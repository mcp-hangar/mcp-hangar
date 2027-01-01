"""Tier 0 live verification: a front-door call checks ``Mcp-Param-*`` without listing (#2343).

BLACK-BOX against a REAL ``mcp-hangar serve --http`` over the shipped
streamable-HTTP ``/mcp`` surface, with ``tool_access.mode: front_door``, API-key
auth and ``headers.param_validation.required: true``. The caller may invoke
tools and holds no management permission. The upstream's ``lookup`` declares
``x-mcp-header: Region`` on its ``region`` argument.

A front-door ``tools/call`` used to run the whole ``tools/list`` before it
dispatched, to learn the called tool's schema. It now resolves that one tool.
What the listing guaranteed must still hold on the served app (ADR-025):

- a header that agrees with the body is served. Under ``required`` this is the
  proof that the schema was resolved and the header checked against it: a call
  whose header nobody checked is refused there;
- a header that disagrees with the body is refused before dispatch, HTTP 400;
- a header the tool does not declare, which nobody can check, is refused with
  ``HEADER_MISMATCH`` (-32020) under ``required``;
- a call with arguments and no ``Mcp-Param-*`` header, of a tool that declares
  none, is served;
- none of these calls writes an ``authorization_denied`` line: the caller asked
  for no management tool.

Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_front_door_call_resolves_only_the_called_tool.py \
        -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from mcp_hangar.tasks_wire import HEADER_MISMATCH
from tests.live import _group_support as gs
from tests.live.conftest import _MATH_SERVER, running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t0]

_TENANT = "tenant-agent"
_TOOL = "lookup"
_REGION_SERVER = Path(__file__).with_name("_region_server.py")
_MODERN = "2026-07-28"
_ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": _MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "called-tool-live-probe", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}

_CONFIG = """\
logging:
  level: INFO
  json_format: true
tool_access:
  mode: front_door
  required_catalogue:
    servers: [region, math]
headers:
  param_validation:
    required: true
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
    - principal: "svc:{tenant}"
      role: service-account
      scope: global
mcp_servers:
  region:
    mode: subprocess
    command: ["{python}", "{server}"]
    idle_ttl_s: 60
    tool_projection:
      flat: [lookup]
  math:
    mode: subprocess
    command: ["{python}", "{math}"]
    env:
      MCP_TRANSPORT: stdio
    idle_ttl_s: 60
    tool_projection:
      flat: [add]
"""


@dataclass
class _FrontDoor:
    base_url: str
    key: str
    log_path: Path

    def denials(self) -> list[dict[str, Any]]:
        lines = []
        for raw in self.log_path.read_text(errors="replace").splitlines():
            if not raw.startswith("{"):
                continue
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if line.get("event") == "authorization_denied":
                lines.append(line)
        return lines

    def lookup(self, region: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        return self.call(_TOOL, {"region": region}, headers)

    def call(
        self, tool: str, arguments: dict[str, Any], headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, Any]]:
        """One stateless modern ``tools/call``: (HTTP status, the JSON-RPC answer or ``{}``)."""
        request_headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": _MODERN,
            "Mcp-Method": "tools/call",
            "Mcp-Name": tool,
            "X-API-Key": self.key,
            **(headers or {}),
        }
        params = {"name": tool, "arguments": arguments, "_meta": _ENVELOPE}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        response = httpx.post(f"{self.base_url}/mcp", headers=request_headers, content=json.dumps(body), timeout=60)
        text = response.text.lstrip()
        if not text.startswith("{"):
            text = next((line[len("data: ") :] for line in text.splitlines() if line.startswith("data: ")), "{}")
        try:
            answer = json.loads(text)
        except ValueError:
            answer = {}
        return response.status_code, answer if isinstance(answer, dict) else {}


@pytest.fixture(scope="module")
def front_door(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_FrontDoor]:
    if not _MATH_SERVER.exists():
        pytest.skip(f"stub backend not found at {_MATH_SERVER}")
    workdir = tmp_path_factory.mktemp("call_resolves_called_tool")
    auth_db = workdir / "auth.db"
    try:
        keys = gs.seed_tenant_keys(auth_db, [_TENANT])
    except Exception as exc:  # noqa: BLE001 -- fixture prerequisite: skip, never fail
        pytest.skip(f"could not seed tenant API keys: {exc}")

    config = _CONFIG.format(
        auth_db=str(auth_db),
        tenant=_TENANT,
        python=sys.executable,
        server=str(_REGION_SERVER),
        math=str(_MATH_SERVER),
    )
    # Ready once both are projected. They start one after another, and between the
    # two `add` is a name nobody holds.
    with running_hangar(workdir, config, wait_for_ready=True) as hangar:
        door = _FrontDoor(base_url=hangar.base_url, key=keys[_TENANT], log_path=hangar.log_path)
        # One served call of each tool, so that a test which fails is not about the setup.
        for tool, arguments, headers in (
            (_TOOL, {"region": "eu-west-1"}, {"Mcp-Param-Region": "eu-west-1"}),
            ("add", {"a": 1, "b": 2}, {}),
        ):
            status, answer = door.call(tool, arguments, headers)
            assert status == 200 and "result" in answer, (tool, status, answer, hangar.output())
        yield door


def _served(answer: dict[str, Any]) -> bool:
    return "result" in answer and not answer["result"].get("isError")


def test_a_header_that_agrees_with_the_body_is_served(front_door: _FrontDoor) -> None:
    status, answer = front_door.lookup("eu-west-1", {"Mcp-Param-Region": "eu-west-1"})

    assert status == 200, answer
    assert _served(answer), answer
    assert "eu-west-1" in json.dumps(answer["result"])


def test_a_header_that_disagrees_with_the_body_is_refused_before_dispatch(front_door: _FrontDoor) -> None:
    status, answer = front_door.lookup("eu-west-1", {"Mcp-Param-Region": "us-east-1"})

    assert status == 400, answer
    assert not _served(answer), answer


def test_a_header_nobody_checked_is_refused_under_required(front_door: _FrontDoor) -> None:
    _, answer = front_door.lookup("eu-west-1", {"Mcp-Param-Region": "eu-west-1", "Mcp-Param-Tier": "gold"})

    assert answer.get("error", {}).get("code") == HEADER_MISMATCH, answer
    assert "could not be validated" in answer["error"]["message"]


def test_a_call_with_arguments_and_no_header_is_served_and_records_no_denial(front_door: _FrontDoor) -> None:
    before = len(front_door.denials())

    status, answer = front_door.call("add", {"a": 2, "b": 3})
    front_door.lookup("eu-west-1", {"Mcp-Param-Region": "eu-west-1"})

    assert status == 200 and _served(answer), answer
    assert "5" in json.dumps(answer["result"])
    assert front_door.denials()[before:] == []
