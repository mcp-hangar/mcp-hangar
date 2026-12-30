"""Tier 1 live verification: a stopped server's container does not stay behind (#2526).

The container's server ignores the end of its input, and a container's main
process ignores SIGTERM unless it handles it, so a stop has to kill the client.
Driven through a real `serve --http`: a stop, a reload that changes the server,
and the exit of the gateway. A container from the same image that Hangar did not
start runs all along and has to stay.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.live.conftest import running_hangar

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


def _config(runtime: str, kind: str, note: str) -> str:
    if kind == "container-mode":
        server = f"    mode: {runtime}\n    image: {_IMAGE}\n    env:\n      NOTE: {note}\n"
    else:
        command = [runtime, "run", "--rm", "-i", "-e", f"NOTE={note}", _IMAGE]
        server = f"    mode: subprocess\n    command: {json.dumps(command)}\n"
    return f"mcp_servers:\n  stubborn:\n{server}event_store:\n  driver: memory\n"


@pytest.mark.parametrize("kind", ["container-mode", "plain-run-command"])
def test_no_container_outlives_its_server(tmp_path: Path, runtime: str, kind: str) -> None:
    if (runtime, kind) == ("docker", "container-mode") and shutil.which("podman"):
        pytest.skip("mode: docker runs podman where it is installed")
    foreign = _run(runtime, "run", "-d", "-i", _IMAGE)
    foreign_only = {foreign}

    def only_the_foreign_one_is_left() -> bool:
        deadline = time.monotonic() + 5  # `--rm` removes it a moment after it ended
        while _containers(runtime) != foreign_only and time.monotonic() < deadline:
            time.sleep(0.1)
        return _containers(runtime) == foreign_only

    with running_hangar(tmp_path, _config(runtime, kind, "first")) as hangar:

        def post(path: str) -> None:
            response = httpx.post(f"{hangar.base_url}/api{path}", json={}, timeout=60)
            assert response.status_code == 200, response.text

        post("/mcp_servers/stubborn/start")
        assert len(_containers(runtime)) == 2
        post("/mcp_servers/stubborn/stop")
        assert only_the_foreign_one_is_left(), "after a stop"

        post("/mcp_servers/stubborn/start")
        (tmp_path / "config.yaml").write_text(_config(runtime, kind, "second"))
        post("/config/reload")
        assert only_the_foreign_one_is_left(), "after a reload"

        post("/mcp_servers/stubborn/start")
        assert len(_containers(runtime)) == 2
        hangar.proc.terminate()
        assert hangar.proc.wait(timeout=30) == 0, hangar.output()
        assert only_the_foreign_one_is_left(), "after the gateway's exit"

    running = _run(runtime, "ps", "-q", "--no-trunc", "--filter", f"ancestor={_IMAGE}").split()
    assert running == [foreign]
    _run(runtime, "rm", "-f", foreign)
