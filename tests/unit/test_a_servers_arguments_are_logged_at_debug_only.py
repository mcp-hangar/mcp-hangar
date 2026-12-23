"""A server's command arguments are in the log at DEBUG only (#2472).

The INFO start line held them: the whole ``run`` command of a container, the first
five elements of a subprocess command. It names the server, its mode, the image or
program and the number of arguments now. Every start goes through ``McpServer`` with
the arguments resolved by the configuration loader, against a stand-in upstream.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog

from mcp_hangar.domain.exceptions import McpServerStartError
from mcp_hangar.domain.model.mcp_server import McpServer
from mcp_hangar.logging_config import setup_logging
from mcp_hangar.server.config import _interpolate_env_vars, _subprocess_command

DECLARED = "declared-argument-71"
RESOLVED = "resolved-argument-42"
ENV_VALUE = "declared-value-93"
#: As a configuration file declares them.
ARGS = ["--account", DECLARED, "--region=${GATEWAY_REGION}"]

#: The runtime and the upstream in one: it records its arguments, then serves MCP or exits.
_UPSTREAM = """\
#!{python}
import json, sys
from pathlib import Path

Path({record!r}).write_text(json.dumps(sys.argv[1:]))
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
    """Put the stand-in on PATH as every runtime; the file it records its arguments in."""
    record = tmp_path / "launched.json"
    for name in ("docker", "podman"):
        runtime = tmp_path / name
        runtime.write_text(_UPSTREAM.format(python=sys.executable, record=str(record)))
        runtime.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.delenv("MCP_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("GATEWAY_REGION", RESOLVED)
    return record


@pytest.fixture
def restored_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level, config = root.handlers[:], root.level, structlog.get_config()
    yield
    structlog.configure(**config)
    root.handlers[:] = handlers
    root.setLevel(level)


def _start(mode: str, image: str, upstream: Path) -> str:
    """Start a server as a configuration declares it; what a failed start tells its caller."""
    spec = {"mode": mode, "args": ARGS, "env": {"SERVICE_PASSWORD": ENV_VALUE}}
    if mode == "subprocess":
        spec = _interpolate_env_vars({**spec, "command": [sys.executable, str(upstream), image]})
        server = McpServer(
            mcp_server_id="billing", mode=mode, command=_subprocess_command("billing", spec), env=spec["env"]
        )
    else:
        spec = _interpolate_env_vars(spec)
        server = McpServer(
            mcp_server_id="billing", mode=mode, image=image, container_args=spec["args"], env=spec["env"]
        )
    try:
        server.ensure_ready()
        return ""
    except McpServerStartError as exc:
        return f"{exc.get_user_message()} {exc.details}"
    finally:
        server.shutdown()


@pytest.mark.usefixtures("restored_logging")
@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
@pytest.mark.parametrize("json_format", [True, False], ids=["json", "text"])
@pytest.mark.parametrize("image", ["some/image:1", "some/broken:1"], ids=["starts", "fails"])
@pytest.mark.parametrize("mode", ["docker", "container", "subprocess"])
def test_arguments_are_logged_at_debug_only(
    launched: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    image: str,
    json_format: bool,
    level: str,
) -> None:
    log_file = tmp_path / "hangar.log"
    setup_logging(level=level, json_format=json_format, log_file=str(log_file))
    # A module's logger cached here would keep this configuration after the test.
    structlog.configure(cache_logger_on_first_use=False)

    error = _start(mode, image, tmp_path / "docker")

    assert bool(error) is ("broken" in image), error
    assert json.loads(launched.read_text())[-3:] == ["--account", DECLARED, f"--region={RESOLVED}"]
    console = capsys.readouterr().err
    # The file is JSON in both formats, so a record's level can be read there.
    records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    above_debug = json.dumps([record for record in records if record["level"] != "debug"])
    for value in (DECLARED, RESOLVED):
        assert value not in above_debug
        assert value not in error
        assert (value in console) is (level == "DEBUG")
    assert ENV_VALUE not in console + json.dumps(records)

    [start] = [record for record in records if record["event"].startswith("Launching ")]
    assert (start["level"], start["mcp_server_id"], start["mode"]) == ("info", "billing", mode)
    named, count = (sys.executable, 5) if mode == "subprocess" else (image, 3)
    assert named in start["event"]
    assert start["argument_count"] == count


@pytest.mark.usefixtures("restored_logging")
def test_a_program_that_cannot_be_run_is_reported_without_its_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    setup_logging(level="INFO")
    structlog.configure(cache_logger_on_first_use=False)
    missing = str(tmp_path / "python")
    server = McpServer(mcp_server_id="billing", mode="subprocess", command=[missing, "--account", DECLARED])

    with pytest.raises(McpServerStartError) as raised:
        server.ensure_ready()

    assert raised.value.details == {"command": [missing], "argument_count": 2}
    assert missing in raised.value.reason
    assert DECLARED not in str(raised.value) + capsys.readouterr().err
