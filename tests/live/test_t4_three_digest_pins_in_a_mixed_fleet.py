"""Tier 4 live verification: a 2.41.0 replica beside this checkout, over one configuration (ADR-033 T17, #2443).

Two real `mcp-hangar serve --http` processes over one PostgreSQL read the same
pins. 2.41.0 cannot read a three-digest pin, so under `block` it withholds the
tool, which is why a rollback or a fleet of mixed versions is an outage for it.
A single-digest pin gives the same answer on both: the tool that matches is
listed and called alike, and the one that drifted is withheld alike.

The upstream is remote: a server run as a subprocess is started only by the
replica that holds the fleet's lease, so the other could not be called at all.

Opt-in twice, as `test_t4_two_replicas.py` is.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from mcp_hangar.domain.services.digest_computation import compute_three_digests, compute_tool_digest
from tests.annotated_upstream import TOOL, answer
from tests.live import _two_replicas as tr
from tests.live.conftest import running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t4]

pytest.importorskip("psycopg2", reason="the postgres extra is not installed")

DSN = os.environ.get(tr.DSN_ENV, "")
if not DSN:
    pytest.skip(f"{tr.DSN_ENV} is not set", allow_module_level=True)

OP, DEV = "operator", "developer"
#: The last release that reads only a single digest.
_PUBLISHED_REQUIREMENT = "mcp-hangar[postgres]==2.41.0"
_EXTRAS = {"annotations": {"readOnlyHint": True}, "title": "Echo"}


class _Upstream(BaseHTTPRequestHandler):
    """`tests/annotated_upstream.py` over HTTP, its tool carrying ``_EXTRAS``."""

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 -- http.server's handler name
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        body = b""
        if "id" in request:
            reply = answer(request)
            for tool in reply.get("result", {}).get("tools", []):
                tool.update(_EXTRAS)
            body = json.dumps(reply).encode()
        self.send_response(200 if body else 202)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def _upstream(address: str) -> Iterator[str]:
    server = ThreadingHTTPServer((address, 0), _Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://{address}:{server.server_port}/mcp"
    finally:
        server.shutdown()
        server.server_close()


def _servers(endpoint: str) -> dict[str, Any]:
    """One upstream under each pin: three digests, the matching single digest, and one that drifted."""
    parts = compute_three_digests({**TOOL, **_EXTRAS})
    pins: dict[str, Any] = {
        "three": {"structure": parts.structure, "description": parts.description, "annotations": parts.annotations},
        "legacy": compute_tool_digest(TOOL).sha256,
        "drifted": "a" * 64,
    }
    return {
        server: {
            "mode": "remote",
            "endpoint": endpoint,
            "tool_projection": {"digest_enforcement": "block", "pins": {"echo": pin}},
        }
        for server, pin in pins.items()
    }


@pytest.fixture(scope="module")
def replicas(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[tr.Replica, tr.Replica]]:
    """This checkout, and 2.41.0 started after it."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH to install the published release")
    address = tr.host_address()
    if address is None:
        pytest.skip("no non-loopback address to serve the upstream on; the gateway refuses loopback endpoints")
    workdir = tmp_path_factory.mktemp("mixed_pins")
    venv = workdir / "venv"
    try:
        subprocess.run([uv, "venv", "-q", "-p", "3.11", str(venv)], check=True, capture_output=True, timeout=120)
        subprocess.run(
            [uv, "pip", "install", "-q", "--python", str(venv / "bin" / "python"), _PUBLISHED_REQUIREMENT],
            check=True,
            capture_output=True,
            timeout=600,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not install {_PUBLISHED_REQUIREMENT}: {exc}")
    with ExitStack() as stack:
        database = stack.enter_context(tr.fresh_database(DSN))
        roles = {OP: "admin", DEV: "developer"}
        keys = tr.seed_keys(database, list(roles))
        servers = _servers(stack.enter_context(_upstream(address)))
        # JSON is YAML, so the block stands where the empty one was.
        config = tr.replica_config(database, address, roles).replace(
            "mcp_servers: {}", f"mcp_servers: {json.dumps(servers)}"
        )
        started = []
        for label, binary in (("new", None), ("old", str(venv / "bin" / "mcp-hangar"))):
            (workdir / label).mkdir()
            hangar = stack.enter_context(running_hangar(workdir / label, config, binary=binary))
            started.append(tr.Replica(label=label, base_url=hangar.base_url, keys=keys))
        yield started[0], started[1]


def _shown(replica: tr.Replica, server: str) -> dict[str, Any]:
    """The tool of *server* as REST shows it, once a call has started the server."""
    (tool,) = replica.request("GET", f"/{server}/tools", OP).json()["tools"]
    return dict(tool)


def test_t17_the_older_replica_withholds_a_tool_pinned_with_three_digests(
    replicas: tuple[tr.Replica, tr.Replica],
) -> None:
    new, old = replicas

    assert new.call(DEV, "three").get("success") is True
    refused = old.call(DEV, "three")
    assert (refused.get("success"), refused.get("error_type")) == (False, "ToolDigestMismatchError"), refused

    served, withheld = _shown(new, "three"), _shown(old, "three")
    assert "withheld" not in served and served["annotations"] == _EXTRAS["annotations"], served
    assert withheld["withheld"] == "digest_drift", withheld


def test_t6_a_single_digest_pin_answers_the_same_on_both(replicas: tuple[tr.Replica, tr.Replica]) -> None:
    for server, error_type in (("legacy", None), ("drifted", "ToolDigestMismatchError")):
        answers = [replica.call(DEV, server) for replica in replicas]
        assert [answer.get("error_type") for answer in answers] == [error_type] * 2, answers
        assert answers[0].get("error") == answers[1].get("error")

        new, old = (_shown(replica, server) for replica in replicas)
        assert new == old
        assert ("withheld" in new) is (error_type is not None)
        assert not {"annotations", "title"} & set(new), new
