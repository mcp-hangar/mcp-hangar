"""Hangar as the MCP client under test, for the official conformance suite (#1902).

    npx @modelcontextprotocol/conformance client --command "python tests/conformance/hangar_client.py"

The suite starts a scenario's test server and appends its URL to the command.
Hangar meets upstreams as a client, so this puts that URL in a config as a
remote server, starts `serve --http` on it, and drives the gateway the way a
caller would: start the server (Hangar's initialize, or its stateless discover
on 2026-07-28), read its tools, and call them through `hangar_call`. A scenario
that names its calls in `MCP_CONFORMANCE_CONTEXT` (`toolCalls`) gets exactly
those, in order, with the arguments verbatim -- a `null` included, since what is
judged is how Hangar mirrors it (#2011). Otherwise the first tool is called.
What the suite then judges is what Hangar sent the test server.

The SEP-2322 scenario goes through the front door instead (#2010). Its tools
ask for input mid-call, and Hangar answers no input request itself (#2013): it
hands the request to its caller sealed, and sends the caller's answers and the
upstream's own `requestState` upstream on the retry. That relay is the front
door's flat tools/call (#2313); `hangar_call` has none. So the server's tools
are projected flat under `tool_access.mode: front_door`, which needs a tenant
and so an API key, and this harness is the caller that answers.

The endpoint is loopback, which the SSRF policy refuses for a server registered
over the API; a server declared in config.yaml is the operator's own and is not
checked, so the config file is the right door here.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import IO

# One id per launch: only this harness's own gateway serves it, so it is what
# tells that gateway apart from another process on the same port (#2374). The
# id stays inside Hangar; the upstream never sees it.
SERVER = f"upstream-{secrets.token_hex(4)}"
# The test server answers tools/list only: a tools/call would get -32601 and
# fail the run, as the reference client notes.
LIST_ONLY = {"json-schema-ref-no-deref"}
# SEP-1613: the schema Hangar shows for this tool is echoed back through that
# one, and the test server checks that `$schema`, `$defs` and the rest survived.
SCHEMA_SCENARIO = "json-schema-2020-12-preservation"
SCHEMA_TOOL, ECHO_TOOL = "json_schema_2020_12_tool", "json_schema_echo"
# SEP-2322: the test server's tools, which a front-door caller reaches flat.
MRTR_SCENARIO = "sep-2322-client-request-state"
ECHO_STATE, NO_STATE = "test_mrtr_echo_state", "test_mrtr_no_state"
UNRELATED, NO_RESULT_TYPE = "test_mrtr_unrelated", "test_mrtr_no_result_type"
MRTR_TOOLS = (ECHO_STATE, NO_STATE, UNRELATED, NO_RESULT_TYPE)
TENANT = "conformance"
PRINCIPAL = f"svc:{TENANT}"
# How many ports a gateway may lose to another process before the run fails.
PORT_ATTEMPTS = 3
# How long the harness waits for its gateway, relaunches included. Below the
# suite's per-client `--timeout` in conformance.yml (#2373), so a gateway that
# never comes up is reported here, with its log, and not as a bare suite
# timeout. On the slowest runner seen every scenario was done within 34 s.
GATEWAY_WAIT_S = 90


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _request(method: str, url: str, timeout: float = 60, headers: dict[str, str] | None = None) -> dict:
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    return json.loads(body) if body else {}


async def _call(gateway: str, calls: list[tuple[str, dict]]) -> None:
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(gateway + "/mcp") as (read, write, *_):
        async with ClientSession(read, write) as session:
            await session.initialize()
            # One hangar_call per call, in order: a batch runs its calls in parallel.
            for tool, arguments in calls:
                result = await session.call_tool(
                    "hangar_call", {"calls": [{"mcp_server": SERVER, "tool": tool, "arguments": arguments}]}
                )
                print(result.content[0].text, file=sys.stderr)


async def _call_front_door(gateway: str, headers: dict[str, str]) -> None:
    """Call the SEP-2322 tools flat, as a 2026-07-28 caller that answers what they ask.

    The SDK client drives the rounds: it answers the elicitation and retries
    with the sealed state Hangar handed it, under a new id. The first round of
    the state-echoing tool is taken by hand so that an unrelated call runs
    between it and its retry, which is what the isolation check judges.
    """
    from mcp import Client
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
    from mcp_types import ElicitResult, InputRequiredResult

    confirmed = ElicitResult(action="accept", content={"confirmed": True})

    async def confirm(context: object, params: object) -> ElicitResult:
        return confirmed

    transport = streamable_http_client(gateway + "/mcp", http_client=create_mcp_http_client(headers=headers))
    async with Client(transport, elicitation_callback=confirm) as client:
        first = await client.session.call_tool(ECHO_STATE, {}, allow_input_required=True)
        print(first, file=sys.stderr)
        print(await client.call_tool(UNRELATED, {}), file=sys.stderr)
        if isinstance(first, InputRequiredResult):
            answers = dict.fromkeys(first.input_requests or {}, confirmed)
            retried = await client.call_tool(ECHO_STATE, {}, input_responses=answers, request_state=first.request_state)
            print(retried, file=sys.stderr)
        for tool in (NO_STATE, NO_RESULT_TYPE):
            print(await client.call_tool(tool, {}), file=sys.stderr)


def _context_calls() -> list[tuple[str, dict]]:
    """The calls the scenario asks for in ``MCP_CONFORMANCE_CONTEXT``, or none."""
    context = json.loads(os.environ.get("MCP_CONFORMANCE_CONTEXT") or "{}")
    return [(call["name"], call.get("arguments") or {}) for call in context.get("toolCalls") or []]


def _is_ours(gateway: str, headers: dict[str, str]) -> bool:
    """Whether this harness's own gateway is the one answering on the port (#2374).

    Another harness's gateway answers ``/health/live`` just as well, and
    driving it would judge two scenarios on the wrong client's traffic. Only
    this gateway serves ``SERVER``.
    """
    try:
        found = _request("GET", f"{gateway}/api/mcp_servers/{SERVER}", timeout=5, headers=headers)
    except (OSError, ValueError):
        return False
    return isinstance(found, dict) and found.get("mcp_server_id") == SERVER


def _start_gateway(config: Path, log: IO[str], headers: dict[str, str]) -> tuple[subprocess.Popen[bytes], str]:
    """Start the gateway and wait until it answers; on another port if its own was taken (#2371).

    ``_free_port`` names a port that was free a moment ago. On a loaded runner
    the gateway binds it many seconds later, while every other scenario's
    harness, gateway and test server start too, and whatever took the port in
    between makes the gateway exit at once. Polling the port alone then waited
    a minute on a dead gateway, past the suite's own timeout, and the scenario
    failed with nothing said about why.
    """
    deadline = time.monotonic() + GATEWAY_WAIT_S
    for _ in range(PORT_ATTEMPTS):
        port = _free_port()
        log.seek(0)
        log.truncate()
        process = subprocess.Popen(
            [
                str(Path(sys.executable).with_name("mcp-hangar")),
                "--config",
                str(config),
                "serve",
                "--http",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            # Its own `data/`: from the repository root every gateway of the run
            # shared one event store and replayed the others' events.
            cwd=config.parent,
        )
        gateway = f"http://127.0.0.1:{port}"
        try:
            while process.poll() is None:
                if _is_ours(gateway, headers):
                    return process, gateway
                if time.monotonic() > deadline:
                    raise RuntimeError(f"the gateway did not answer within {GATEWAY_WAIT_S} s")
                time.sleep(0.5)
        except BaseException:
            process.terminate()
            process.wait(timeout=30)
            raise
        log.seek(0)
        if "address already in use" not in log.read():
            raise RuntimeError(f"the gateway exited with code {process.returncode} before it became healthy")
        print(f"port {port} was taken before the gateway bound it; starting it on another", file=sys.stderr)
    raise RuntimeError(f"the gateway lost its port {PORT_ATTEMPTS} times")


def _config(url: str, scenario: str, tmp: Path) -> tuple[str, dict[str, str]]:
    """The gateway's config for *scenario*, and the headers its caller presents."""
    server = f"  {SERVER}:\n    mode: remote\n    endpoint: {json.dumps(url)}\n    idle_ttl_s: 300\n"
    if scenario != MRTR_SCENARIO:
        return f"logging:\n  level: WARNING\nmcp_servers:\n{server}", {}
    from mcp_hangar.auth.infrastructure.sqlite_store import SQLiteApiKeyStore

    auth_db = tmp / "auth.db"
    store = SQLiteApiKeyStore(auth_db)
    store.initialize()
    try:
        key = store.create_key(principal_id=PRINCIPAL, name="conformance", tenant_id=TENANT)
    finally:
        store.close()
    config = f"""\
logging:
  level: WARNING
tool_access:
  mode: front_door
auth:
  enabled: true
  allow_anonymous: false
  api_key:
    enabled: true
    header_name: X-API-Key
  storage:
    driver: sqlite
    path: {json.dumps(str(auth_db))}
  role_assignments:
    - principal: "{PRINCIPAL}"
      role: developer
      scope: global
mcp_servers:
{server}    tool_projection:
      flat: [{", ".join(MRTR_TOOLS)}]
"""
    return config, {"X-API-Key": key}


def main() -> int:
    url = sys.argv[-1]
    scenario = os.environ.get("MCP_CONFORMANCE_SCENARIO", "")
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config.yaml"
        text, headers = _config(url, scenario, Path(tmp))
        config.write_text(text, encoding="utf-8")
        log = open(Path(tmp) / "gateway.log", "w+", encoding="utf-8")  # noqa: SIM115 -- read back on failure
        gateway_process = None
        try:
            gateway_process, gateway = _start_gateway(config, log, headers)
            _request("POST", f"{gateway}/api/mcp_servers/{SERVER}/start", headers=headers)
            tools = _request("GET", f"{gateway}/api/mcp_servers/{SERVER}/tools", headers=headers).get("tools", [])
            print(f"listed {[t.get('name') for t in tools]}", file=sys.stderr)
            if scenario == MRTR_SCENARIO:
                asyncio.run(_call_front_door(gateway, headers))
            elif scenario == SCHEMA_SCENARIO:
                shown = next((t for t in tools if t.get("name") == SCHEMA_TOOL), {})
                asyncio.run(_call(gateway, [(ECHO_TOOL, {"schema": shown.get("inputSchema", {})})]))
            elif calls := _context_calls():
                asyncio.run(_call(gateway, calls))
            elif tools and scenario not in LIST_ONLY:
                asyncio.run(_call(gateway, [(tools[0]["name"], {"a": 2, "b": 3})]))
            return 0
        except Exception as error:
            if isinstance(error, urllib.error.HTTPError):
                # The gateway names the reason in the body; the exception's own
                # text is only the status line (#2377).
                body = error.read()[:2000].decode("utf-8", "replace")
                print(f"HTTP {error.code} from {error.filename}: {body}", file=sys.stderr)
            log.seek(0)
            print(log.read()[-4000:], file=sys.stderr)
            raise
        finally:
            if gateway_process is not None:
                gateway_process.terminate()
                gateway_process.wait(timeout=30)


if __name__ == "__main__":
    sys.exit(main())
