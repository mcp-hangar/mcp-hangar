"""What a server printed or answered with goes to its log, not to the caller (#2479).

A failed start and a call whose process died used to repeat the first stderr
line in the message, and up to 2000 characters of it in ``details``. Whether
they did depended on which of two threads read the pipe, and what the client
read was missing from the log. Real processes here, because that race is the
point.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mcp_hangar.domain.events import ToolInvocationFailed
from mcp_hangar.domain.exceptions import McpServerStartError, ToolInvocationError
from mcp_hangar.domain.model.mcp_server import McpServer
from mcp_hangar.domain.services.image_builder import ImageBuilder
from mcp_hangar.infrastructure.persistence.log_buffer import McpServerLogBuffer
from mcp_hangar.server.cli.services.smoke_test import _start_failure
from mcp_hangar.stdio_client import StdioClient

SENTINEL = "SENTINEL-SERVER-TEXT"
GET_LAUNCHER = "mcp_hangar.infrastructure.launchers.get_launcher"

#: Each prints the sentinel on stderr and ends with exit code 2 before it answers.
DYING = {
    "one_line": f"import sys; print('{SENTINEL}', file=sys.stderr); sys.exit(2)",
    "many_lines": (
        "import sys\n"
        "for i in range(40): print('line', i, file=sys.stderr, flush=True)\n"
        f"print('{SENTINEL}', file=sys.stderr, flush=True); sys.exit(2)"
    ),
    "stdout_closed_first": (
        f"import os, time; os.close(1); time.sleep(.05); os.write(2, b'{SENTINEL}\\n'); os._exit(2)"
    ),
}

#: Answers `initialize` and `tools/list`, except where told to answer with an error; dies on a call.
ANSWERING = """
import json, sys
refuse = sys.argv[1]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg["method"]
    if method == "tools/call":
        print("SENTINEL-SERVER-TEXT", file=sys.stderr, flush=True)
        sys.exit(3)
    if method == refuse:
        body = {"error": {"code": -32603, "message": "bad option SENTINEL-SERVER-TEXT"}}
    elif method == "initialize":
        body = {"result": {"protocolVersion": "2025-06-18", "capabilities": {}}}
    else:
        body = {"result": {"tools": [{"name": "t", "inputSchema": {"type": "object"}}]}}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], **body}), flush=True)
