"""A stop that has to signal a `docker run` ends its container too (#2526).

Killing the client leaves the container running. The runtime here is a script
that behaves like that; `tests/live/test_t1_a_stopped_servers_container_is_gone.py`
does the same with a real one.
"""

import os
import signal
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mcp_hangar import stdio_client
from mcp_hangar.infrastructure.launchers import get_launcher, leftover
from mcp_hangar.infrastructure.launchers.docker import DockerLauncher
from mcp_hangar.infrastructure.launchers.leftover import LAUNCH_LABEL, container_run_by
from mcp_hangar.stdio_client import StdioClient

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

# `run` starts a process of its own as the container, then stands by as the
# client. The image says how it takes a stop.
_RUNTIME = """#!{python}
import json, os, signal, subprocess, sys, time
state, args = {state!r}, sys.argv[1:]
with open(state + "/calls", "a") as calls:
    calls.write(json.dumps(args) + "\\n")
if args[0] == "container":
    args = args[1:]
known = [name for name in os.listdir(state) if name.isdigit()]
if args[0] == "run" and args[-1] == "example/created:1":
    # Stopped between creating its container and starting it.
    with open(state + "/999999999", "w") as f:
        f.write(args[args.index("--label") + 1])
    print("up", file=sys.stderr, flush=True)
    time.sleep(60)
elif args[0] == "run":
    container = subprocess.Popen(["sleep", "60"], stdin=-3, stdout=-3, stderr=-3, start_new_session=True)
    labels = [args[i + 1] for i, arg in enumerate(args) if arg == "--label"]
    with open(f"{{state}}/{{container.pid}}", "w") as f:
        f.write("\\n".join(labels))
    if args[-1] == "example/stubborn:1":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    print("up", file=sys.stderr, flush=True)
    sys.stdin.read()
    if args[-1] != "example/polite:1":
        time.sleep(60)
    container.kill()
    os.unlink(f"{{state}}/{{container.pid}}")
elif args[0] == "ps":
    if os.path.exists(state + "/hangs"):
        time.sleep(60)
    label = args[args.index("--filter") + 1].removeprefix("label=")
    if "-aq" not in args:
        known = [name for name in known if name != "999999999"]
    print("\\n".join(name for name in known if label in open(f"{{state}}/{{name}}").read().split("\\n")))
elif args[0] == "kill":
    for name in args[1:]:
        os.kill(int(name), signal.SIGKILL)
        os.unlink(f"{{state}}/{{name}}")
elif args[0] == "rm":
    if args[-1] != "999999999":
        time.sleep(10)  # as podman does for a running one
    os.unlink(f"{{state}}/{{args[-1]}}")
"""


class Runtime:
    def __init__(self, state: Path) -> None:
        self.state = state

    def containers(self) -> set[str]:
        return {entry.name for entry in self.state.iterdir() if entry.name.isdigit()}

    def calls(self) -> list[str]:
        """The subcommands after the first `run`."""
        lines = (self.state / "calls").read_text().splitlines()
        return [line.split('"')[1] for line in lines[1:]]


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Runtime]:
    state, programs = tmp_path / "state", tmp_path / "bin"
    state.mkdir()
    programs.mkdir()
    for name in ("docker", "podman"):
        (programs / name).write_text(_RUNTIME.format(python=sys.executable, state=str(state)))
        (programs / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(stdio_client, "_TERMINATE_WAIT_S", 0.3)
    yield Runtime(state)
    for name in Runtime(state).containers():
        try:
            os.kill(int(name), signal.SIGKILL)
        except (ProcessLookupError, OverflowError):
            pass


Launch = Callable[[str], StdioClient]


def _up(client: StdioClient) -> StdioClient:
    assert client.process.stderr is not None and client.process.stderr.readline() == "up\n"
    return client


def _command(*command: str) -> Launch:
    return lambda image: _up(get_launcher("subprocess").launch([*command, image]))


LAUNCHES: dict[str, Launch] = {
    "container-mode": lambda image: _up(get_launcher("docker").launch(image)),
    "docker-launcher": lambda image: _up(DockerLauncher(runtime="docker").launch(image)),
    "docker-run": _command("docker", "run", "--rm", "-i"),
    "docker-container-run": _command("docker", "container", "run", "--rm", "-i"),
    "podman-run-named": _command("podman", "run", "--rm", "-i", "--name", "mine"),
}


@pytest.fixture(params=LAUNCHES)
def launch(request: pytest.FixtureRequest) -> Launch:
    return LAUNCHES[request.param]


def test_the_container_of_a_killed_client_is_ended_and_no_other(runtime: Runtime, launch: Launch) -> None:
    other = launch("example/stubborn:1")
    others = runtime.containers()
    client = launch("example/stubborn:1")
    assert len(runtime.containers()) == 2

    client.close()

    assert client.process.returncode == -signal.SIGKILL
    assert runtime.containers() == others
    other.close()


def test_a_client_something_else_killed_has_its_container_ended(runtime: Runtime, launch: Launch) -> None:
    client = launch("example/stubborn:1")
    client.process.kill()
    client.process.wait()
    client.close()
    assert runtime.containers() == set()


def test_a_container_that_never_started_is_removed(runtime: Runtime) -> None:
    client = LAUNCHES["container-mode"]("example/created:1")
    assert runtime.containers() == {"999999999"}
    client.close()
    assert runtime.containers() == set()
    assert runtime.calls() == ["ps", "ps", "rm"]


def test_a_server_that_ends_with_its_input_costs_no_call(runtime: Runtime, launch: Launch, monkeypatch) -> None:
    monkeypatch.setattr(stdio_client, "_INPUT_END_WAIT_S", 20.0)
    launch("example/polite:1").close()
    assert runtime.containers() == set()
    assert runtime.calls() == []


def test_a_runtime_that_does_not_answer_holds_the_stop_for_a_bounded_time(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(leftover, "_RUNTIME_WAIT_S", 0.5)
    client = LAUNCHES["container-mode"]("example/stubborn:1")
    (runtime.state / "hangs").touch()
    started = time.monotonic()
    client.close()
    assert time.monotonic() - started < 5
    assert runtime.calls() == ["ps"]


@pytest.mark.parametrize(
    "command",
    [
        ["docker", "--context", "far", "run", "-i", "example/server:1"],
        ["docker", "exec", "-i", "box", "run"],
        ["docker", "compose", "run", "server"],
        ["docker"],
        ["sh", "-c", "docker run -i example/server:1"],
        ["my-docker", "run", "-i", "example/server:1"],
    ],
)
def test_a_command_that_is_not_plainly_a_run_is_left_alone(command: list[str]) -> None:
    assert container_run_by(command, {}) is None


def test_the_label_goes_behind_run_and_differs_each_time() -> None:
    command = ["/opt/bin/docker", "run", "--rm", "-i", "--name", "mine", "example/server:1", "--label", "x"]
    first, second = container_run_by(command, {}), container_run_by(command, {})
    assert first is not None and second is not None
    assert first.command[:3] == ["/opt/bin/docker", "run", "--label"]
    assert first.command[3].startswith(f"{LAUNCH_LABEL}=") and first.command[3] != second.command[3]
    assert first.command[4:] == command[2:]
