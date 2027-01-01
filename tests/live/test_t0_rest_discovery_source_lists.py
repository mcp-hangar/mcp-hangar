"""Tier 0 live verification: a source added over REST is refused when one of its lists is not a list.

Black-box against a REAL ``mcp-hangar serve --http``. A source is added with
``POST /api/discovery/sources``; what it then finds comes from a stand-in for the
Docker API on a unix socket, and for the Kubernetes API named by ``KUBECONFIG``,
so neither a container nor a cluster is involved.

Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import ThreadingUnixStreamServer
from typing import Any

import httpx
import pytest

from tests.live.conftest import running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t0]

_CONFIG = """\
logging:
  level: WARNING
mcp_servers: {{}}
discovery:
  enabled: true
  auto_register: {auto_register}
  refresh_interval_s: 1
  security:
    require_health_check: false
"""


def _container(name: str, volume: str) -> dict[str, Any]:
    labels = {"mcp.hangar.enabled": "true", "mcp.hangar.name": name, "mcp.hangar.volumes": volume}
    return {
        "Id": name * 8,
        "Name": f"/{name}",
        "Image": "sha256:" + "a" * 64,
        "State": {"Status": "running", "Running": True},
        "Config": {"Labels": labels, "Image": "example/store:1"},
        "NetworkSettings": {"Networks": {}, "Ports": {}},
    }


CONTAINERS = [_container("inside", "/srv/mcp/data:/data:ro"), _container("outside", "/srv/other/data:/data:ro")]


def _pod(namespace: str) -> dict[str, Any]:
    return {
        "metadata": {"name": f"in-{namespace}", "uid": namespace, "annotations": {"mcp-hangar.io/enabled": "true"}},
        "spec": {"containers": []},
        "status": {"phase": "Running", "podIP": "127.0.0.1"},
    }


class _Api(BaseHTTPRequestHandler):
    """The few calls the two sources make."""

    protocol_version = "HTTP/1.1"

    def address_string(self) -> str:  # a unix socket has no address to name
        return "stand-in"

    def log_message(self, *_: Any) -> None: ...

    def do_HEAD(self) -> None:
        self._answer(b"")

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        namespaces = ["team-a", "team-b"]
        if path.endswith("/version"):
            body: Any = {"ApiVersion": "1.44", "Version": "25.0.0"}
        elif path.endswith("/containers/json"):
            body = [{"Id": c["Id"]} for c in CONTAINERS]
        elif found := re.search(r"/containers/([^/]+)/json$", path):
            body = next(c for c in CONTAINERS if c["Id"] == found[1])
        elif "/images/" in path:
            body = {"Id": "sha256:" + "a" * 64, "RepoTags": ["example/store:1"], "Config": {}}
        elif path == "/api/v1/namespaces":
            body = {"kind": "NamespaceList", "metadata": {}, "items": [{"metadata": {"name": n}} for n in namespaces]}
        elif found := re.fullmatch(r"/api/v1/namespaces/([^/]+)/pods", path):
            body = {"kind": "PodList", "metadata": {}, "items": [_pod(found[1])]}
        else:
            body = "OK"
        self._answer(json.dumps(body).encode())

    def _answer(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@dataclass
class Gateway:
    base_url: str
    socket: str

    def add(self, source_type: str, config: dict[str, Any]) -> httpx.Response:
        body = {"source_type": source_type, "mode": "additive", "config": config}
        return httpx.post(f"{self.base_url}/api/discovery/sources", json=body, timeout=30)

    def add_docker(self, **lists: Any) -> httpx.Response:
        return self.add("docker", {"socket_path": self.socket, **lists})

    def add_kubernetes(self, **lists: Any) -> httpx.Response:
        return self.add("kubernetes", {"in_cluster": False, "namespaces": ["team-a", "team-b"], **lists})

    def sources(self) -> list[Any]:
        return httpx.get(f"{self.base_url}/api/discovery/sources", timeout=30).json()["sources"]

    def judged(self, listing: str, expected: set[str]) -> set[str]:
        """The names under `/discovery/<listing>`, once *expected* is there or 20 seconds are over."""
        names: set[str] = set()
        for _ in range(100):
            entries = httpx.get(f"{self.base_url}/api/discovery/{listing}", timeout=30).json()[listing]
            names = {entry["name"] for entry in entries} if isinstance(entries, list) else set(entries)
            if names >= expected:
                break
            time.sleep(0.2)
        return names


@pytest.fixture
def gateway(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Gateway]:
    sockets = tempfile.mkdtemp(prefix="hs", dir="/tmp")  # a unix socket path is limited to about 100 characters
    docker = ThreadingUnixStreamServer(f"{sockets}/d.sock", _Api)
    cluster = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    for server in (docker, cluster):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text(
        json.dumps(
            {
                "clusters": [{"name": "c", "cluster": {"server": f"http://127.0.0.1:{cluster.server_port}"}}],
                "contexts": [{"name": "c", "context": {"cluster": "c", "user": "u"}}],
                "users": [{"name": "u", "user": {}}],
                "current-context": "c",
            }
        )
    )
    config = _CONFIG.format(auto_register=str(getattr(request, "param", False)).lower())
    try:
        with running_hangar(tmp_path, config, env={**os.environ, "KUBECONFIG": str(kubeconfig)}) as hangar:
            yield Gateway(hangar.base_url, f"{sockets}/d.sock")
    finally:
        docker.shutdown()
        cluster.shutdown()
        shutil.rmtree(sockets)


def test_a_value_that_is_not_a_list_is_refused_and_adds_no_source(gateway: Gateway) -> None:
    answers = [
        gateway.add_docker(allowed_mount_paths="/srv/mcp"),
        gateway.add_kubernetes(denied_namespaces="team-b"),
        gateway.add_kubernetes(allowed_namespaces="team-a"),
    ]

    assert [(a.status_code, name in a.text) for a, name in zip(answers, LISTS, strict=True)] == [(422, True)] * 3
    assert gateway.sources() == []


LISTS = ["allowed_mount_paths", "denied_namespaces", "allowed_namespaces"]


def test_a_mount_list_governs_what_a_label_may_mount(gateway: Gateway) -> None:
    assert gateway.add_docker(allowed_mount_paths=["/srv/mcp"]).status_code == 201

    assert gateway.judged("pending", {"inside"}) == {"inside"}


@pytest.mark.parametrize("gateway", [True], indirect=True)
@pytest.mark.parametrize("lists", [{"denied_namespaces": ["team-b"]}, {"allowed_namespaces": ["team-a"]}])
def test_a_namespace_list_governs_what_is_registered(gateway: Gateway, lists: dict[str, Any]) -> None:
    assert gateway.add_kubernetes(**lists).status_code == 201

    assert gateway.judged("quarantined", {"in-team-b"}) == {"in-team-b"}
