"""A server's log holds none of the values the server was given (#2482).

The log redacted what looks like a credential. A plain argument or `env` value
looks like nothing, and a program that rejects its command line prints it back.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from mcp_hangar.domain.exceptions import McpServerStartError
from mcp_hangar.domain.model.mcp_server import McpServer
from mcp_hangar.domain.security.server_output_redaction import server_output_redactor
from mcp_hangar.infrastructure.persistence.log_buffer import McpServerLogBuffer

PLAIN = "plain-argument-value"
ENV = "plain-env-value"


def _fails(tmp_path: Path, source: str, *args: str, env: dict[str, str] | None = None) -> list[str]:
    script = tmp_path / "server.py"
    script.write_text(source)
    log = McpServerLogBuffer("s")
    command = [sys.executable, str(script), *args]
    server = McpServer(mcp_server_id="s", mode="subprocess", command=command, env=env, log_buffer=log)
    with pytest.raises(McpServerStartError):
        server.ensure_ready()
    return [line.content for line in log.tail(100)]


def test_a_rejected_argument_and_an_env_value_are_not_in_the_log(tmp_path: Path) -> None:
    source = "import os, sys; print('unknown option', sys.argv[1], os.environ['SETTING'], file=sys.stderr); sys.exit(2)"

    logged = _fails(tmp_path, source, f"--token={PLAIN}", env={"SETTING": ENV})

    assert logged == ["unknown option --token=[REDACTED:token] [REDACTED:SETTING]"]


def test_an_error_the_server_answers_with_is_redacted_the_same_way(tmp_path: Path) -> None:
    source = (
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    error = {'code': -32603, 'message': 'bad ' + sys.argv[1]}\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': json.loads(line)['id'], 'error': error}), flush=True)\n"
    )

    assert "MCP initialization failed: bad [REDACTED:argument]" in _fails(tmp_path, source, PLAIN)


def test_an_update_while_the_process_runs_does_not_forget_what_it_was_given() -> None:
    class Client:
        """Prints once the server's configuration has changed."""

        def __init__(self) -> None:
            self.process = type("P", (), {"stderr": self._lines()})()

        def _lines(self):
            assert changed.wait(5)
            yield f"using {ENV}\n"

        def hand_over_stderr(self, tail, sink) -> None:
            self.tail = tail

    changed = threading.Event()
    log = McpServerLogBuffer("s")
    server = McpServer(mcp_server_id="s", mode="subprocess", command=["x"], env={"SETTING": ENV}, log_buffer=log)
    client = Client()

    server._start_stderr_reader(client)
    server._env = {"SETTING": "something-else"}
    changed.set()
    client.tail(5)

    assert [line.content for line in log.tail(10)] == ["using [REDACTED:SETTING]"]


def test_a_container_servers_arguments_are_known() -> None:
    server = McpServer(mcp_server_id="s", mode="docker", image="tool:1", container_args=[f"--token={PLAIN}"])

    assert (
        server._output_redactor()(f"node: bad option: --token={PLAIN}") == "node: bad option: --token=[REDACTED:token]"
    )


@pytest.mark.parametrize(
    ("arguments", "printed", "logged"),
    [
        (["--token", PLAIN], f"got {PLAIN}", "got [REDACTED:token]"),
        ([f"-p{PLAIN}"], f"got {PLAIN}", "got [REDACTED:p]"),
        ([f"API_KEY={PLAIN}"], f"got {PLAIN}", "got [REDACTED:API_KEY]"),
        (["-c", f"server --token {PLAIN} run"], f"got {PLAIN}", "got [REDACTED:token]"),
        (["--dsn=db://u:p%40ssword@h/d"], "bad password p@ssword", "bad password [REDACTED:dsn]"),
        (["--key", "first-line\nsecond-line"], "at second-line", "at [REDACTED:key]"),
        (["long-value", "long-value-and-more"], "long-value-and-more", "[REDACTED:argument]"),
        (["--verbose", "-m"], "unknown option --verbose -m", "unknown option --verbose -m"),
        (["info"], "information: info", "information: [REDACTED:argument]"),
        (["-n", "80"], "port 80", "port 80"),
        ([], "Bearer abcdefghijklmnopqrstuvwxyz0123456789", None),
    ],
)
def test_what_counts_as_a_value(arguments: list[str], printed: str, logged: str | None) -> None:
    result = server_output_redactor(arguments, {})(printed)

    if logged is None:
        assert "abcdefghijklmnopqrstuvwxyz" not in result, "redaction by shape still applies"
    else:
        assert result == logged
