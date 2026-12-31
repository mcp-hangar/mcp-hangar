"""Tier 1 live verification: a stopped server's container does not stay behind (#2526).

The container's server ignores the end of its input, and a container's main
process ignores SIGTERM unless it handles it, so a stop has to kill the client.
Driven through a real `serve --http`: a stop, a reload that changes the server,
and the exit of the gateway. A container from the same image that Hangar did not
start runs all along and has to stay.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from tests.live.conftest import RunningHangar, running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t1]

_IMAGE = "localhost/mcp-hangar-live/stubborn:1"
_SERVER = """
import json, sys, time
for line in sys.stdin:
    message = json.loads(line)
    result = {"tools": [{"name": "t", "description": "d", "inputSchema": {"type": "object"}}]}
    if message["method"] == "initialize":
        info = {"name": "stubborn", "version": "1"}
        version = message["params"]["protocolVersion"]
        result = {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": info}
    if "id" in message:
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
time.sleep(600)
"""


def _run(*command: str, timeout: float = 60) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


def _containers(runtime: str) -> set[str]:
    """Every container from the image, whatever its state."""
    return set(_run(runtime, "ps", "-aq", "--no-trunc", "--filter", f"ancestor={_IMAGE}").split())


@pytest.fixture(scope="module", params=["docker", "podman"])
def runtime(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    name: str = request.param
    if shutil.which(name) is None:
        pytest.skip(f"{name} is not installed")
    context = tmp_path_factory.mktemp("image")
    (context / "server.py").write_text(_SERVER)
    (context / "Dockerfile").write_text(
        'FROM docker.io/library/python:3.11-slim\nCOPY server.py /server.py\nCMD ["python", "-u", "/server.py"]\n'
    )
    try:
        _run(name, "build", "-t", _IMAGE, str(context), timeout=150)
    except (subprocess.SubprocessError, OSError) as exc:
        pytest.skip(f"{name} cannot build the test image: {exc}")
    yield name
    for container in _containers(name):
        subprocess.run([name, "rm", "-f", container], capture_output=True, timeout=60, check=False)
    subprocess.run([name, "rmi", "-f", _IMAGE], capture_output=True, timeout=60, check=False)


@pytest.fixture
def foreign(runtime: str) -> Iterator[str]:
    """A running container from the same image that Hangar did not start."""
    container = _run(runtime, "run", "-d", "-i", _IMAGE)
    yield container
    # Whatever a failed case left behind too, so the next one starts clean.
    for left in _containers(runtime):
        subprocess.run([runtime, "rm", "-f", left], capture_output=True, timeout=60, check=False)


@contextmanager
def _serving(workdir: Path, config_text: str, runtime: str) -> Iterator[RunningHangar]:
    """A gateway whose container servers run on *runtime*, also where both are installed.

    One that does not come up fails the test: skipping would hide a refused configuration.
    """
    try:
        with running_hangar(workdir, config_text, env=dict(os.environ, MCP_CONTAINER_RUNTIME=runtime)) as hangar:
            yield hangar
    except pytest.skip.Exception as exc:
        pytest.fail(str(exc))


def _config(runtime: str, kind: str, note: str) -> str:
    if kind == "container-mode":
        server = f"    mode: container\n    image: {_IMAGE}\n    env:\n      NOTE: {note}\n"
    else:
        command = [runtime, "run", "--rm", "-i", "-e", f"NOTE={note}", _IMAGE]
        server = f"    mode: subprocess\n    command: {json.dumps(command)}\n"
    return f"mcp_servers:\n  stubborn:\n{server}event_store:\n  driver: memory\n"


@pytest.mark.parametrize("kind", ["container-mode", "plain-run-command"])
def test_no_container_outlives_its_server(tmp_path: Path, runtime: str, foreign: str, kind: str) -> None:
    foreign_only = {foreign}

    def only_the_foreign_one_is_left() -> bool:
        deadline = time.monotonic() + 5  # `--rm` removes it a moment after it ended
        while _containers(runtime) != foreign_only and time.monotonic() < deadline:
            time.sleep(0.1)
        return _containers(runtime) == foreign_only

    with _serving(tmp_path, _config(runtime, kind, "first"), runtime) as hangar:

        def state() -> str:
            """What a failure needs to be understood: every container with its labels, and the gateway's cleanup lines."""
            columns = "{{.ID}} {{.Status}} {{.Labels}}"
            listed = _run(runtime, "ps", "-a", "--no-trunc", "--filter", f"ancestor={_IMAGE}", "--format", columns)
            log = hangar.log_path.read_text(errors="replace").splitlines()
            return "\n".join([f"foreign: {foreign}", listed, *(line for line in log if "container_" in line)])

        def post(path: str) -> None:
            response = httpx.post(f"{hangar.base_url}/api{path}", json={}, timeout=60)
            assert response.status_code == 200, response.text

        post("/mcp_servers/stubborn/start")
        assert len(_containers(runtime)) == 2, state()
        post("/mcp_servers/stubborn/stop")
        assert only_the_foreign_one_is_left(), f"after a stop\n{state()}"

        post("/mcp_servers/stubborn/start")
        (tmp_path / "config.yaml").write_text(_config(runtime, kind, "second"))
        post("/config/reload")
        assert only_the_foreign_one_is_left(), f"after a reload\n{state()}"

        post("/mcp_servers/stubborn/start")
        assert len(_containers(runtime)) == 2, state()
        hangar.proc.terminate()
        assert hangar.proc.wait(timeout=30) == 0, hangar.output()
        assert only_the_foreign_one_is_left(), f"after the gateway's exit\n{state()}"

    running = _run(runtime, "ps", "-q", "--no-trunc", "--filter", f"ancestor={_IMAGE}").split()
    assert running == [foreign]
