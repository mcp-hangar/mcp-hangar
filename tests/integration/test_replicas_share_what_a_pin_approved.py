"""What a three-digest pin approved is in the shared event log, for every replica (ADR-033 §3, #2445).

Each replica is the real ``bootstrap()`` in its own interpreter, with its own
directory and a real upstream, over one SQLite event store. The first one whose
upstream serves the pinned definition records its text; the others, and a
restart, add nothing and read it, even where the upstream has changed since.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from mcp_hangar.application.services.pin_ledger import ApprovedDefinition, approved_definition
from mcp_hangar.domain.events import ToolPinRecorded
from mcp_hangar.domain.services.digest_computation import compute_three_digests
from mcp_hangar.domain.value_objects.tool_digest import ToolDigest
from mcp_hangar.infrastructure.persistence.sqlite_event_store import SQLiteEventStore
from mcp_hangar.stream_ids import PIN_LEDGER, stream_id_for
from tests.annotated_upstream import TOOL

HARNESS = Path(__file__).with_name("_approved_text_harness.py")
UPSTREAM = Path(__file__).resolve().parent.parent / "annotated_upstream.py"
SERVER, GROUP = "store", "shelf"
EXTRAS = {"annotations": {"readOnlyHint": True, "title": "Echo"}}
#: Another definition, approved for one tenant only.
TENANT_EXTRAS = {**EXTRAS, "description": "Echo the text back, for one tenant."}
CHANGED = {**EXTRAS, "description": "Echo it."}


def _pin(extras: dict[str, Any]) -> ToolDigest:
    parts = compute_three_digests({**TOOL, **extras})
    return ToolDigest(tool_name=TOOL["name"], sha256=parts.sha256, parts=parts)


def _mapping(extras: dict[str, Any]) -> dict[str, dict[str, str]]:
    parts = compute_three_digests({**TOOL, **extras})
    digests = {"structure": parts.structure, "description": parts.description, "annotations": parts.annotations}
    return {TOOL["name"]: digests}


def _boot(replica: Path, db: Path, served: dict[str, Any]) -> None:
    """One life of *replica*, whose upstream serves the tool with *served*."""
    replica.mkdir(exist_ok=True)
    tenants = {"tenant:a": {"pins": _mapping(TENANT_EXTRAS)}}
    config = {
        "event_store": {"driver": "sqlite", "path": str(db)},
        # A gateway without authentication refuses to boot with a tenant's pin.
        "auth": {"enabled": True, "storage": {"driver": "memory"}},
        "mcp_servers": {
            SERVER: {
                "mode": "subprocess",
                "command": [sys.executable, str(UPSTREAM)],
                "env": {"UPSTREAM_EXTRAS": json.dumps(served)},
                "tool_projection": {"pins": _mapping(EXTRAS), "tenant_overrides": tenants},
            },
            GROUP: {
                "mode": "group",
                "members": [{"id": SERVER}],
                "tool_projection": {"pins": _mapping(EXTRAS)},
            },
        },
    }
    path = replica / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    result = subprocess.run(
        [sys.executable, str(HARNESS), str(path), SERVER], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr[-3000:]


def _lines(db: Path, scope: str) -> tuple[int, int]:
    """How many lines *scope*'s ledger has, and how many of them carry a text."""
    events = SQLiteEventStore(db).read_stream(stream_id_for(PIN_LEDGER, scope))
    return len(events), sum(isinstance(e, ToolPinRecorded) and e.approved_definition is not None for e in events)


def _read(db: Path, scope: str, extras: dict[str, Any]) -> ApprovedDefinition:
    return approved_definition(SQLiteEventStore(db), scope, TOOL["name"], _pin(extras))


@pytest.mark.timeout(180)
def test_one_replica_records_the_text_and_the_others_read_it(tmp_path: Path) -> None:
    db, first, second = tmp_path / "events.db", tmp_path / "first", tmp_path / "second"
    approved = ApprovedDefinition(TOOL["description"], EXTRAS["annotations"])

    # An upstream that already differs from every pin gives nothing to record.
    _boot(first, db, CHANGED)
    assert (_lines(db, SERVER), _lines(db, GROUP)) == ((2, 0), (1, 0))
    assert _read(db, SERVER, EXTRAS) == ApprovedDefinition()

    _boot(first, db, EXTRAS)
    assert (_lines(db, SERVER), _lines(db, GROUP)) == ((3, 1), (2, 1))
    assert _read(db, SERVER, EXTRAS) == _read(db, GROUP, EXTRAS) == approved
    assert _read(db, SERVER, TENANT_EXTRAS) == ApprovedDefinition(), "the tenant's definition was not served yet"

    # A restart, and a second replica whose upstream has changed and then has not.
    _boot(first, db, EXTRAS)
    _boot(second, db, CHANGED)
    _boot(second, db, EXTRAS)
    assert (_lines(db, SERVER), _lines(db, GROUP)) == ((3, 1), (2, 1))
    assert _read(db, SERVER, EXTRAS) == approved

    # The second replica is the first to serve what the tenant's pin approved.
    _boot(second, db, TENANT_EXTRAS)
    assert (_lines(db, SERVER), _lines(db, GROUP)) == ((4, 2), (2, 1))
    assert _read(db, SERVER, TENANT_EXTRAS).description == TENANT_EXTRAS["description"]
