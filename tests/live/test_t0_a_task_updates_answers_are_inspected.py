"""Tier 0 live verification: a ``tasks/update``'s answers are read as a retry's are (#2388).

BLACK-BOX against a REAL ``mcp-hangar serve --http`` with the governed task
relay on and API-key tenants, over the shipped streamable-HTTP ``/mcp``
surface. Its one upstream, ``_task_server.py``, answers every ``job`` call with
a new task and logs each ``tasks/update`` it is sent, answers included. Each
topology runs its own gateway: on ``front_door`` the task is created by the
flat ``tools/call`` of ``job``, on ``egress`` by ``hangar_call``.

An L7 egress policy is set on the upstream over REST, a task is created, and
its owner sends a ``tasks/update``:

- with no policy, the answers reach the upstream as sent;
- a secret the policy scans for is refused in Enforce with ``-32602`` and
  ``data.error_type: EgressPolicyDeniedError``, and the upstream is asked
  nothing about the task: no ``tasks/get`` probe, no ``tasks/update``;
- the same answers pass in Audit, reach the upstream unchanged, and the
  gateway logs the would-be verdict;
- answers over ``arguments.maxPayloadBytes`` are refused in Enforce;
- answers the policy allows reach the upstream unchanged.

Skip-safe like the rest of the tier. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_a_task_updates_answers_are_inspected.py -m "live and t0"
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from mcp_hangar.tasks_wire import EXTENSION_ID
from tests.live import _group_support as gs
from tests.live.conftest import running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t0]

_TASK_SERVER = Path(__file__).with_name("_task_server.py")
_OWNER, _ADMIN = "tenant-task-owner", "tenant-task-admin"
_SERVER_ID = "jobs"
_TOOL = "job"
_MODERN = "2026-07-28"
#: A JWT-shaped value, which the L7 ``jwt`` secret-pattern group matches.
_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlLXZhbHVl"
_ANSWERS = {"q": {"action": "accept", "content": {"item": "first"}}}
_SECRET_ANSWERS = {"q": {"action": "accept", "content": {"item": _JWT}}}

_CONFIG = """\
logging:
  level: INFO
relay_tasks_enabled: true
tool_access:
  mode: {topology}
auth:
  enabled: true
  allow_anonymous: false
  api_key:
    enabled: true
    header_name: X-API-Key
  storage:
    driver: sqlite
    path: {auth_db}
  role_assignments:
    - principal: "svc:{owner}"
      role: developer
      scope: global
    - principal: "svc:{admin}"
      role: admin
      scope: global
mcp_servers:
  {server_id}:
    mode: subprocess
    command: ["{python}", "{task_server}", "{upstream_log}"]
    idle_ttl_s: 120
{flat}"""


@dataclass
class _Gateway:
    topology: str
    client: httpx.Client
    owner_key: str
    admin_key: str
    upstream_log: Path
    log_path: Path

    def upstream(self, task_id: str) -> list[dict[str, Any]]:
        """The follow-ups the upstream was sent for *task_id*, in order; the call that created it is not one."""
        lines = self.upstream_log.read_text().splitlines()
        entries = map(json.loads, lines)
        return [e for e in entries if e["task_id"] == task_id and e["method"].startswith("tasks/")]

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")


def _jsonrpc(text: str) -> dict[str, Any]:
    """The JSON-RPC payload, from plain JSON or from an SSE ``data:`` frame."""
    stripped = text.lstrip()
    if stripped.startswith("{"):
        return dict(json.loads(stripped))
    for line in text.splitlines():
        if line.startswith("data: "):
            return dict(json.loads(line[len("data: ") :]))
    raise AssertionError(f"no JSON-RPC payload in: {text[:300]}")


def _post(gateway: _Gateway, method: str, params: dict[str, Any], name: str) -> dict[str, Any]:
    """One request on the modern wire, from a caller that declared the tasks extension."""
    headers = {
        "MCP-Protocol-Version": _MODERN,
        "Mcp-Method": method,
        "Mcp-Name": name,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "X-API-Key": gateway.owner_key,
    }
    envelope = {
        "io.modelcontextprotocol/protocolVersion": _MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "t0-task-update-answers", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {"extensions": {EXTENSION_ID: {}}},
    }
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": envelope}}
    return _jsonrpc(gateway.client.post("/mcp", headers=headers, content=json.dumps(body)).text)


def _create(gateway: _Gateway) -> str:
    """A new task of ``job``, created the way the topology creates one; its id."""
    if gateway.topology == "front_door":
        payload = _post(gateway, "tools/call", {"name": _TOOL, "arguments": {}}, name=_TOOL)
        result = payload.get("result") or {}
        assert result.get("resultType") == "task", payload
        return str(result["taskId"])
    call = {"calls": [{"mcp_server": _SERVER_ID, "tool": _TOOL, "arguments": {}}]}
    payload = _post(gateway, "tools/call", {"name": "hangar_call", "arguments": call}, name="hangar_call")
    [result] = json.loads(payload["result"]["content"][0]["text"])["results"]
    assert result["success"], result
    return str(result["result"]["task"]["taskId"])


def _update(gateway: _Gateway, task_id: str, answers: dict[str, Any]) -> dict[str, Any]:
    return _post(gateway, "tasks/update", {"taskId": task_id, "inputResponses": answers}, name=task_id)


def _listed(gateway: _Gateway) -> list[str]:
    tools = (_post(gateway, "tools/list", {}, name="tools/list").get("result") or {}).get("tools") or []
    return [tool["name"] for tool in tools]


@pytest.fixture(scope="module", params=["front_door", "egress"])
def gateway(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Gateway]:
    topology: str = request.param
    workdir = tmp_path_factory.mktemp(f"task_update_answers_{topology}")
    auth_db = workdir / "auth.db"
    try:
        keys = gs.seed_tenant_keys(auth_db, [_OWNER, _ADMIN])
    except Exception as exc:  # noqa: BLE001 -- fixture prerequisite: skip, never fail
        pytest.skip(f"could not seed tenant API keys: {exc}")
    upstream_log = workdir / "upstream.jsonl"
    upstream_log.touch()
    config = _CONFIG.format(
        topology=topology,
        auth_db=auth_db,
        owner=_OWNER,
        admin=_ADMIN,
        server_id=_SERVER_ID,
        python=sys.executable,
        task_server=_TASK_SERVER,
        upstream_log=upstream_log,
        # The tool a front door projects under its own name (#1372); a front-door key only.
        flat=f"    tool_projection:\n      flat: [{_TOOL}]\n" if topology == "front_door" else "",
    )
    with (
        running_hangar(workdir, config) as hangar,
        httpx.Client(base_url=hangar.base_url, timeout=30.0) as client,
    ):
        gw = _Gateway(topology, client, keys[_OWNER], keys[_ADMIN], upstream_log, hangar.log_path)
        if topology == "front_door":  # the flat names appear once the boot warm-up lists them
            deadline = time.monotonic() + 60
            while _TOOL not in _listed(gw):
                if time.monotonic() > deadline:
                    pytest.fail(f"{_TOOL} never reached the front door's listing:\n{hangar.output()}")
                time.sleep(0.5)
        yield gw


def _with_policy(gateway: _Gateway, policy: dict[str, Any] | None, answers: dict[str, Any]) -> tuple[str, Any]:
    """Create a task under *policy* and update it with *answers*: the task id and the update's answer."""
    path = f"/api/mcp_servers/{_SERVER_ID}/l7_policy"
    headers = {"X-API-Key": gateway.admin_key}
    if policy is not None:
        put = gateway.client.put(path, json=policy, headers=headers)
        assert put.status_code in (200, 204), put.text[:300]
    try:
        task_id = _create(gateway)
        return task_id, _update(gateway, task_id, answers)
    finally:
        if policy is not None:
            gateway.client.delete(path, headers=headers)


