"""Tier 0 live verification: a successful front-door call writes at most 3 INFO lines (#2395).

BLACK-BOX against a REAL ``mcp-hangar serve --http`` over the shipped
streamable-HTTP ``/mcp`` surface, set up as the #2311 profile was:
``tool_access.mode: front_door``, an OIDC caller with a tenant whose JWKS this
module serves on loopback, and a remote stateless HTTP upstream
(``_echo_server.py``). Each call is one stateless ``2026-07-28`` ``tools/call``
on a kept-alive connection. The server's JSON log is read back after warm calls.

At ``INFO`` a successful call writes three lines: the ``AuthenticationSucceeded``
and ``AuthorizationGranted`` domain events, and ``front_door_tool_call``. The
JWT and middleware authentication lines and the four batch-of-one lines are
``DEBUG``. A failing call still writes its ``WARNING``.

Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_front_door_info_lines.py -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.live.conftest import _free_port, running_hangar
from tests.live.test_t2_session_suspension import _AUDIENCE, _Issuer

pytestmark = [pytest.mark.live, pytest.mark.t0]

_ECHO_SERVER = Path(__file__).with_name("_echo_server.py")
_MODERN = "2026-07-28"
_ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": _MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "info-lines-live-probe", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
_TENANT = "tenant-a"
_WARM_UP = 5
_CALLS = 20
_BUDGET = 3
#: The lines option B keeps at INFO for a successful call: one authentication, one authorization, the call.
_KEPT = {"domain_event AuthenticationSucceeded", "domain_event AuthorizationGranted", "front_door_tool_call"}

_CONFIG = """\
logging:
  level: INFO
  json_format: true
tool_access:
  mode: front_door
auth:
  enabled: true
  allow_anonymous: false
  api_key:
    enabled: false
  oidc:
    enabled: true
    issuer: "{issuer}"
    audience: "{audience}"
    jwks_uri: "{jwks_uri}"
  role_assignments:
    - principal: "user:jwt-agent"
      role: developer
      scope: global
mcp_servers:
  echo:
    mode: remote
    endpoint: "{endpoint}"
    tool_projection:
      flat: [echo, fail]
"""


@dataclass
class _FrontDoor:
    client: httpx.Client
    token: str
    log_path: Path

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """One stateless modern ``tools/call``; the JSON-RPC answer or ``{}``."""
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.token}",
            "MCP-Protocol-Version": _MODERN,
            "Mcp-Method": "tools/call",
            "Mcp-Name": tool,
        }
        params = {"name": tool, "arguments": arguments, "_meta": _ENVELOPE}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        response = self.client.post("/mcp", headers=headers, content=json.dumps(body))
        text = response.text.lstrip()
        if not text.startswith("{"):
            text = next((line[len("data: ") :] for line in text.splitlines() if line.startswith("data: ")), "{}")
        try:
            answer = json.loads(text)
        except ValueError:
            answer = {}
        return answer if isinstance(answer, dict) else {}

    def lines(self) -> list[dict[str, Any]]:
        lines = []
        for raw in self.log_path.read_text(errors="replace").splitlines():
            if not raw.startswith("{"):
                continue
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict):
                lines.append(line)
        return lines

    def lines_of(self, calls: int, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
        """Every log line written while *calls* calls run, once the last call's line is in."""
        before = len(self.lines())
        for _ in range(calls):
            self.call(tool, arguments)
        deadline = time.monotonic() + 10
        while True:
            written = self.lines()[before:]
            done = sum(line.get("event") == "front_door_tool_call" for line in written) >= calls
            if done or time.monotonic() > deadline:
                return written
            time.sleep(0.05)


def _key(line: dict[str, Any]) -> str:
    event = str(line.get("event"))
    return f"{event} {line['event_type']}" if "event_type" in line else event


@pytest.fixture(scope="module")
def upstream_endpoint() -> Iterator[str]:
    port = _free_port()
    process = subprocess.Popen(  # noqa: S603 -- this checkout's stub, this interpreter
        [sys.executable, str(_ECHO_SERVER), str(port)],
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
            pytest.skip("the echo upstream never came up")
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture(scope="module")
def front_door(tmp_path_factory: pytest.TempPathFactory, upstream_endpoint: str) -> Iterator[_FrontDoor]:
    issuer = _Issuer()
    workdir = tmp_path_factory.mktemp("front_door_info_lines")
    config = _CONFIG.format(
        issuer=issuer.issuer, audience=_AUDIENCE, jwks_uri=issuer.jwks_uri, endpoint=upstream_endpoint
    )
    try:
        with running_hangar(workdir, config) as hangar, httpx.Client(base_url=hangar.base_url, timeout=60) as client:
            door = _FrontDoor(client=client, token=issuer.token(tenant_id=_TENANT), log_path=hangar.log_path)
            # The first calls reach the upstream and fetch the JWKS; the tests read a warm front door.
            deadline = time.monotonic() + 30
            served = 0
            while served < _WARM_UP:
                answer = door.call("echo", {"text": "warm"})
                if "result" in answer and not answer["result"].get("isError"):
                    served += 1
                elif time.monotonic() > deadline:
                    pytest.fail(f"the front door never served echo: {answer}\n{hangar.output()}")
                else:
                    time.sleep(0.2)
            yield door
    finally:
        issuer.close()


def test_a_successful_call_writes_at_most_three_info_lines(front_door: _FrontDoor) -> None:
    written = front_door.lines_of(_CALLS, "echo", {"text": "hello"})

    info = Counter(_key(line) for line in written if line.get("level") == "info")
    calls = [line for line in written if line.get("event") == "front_door_tool_call"]
    assert [line["outcome"] for line in calls] == ["ok"] * _CALLS, calls
    assert info.total() <= _BUDGET * _CALLS, (info.total() / _CALLS, info)
    assert set(info) <= _KEPT, info


def test_a_failing_call_still_writes_its_warning(front_door: _FrontDoor) -> None:
    written = front_door.lines_of(1, "fail", {"text": "boom"})

    calls = [line for line in written if line.get("event") == "front_door_tool_call"]
    assert [line["outcome"] for line in calls] == ["tool_error"], calls
    assert any(line.get("level") == "warning" for line in written), Counter(_key(line) for line in written)
