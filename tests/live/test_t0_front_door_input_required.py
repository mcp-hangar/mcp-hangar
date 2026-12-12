"""Tier 0 live verification: an upstream's InputRequiredResult reaches a front-door caller and back (#2313).

BLACK-BOX against a REAL ``mcp-hangar serve --http`` with
``tool_access.mode: front_door`` and API-key auth, over the shipped
streamable-HTTP ``/mcp`` surface. Its one upstream is a real SDK server over
HTTP (``_input_required_server.py``, stateless, 2026-07-28) whose tool ``ask``
answers an ``InputRequiredResult`` (SEP-2322) and completes once it gets its
own sealed ``requestState`` back with the answers.

- A 2026-07-28 caller gets ``resultType: input_required`` with the upstream's
  elicitation, and a state it cannot read. Before #2313 it got ``isError: true``
  ("cannot return as a tool result").
- Its retry completes, ``state-ok``: the upstream verified its own state, so
  the gateway handed it back byte for byte.
- Another tenant replaying that state, and a tampered state, get ``-32602``.
- With an L7 egress policy on the upstream, the policy reads the answers
  (#2342): an answer it allows reaches the upstream, one with a secret it scans
  for is refused in Enforce and passes in Audit, and the size limit counts the
  answers with the arguments.
- A 2025-11-25 caller gets a tool error that says why, not the result.

Skip-safe like the rest of the tier. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_front_door_input_required.py -m "live and t0"
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.live import _group_support as gs
from tests.live.conftest import _free_port, running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t0]

_TENANT = "tenant-asking"
_OTHER_TENANT = "tenant-other"
_ADMIN = "tenant-admin"
_TOOL = "ask"
_CAPABILITY_SERVER = Path(__file__).with_name("_input_required_server.py")
_ANSWER = {"action": "accept", "content": {"item": "first"}}
_MODERN = "2026-07-28"

_CONFIG = """\
logging:
  level: INFO
tool_access:
  mode: front_door
auth:
  enabled: true
  allow_anonymous: true
  api_key:
    enabled: true
    header_name: X-API-Key
  storage:
    driver: sqlite
    path: {auth_db}
  role_assignments:
    - principal: "svc:{tenant}"
      role: developer
      scope: global
    - principal: "svc:{other}"
      role: developer
      scope: global
    - principal: "svc:{admin}"
      role: admin
      scope: global
mcp_servers:
  asking:
    mode: remote
    endpoint: "{endpoint}"
    tool_projection:
      flat: [{tool}]
"""


@dataclass
class _FrontDoor:
    base_url: str
    api_key: str
    other_key: str
    admin_key: str


@pytest.fixture(scope="module")
def upstream_endpoint() -> Iterator[str]:
    port = _free_port()
    endpoint = f"http://127.0.0.1:{port}/mcp"
    process = subprocess.Popen(  # noqa: S603 -- this checkout's stub, this interpreter
        [sys.executable, str(_CAPABILITY_SERVER), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.skip("the input-required upstream never came up")
        yield endpoint
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture(scope="module")
def front_door(tmp_path_factory: pytest.TempPathFactory, upstream_endpoint: str) -> Iterator[_FrontDoor]:
    workdir = tmp_path_factory.mktemp("front_door_input_required")
    auth_db = workdir / "auth.db"
    try:
        keys = gs.seed_tenant_keys(auth_db, [_TENANT, _OTHER_TENANT, _ADMIN])
    except Exception as exc:  # noqa: BLE001 -- fixture prerequisite: skip, never fail
        pytest.skip(f"could not seed tenant API keys: {exc}")

    config = _CONFIG.format(
        auth_db=str(auth_db), tenant=_TENANT, other=_OTHER_TENANT, admin=_ADMIN, endpoint=upstream_endpoint, tool=_TOOL
    )
    with running_hangar(workdir, config) as hangar:
        door = _FrontDoor(
            base_url=hangar.base_url, api_key=keys[_TENANT], other_key=keys[_OTHER_TENANT], admin_key=keys[_ADMIN]
        )
        _wait_for_the_tool(door)
        yield door


def _post(
    door: _FrontDoor, method: str, params: dict[str, Any], capabilities: dict[str, Any], *, key: str | None = None
) -> httpx.Response:
    meta = {
        "io.modelcontextprotocol/protocolVersion": _MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "input-required-probe", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": capabilities,
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": _MODERN,
        "Mcp-Method": method,
        "X-API-Key": key or door.api_key,
    }
    if method == "tools/call":
        headers["Mcp-Name"] = params["name"]
    body = {"jsonrpc": "2.0", "id": 41, "method": method, "params": {**params, "_meta": meta}}
    return httpx.post(f"{door.base_url}/mcp", headers=headers, content=json.dumps(body), timeout=60)


def _payload(response: httpx.Response) -> dict[str, Any]:
    text = response.text.lstrip()
    if not text.startswith("{"):
        text = next(line[len("data: ") :] for line in text.splitlines() if line.startswith("data: "))
    return dict(json.loads(text))


def _wait_for_the_tool(door: _FrontDoor) -> None:
    """The front door warms its upstream after boot; wait until the caller's listing holds the tool."""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        answer = _payload(_post(door, "tools/list", {}, {}))
        if _TOOL in [tool["name"] for tool in answer.get("result", {}).get("tools", [])]:
            return
        time.sleep(0.5)
    pytest.fail(f"{_TOOL} never reached the front door's listing")


