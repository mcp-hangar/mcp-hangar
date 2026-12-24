"""The pin ledger keeps the approved description and annotations of a three-digest pin (ADR-033 §3, #2445).

The text is recorded the first time a replica serves a definition that matches
the pin, and is read back only when it hashes to the pin. What the classifier
makes of a lookup that finds nothing is the other half of T5 and T15.

Naming: neutral placeholders only (store, shelf, read_item, tenant:a).
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
from starlette.testclient import TestClient

from mcp_hangar.application.event_handlers.audit_handler import AuditEventHandler
from mcp_hangar.application.read_models.tool_projection import (
    get_tool_projection_registry,
    reset_tool_projection_registry,
)
from mcp_hangar.application.services.pin_ledger import (
    ApprovedDefinition,
    HeldPin,
    Reconciled,
    approved_definition,
    ledger_state,
    reconcile_pin_ledger,
    record_approved_definitions,
)
from mcp_hangar.compliance.cef_formatter import format_audit_record
from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.contracts.event_store import NullEventStore
from mcp_hangar.domain.events import ConfigurationReloaded, McpServerStarted, ToolPinRecorded
from mcp_hangar.domain.model.mcp_server_group import GroupMemberAdded
from mcp_hangar.domain.model.tool_catalog import ToolCatalog, ToolSchema
from mcp_hangar.domain.services.digest_computation import compute_three_digests, compute_tool_digest
from mcp_hangar.domain.services.pin_change import (
    MAX_SCREENED_TEXT_BYTES,
    PinChangeCause,
    PinChangeClass,
    classify_pin_change,
)
from mcp_hangar.domain.value_objects.tool_digest import PinForm, ToolDigest
from mcp_hangar.infrastructure.event_bus import EventBus
from mcp_hangar.infrastructure.persistence.event_serializer import EventSerializer
from mcp_hangar.infrastructure.persistence.sqlite_event_store import SQLiteEventStore
from mcp_hangar.server.bootstrap.event_handlers import subscribe_tool_projection
from mcp_hangar.server.cli.services.refusal_log import read_pin_history
from mcp_hangar.stream_ids import PIN_LEDGER, stream_id_for

SERVER, GROUP, TOOL = "store", "shelf", "read_item"
DESCRIPTION = "Read one item."
ANNOTATIONS = {"readOnlyHint": True, "title": "Read"}
DEFINITION: dict[str, Any] = {
    "name": TOOL,
    "description": DESCRIPTION,
    "inputSchema": {"type": "object"},
    "annotations": ANNOTATIONS,
}
APPROVED = ApprovedDefinition(DESCRIPTION, ANNOTATIONS)
NOTHING = ApprovedDefinition()


@pytest.fixture(autouse=True)
def _registry():
    reset_tool_projection_registry()
    yield
    reset_tool_projection_registry()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "events.db"


@pytest.fixture
def bus(db: Path) -> EventBus:
    return EventBus(event_store=SQLiteEventStore(db))


def _pin(definition: dict[str, Any] = DEFINITION) -> ToolDigest:
    parts = compute_three_digests(definition)
    return ToolDigest(tool_name=definition["name"], sha256=parts.sha256, parts=parts)


def _declare(definition: dict[str, Any] = DEFINITION, scope: str = SERVER, tenant: str | None = None) -> ToolDigest:
    pin = _pin(definition)
    get_tool_projection_registry().set_config_pin(scope, definition["name"], tenant, pin)
    return pin


def _schema(definition: dict[str, Any]) -> ToolSchema:
    return ToolSchema(
        name=definition["name"],
        description=definition["description"],
        input_schema=definition["inputSchema"],
        annotations=definition.get("annotations"),
    )


def _serve(definition: dict[str, Any] = DEFINITION, server: str = SERVER) -> None:
    get_tool_projection_registry().build_from_tools(server, [_schema(definition)])


def _record(bus: EventBus, *groups: str) -> int:
    return record_approved_definitions(get_tool_projection_registry(), bus, SERVER, groups)


def _backfills(bus: EventBus, scope: str = SERVER) -> list[ToolPinRecorded]:
    events = bus.event_store.read_stream(stream_id_for(PIN_LEDGER, scope))
    return [e for e in events if isinstance(e, ToolPinRecorded) and e.approved_definition is not None]


class TestWhatIsRecorded:
    def test_a_matching_definition_is_recorded_for_a_pin_recorded_earlier(self, bus: EventBus) -> None:
        pin = _declare()
        assert reconcile_pin_ledger(get_tool_projection_registry(), bus) == Reconciled(1, 0)
        assert approved_definition(bus.event_store, SERVER, TOOL, pin) == NOTHING

        _serve()
        assert _record(bus) == 1
        assert approved_definition(bus.event_store, SERVER, TOOL, pin) == APPROVED

    @pytest.mark.parametrize("scope", [SERVER, GROUP])
    @pytest.mark.parametrize("tenant", [None, "tenant:a"])
    def test_server_group_and_tenant_pins_alike(self, bus: EventBus, scope: str, tenant: str | None) -> None:
        pin = _declare(scope=scope, tenant=tenant)
        _serve()

        assert _record(bus, GROUP) == 1

        (event,) = _backfills(bus, scope)
        assert (event.mcp_server_id, event.tenant_id) == (scope, tenant)
        assert approved_definition(bus.event_store, scope, TOOL, pin) == APPROVED

    def test_a_tenant_pin_has_its_own_text(self, bus: EventBus) -> None:
        other = {**DEFINITION, "description": "Read an item of this tenant."}
        for_all, for_one = _declare(), _declare(other, tenant="tenant:a")
        for definition in (DEFINITION, other):
            _serve(definition)
            _record(bus)

        assert approved_definition(bus.event_store, SERVER, TOOL, for_all).description == DESCRIPTION
        assert approved_definition(bus.event_store, SERVER, TOOL, for_one).description == other["description"]

    def test_pins_of_two_tenants_with_one_digest_keep_one_text(self, bus: EventBus) -> None:
        pin = _declare(tenant="tenant:a")
        _declare(tenant="tenant:b")
        _serve()

        assert _record(bus) == 1
        assert approved_definition(bus.event_store, SERVER, TOOL, pin) == APPROVED

    def test_a_tool_with_neither_is_known_to_have_neither(self, bus: EventBus) -> None:
        bare = {"name": TOOL, "description": "", "inputSchema": {"type": "object"}}
        pin = _declare(bare)
        _serve(bare)
        _record(bus)

        assert approved_definition(bus.event_store, SERVER, TOOL, pin) == ApprovedDefinition("", {})

    def test_a_definition_that_differs_from_the_pin_is_never_recorded(self, bus: EventBus) -> None:
        """T15: what was served before is not what was approved, for any of the three digests."""
        pin = _declare()
        for change in (
            {"description": "Read it."},
            {"annotations": {"readOnlyHint": False}},
            {"inputSchema": {"type": "object", "properties": {}}},
        ):
            _serve({**DEFINITION, **change})
            assert _record(bus) == 0

        assert approved_definition(bus.event_store, SERVER, TOOL, pin) == NOTHING

    def test_a_legacy_pin_and_an_unpinned_tool_record_nothing(self, bus: EventBus) -> None:
        _serve()
        assert _record(bus) == 0
        legacy = compute_tool_digest(DEFINITION)
        get_tool_projection_registry().set_config_pin(SERVER, TOOL, None, legacy)
        assert _record(bus) == 0
        assert approved_definition(bus.event_store, SERVER, TOOL, legacy) == NOTHING

    @pytest.mark.parametrize("bus", [EventBus(event_store=NullEventStore()), Mock(event_store=None)])
    def test_without_a_store_nothing_is_announced_and_nothing_found(self, bus: Any) -> None:
        pin = _declare()
        _serve()
        heard: list[Any] = []
        bus.subscribe_to_all(heard.append, kind=HandlerKind.EFFECT)

        assert _record(bus) == 0
        assert heard == []
        assert approved_definition(bus.event_store, SERVER, TOOL, pin) == NOTHING


class TestTheTextIsBounded:
    #: Two bytes each, so the bound is counted in bytes and not in characters.
    FITS = "\u00e9" * (MAX_SCREENED_TEXT_BYTES // 2)

    def _lookup(self, bus: EventBus, change: dict[str, Any]) -> ApprovedDefinition:
        definition = {**DEFINITION, **change}
        pin = _declare(definition)
        _serve(definition)
        assert _record(bus) == 1
        assert _record(bus) == 0, "a text that was left out is not tried again"
        return approved_definition(bus.event_store, SERVER, TOOL, pin)

    def test_a_text_at_the_bound_is_kept_whole(self, bus: EventBus) -> None:
        annotations = {**ANNOTATIONS, "title": self.FITS}

        held = self._lookup(bus, {"description": self.FITS, "annotations": annotations})

        assert held == ApprovedDefinition(self.FITS, annotations)

    def test_a_longer_description_is_left_out(self, bus: EventBus) -> None:
        assert self._lookup(bus, {"description": self.FITS + "x"}) == ApprovedDefinition(None, ANNOTATIONS)

    @pytest.mark.parametrize("member", ["title", "vendorNote"])
    def test_longer_annotations_are_left_out(self, bus: EventBus, member: str) -> None:
        held = self._lookup(bus, {"annotations": {member: self.FITS + "x"}})

        assert held == ApprovedDefinition(DESCRIPTION, None)


class TestALookupProvesWhatItReturns:
    """T5 and T15: whatever cannot be proved is not returned, and the change gets the stricter class."""

    def _hold(self, bus: EventBus, pin: ToolDigest, approved: dict[str, Any]) -> ApprovedDefinition:
        bus.publish(
            ToolPinRecorded(
                mcp_server_id=SERVER, tool_name=TOOL, sha256=pin.sha256, form=pin.form, approved_definition=approved
            )
        )
        return approved_definition(bus.event_store, SERVER, TOOL, pin)

    def test_each_member_is_proved_apart(self, bus: EventBus) -> None:
        held = self._hold(bus, _pin(), {"description": "Another text.", "annotations": ANNOTATIONS})

        assert held == ApprovedDefinition(None, ANNOTATIONS)

    @pytest.mark.parametrize("value", [7, ["a"], "", {"title": "Other"}, {"n": 2**60 + 1}])
    def test_a_value_that_is_not_the_approved_one_is_not_returned(self, bus: EventBus, value: Any) -> None:
        assert self._hold(bus, _pin(), {"description": value, "annotations": value}) == NOTHING

    def test_the_text_of_another_pin_is_not_returned(self, bus: EventBus) -> None:
        _declare()
        _serve()
        _record(bus)
        approved_later = _declare({**DEFINITION, "annotations": {}})

        assert approved_definition(bus.event_store, SERVER, TOOL, approved_later) == NOTHING
        assert approved_definition(bus.event_store, "other", TOOL, _pin()) == NOTHING
        assert approved_definition(bus.event_store, SERVER, "other", _pin()) == NOTHING

    @pytest.mark.parametrize(
        ("change", "recorded", "expected"),
        [
            ({"description": "Read an item."}, True, (PinChangeClass.DESCRIPTION_PLAIN, PinChangeCause.NO_NEW_CUE)),
            (
                {"description": "Read an item."},
                False,
                (PinChangeClass.DESCRIPTION_CUE, PinChangeCause.APPROVED_TEXT_UNAVAILABLE),
            ),
            (
                {"annotations": {"title": "Read"}},
                True,
                (PinChangeClass.DESCRIPTION_PLAIN, PinChangeCause.ANNOTATION_NOT_SAFER),
            ),
            (
                {"annotations": {"title": "Read"}},
                False,
                (PinChangeClass.STRUCTURAL, PinChangeCause.APPROVED_ANNOTATIONS_UNAVAILABLE),
            ),
        ],
    )
    def test_the_classifier_reads_the_lookup(
        self, bus: EventBus, change: dict[str, Any], recorded: bool, expected: tuple[PinChangeClass, PinChangeCause]
    ) -> None:
        pin = _declare()
        if recorded:
            _serve()
            _record(bus)
        served = {**DEFINITION, **change}
        _serve(served)
        _record(bus)

        held = approved_definition(bus.event_store, SERVER, TOOL, pin)
        assert pin.parts is not None
        judged = classify_pin_change(
            pin.parts,
            compute_three_digests(served),
            served,
            approved_description=held.description,
            approved_annotations=held.annotations,
        )

        assert judged is not None
        assert (judged.change, judged.cause) == expected


class TestTheLedgerIsShared:
    def test_a_second_replica_reads_what_the_first_recorded_and_adds_nothing(self, db: Path, bus: EventBus) -> None:
        pin = _declare()
        _serve()
        _record(bus)

        reset_tool_projection_registry()
        second = EventBus(event_store=SQLiteEventStore(db))
        _declare()
        _serve({**DEFINITION, "description": "Changed since."})
        assert _record(second) == 0
        assert approved_definition(second.event_store, SERVER, TOOL, pin) == APPROVED

        _serve()
        assert _record(second) == 0
        assert len(_backfills(second)) == 1

    def test_a_backfill_changes_no_pin(self, db: Path, bus: EventBus) -> None:
        old = _declare()
        _serve()
        reconcile_pin_ledger(get_tool_projection_registry(), bus)
        new = _declare({**DEFINITION, "description": "Read it."})
        reconcile_pin_ledger(get_tool_projection_registry(), bus)
        # A replica that still has the old file records the text of the pin it has.
        get_tool_projection_registry().set_config_pin(SERVER, TOOL, None, old)
        assert _record(bus) == 1
        get_tool_projection_registry().set_config_pin(SERVER, TOOL, None, new)

        events = bus.event_store.read_stream(stream_id_for(PIN_LEDGER, SERVER))
        assert ledger_state(events) == {(TOOL, None): HeldPin(new.sha256, None, PinForm.THREE_DIGEST.value)}
        assert reconcile_pin_ledger(get_tool_projection_registry(), bus) == Reconciled(0, 0)

    def test_a_backfill_is_not_a_line_of_the_pins_history(self, db: Path, bus: EventBus) -> None:
        from mcp_hangar.server.api.router import create_api_router

        pin = _declare()
        reconcile_pin_ledger(get_tool_projection_registry(), bus)
        _serve()
        _record(bus)

        ctx = Mock(event_bus=bus, auth_components=None)
        with (
            patch("mcp_hangar.server.api.middleware.get_context", return_value=ctx),
            patch("mcp_hangar.server.api.admin_tools.get_context", return_value=ctx),
        ):
            client = TestClient(create_api_router(auth_components=None), raise_server_exceptions=False)
            answer = client.get("/admin/tools/pins", params={"tool": TOOL})

        assert [entry["sha256"] for entry in answer.json()["pins"]] == [pin.sha256]
        assert DESCRIPTION not in answer.text
        assert [entry.sha256 for entry in read_pin_history(db, TOOL)] == [pin.sha256]

    def test_a_line_written_before_this_release_still_loads(self) -> None:
        old = {"mcp_server_id": SERVER, "tool_name": TOOL, "sha256": "a" * 64, "approved_by": "config"}

        event = EventSerializer().deserialize("ToolPinRecorded", json.dumps({"_version": 1, **old}))

        assert isinstance(event, ToolPinRecorded)
        assert (event.approved_definition, event.form) == (None, "legacy")
        assert ledger_state([event]) == {(TOOL, None): HeldPin("a" * 64, None)}


class _Repository:
    def __init__(self, definition: dict[str, Any]) -> None:
        self.server = Mock(tools=ToolCatalog({TOOL: _schema(definition)}))

    def get(self, _server: str) -> Any:
        return self.server

    def exists(self, _server: str) -> bool:
        return True


class TestNoLockIsHeldWhileAHandlerRuns:
    """The bus runs every handler inside ``publish``, so a held lock could deadlock with one of them."""

    def _in_a_thread(self, target: Any) -> bool:
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        thread.join(10)
        return not thread.is_alive()

    def test_a_handler_that_records_does_not_deadlock(self, bus: EventBus) -> None:
        _declare()
        _serve()
        again: list[int] = []
        bus.subscribe(ToolPinRecorded, lambda _event: again.append(_record(bus)), kind=HandlerKind.EFFECT)

        assert self._in_a_thread(lambda: _record(bus)), "record did not return"
        assert (again, len(_backfills(bus))) == ([0], 1)

    def test_a_handler_that_waits_for_another_thread_does_not_deadlock(self, bus: EventBus) -> None:
        _declare()
        _serve()
        returned: list[bool] = []
        bus.subscribe(
            ToolPinRecorded,
            lambda _event: returned.append(self._in_a_thread(lambda: _record(bus))),
            kind=HandlerKind.EFFECT,
        )

        assert _record(bus) == 1
        assert returned == [True]

    def test_servers_that_start_at_once_record_a_groups_text_once(self, bus: EventBus) -> None:
        _declare(scope=GROUP)
        members = [f"member-{n}" for n in range(8)]
        for member in members:
            _serve(server=member)
        together = threading.Barrier(len(members))

        def start(member: str) -> int:
            together.wait(10)
            return record_approved_definitions(get_tool_projection_registry(), bus, member, (GROUP,))

        with ThreadPoolExecutor(len(members)) as pool:
            assert sum(pool.map(start, members)) == 1
        assert len(_backfills(bus, GROUP)) == 1

    def test_a_publish_that_fails_is_tried_again(self, bus: EventBus) -> None:
        _declare()
        _serve()
        with patch.object(bus, "publish", side_effect=OSError("gone")), pytest.raises(OSError):
            _record(bus)

        assert _record(bus) == 1


class TestWhenItIsRecorded:
    """Through ``subscribe_tool_projection``, the function bootstrap wires the handler with."""

    @pytest.fixture
    def owners(self):
        owners: dict[str, tuple[str, ...]] = {}
        with patch("mcp_hangar.server.tools.batch.executor.owners_by_member", return_value=owners):
            yield owners

    def _started(self) -> McpServerStarted:
        return McpServerStarted(mcp_server_id=SERVER, mode="subprocess", tools_count=1, startup_duration_ms=1.0)

    def test_on_a_start_for_the_server_and_its_groups(self, bus: EventBus, owners: dict[str, Any]) -> None:
        owners[SERVER] = (GROUP,)
        _declare()
        _declare(scope=GROUP)
        subscribe_tool_projection(bus, _Repository(DEFINITION))  # type: ignore[arg-type]

        bus.publish(self._started())
        bus.publish(self._started())

        assert (len(_backfills(bus)), len(_backfills(bus, GROUP))) == (1, 1)

    def test_on_a_reload_that_pins_a_tool_of_a_running_server(self, bus: EventBus, owners: dict[str, Any]) -> None:
        subscribe_tool_projection(bus, _Repository(DEFINITION))  # type: ignore[arg-type]
        bus.publish(self._started())
        assert _backfills(bus) == []

        _declare()
        bus.publish(
            ConfigurationReloaded(
                config_path="c",
                mcp_servers_added=[],
                mcp_servers_removed=[],
                mcp_servers_updated=[],
                mcp_servers_unchanged=[SERVER],
                reload_duration_ms=1.0,
                requested_by="test",
            )
        )

        assert len(_backfills(bus)) == 1

    def test_on_a_running_server_that_joins_a_pinned_group(self, bus: EventBus, owners: dict[str, Any]) -> None:
        _declare(scope=GROUP)
        subscribe_tool_projection(bus, _Repository(DEFINITION))  # type: ignore[arg-type]
        bus.publish(self._started())
        assert _backfills(bus, GROUP) == []

        owners[SERVER] = (GROUP,)
        bus.publish(GroupMemberAdded(group_id=GROUP, member_id=SERVER, weight=1, priority=1))

        assert len(_backfills(bus, GROUP)) == 1

    def test_a_ledger_that_cannot_be_read_does_not_stop_the_projection(self, owners: dict[str, Any]) -> None:
        store = Mock()
        store.read_stream.side_effect = OSError("the store is gone")
        _declare()
        handler = subscribe_tool_projection(Mock(event_store=store), _Repository(DEFINITION))  # type: ignore[arg-type]

        handler.project(SERVER)  # must not raise

        assert get_tool_projection_registry().list_for_server(SERVER)


class TestEverySinkEscapesTheText:
    HOSTILE = "a|b=c\\d\r\nCEF:0|forged\t\x1b[2J\x85\u2028end"

    def _line(self, bus: EventBus, change: dict[str, Any]) -> str:
        audit = AuditEventHandler()
        bus.subscribe_to_all(audit.handle, kind=HandlerKind.EFFECT)
        definition = {**DEFINITION, **change}
        _declare(definition)
        _serve(definition)
        _record(bus)
        (record,) = audit.store.query()
        return format_audit_record(record)

    def test_the_cef_line_is_one_line_with_no_control_character(self, bus: EventBus) -> None:
        line = self._line(bus, {"description": self.HOSTILE, "annotations": {"title": self.HOSTILE}})

        assert len(line.splitlines()) == 1
        assert line.isprintable()
        escaped = r"a|b\=c\\d\r\nCEF:0|forged\\u0009\\u001b[2J\\u0085\\u2028end"
        assert f" msg={escaped} flexString1=" in line
        assert line.endswith(" flexString1Label=ApprovedAnnotations")

    def test_the_cef_line_cuts_the_text_to_what_the_dictionary_allows(self, bus: EventBus) -> None:
        line = self._line(bus, {"description": "x" * 2000, "annotations": {}})

        text = line.split(" msg=")[1]
        assert len(text) <= 1023 and "truncated" in text
        assert "flexString1" not in line

    def test_the_debug_log_line_is_one_line_on_a_console(self, bus: EventBus, capfd: Any) -> None:
        import structlog

        rendered = structlog.dev.ConsoleRenderer(colors=False)(
            logging.getLogger(),
            "debug",
            {
                "event": "domain_event_detail",
                # No space or quote, which is what makes the renderer quote a bare string.
                **ToolPinRecorded(
                    mcp_server_id=SERVER,
                    tool_name=TOOL,
                    sha256="a" * 64,
                    approved_definition={"description": "\x1b[2J\u2028"},
                ).to_dict(),
            },
        )

        assert len(str(rendered).splitlines()) == 1 and "\x1b" not in str(rendered)
