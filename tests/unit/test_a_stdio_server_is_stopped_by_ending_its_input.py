"""Closing a stdio client ends the server's input, waits, then sends SIGTERM, then SIGKILL (#2509).

That is the order the MCP specification gives. The client used to go straight to
SIGTERM, after a `shutdown` request that it never sent.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mcp_hangar import stdio_client
from mcp_hangar.domain.exceptions import ClientError
from mcp_hangar.stdio_client import StdioClient, shared_input_end_wait

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

#: Longer than any test takes: a server that exits by itself is not cut short on a slow machine.
_AMPLE_S = 20.0

# Writes down what ends it. `sigterm` says whether SIGTERM does.
_SERVER = """
import os, signal, sys, time

def note(what):
    with open(sys.argv[1], "a") as log:
        log.write(what + "\\n")

def on_term(*_):
    note("SIGTERM")
    if {sigterm}:
        os._exit(0)

signal.signal(signal.SIGTERM, on_term)
print("up", file=sys.stderr, flush=True)
{body}
"""
_READS = "for line in sys.stdin: note('request')\nnote('end of input')\n"
# In short steps: a SIGTERM that arrives just before a sleep begins is handled only after it.
_HANGS = "while True: time.sleep(0.01)\n"

Start = Callable[..., StdioClient]


@pytest.fixture
def seen(tmp_path: Path) -> Path:
    log = tmp_path / "seen"
    log.touch()
    return log


@pytest.fixture
def start(seen: Path) -> Iterator[Start]:
    """Start a server, and leave none of its processes behind."""
    clients: list[StdioClient] = []

    def _start(body: str, *, sigterm: bool = True, shell: str | None = None) -> StdioClient:
        command = [sys.executable, "-c", _SERVER.format(body=body, sigterm=sigterm), str(seen)]
        if shell is not None:
            command = ["/bin/sh", "-c", shell, "sh", *command]
        pipe = subprocess.PIPE
        process = subprocess.Popen(command, stdin=pipe, stdout=pipe, stderr=pipe, text=True, start_new_session=True)
        assert process.stderr is not None and process.stderr.readline() == "up\n"
        clients.append(StdioClient(process))
        return clients[-1]

    yield _start
    for client in clients:
        try:
            os.killpg(client.process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        client.process.wait()


def _wait_for(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    monkeypatch.setattr(stdio_client, "_INPUT_END_WAIT_S", seconds)


def _timed_close(client: StdioClient) -> float:
    started = time.monotonic()
    client.close()
    return time.monotonic() - started


def test_a_server_that_exits_at_the_end_of_its_input_gets_no_signal(
    start: Start, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wait_for(monkeypatch, _AMPLE_S)
    client = start(_READS + "time.sleep(0.2)\nnote('cleaned up')\n")
    client.close()
    # No `shutdown` request either: that would read `request`.
    assert seen.read_text().split("\n")[:-1] == ["end of input", "cleaned up"]
    assert client.process.returncode == 0


def test_a_stopping_server_may_still_write_more_than_a_pipe_holds(
    start: Start, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wait_for(monkeypatch, _AMPLE_S)
    client = start(_READS + "for _ in range(300): print('{\"jsonrpc\": \"2.0\"}' + ' ' * 1000)\nsys.stdout.flush()\n")
    client.close()
    assert seen.read_text().split("\n")[:-1] == ["end of input"]  # and no SIGTERM


def test_the_child_behind_a_wrapper_ends_too(start: Start, seen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The shape of `npx` and `uvx`: SIGTERM reaches the wrapper alone.
    _wait_for(monkeypatch, _AMPLE_S)
    client = start(_READS + "note('cleaned up')\n", shell='"$@"; exit 0')
    client.close()
    assert "cleaned up" in seen.read_text()


def test_one_that_ignores_the_end_of_its_input_gets_sigterm_after_the_wait(
    start: Start, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wait_for(monkeypatch, 0.5)
    client = start(_READS + _HANGS)
    assert 0.5 <= _timed_close(client) < 3
    assert seen.read_text().split("\n")[:-1] == ["end of input", "SIGTERM"]


def test_one_that_ignores_sigterm_too_is_killed(start: Start, seen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _wait_for(monkeypatch, 0.5)
    monkeypatch.setattr(stdio_client, "_TERMINATE_WAIT_S", 0.5)
    client = start(_READS + _HANGS, sigterm=False)
    client.close()
    assert seen.read_text().split("\n")[:-1] == ["end of input", "SIGTERM"]
    assert client.process.returncode == -signal.SIGKILL


def test_a_server_already_gone_is_not_waited_for(start: Start) -> None:
    client = start("")
    client.process.wait(10)
    assert _timed_close(client) < 0.4
    assert client.process.stdin is not None and client.process.stdin.closed


#: More than a pipe holds, so writing it to a server that does not read blocks.
_LARGE = {"text": "x" * 1_000_000}


def test_a_write_in_progress_on_another_thread_does_not_hold_the_stop(start: Start) -> None:
    client = start(_HANGS)
    failed: list[Exception] = []

    def write() -> None:
        try:
            client.call("tools/call", _LARGE, timeout=30)
        except ClientError as e:
            failed.append(e)

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    while not client._stdin_lock.locked():
        time.sleep(0.01)
    time.sleep(0.1)
    assert _timed_close(client) < 3
    writer.join(5)
    assert not writer.is_alive() and "write_failed" in str(failed[0])


def test_a_signal_handler_may_close_the_client_its_own_thread_is_writing_to(start: Start) -> None:
    client = start(_HANGS)
    took: list[float] = []
    previous = signal.signal(signal.SIGUSR1, lambda *_: took.append(_timed_close(client)))
    timer = threading.Timer(0.5, signal.pthread_kill, (threading.get_ident(), signal.SIGUSR1))
    try:
        timer.start()
        with pytest.raises(ClientError, match="write_failed"):
            client.call("tools/call", _LARGE, timeout=30)
    finally:
        timer.join()
        signal.signal(signal.SIGUSR1, previous)
    assert took and took[0] < 3


def test_servers_stopped_together_share_one_wait(start: Start, seen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _wait_for(monkeypatch, 0.4)
    monkeypatch.setattr(stdio_client, "_GATEWAY_INPUT_END_WAIT_S", 0.6)
    clients = [start(_READS + _HANGS) for _ in range(6)]
    with shared_input_end_wait():
        with shared_input_end_wait():  # as the context's stop sits inside the lifecycle's
            took = [_timed_close(client) for client in clients[:3]]
        took += [_timed_close(client) for client in clients[3:]]
    assert sum(took) < 6 * 0.4
    assert took[0] >= 0.4 and max(took[2:]) < 0.3
    # Outside a gateway's stop each has its own wait again.
    assert _timed_close(start(_READS + _HANGS)) >= 0.4