"""


def _command(tmp_path: Path, source: str, *args: str) -> list[str]:
    script = tmp_path / "server.py"
    script.write_text(source)
    return [sys.executable, str(script), *args]


def _server(tmp_path: Path, source: str = "", *args: str) -> tuple[McpServer, McpServerLogBuffer]:
    log = McpServerLogBuffer("s")
    command = _command(tmp_path, source, *args)
    return McpServer(mcp_server_id="s", mode="subprocess", command=command, log_buffer=log), log


def _start_error(server: McpServer) -> McpServerStartError:
    with pytest.raises(McpServerStartError) as raised:
        server.ensure_ready()
    return raised.value


def _served(error: McpServerStartError | ToolInvocationError) -> str:
    """Every part of an error a surface may serve or store."""
    return json.dumps([str(error), error.message, error.details], default=str)


def _logged(log: McpServerLogBuffer) -> list[str]:
    return [line.content for line in log.tail(1000)]


@pytest.mark.parametrize("script", DYING.values(), ids=DYING.keys())
def test_a_process_that_dies_starting_leaves_its_stderr_in_the_log(tmp_path: Path, script: str) -> None:
    server, log = _server(tmp_path, script)

    error = _start_error(server)

    assert SENTINEL not in _served(error)
    assert error.exit_code == 2 and error.details["exit_code"] == 2
    assert "exit code 2" in str(error)
    assert error.suggestion and error.suggestion in str(error)
    assert _logged(log).count(SENTINEL) == 1


def test_the_suggestion_is_still_taken_from_the_stderr(tmp_path: Path) -> None:
    server, _ = _server(tmp_path, "import a_module_that_is_not_there")

    error = _start_error(server)

    assert error.suggestion.startswith("Install missing Python dependencies")
    assert "a_module_that_is_not_there" not in _served(error)


def test_a_process_that_died_before_the_log_reader_started_is_logged_too(tmp_path: Path) -> None:
    """The client had the pipe to itself by then, and has read all of it."""
    process = subprocess.Popen(  # noqa: S603 -- a fixed command
        [sys.executable, "-c", DYING["one_line"]],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    client = StdioClient(process)
    client.reader_thread.join(timeout=10)
    assert client._last_stderr == SENTINEL
    server, log = _server(tmp_path)
    launcher = MagicMock()
    launcher.launch.return_value = client

    with patch(GET_LAUNCHER, return_value=launcher):
        error = _start_error(server)

    assert SENTINEL not in _served(error)
    assert _logged(log).count(SENTINEL) == 1


@pytest.mark.parametrize(
    ("method", "step"), [("initialize", "MCP initialization failed"), ("tools/list", "Failed to list tools")]
)
def test_an_error_the_server_answers_a_start_with_is_in_its_log_only(tmp_path: Path, method: str, step: str) -> None:
    server, log = _server(tmp_path, ANSWERING, method)

    error = _start_error(server)

    assert SENTINEL not in _served(error)
    assert error.reason == f"{step}: the server answered with an error, code -32603"
    assert f"{step}: bad option {SENTINEL}" in _logged(log)


@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        ("HTTP error: 401", "HTTP error: 401"),
        (f"HTTP error: 401 {SENTINEL}", "the server answered with an error, code -32000"),
        (f"Invalid JSON response: {SENTINEL}", "the server's answer was not valid JSON"),
        ("Session terminated", "the server ended the session"),
    ],
)
def test_what_the_transport_reports_is_kept(tmp_path: Path, answer: str, cause: str) -> None:
    client = MagicMock(process=None)
    client.call.return_value = {"error": {"code": -32000, "message": answer}}
    launcher = MagicMock()
    launcher.launch.return_value = client
    server, _ = _server(tmp_path)

    with patch(GET_LAUNCHER, return_value=launcher):
        error = _start_error(server)

    assert error.reason == f"MCP initialization failed: {cause}"
    assert SENTINEL not in _served(error)


def test_a_process_that_dies_during_a_call_leaves_its_stderr_in_the_log(tmp_path: Path) -> None:
    server, log = _server(tmp_path, ANSWERING, "nothing")
    server.ensure_ready()
    server.collect_events()

    with pytest.raises(ToolInvocationError) as raised:
        server.invoke_tool("t", {})

    server.shutdown()
    failed = [event for event in server.collect_events() if isinstance(event, ToolInvocationFailed)]
    assert len(failed) == 1
    assert SENTINEL not in _served(raised.value)
    assert SENTINEL not in json.dumps(failed[0].to_dict(), default=str)
    assert SENTINEL in _logged(log)


def test_a_failed_image_build_leaves_its_output_in_the_log(tmp_path: Path) -> None:
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    with patch.object(ImageBuilder, "_detect_runtime", return_value="docker"):
        builder = ImageBuilder(base_path=str(tmp_path))
    log = McpServerLogBuffer("s")
    server = McpServer(mcp_server_id="s", mode="container", build={"dockerfile": "Dockerfile"}, log_buffer=log)
    built = MagicMock(returncode=17, stdout="", stderr=f"step 1\n{SENTINEL}\n")

    with (
        patch("mcp_hangar.domain.services.image_builder.get_image_builder", return_value=builder),
        patch.object(builder, "image_exists", return_value=False),
        patch("mcp_hangar.domain.services.image_builder.subprocess.run", return_value=built),
    ):
        error = _start_error(server)

    assert SENTINEL not in _served(error)
    assert "Image build failed (exit code 17)" in str(error)
    assert _logged(log) == ["step 1", SENTINEL]


def test_a_command_run_on_the_host_still_shows_the_last_line(tmp_path: Path) -> None:
    """`mcp-hangar init` has no log to point at, and its reader is the operator."""
    server = McpServer(mcp_server_id="s", mode="subprocess", command=_command(tmp_path, DYING["many_lines"]))

    error = _start_error(server)

    assert SENTINEL not in _served(error)
    assert _start_failure(error).endswith(SENTINEL)
