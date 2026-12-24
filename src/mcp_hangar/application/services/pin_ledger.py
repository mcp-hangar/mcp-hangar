"""The pin ledger: how the event log learns of the pins in the configuration (#1800).

Pins are declared in the configuration. Nothing recorded that one was created,
re-approved with another digest or removed, so the history of a tool's pin
lived in the file's version control, if anywhere, and in no replica's log.

Each time a configuration is applied -- at boot and on reload -- the pins it
declares are compared with what the server's pin-ledger stream already says,
and the differences are appended: a ``ToolPinRecorded`` for a pin that is new or
whose digest, form or upstream binding changed (naming the digest it replaced), a
``ToolPinRevoked`` for one the log holds that the file no longer declares. An
unchanged pin appends nothing, so a restart does not repeat the history.

The state is read from the log, not remembered in memory, so a restart and a
second replica reconstruct the same history. Two replicas that start at once can
both append the same line; the state is the last line for a pin, so a duplicate
changes nothing about it.

The ledger also keeps what a three-digest pin approved (ADR-033 §3): the first
time a replica serves a definition that matches the pin, ``record_approved_definitions``
appends its description and annotations as a backfill, a ``ToolPinRecorded`` that
changes no pin. ``approved_definition`` reads them back.

The approver is ``config``: the configuration file carries no author, and the
file is the authority a pin comes from.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, NamedTuple

import jcs

from ...domain.contracts.event_store import NullEventStore
from ...domain.events import ToolPinRecorded, ToolPinRevoked
from ...domain.services.digest_computation import compute_digest_parts, compute_three_digests
from ...domain.services.pin_change import MAX_SCREENED_TEXT_BYTES
from ...domain.value_objects.tool_digest import PinForm, ToolDigest
from ...logging_config import get_logger
from ...stream_ids import PIN_LEDGER, SEPARATOR, stream_id_for

logger = get_logger(__name__)

#: The backfills being published, as (store, scope, tool, digest), so two servers of
#: one group that start at once record the group's approved definition once. The lock
#: guards the set and is never held over a publish, which runs every handler.
_publishing: set[tuple[int, str, str, str]] = set()
_publishing_lock = threading.Lock()


class HeldPin(NamedTuple):
    """A pin as the ledger last recorded it. ``form`` says what ``sha256`` is a digest of."""

    sha256: str
    upstream: str | None
    form: str = PinForm.LEGACY.value


#: (tool, tenant or None) -> the pin the ledger holds.
LedgerState = dict[tuple[str, str | None], HeldPin]


@dataclass(frozen=True)
class Reconciled:
    """What one reconciliation appended."""

    recorded: int
    revoked: int


def ledger_state(events: list[Any]) -> LedgerState:
    """Fold a pin-ledger stream into the pins it currently holds."""
    state: LedgerState = {}
    for event in events:
        if isinstance(event, ToolPinRecorded):
            if event.approved_definition is not None:
                continue  # a backfill adds text to a pin and changes none
            state[(event.tool_name, event.tenant_id)] = HeldPin(event.sha256, event.upstream, event.form)
        elif isinstance(event, ToolPinRevoked):
            state.pop((event.tool_name, event.tenant_id), None)
    return state


def reconcile_pin_ledger(registry: Any, event_bus: Any) -> Reconciled:
    """Append to each server's pin-ledger stream what the configuration's pins changed (#1800).

    Args:
        registry: The ``ToolProjectionRegistry`` holding the configuration's pins.
        event_bus: Publishes each line to its stream. Its ``event_store`` is read for the state.
    """
    store = getattr(event_bus, "event_store", None)
    if store is None or isinstance(store, NullEventStore):
        # No log to keep the history in; announcing it on every start would only be noise.
        return Reconciled(0, 0)

    declared: dict[str, dict[tuple[str, str | None], Any]] = {}
    for scope, tool, tenant_id, digest in registry.config_pins():
        declared.setdefault(scope, {})[(tool, tenant_id)] = digest
    prefix = f"{PIN_LEDGER}{SEPARATOR}"
    held = {stream[len(prefix) :] for stream in store.list_streams(prefix=prefix)}

    recorded = revoked = 0
    for server in sorted(set(declared) | held):
        state = ledger_state(store.read_stream(stream_id_for(PIN_LEDGER, server)))
        wanted = declared.get(server, {})
        projections = {p.tool: p for p in registry.list_for_server(server)}
        for (tool, tenant_id), digest in sorted(wanted.items(), key=lambda item: (item[0][0], item[0][1] or "")):
            before = state.get((tool, tenant_id))
            if before == HeldPin(digest.sha256, digest.upstream, digest.form.value):
                continue
            structure = description = annotations = None
            served = projections.get(tool)
            if digest.parts is not None:
                structure, description = digest.parts.structure, digest.parts.description
                annotations = digest.parts.annotations
            elif served is not None and served.digest.sha256 == digest.sha256:
                structure, description = compute_digest_parts(served.schema)
            event_bus.publish(
                ToolPinRecorded(
                    mcp_server_id=server,
                    tool_name=tool,
                    sha256=digest.sha256,
                    tenant_id=tenant_id,
                    previous_sha256=before.sha256 if before else None,
                    upstream=digest.upstream,
                    structure_sha256=structure,
                    description_sha256=description,
                    annotations_sha256=annotations,
                    form=digest.form.value,
                )
            )
            recorded += 1
        for (tool, tenant_id), held_pin in sorted(state.items(), key=lambda i: (i[0][0], i[0][1] or "")):
            if (tool, tenant_id) in wanted:
                continue
            event_bus.publish(
                ToolPinRevoked(mcp_server_id=server, tool_name=tool, sha256=held_pin.sha256, tenant_id=tenant_id)
            )
            revoked += 1
    if recorded or revoked:
        logger.info("pin_ledger_reconciled", recorded=recorded, revoked=revoked)
    return Reconciled(recorded, revoked)


@dataclass(frozen=True)
class ApprovedDefinition:
    """What an administrator approved with a three-digest pin, as far as the ledger can prove it.

    The two are the ``approved_description`` and ``approved_annotations`` of
    ``classify_pin_change``. Each is None when the ledger does not hold it, when it
    is longer than the ledger keeps, or when it does not hash to the pin's digest.
    An approved tool that had none holds ``""`` or ``{}``. Text the upstream wrote:
    for operator surfaces only.
    """

    description: str | None = None
    annotations: dict[str, Any] | None = None


def approved_definition(event_store: Any, scope: str, tool: str, pin: ToolDigest) -> ApprovedDefinition:
    """The approved description and annotations of *pin*, read from the ledger (ADR-033 §3).

    Needs no tenant: the text is found by the pin's digest and proved by it, so
    pins of two tenants with one digest approve one text.

    Args:
        event_store: The store the ledger is in. ``NullEventStore`` or None holds nothing.
        scope: The server or group the pin is declared for.
        tool: The pinned tool.
        pin: The pin, as the configuration declares it. A legacy pin finds nothing.
    """
    if event_store is None or pin.parts is None:
        return ApprovedDefinition()
    for event in event_store.read_stream(stream_id_for(PIN_LEDGER, scope)):
        if not isinstance(event, ToolPinRecorded) or (event.tool_name, event.sha256) != (tool, pin.sha256):
            continue
        if event.approved_definition is not None:
            held = event.approved_definition
            description, annotations = held.get("description"), held.get("annotations")
            return ApprovedDefinition(
                description if _hashes_to(pin.parts.description, "description", description) else None,
                annotations if _hashes_to(pin.parts.annotations, "annotations", annotations) else None,
            )
    return ApprovedDefinition()


def _hashes_to(sha256: str, member: str, value: Any) -> bool:
    if value is None:
        return False
    try:
        return bool(getattr(compute_three_digests({"name": member, member: value}), member) == sha256)
    except (TypeError, ValueError):  # not what a tool can hold, so not what was approved
        return False


def record_approved_definitions(registry: Any, event_bus: Any, server: str, groups: Iterable[str] = ()) -> int:
    """Append the approved text of each three-digest pin that a tool of *server* matches now.

    Once for each scope, tool and digest: the ledger is read first, so a restart
    and another replica add nothing. Two replicas that start at once can both
    append, which changes nothing, as for the pins.

    Args:
        registry: The ``ToolProjectionRegistry`` with the pins and the served definitions.
        event_bus: Publishes each line. Its ``event_store`` is read for what is held.
        server: The server whose definitions are served.
        groups: The groups that own it, whose pins cover its tools too.

    Returns:
        How many lines were appended.
    """
    store = getattr(event_bus, "event_store", None)
    if store is None or isinstance(store, NullEventStore):
        return 0
    scopes = {server, *groups}
    served = {projection.tool: projection for projection in registry.list_for_server(server)}
    matching: dict[str, list[tuple[str, str | None, ToolDigest]]] = {}
    for scope, tool, tenant_id, pin in registry.config_pins():
        if scope in scopes and pin.parts is not None and tool in served and served[tool].three_digest == pin.sha256:
            matching.setdefault(scope, []).append((tool, tenant_id, pin))

    recorded = 0
    for scope, pins in sorted(matching.items()):
        claimed: dict[tuple[int, str, str, str], ToolPinRecorded] = {}
        with _publishing_lock:
            held = {
                (event.tool_name, event.sha256)
                for event in store.read_stream(stream_id_for(PIN_LEDGER, scope))
                if isinstance(event, ToolPinRecorded) and event.approved_definition is not None
            }
            for tool, tenant_id, pin in pins:
                claim = (id(store), scope, tool, pin.sha256)
                if (tool, pin.sha256) not in held and claim not in _publishing and claim not in claimed:
                    claimed[claim] = _backfill(scope, tool, tenant_id, pin, served[tool].schema)
            _publishing.update(claimed)
        try:
            for event in claimed.values():
                event_bus.publish(event)
                recorded += 1
        finally:
            with _publishing_lock:
                _publishing.difference_update(claimed)
    return recorded


def _backfill(scope: str, tool: str, tenant_id: str | None, pin: ToolDigest, definition: Any) -> ToolPinRecorded:
    parts = pin.parts
    return ToolPinRecorded(
        mcp_server_id=scope,
        tool_name=tool,
        sha256=pin.sha256,
        tenant_id=tenant_id,
        upstream=pin.upstream,
        structure_sha256=parts.structure if parts else None,
        description_sha256=parts.description if parts else None,
        annotations_sha256=parts.annotations if parts else None,
        form=pin.form.value,
        approved_definition=_bounded_definition(definition),
    )


def _bounded_definition(tool: Any) -> dict[str, Any]:
    """The description and annotations of *tool*, without the one that is too long to keep.

    ``annotations.title`` and the rest of ``annotations`` are bounded apart, so the
    title has the whole bound the classifier screens it to. Never cut: a cut text
    does not hash to the pin.
    """
    description, annotations = tool.get("description") or "", tool.get("annotations") or {}
    kept: dict[str, Any] = {}
    if len(description.encode("utf-8")) <= MAX_SCREENED_TEXT_BYTES:
        kept["description"] = description
    title = annotations.get("title") or ""
    rest = jcs.canonicalize({key: value for key, value in annotations.items() if key != "title"})
    if max(len(title.encode("utf-8")), len(rest)) <= MAX_SCREENED_TEXT_BYTES:
        kept["annotations"] = annotations
    return kept