def _first_round(door: _FrontDoor) -> dict[str, Any]:
    payload = _payload(_post(door, "tools/call", {"name": _TOOL, "arguments": {}}, {"elicitation": {}}))
    assert "result" in payload, payload
    return dict(payload["result"])


def _retry(door: _FrontDoor, state: str, *, key: str | None = None, answer: dict[str, Any] = _ANSWER) -> dict[str, Any]:
    params = {"name": _TOOL, "arguments": {}, "inputResponses": {"q": answer}, "requestState": state}
    return _payload(_post(door, "tools/call", params, {"elicitation": {}}, key=key))


def test_the_caller_gets_the_upstreams_input_required_result(front_door: _FrontDoor) -> None:
    result = _first_round(front_door)

    assert result["resultType"] == "input_required", result
    assert result["inputRequests"]["q"]["method"] == "elicitation/create"
    assert result["inputRequests"]["q"]["params"]["message"] == "Which item?"
    assert isinstance(result["requestState"], str)


def test_the_retry_completes_with_the_upstreams_own_state(front_door: _FrontDoor) -> None:
    payload = _retry(front_door, _first_round(front_door)["requestState"])

    assert "error" not in payload, payload
    assert payload["result"].get("isError") is not True, payload
    text = payload["result"]["content"][0]["text"]
    assert text.startswith("state-ok round-1 "), text
    assert json.loads(text[len("state-ok round-1 ") :]) == {"q": _ANSWER}


def test_another_tenant_and_a_tampered_state_are_refused(front_door: _FrontDoor) -> None:
    state = _first_round(front_door)["requestState"]

    replayed = _retry(front_door, state, key=front_door.other_key)
    tampered = _retry(front_door, state[:-4] + ("AAAA" if not state.endswith("AAAA") else "BBBB"))

    for payload in (replayed, tampered):
        assert payload["error"]["code"] == -32602, payload
        assert payload["error"]["message"] == "Invalid or expired requestState"


#: A JWT-shaped value, which the L7 ``jwt`` secret-pattern group matches.
_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlLXZhbHVl"
_SECRET_ANSWER = {"action": "accept", "content": {"item": _JWT}}


def _with_policy(door: _FrontDoor, policy: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    path = f"{door.base_url}/api/mcp_servers/asking/l7_policy"
    headers = {"X-API-Key": door.admin_key}
    put = httpx.put(path, json=policy, headers=headers, timeout=30)
    assert put.status_code in (200, 204), put.text[:300]
    try:
        return _retry(door, _first_round(door)["requestState"], answer=answer)
    finally:
        httpx.delete(path, headers=headers, timeout=30)


def _completed(payload: dict[str, Any]) -> None:
    assert "error" not in payload, payload
    assert payload["result"].get("isError") is not True, payload
    text = payload["result"]["content"][0]["text"]
    assert text.startswith("state-ok round-1 "), text


@pytest.mark.parametrize("mode", ["Enforce", "Audit"])
def test_a_policy_governed_upstream_gets_the_answers_it_allows(front_door: _FrontDoor, mode: str) -> None:
    policy = {"arguments": {"secretPatterns": ["jwt"]}, "defaultAction": "Allow", "mode": mode}

    _completed(_with_policy(front_door, policy, _ANSWER))


def test_an_answer_with_a_secret_is_refused_in_enforce_and_passes_in_audit(front_door: _FrontDoor) -> None:
    enforce = {"arguments": {"secretPatterns": ["jwt"]}, "defaultAction": "Allow", "mode": "Enforce"}
    audit = {**enforce, "mode": "Audit"}

    refused = _with_policy(front_door, enforce, _SECRET_ANSWER)
    assert refused["result"]["isError"] is True, refused
    assert refused["result"]["content"][0]["text"].startswith("Refused by MCP Hangar (l7): deny"), refused
    assert _JWT not in json.dumps(refused)
    _completed(_with_policy(front_door, audit, _SECRET_ANSWER))


def test_the_size_limit_counts_the_answers(front_door: _FrontDoor) -> None:
    # Room for the empty arguments, not for the arguments and the answer.
    policy = {"arguments": {"maxPayloadBytes": 16}, "defaultAction": "Allow", "mode": "Enforce"}

    payload = _with_policy(front_door, policy, _ANSWER)

    assert payload["result"]["isError"] is True, payload
    assert payload["result"]["content"][0]["text"].startswith("Refused by MCP Hangar (l7): deny"), payload


def test_a_2025_11_25_caller_gets_a_tool_error_that_says_why(front_door: _FrontDoor) -> None:
    from mcp_hangar.fastmcp_server.input_required_relay import UNSUPPORTED_TEXT

    legacy = "2025-11-25"
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": legacy,
        "X-API-Key": front_door.api_key,
    }
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": legacy,
            "capabilities": {"elicitation": {}},
            "clientInfo": {"name": "p", "version": "0"},
        },
    }
    assert httpx.post(f"{front_door.base_url}/mcp", headers=headers, json=init, timeout=60).status_code == 200
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": _TOOL, "arguments": {}}}
    payload = _payload(httpx.post(f"{front_door.base_url}/mcp", headers=headers, json=call, timeout=60))

    assert payload["result"]["isError"] is True, payload
    assert payload["result"]["content"][0]["text"] == UNSUPPORTED_TEXT
