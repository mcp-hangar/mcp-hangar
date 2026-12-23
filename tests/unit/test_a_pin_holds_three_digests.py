"""A pin is a single SHA-256, or a mapping of three digests compared apart (ADR-033 §2, §7, #2443).

A three-digest pin names the structure, the description and the annotations of
a tool. Until changes are classified (#2446) a difference in any of them is a
mismatch. Every surface that compares a pin compares the form it has, and a
single-digest pin behaves as in 2.41.0: the digests asserted for it here were
computed with the published 2.41.0 wheel.

Naming: neutral placeholders only (store, shelf, read_item, tenant:a).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from mcp_hangar._sdk_compat import McpError
from mcp_hangar.application.read_models.tool_projection import (
    UNREADABLE_PIN_SHA256,
    WITHHELD_DIGEST_DRIFT,
    WITHHELD_INVALID_DEFINITION,
    ToolProjectionRegistry,
    definition_fault,
    get_tool_projection_registry,
    reset_tool_projection_registry,
)
from mcp_hangar.application.services.pin_ledger import HeldPin, Reconciled, ledger_state, reconcile_pin_ledger
from mcp_hangar.application.tasks.governed_task_store import GovernedTaskStore
from mcp_hangar.application.tasks.tool_pin_context import clear_current_tool_pin, get_current_tool_pin
from mcp_hangar.domain.events import DigestMismatchEvent, ToolPinRecorded
from mcp_hangar.domain.model.tool_catalog import ToolCatalog
from mcp_hangar.domain.services.digest_computation import (
    compute_digest_as,
    compute_digest_parts,
    compute_three_digests,
    compute_tool_digest,
)
from mcp_hangar.domain.services.task_ownership import TaskOwner
from mcp_hangar.domain.services.tool_access_resolver import reset_tool_access_resolver
from mcp_hangar.domain.value_objects.tool_digest import DigestEnforcement, DigestParts, PinForm, ToolDigest
from mcp_hangar.infrastructure.event_bus import EventBus
from mcp_hangar.infrastructure.persistence.sqlite_event_store import SQLiteEventStore
from mcp_hangar.pin_recheck import PinRecheckWorker
from mcp_hangar.server import config as config_module
from mcp_hangar.server.api.mcp_servers import tool_with_digest
from mcp_hangar.server.config import _register_tool_projection_block
from mcp_hangar.server.tools.batch import BatchExecutor, CallSpec
from mcp_hangar.stream_ids import PIN_LEDGER, stream_id_for

SERVER, TOOL = "store", "t"
SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}}
BASE: dict[str, Any] = {"name": TOOL, "description": "Read.", "inputSchema": SCHEMA}
HINTED = {**BASE, "annotations": {"readOnlyHint": True}, "title": "T", "_meta": {"k": "v"}}
#: One change to each part of HINTED, by the member of the pin it moves.
CHANGES: dict[str, dict[str, Any]] = {
    "structure": {**HINTED, "inputSchema": {"type": "object"}},
    "description": {**HINTED, "description": "Read it."},
    "annotations": {**HINTED, "annotations": {"readOnlyHint": False}},
}
EVERY_MODE = list(DigestEnforcement)


def _pin(tool: dict[str, Any], form: PinForm = PinForm.THREE_DIGEST) -> ToolDigest:
    if form is PinForm.LEGACY:
        return compute_tool_digest(tool)
    parts = compute_three_digests(tool)
    return ToolDigest(tool_name=tool["name"], sha256=parts.sha256, parts=parts)


def _mapping(tool: dict[str, Any]) -> dict[str, str]:
    parts = compute_three_digests(tool)
    return {"structure": parts.structure, "description": parts.description, "annotations": parts.annotations}


def _serve(registry: ToolProjectionRegistry, *tools: dict[str, Any], server: str = SERVER) -> None:
    """Discover *tools* as `tools/list` hands them over."""
    catalogue = ToolCatalog()
    catalogue.update_from_list(list(tools))
    registry.build_from_tools(server, catalogue.list_tools())


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    reset_tool_projection_registry()
    reset_tool_access_resolver()
    clear_current_tool_pin()
    yield
    clear_current_tool_pin()
    reset_tool_projection_registry()
    reset_tool_access_resolver()


@pytest.fixture
def registry() -> ToolProjectionRegistry:
    return get_tool_projection_registry()


def _call() -> tuple[Any, list[DigestMismatchEvent]]:
    """One call of the tool through the batch executor, and the mismatch events it published."""
    ctx = Mock()
    ctx.command_bus.send.return_value = {"ok": True}
    ctx.get_mcp_server.return_value = Mock(
        state=Mock(value="ready"), has_tools=False, health=Mock(should_degrade=Mock(return_value=False))
    )
    ctx.mcp_server_exists.return_value = True
    with (
        patch("mcp_hangar.server.tools.batch.executor.get_context", return_value=ctx),
        patch("mcp_hangar.server.tools.batch.validator.get_context", return_value=ctx),
        patch("mcp_hangar.server.tools.batch.executor.GROUPS") as executor_groups,
        patch("mcp_hangar.server.tools.batch.validator.GROUPS") as validator_groups,
    ):
        executor_groups.get.return_value = None
        validator_groups.get.return_value = None
        result = BatchExecutor().execute(
            batch_id="b",
            calls=[CallSpec(index=0, call_id="c", mcp_server=SERVER, tool=TOOL, arguments={})],
            max_concurrency=1,
            global_timeout=30.0,
            fail_fast=False,
        )
    published = [call.args[0] for call in ctx.event_bus.publish.call_args_list]
    return result.results[0], [event for event in published if isinstance(event, DigestMismatchEvent)]


class TestTheThreeDigests:
    def test_each_is_over_what_the_record_names(self) -> None:
        parts = compute_three_digests({**HINTED, "description": "Zażółć"})

        def canonical(value: Any) -> str:
            text = json.dumps(value, sort_keys=True, separators=(",", ":"))
            return hashlib.sha256(text.encode()).hexdigest()

        assert parts.structure == canonical({"name": TOOL, "inputSchema": SCHEMA})
        assert parts.description == hashlib.sha256("Zażółć".encode()).hexdigest()
        assert parts.annotations == canonical({"readOnlyHint": True})
        assert parts.sha256 == canonical(
            {"structure": parts.structure, "description": parts.description, "annotations": parts.annotations}
        )

    @pytest.mark.parametrize("moved", CHANGES)
    def test_a_change_moves_its_own_digest_and_no_other(self, moved: str) -> None:
        before, after = _mapping(HINTED), _mapping(CHANGES[moved])

        assert {member for member in before if before[member] != after[member]} == {moved}

    def test_an_absent_output_schema_is_not_the_empty_one(self) -> None:
        """T7. Read through the catalogue, as discovery does."""
        absent, empty = ToolCatalog(), ToolCatalog()
        absent.update_from_list([BASE])
        empty.update_from_list([{**BASE, "outputSchema": {}}])
        absent_tool, empty_tool = absent.list_tools()[0].to_dict(), empty.list_tools()[0].to_dict()

        assert compute_three_digests(absent_tool).structure != compute_three_digests(empty_tool).structure
        assert compute_tool_digest(absent_tool) == compute_tool_digest(empty_tool)

    def test_absent_and_empty_are_one_value_where_they_mean_the_same(self) -> None:
        nothing = compute_three_digests({"name": TOOL, "inputSchema": {}})

        assert nothing.description == hashlib.sha256(b"").hexdigest()
        assert nothing.annotations == hashlib.sha256(b"{}").hexdigest()
        for same in ({"description": ""}, {"description": None}, {"annotations": {}}, {"annotations": None}):
            assert compute_three_digests({"name": TOOL, "inputSchema": {}, **same}) == nothing
        assert compute_three_digests({"name": TOOL, "inputSchema": {}, "outputSchema": None}) == nothing

    @pytest.mark.parametrize("bad", [{"description": "d"}, {"name": ""}, {"name": TOOL, "description": 4}])
    def test_a_definition_with_no_name_or_no_text_has_none(self, bad: dict[str, Any]) -> None:
        with pytest.raises((ValueError, TypeError)):
            compute_three_digests(bad)

    def test_a_malformed_digest_or_a_total_that_is_not_theirs_is_refused(self) -> None:
        good = compute_three_digests(BASE)
        with pytest.raises(ValueError, match="annotations"):
            DigestParts(good.structure, good.description, "AB" * 32)
        with pytest.raises(ValueError, match="parts"):
            ToolDigest(tool_name=TOOL, sha256="a" * 64, parts=good)


class TestALegacyPinIsWhatItWasIn2410:
    """T6, first half. The literals come from the published 2.41.0 wheel."""

    WHOLE = "4eecc4d59d998fb48423038b565caafbed43468002f5dabeb6d78fbb142b7dde"
    STRUCTURE = "f321a093691ed2ff40fe84a8016621d6b30531c8ea5cb6f3a65130f3efd7f8e4"
    DESCRIPTION = "b00ccb589bcef337db8a18fd57cd64007a14fd351dc7f56e832feb56171d10d6"

    @pytest.mark.parametrize(
        ("tool", "sha256"),
        [
            (BASE, WHOLE),
            ({**BASE, "outputSchema": {}}, WHOLE),
            (HINTED, WHOLE),
            (
                {**BASE, "outputSchema": {"type": "object"}},
                "e28d63d5c6cb8368969b01c6d560ffeae81d7f4a1b7de6cd49afd06d2d26be2a",
            ),
            (
                {"name": TOOL, "description": "", "inputSchema": {}},
                "3647a67649228b62fe3d139c47f7a3c673c31ce57da824082b6654fc0b15751f",
            ),
        ],
    )
    def test_the_digest_has_not_moved(self, tool: dict[str, Any], sha256: str) -> None:
        assert compute_tool_digest(tool) == ToolDigest(tool_name=TOOL, sha256=sha256)
        assert compute_digest_as(PinForm.LEGACY, tool) == sha256

    def test_the_halves_in_the_ledger_have_not_moved(self) -> None:
        assert compute_digest_parts(HINTED) == (self.STRUCTURE, self.DESCRIPTION)

    @pytest.mark.parametrize("mode", EVERY_MODE)
    def test_an_annotation_change_is_no_drift_and_no_annotation_is_served_under_block(
        self, registry: ToolProjectionRegistry, mode: DigestEnforcement
    ) -> None:
        registry.set_config_pin(SERVER, TOOL, None, ToolDigest(tool_name=TOOL, sha256=self.WHOLE))
        registry.set_digest_enforcement(SERVER, mode)
        _serve(registry, CHANGES["annotations"])

        result, events = _call()
        shown = tool_with_digest(CHANGES["annotations"], SERVER)

        assert (result.success, events) == (True, [])
        assert (shown["digest"], shown["pinned_digest"]) == (self.WHOLE, self.WHOLE)
        assert "withheld" not in shown
        extras = {"annotations", "title", "_meta"} & set(shown)
        assert extras == (set() if mode is DigestEnforcement.BLOCK else {"annotations", "title", "_meta"})

    @pytest.mark.parametrize("mode", EVERY_MODE)
    @pytest.mark.parametrize("moved", ["structure", "description"])
    def test_a_covered_change_is_drift_named_by_the_whole_digest(
        self, registry: ToolProjectionRegistry, moved: str, mode: DigestEnforcement
    ) -> None:
        registry.set_config_pin(SERVER, TOOL, None, ToolDigest(tool_name=TOOL, sha256=self.WHOLE))
        registry.set_digest_enforcement(SERVER, mode)
        _serve(registry, CHANGES[moved])

        result, (event,) = _call()

        assert result.success is (mode is not DigestEnforcement.BLOCK)
        observed = compute_tool_digest(CHANGES[moved]).sha256
        assert (event.expected_digest, event.observed_digest) == (self.WHOLE, observed)
        assert event.enforcement == mode.value


def _load(block: dict[str, Any]) -> ToolProjectionRegistry:
    registry = ToolProjectionRegistry()
    staged = type("Staged", (), {"projections": registry})()
    with patch.object(config_module, "_staged_config", lambda: staged):
        _register_tool_projection_block(SERVER, block)
    return registry


GOOD = _mapping(HINTED)


class TestTheConfigurationReadsBothForms:
    def test_a_mapping_is_a_three_digest_pin_for_all_tenants_and_for_one(self) -> None:
        registry = _load(
            {"upstream": "u", "pins": {TOOL: GOOD}, "tenant_overrides": {"tenant:a": {"pins": {TOOL: GOOD}}}}
        )

        for tenant in (None, "tenant:a"):
            pin = registry.resolve_pin(SERVER, TOOL, tenant)
            assert pin is not None
            assert (pin.form, pin.parts, pin.upstream) == (PinForm.THREE_DIGEST, compute_three_digests(HINTED), "u")

    def test_each_member_takes_the_spellings_a_single_digest_does(self) -> None:
        spelled = {**GOOD, "structure": f"sha256:{GOOD['structure'].upper()}"}

        assert _load({"pins": {TOOL: spelled}}).resolve_pin(SERVER, TOOL, None) == _pin(HINTED)

    def test_a_string_is_a_legacy_pin(self) -> None:
        pin = _load({"pins": {TOOL: "a" * 64}}).resolve_pin(SERVER, TOOL, None)

        assert pin == ToolDigest(tool_name=TOOL, sha256="a" * 64)
        assert pin.form is PinForm.LEGACY

    @pytest.mark.parametrize(
        "malformed",
        [
            {},
            {key: GOOD[key] for key in ("structure", "description")},
            {**GOOD, "annotations": None},
            {**GOOD, "extra": "a" * 64},
            {**GOOD, "description": "nothex"},
            {**GOOD, "structure": 7},
            {**GOOD, "structure": {"sha256": GOOD["structure"]}},
            {1: "a" * 64, None: "b" * 64},
        ],
        ids=["empty", "missing", "null", "extra", "not-hex", "number", "nested", "odd-keys"],
    )
    def test_a_malformed_mapping_withholds_its_tool_alone(self, malformed: dict[Any, Any]) -> None:
        """T11, without the typed model."""
        registry = _load({"pins": {TOOL: malformed, "other": GOOD}})
        _serve(registry, HINTED)

        pin = registry.resolve_pin(SERVER, TOOL, None)
        assert pin == ToolDigest(tool_name=TOOL, sha256=UNREADABLE_PIN_SHA256)
        assert registry.digest_fields(HINTED, named=SERVER)["withheld"] == WITHHELD_DIGEST_DRIFT
        assert "annotations" not in registry.served_definition(HINTED, None, [SERVER])
        assert registry.resolve_pin(SERVER, "other", None).form is PinForm.THREE_DIGEST

    def test_under_withhold_a_malformed_mapping_admits_nothing(self) -> None:
        registry = _load({"new_tools": "withhold", "digest_enforcement": "audit", "pins": {TOOL: {}, "other": GOOD}})

        assert registry.is_unadmitted(SERVER, TOOL)
        assert not registry.is_unadmitted(SERVER, "other")


class TestEverySurfaceComparesTheFormThePinHas:
    def test_the_pinned_definition_is_called_and_listed_with_its_annotations(
        self, registry: ToolProjectionRegistry
    ) -> None:
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED))
        _serve(registry, HINTED)

        result, events = _call()
        shown = tool_with_digest(HINTED, SERVER)

        assert (result.success, events) == (True, [])
        assert shown == {**BASE, "annotations": {"readOnlyHint": True}, "digest": shown["pinned_digest"]} | {
            "pinned_digest": _pin(HINTED).sha256
        }

    @pytest.mark.parametrize("mode", EVERY_MODE)
    @pytest.mark.parametrize("moved", CHANGES)
    def test_a_change_to_any_part_is_a_mismatch_everywhere(
        self, registry: ToolProjectionRegistry, moved: str, mode: DigestEnforcement
    ) -> None:
        served, pin = CHANGES[moved], _pin(HINTED)
        registry.set_config_pin(SERVER, TOOL, None, pin)
        registry.set_digest_enforcement(SERVER, mode)
        _serve(registry, served)
        blocks = mode is DigestEnforcement.BLOCK

        result, (event,) = _call()
        assert result.success is not blocks
        assert result.error_type == ("ToolDigestMismatchError" if blocks else None)
        assert (event.expected_digest, event.observed_digest) == (pin.sha256, _pin(served).sha256)

        assert ("withheld" in registry.digest_fields(served, named=SERVER)) is blocks
        assert (tool_with_digest(served, SERVER).get("withheld") == WITHHELD_DIGEST_DRIFT) is blocks
        (projection,) = registry.list_for_server(SERVER)
        drifted = registry.drifted_pin(
            TOOL, projection.digest.sha256, None, [SERVER], three_digest=projection.three_digest
        )
        assert (drifted == (SERVER, pin)) is blocks

        bus = Mock()
        worker = PinRecheckWorker(Mock(), {}, event_bus=bus, registry=lambda: registry)
        worker.report_drift()
        worker.report_drift()
        assert [call.args[0].observed_digest for call in bus.publish.call_args_list] == [_pin(served).sha256]

    def test_the_recheck_reports_a_second_annotation_change_and_a_return(
        self, registry: ToolProjectionRegistry
    ) -> None:
        """The whole digest does not move with an annotation, so it cannot be what the report is keyed on."""
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED))
        bus = Mock()
        worker = PinRecheckWorker(Mock(), {}, event_bus=bus, registry=lambda: registry)
        for hints in ({"readOnlyHint": False}, {"readOnlyHint": False, "x": 1}, {"readOnlyHint": True}):
            _serve(registry, {**HINTED, "annotations": hints})
            worker.report_drift()

        assert bus.publish.call_count == 2

    def test_a_pin_compared_with_the_whole_digest_alone_has_drifted(self, registry: ToolProjectionRegistry) -> None:
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED))

        assert registry.drifted_pin(TOOL, _pin(HINTED).sha256, None, [SERVER]) is not None

    def test_annotations_are_served_only_when_every_blocking_pin_covers_them(
        self, registry: ToolProjectionRegistry
    ) -> None:
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED))
        registry.set_config_pin("shelf", TOOL, None, _pin(HINTED, PinForm.LEGACY))
        scopes = [SERVER, "shelf"]

        assert "annotations" not in registry.served_definition(HINTED, None, scopes)
        assert "annotations" not in registry.served_definition(HINTED, None, scopes[::-1])
        registry.set_digest_enforcement("shelf", DigestEnforcement.AUDIT)
        assert registry.served_definition(HINTED, None, scopes)["annotations"] == {"readOnlyHint": True}

    def test_a_fleet_wide_view_serves_them_only_when_every_tenants_pin_covers_them(
        self, registry: ToolProjectionRegistry
    ) -> None:
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED))
        registry.set_config_pin(SERVER, TOOL, "tenant:a", _pin(HINTED, PinForm.LEGACY))

        assert "annotations" not in registry.served_definition(HINTED, None, [SERVER], any_tenant=True)
        assert "annotations" in registry.served_definition(HINTED, None, [SERVER])

    def test_an_undiscovered_tool_matches_no_pin(self, registry: ToolProjectionRegistry) -> None:
        registry.set_config_withdrawal(SERVER, TOOL)
        projection = registry.resolve(SERVER, TOOL)

        assert projection.digest_as(PinForm.THREE_DIGEST) == UNREADABLE_PIN_SHA256


UNSERVABLE = {
    "an annotation RFC 8785 cannot represent": {**HINTED, "annotations": {"x": 2**60}},
    "annotations that are not an object": {**HINTED, "annotations": ["x"]},
    "a description that is not text": {**HINTED, "description": 42},
}


@pytest.mark.parametrize("bad", UNSERVABLE.values(), ids=UNSERVABLE.keys())
@pytest.mark.parametrize("mode", EVERY_MODE)
@pytest.mark.parametrize("form", [None, *PinForm], ids=["unpinned", "legacy", "three-digest"])
def test_a_bad_definition_withholds_its_tool_alone(
    registry: ToolProjectionRegistry, bad: dict[str, Any], mode: DigestEnforcement, form: PinForm | None
) -> None:
    """T10: in every mode, unpinned or pinned in either form."""
    registry.set_digest_enforcement(SERVER, mode)
    if form is not None:
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED, form))
    other = {**HINTED, "name": "other", "description": "Reworded."}
    _serve(registry, bad, other)

    assert definition_fault(bad) is not None
    assert registry.digest_fields(bad, named=SERVER) == {"name": TOOL, "withheld": WITHHELD_INVALID_DEFINITION}
    assert tool_with_digest(bad, SERVER) == {"name": TOOL, "withheld": WITHHELD_INVALID_DEFINITION}
    assert [p.schema["description"] for p in registry.list_for_server(SERVER)] == ["Reworded."]
    result, _events = _call()
    assert (result.success, result.error_type) == (False, "ToolDefinitionInvalidError")


class TestTheLedgerNamesTheForm:
    @pytest.fixture
    def bus(self, tmp_path: Path) -> EventBus:
        return EventBus(event_store=SQLiteEventStore(tmp_path / "events.db"))

    @staticmethod
    def _events(bus: EventBus) -> list[Any]:
        return bus.event_store.read_stream(stream_id_for(PIN_LEDGER, SERVER))

    def test_a_three_digest_pin_is_recorded_whole_before_its_server_starts(
        self, registry: ToolProjectionRegistry, bus: EventBus
    ) -> None:
        pin = _pin(HINTED)
        registry.set_config_pin(SERVER, TOOL, None, pin)

        assert reconcile_pin_ledger(registry, bus) == Reconciled(1, 0)
        assert reconcile_pin_ledger(registry, bus) == Reconciled(0, 0)

        (event,) = self._events(bus)
        assert (event.form, event.sha256) == ("three_digest", pin.sha256)
        assert {
            "structure": event.structure_sha256,
            "description": event.description_sha256,
            "annotations": event.annotations_sha256,
        } == GOOD

    @pytest.mark.parametrize("moved", CHANGES)
    def test_a_change_to_any_digest_is_a_new_record(
        self, registry: ToolProjectionRegistry, bus: EventBus, moved: str
    ) -> None:
        for tool in (HINTED, CHANGES[moved]):
            registry.set_config_pin(SERVER, TOOL, None, _pin(tool))
            assert reconcile_pin_ledger(registry, bus) == Reconciled(1, 0)

        assert self._events(bus)[1].previous_sha256 == _pin(HINTED).sha256

    def test_a_change_of_form_is_recorded_both_ways(self, registry: ToolProjectionRegistry, bus: EventBus) -> None:
        for form in (PinForm.LEGACY, PinForm.THREE_DIGEST, PinForm.LEGACY):
            registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED, form))
            reconcile_pin_ledger(registry, bus)
        # The same hex, now declared as a single digest, is another pin.
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED))
        reconcile_pin_ledger(registry, bus)
        registry.set_config_pin(SERVER, TOOL, None, ToolDigest(tool_name=TOOL, sha256=_pin(HINTED).sha256))
        reconcile_pin_ledger(registry, bus)

        forms = [event.form for event in self._events(bus)]
        assert forms == ["legacy", "three_digest", "legacy", "three_digest", "legacy"]

    def test_a_legacy_record_keeps_its_halves_and_names_no_annotations(
        self, registry: ToolProjectionRegistry, bus: EventBus
    ) -> None:
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED, PinForm.LEGACY))
        _serve(registry, HINTED)
        reconcile_pin_ledger(registry, bus)

        (event,) = self._events(bus)
        assert (event.structure_sha256, event.description_sha256) == compute_digest_parts(HINTED)
        assert (event.form, event.annotations_sha256) == ("legacy", None)

    def test_a_record_written_by_2_41_0_reads_as_legacy(self) -> None:
        assert ledger_state([ToolPinRecorded(mcp_server_id=SERVER, tool_name=TOOL, sha256="a" * 64)]) == {
            (TOOL, None): HeldPin("a" * 64, None, "legacy")
        }


class TestATaskIsReverifiedInTheFormOfItsPin:
    KEY = (SERVER, "task-1")

    def _relay(self, registry: ToolProjectionRegistry, form: PinForm) -> tuple[GovernedTaskStore, list[Any]]:
        """Bind the pin the call gate verified to a relayed task."""
        registry.set_config_pin(SERVER, TOOL, None, _pin(HINTED, form))
        _serve(registry, HINTED)
        events: list[Any] = []
        store = GovernedTaskStore(event_publisher=events.append)
        self._through_the_gate()
        assert get_current_tool_pin().form is form
        task = store.mint_from_upstream(
            {
                "taskId": self.KEY[1],
                "status": "working",
                "createdAt": "2020-01-01T00:00:00Z",
                "lastUpdatedAt": "2020-01-01T00:00:00Z",
                "ttl": 60_000,
            }
        )
        store.register_relayed_task(
            target_server_id=SERVER,
            task=task,
            expected_owner=TaskOwner(None, None),
            mcp_server_id=SERVER,
            tool_name=TOOL,
        )
        return store, events

    @staticmethod
    def _through_the_gate() -> None:
        registry = get_tool_projection_registry()
        pin = registry.resolve_pin(SERVER, TOOL, None)
        pipeline = Mock(gate_note=None)
        pipeline.call.mcp_server, pipeline.call.tool = SERVER, TOOL
        refusal = BatchExecutor()._enforce_digest_pin(
            pipeline, registry.resolve(SERVER, TOOL), SERVER, pin, registry.pin_policy(SERVER, pin)
        )
        assert refusal is None

    @pytest.mark.parametrize("form", list(PinForm))
    def test_an_unchanged_tool_passes(self, registry: ToolProjectionRegistry, form: PinForm) -> None:
        store, _events = self._relay(registry, form)

        store._verify_pinned_digest(self.KEY)

    def test_an_annotation_change_fails_a_three_digest_task_only(self, registry: ToolProjectionRegistry) -> None:
        store, _events = self._relay(registry, PinForm.LEGACY)
        _serve(registry, CHANGES["annotations"])
        store._verify_pinned_digest(self.KEY)

        registry.clear_config_pins()
        store, events = self._relay(registry, PinForm.THREE_DIGEST)
        _serve(registry, CHANGES["annotations"])
        with pytest.raises(McpError):
            store._verify_pinned_digest(self.KEY)
        drift = [event for event in events if type(event).__name__ == "DigestMismatchInTask"]
        assert [event.observed_digest for event in drift] == [_pin(CHANGES["annotations"]).sha256]
