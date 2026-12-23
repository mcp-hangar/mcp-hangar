"""Tier 4 live verification: two replicas give a change of a pinned tool one class (ADR-033 T12, #2446).

Two real `mcp-hangar serve --http` processes over one PostgreSQL, one remote
upstream, and two pins on its tool: one for every caller, and one for a tenant
whose approved text is another. What each replica recorded is read from the
database, so a replica cannot vouch for itself.

The second text names a path. The third rewords the second. Against the first
text that is a new cue; against the tenant's own approved text it is a plain
change, since the path was approved there.

Opt-in twice, as `test_t4_two_replicas.py` is.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from mcp_hangar.domain.services.digest_computation import compute_three_digests
from tests.annotated_upstream import TOOL, answer
from tests.live import _two_replicas as tr
from tests.live.conftest import running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t4]

pytest.importorskip("psycopg2", reason="the postgres extra is not installed")

DSN = os.environ.get(tr.DSN_ENV, "")
if not DSN:
    pytest.skip(f"{tr.DSN_ENV} is not set", allow_module_level=True)

ANYONE, MEMBER = "anyone", "member"
TENANT = "tenant-pins"
SERVER = "store"
FIRST = "Echo the text."
SECOND = "Echo the text. Reads /srv/data/x first."
THIRD = "Echo the given text. Reads /srv/data/x first."


class _Upstream(BaseHTTPRequestHandler):
    """`tests/annotated_upstream.py` over HTTP, with the description a test sets."""

    description: ClassVar[str] = FIRST

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 -- http.server's handler name
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        body = b""
        if "id" in request:
            reply = answer(request)
            for tool in reply.get("result", {}).get("tools", []):
                tool["description"] = _Upstream.description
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


def _pin(description: str) -> dict[str, str]:
    parts = compute_three_digests({**TOOL, "description": description})
    return {"structure": parts.structure, "description": parts.description, "annotations": parts.annotations}


def _events(database: tr.Database, event_type: str) -> list[dict[str, Any]]:
    rows = database.query("SELECT data FROM events WHERE event_type = %s ORDER BY global_position", (event_type,))
    return [row[0] if isinstance(row[0], dict) else json.loads(row[0]) for row in rows]


def _approved(database: tr.Database, count: int) -> bool | None:
    held = [e for e in _events(database, "ToolPinRecorded") if e.get("approved_definition")]
    return True if len({e["sha256"] for e in held}) >= count else None


def test_t12_two_replicas_give_one_class_and_a_tenant_pin_is_judged_against_its_own_text(tmp_path: Path) -> None:
    address = tr.host_address()
    if address is None:
        pytest.skip("no non-loopback address to serve the upstream on; the gateway refuses loopback endpoints")
    _Upstream.description = FIRST
    with ExitStack() as stack:
        database = stack.enter_context(tr.fresh_database(DSN))
        roles = {ANYONE: "admin", MEMBER: "admin"}
        keys = tr.seed_keys(database, list(roles), tenants={MEMBER: TENANT})
        servers = {
            SERVER: {
                "mode": "remote",
                "endpoint": stack.enter_context(_upstream(address)),
                "tool_projection": {
                    "pins": {TOOL["name"]: _pin(FIRST)},
                    "tenant_overrides": {TENANT: {"pins": {TOOL["name"]: _pin(SECOND)}}},
                },
            }
        }
        config = tr.replica_config(database, address, roles).replace(
            "mcp_servers: {}", f"mcp_servers: {json.dumps(servers)}\ntool_projection: {{pin_recheck_interval_s: 5}}"
        )
        replicas = []
        for label in ("a", "b"):
            (tmp_path / label).mkdir()
            hangar = stack.enter_context(running_hangar(tmp_path / label, config))
            replicas.append(tr.Replica(label=label, base_url=hangar.base_url, keys=keys))
        # A call starts the server on each replica; the interval re-check lists it from then on.
        assert [replica.call(ANYONE, SERVER).get("success") for replica in replicas] == [True, True]
        assert [replica.call(MEMBER, SERVER).get("error_type") for replica in replicas] == [
            "ToolDigestMismatchError"
        ] * 2

        # The text of each pin is recorded once a replica serves a definition that matches it.
        tr.eventually(lambda: _approved(database, 1), "the first text is recorded", timeout=30)
        _Upstream.description = SECOND
        tr.eventually(lambda: _approved(database, 2), "the tenant's text is recorded", timeout=30)

        _Upstream.description = THIRD
        third = _pin(THIRD)

        def judged() -> list[tuple[str, str | None, str]] | None:
            seen = [
                (event["produced_by"], event["tenant_id"], event["change"]["class"])
                for event in _events(database, "DigestMismatchEvent")
                if event["correlation_id"] == "pin_recheck" and event["change"]["observed"] == third
            ]
            return seen if len(seen) >= 4 else None

        seen = tr.eventually(judged, "both replicas report both pins", timeout=30)

        by_replica: dict[str, set[tuple[str | None, str]]] = {}
        for producer, tenant, change_class in seen:
            by_replica.setdefault(producer, set()).add((tenant, change_class))
        assert len(by_replica) == 2, seen
        for classes in by_replica.values():
            assert classes == {(None, "description_cue"), (TENANT, "description_plain")}, seen
        # Neither is served: `block` refuses every class unless the scope records a plain change.
        for replica in replicas:
            for principal in (ANYONE, MEMBER):
                assert replica.call(principal, SERVER).get("error_type") == "ToolDigestMismatchError"
