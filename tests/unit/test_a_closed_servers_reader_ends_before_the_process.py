"""A process that closed its stdio servers waits for their reader threads before it exits (#2508).

The reader logs the server's exit to stderr. It is a daemon thread, and one
stopped by interpreter shutdown inside that write never gives the stderr buffer
back, so the interpreter aborts with -6 at its last flush. `mcp-hangar init`
reported success and then failed that way.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mcp_hangar import stdio_client
from mcp_hangar.stdio_client import StdioClient

_SERVER = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {"tools": [{"name": "t", "description": "d", "inputSchema": {"type": "object"}}]}
    if message["method"] == "initialize":
        result = {
            "protocolVersion": message["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "up", "version": "1"},
        }
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""

# Runs the real command with a stderr whose raw write holds the reader from its
# line about the end of stdout on. That line is let go once the process is
# exiting, and the one about the exit code, which always follows as `close` has
# reaped the server by then, takes as long again. Exit callbacks run last
# registered first, so `leave` runs before anything the package registered, and
# `gone` after all of it, but before `logging` flushes stderr: that flush waits
# for the write in progress, and would hide a reader nobody waited for.
_INIT = """
import logging  # first, so that its exit callback comes after `gone`
import atexit, io, sys, threading, time

readers, writing, exiting = [], threading.Event(), threading.Event()

class Held(io.FileIO):
    def write(self, data):
        count = super().write(data)
        if b"stdio_client_eof_on_stdout" in bytes(data):
            readers.append(threading.current_thread())
            writing.set()
        if threading.current_thread() in readers:
            exiting.wait(30)
            time.sleep(0.3)
        return count

def gone():
    print("reader ended before exit:", not readers[0].is_alive(), flush=True)

def leave():
    print("reader was writing:", writing.wait(20), flush=True)
    exiting.set()

atexit.register(gone)
sys.stderr = io.TextIOWrapper(io.BufferedWriter(Held(2, "w", closefd=False)), line_buffering=True)
from mcp_hangar.server.cli import cli_main
atexit.register(leave)
cli_main()
"""

# Ends on SIGTERM like any server, but leaves a child that holds its stdout open.
_LEAVES_A_CHILD = """
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
print("started", file=sys.stderr, flush=True)
sys.stdin.read()
"""


def test_init_exits_cleanly_while_a_reader_is_still_logging(tmp_path: Path) -> None:
    server = tmp_path / "server.py"
    server.write_text(_SERVER)
    (tmp_path / ".cursor").mkdir()
    entry = {"command": sys.executable, "args": [str(server)]}
    (tmp_path / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {"up": entry}}))

    done = subprocess.run(
        [sys.executable, "-c", _INIT, "init", "-y", "--client", "cursor", "--config-path", str(tmp_path / "h.yaml")],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_CONFIG_HOME": str(tmp_path / ".config")},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=50,
    )

    assert "reader was writing: True" in done.stdout, done.stdout + done.stderr
    assert "reader ended before exit: True" in done.stdout, done.stderr
    assert done.returncode == 0, done.stderr


def _start(code: str) -> StdioClient:
    pipe = subprocess.PIPE
    process = subprocess.Popen(
        [sys.executable, "-c", code], stdin=pipe, stdout=pipe, stderr=pipe, text=True, start_new_session=True
    )
    return StdioClient(process)


@pytest.fixture
def no_other_readers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stdio_client, "_closed_readers", {})


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_children_holding_stdout_cost_one_bound_between_them(no_other_readers: None) -> None:
    clients = [_start(_LEAVES_A_CHILD) for _ in range(3)]
    try:
        for client in clients:
            assert client.process.stderr is not None
            assert client.process.stderr.readline() == "started\n"
            client.close()
        started = time.monotonic()
        stdio_client._wait_for_closed_readers()
        waited = time.monotonic() - started
        assert all(client.reader_thread.is_alive() for client in clients)
        assert waited < stdio_client._READER_EXIT_S + 0.5
    finally:
        for client in clients:
            os.killpg(client.process.pid, signal.SIGKILL)


def test_a_server_nobody_closed_is_not_waited_for(no_other_readers: None) -> None:
    client = _start("import sys; sys.stdin.read()")
    try:
        started = time.monotonic()
        stdio_client._wait_for_closed_readers()
        assert time.monotonic() - started < 0.5
        assert client.reader_thread.is_alive()
    finally:
        client.close()


def test_readers_that_ended_are_not_kept(no_other_readers: None) -> None:
    for _ in range(3):
        client = _start("import sys; sys.stdin.read()")
        client.close()
        client.reader_thread.join(10)
    assert list(stdio_client._closed_readers) == [client.reader_thread]
