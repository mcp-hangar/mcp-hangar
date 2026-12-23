"""A server's ``env`` values reach the process it starts and no log record (#2467).

A container's start line is the ``run`` command, and it carried each variable as
``-e NAME=value``. It names the variable now. Every start here goes through
``McpServer`` with ``env`` resolved by the configuration loader, against a stand-in
container runtime that records the arguments it was given.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import structlog

from mcp_hangar.domain.exceptions import McpServerStartError
from mcp_hangar.domain.model.mcp_server import McpServer
from mcp_hangar.infrastructure.launchers.container import _loggable
from mcp_hangar.logging_config import setup_logging
from mcp_hangar.server.config import _interpolate_env_vars

DECLARED = "declared-value-71"
RESOLVED = "resolved-value-42"
#: As a configuration file declares it.
ENV = {"SERVICE_PASSWORD": DECLARED, "SERVICE_ACCOUNT": "${GATEWAY_ACCOUNT}"}

#: The runtime and the upstream in one: it records its arguments, then serves MCP or exits.
_RUNTIME = """\
#!{python}
import json, os, sys
from pathlib import Path

Path({record!r}).write_text(json.dumps([sys.argv[1:], dict(os.environ)]))
if any("broken" in argument for argument in sys.argv):
    sys.exit("cannot start")
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    result = {{"tools": []}}
    if request["method"] == "initialize":
        result = {{
            "protocolVersion": request["params"]["protocolVersion"],
            "capabilities": {{"tools": {{}}}},
            "serverInfo": {{"name": "stand-in", "version": "0"}},
        }}
    print(json.dumps({{"jsonrpc": "2.0", "id": request["id"], "result": result}}), flush=True)
"""


@pytest.fixture
def launched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the stand-in on PATH as every runtime; the file it records its launch in."""
    record = tmp_path / "launched.json"
    for name in ("docker", "podman"):
        runtime = tmp_path / name
        runtime.write_text(_RUNTIME.format(python=sys.executable, record=str(record)))
        runtime.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.delenv("MCP_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("GATEWAY_ACCOUNT", RESOLVED)
    return record


@pytest.fixture
def restored_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level, config = root.handlers[:], root.level, structlog.get_config()
    yield
    structlog.configure(**config)
    root.handlers[:] = handlers
    root.setLevel(level)


def _server(mode: str, image: str, runtime: Path) -> McpServer:
    env = _interpolate_env_vars({"env": ENV})["env"]
    if mode == "subprocess":
        # The stand-in as a plain child process.
        return McpServer(mcp_server_id="s", mode=mode, command=[sys.executable, str(runtime), image], env=env)
    return McpServer(mcp_server_id="s", mode=mode, image=image, env=env)


@pytest.mark.usefixtures("restored_logging")
@pytest.mark.parametrize("json_format", [True, False], ids=["json", "text"])
@pytest.mark.parametrize("image", ["some/image:1", "some/broken:1"], ids=["starts", "fails"])
@pytest.mark.parametrize("mode", ["docker", "container", "subprocess"])
def test_no_env_value_is_logged_at_any_level(
    launched: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], mode: str, image: str, json_format: bool
) -> None:
    log_file = tmp_path / "hangar.log"
    setup_logging(level="DEBUG", json_format=json_format, log_file=str(log_file))
    # A module's logger cached here would keep this configuration after the test.
    structlog.configure(cache_logger_on_first_use=False)
    server = _server(mode, image, tmp_path / "docker")

    error = ""
    try:
        server.ensure_ready()
    except McpServerStartError as exc:
        error = f"{exc.get_user_message()} {exc.details}"
    events = repr([event.to_dict() for event in server.collect_events()])
    server.shutdown()

    assert bool(error) is ("broken" in image), error
    arguments, environment = json.loads(launched.read_text())
    if mode == "subprocess":
        assert (environment["SERVICE_PASSWORD"], environment["SERVICE_ACCOUNT"]) == (DECLARED, RESOLVED)
    else:
        assert f"SERVICE_PASSWORD={DECLARED}" in arguments
        assert f"SERVICE_ACCOUNT={RESOLVED}" in arguments
    written = capsys.readouterr().err + log_file.read_text(encoding="utf-8")
    assert written
    for where, text in {"log": written, "error": error, "events": events}.items():
        assert DECLARED not in text, where
        assert RESOLVED not in text, where
    if mode != "subprocess":
        assert "-e SERVICE_PASSWORD -e SERVICE_ACCOUNT " in written


@pytest.mark.parametrize(
    ("command", "logged"),
    [
        (["docker", "run", "-e", "A=x=y", "-e", "B=", "img"], "docker run -e A -e B img"),
        (["docker", "run", "-v", "/a:/b:ro", "img", "--opt=value"], "docker run -v /a:/b:ro img --opt=value"),
        (["docker", "run", "img"], "docker run img"),
    ],
)
def test_only_the_values_of_variables_are_left_out(command: list[Any], logged: str) -> None:
    before = list(command)

    assert _loggable(command) == logged
    assert command == before