def _policy(mode: str = "Enforce", **arguments: Any) -> dict[str, Any]:
    return {"arguments": arguments or {"secretPatterns": ["jwt"]}, "defaultAction": "Allow", "mode": mode}


def _relayed_unchanged(gateway: _Gateway, task_id: str, payload: dict[str, Any], answers: dict[str, Any]) -> None:
    assert "error" not in payload, payload
    updates = [e for e in gateway.upstream(task_id) if e["method"] == "tasks/update"]
    assert [e["input_responses"] for e in updates] == [answers], gateway.upstream(task_id)


def _refused(gateway: _Gateway, task_id: str, payload: dict[str, Any]) -> None:
    assert payload["error"]["code"] == -32602, payload
    assert payload["error"]["message"] == "Refused by MCP Hangar (l7): deny", payload
    assert payload["error"]["data"] == {"error_type": "EgressPolicyDeniedError"}, payload
    # Refused before the upstream was asked anything about the task: no probe, no update.
    assert gateway.upstream(task_id) == [], gateway.upstream(task_id)


def test_without_a_policy_the_answers_reach_the_upstream_as_sent(gateway: _Gateway) -> None:
    task_id, payload = _with_policy(gateway, None, _SECRET_ANSWERS)

    _relayed_unchanged(gateway, task_id, payload, _SECRET_ANSWERS)


def test_a_secret_in_the_answers_is_refused_in_enforce(gateway: _Gateway) -> None:
    task_id, payload = _with_policy(gateway, _policy(), _SECRET_ANSWERS)

    _refused(gateway, task_id, payload)
    assert "egress_policy_enforced" in gateway.log()


def test_a_secret_in_the_answers_is_observed_in_audit_and_relayed(gateway: _Gateway) -> None:
    observed_before = gateway.log().count("egress_policy_violation_observed")

    task_id, payload = _with_policy(gateway, _policy("Audit"), _SECRET_ANSWERS)

    _relayed_unchanged(gateway, task_id, payload, _SECRET_ANSWERS)
    assert gateway.log().count("egress_policy_violation_observed") == observed_before + 1


def test_answers_over_the_payload_limit_are_refused_in_enforce(gateway: _Gateway) -> None:
    task_id, payload = _with_policy(gateway, _policy(maxPayloadBytes=16), _ANSWERS)

    _refused(gateway, task_id, payload)


def test_answers_the_policy_allows_reach_the_upstream_unchanged(gateway: _Gateway) -> None:
    policy = _policy(secretPatterns=["jwt"], maxPayloadBytes=4096)

    task_id, payload = _with_policy(gateway, policy, _ANSWERS)

    _relayed_unchanged(gateway, task_id, payload, _ANSWERS)
