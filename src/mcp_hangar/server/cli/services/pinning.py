"""Observe, merge and compare tool digests for `mcp-hangar pin` (#1191).

`digest_enforcement` has defaulted to `block` for releases, and a mismatch
already refuses the call. What was missing is the other half: nothing exposed a
computed digest, so writing a pin meant deriving a SHA-256 by hand from a
canonicalization the operator could not see. The feature shipped enforceable and
unreachable.

Digests here come from `digest_computation` -- the same functions the projection
registry uses to build what the gate compares against -- so a pin written from
this output matches by construction rather than by two implementations agreeing.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ....application.read_models.tool_projection import definition_fault, shown_name
from ....application.services.pin_ledger import approved_definition
from ....domain.model.mcp_server import McpServer
from ....domain.services.description_screen import DescriptionCue, screen_tool
from ....domain.services.digest_computation import compute_digest_as, compute_three_digests, compute_tool_digest
from ....domain.services.pin_change import PinChange, classify_pin_change
from ....domain.value_objects import McpServerState
from ....domain.value_objects.tool_digest import PinForm, ToolDigest
from ....infrastructure.persistence.event_serializer import EventSerializationError, EventSerializer
from ....logging_config import get_logger
from ....server.config import _read_pin, load_configuration, withdrawal_names
from ....stream_ids import stream_id_for_event
from .refusal_log import EventStoreNotReadable, _read_rows, event_store_path
from .smoke_test import DEFAULT_TIMEOUT_SECONDS, MIN_PER_SERVER_TIMEOUT_SECONDS, build_mcp_server

logger = get_logger(__name__)


@dataclass
class Observation:
    """What one server was serving when we asked."""

    mcp_server_id: str
    digests: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    #: The upstream these were read from (`McpServer.upstream_identity`), for the pins to bind to (#1802).
    upstream: str | None = None
    #: `{tool: definition}` as served, for the description screen at first pin (#1803).
    definitions: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: `{tool: error type}` for each tool served whose definition cannot be served by the gateway (#2405).
    skipped: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def pins(self) -> dict[str, dict[str, str]]:
        """`{tool: pin}` for every tool served, each in the three-digest form (ADR-033 §7)."""
        return {tool: three_digest_pin(definition) for tool, definition in self.definitions.items()}


@dataclass
class Drift:
    """A tool whose configured pin disagrees with what the server serves."""

    mcp_server_id: str
    tool: str
    expected: str | None  # pin in the config; None when the tool has no pin
    observed: str | None  # digest now; None when the tool is no longer served
    #: For a pin declared on a group: the member that serves *observed*; None when no member serves it.
    member: str | None = None
    #: Which digests of a three-digest pin differ. *expected* and *observed* are then one digest over the three.
    changed: tuple[str, ...] = ()


def three_digest_pin(definition: dict[str, Any]) -> dict[str, str]:
    """The pin of *definition* as the configuration spells it."""
    parts = compute_three_digests(definition)
    return {"structure": parts.structure, "description": parts.description, "annotations": parts.annotations}


def read_pin(tool: str, raw: Any) -> ToolDigest | None:
    """The pin *raw* declares, in either form, or None for one the gateway cannot read."""
    try:
        return _read_pin(tool, raw, None)
    except ValueError:
        return None


def is_group(spec: Any) -> bool:
    """Whether an `mcp_servers` entry is a group, tested exactly as the loader tests it."""
    return isinstance(spec, dict) and spec.get("mode", "subprocess") == "group"


def group_members(config: dict[str, Any]) -> dict[str, list[str]]:
    """Each group's member ids, in declaration order, as the loader reads them."""
    members: dict[str, list[str]] = {}
    for group_id, spec in (config.get("mcp_servers") or {}).items():
        if not is_group(spec):
            continue
        ids = [str(m["id"]) for m in spec.get("members") or [] if isinstance(m, dict) and m.get("id")]
        members[str(group_id)] = list(dict.fromkeys(ids))
    return members


def tool_definitions(mcp_server: McpServer) -> dict[str, dict[str, Any]]:
    """Every tool a started server is serving that the gateway can serve, as `{tool: definition}`.

    A tool whose definition fails `definition_fault` is left out, as the gateway
    withholds it (#2404): it is judged alone, and the server's other tools are
    still read. `skipped_tools` names it.
    """
    definitions = {schema.name: schema.to_dict() for schema in mcp_server.get_tool_schemas()}
    return {tool: definition for tool, definition in definitions.items() if definition_fault(definition) is None}


def skipped_tools(mcp_server: McpServer) -> dict[str, str]:
    """`{tool: error type}` for each tool `tool_definitions` leaves out (#2405)."""
    faults = {schema.name: definition_fault(schema.to_dict()) for schema in mcp_server.get_tool_schemas()}
    return {tool: fault for tool, fault in faults.items() if fault is not None}


def digest_tools(mcp_server: McpServer) -> dict[str, str]:
    """Digest every tool of `tool_definitions`, as `{tool: sha256}`.

    What a single-digest pin is compared with; `three_digest_pin` makes a new one.
    """
    return {tool: compute_tool_digest(definition).sha256 for tool, definition in tool_definitions(mcp_server).items()}


def describe_skipped(mcp_server_id: str, skipped: dict[str, str]) -> list[str]:
    """One line per skipped tool, naming it and the error type, never its definition (#2405)."""
    return [
        f"{mcp_server_id}.{shown_name(tool)}: its definition cannot be served ({fault})"
        for tool, fault in sorted(skipped.items())
    ]


def skipped_json(observations: list[Observation]) -> dict[str, dict[str, str]]:
    """`{server: {tool: error type}}` for `--json`, each name as `shown_name` writes it."""
    return {
        o.mcp_server_id: {shown_name(tool): fault for tool, fault in sorted(o.skipped.items())}
        for o in observations
        if o.ok and o.skipped
    }


#: `{server: {tool: cues}}`, only for tools with at least one cue.
Flagged = dict[str, dict[str, tuple[DescriptionCue, ...]]]


def screen_first_pins(config: dict[str, Any], definitions: dict[str, dict[str, dict[str, Any]]]) -> Flagged:
    """Screen the description of every tool about to be pinned for the first time (#1803).

    A pin vouches for the definition it was taken from, so a description that is
    poisoned on day one would be pinned as the baseline and never drift. A tool
    that already has a pin -- on its server, or on a group the server is a member
    of -- is not screened again: that pin was a decision, and a change from it
    is drift, which the pin itself catches.

    *definitions* is `{server: {tool: definition}}` for the servers that
    answered. A tool name another server serves or pins counts as a reference
    to another tool; one the same server serves does not.
    """
    pins = configured_pins(config)
    groups = group_members(config)
    known = {server: set(tools) | set(pins.get(server, {})) for server, tools in definitions.items()}
    for server, pinned_tools in pins.items():
        known.setdefault(server, set()).update(pinned_tools)
    flagged: Flagged = {}
    for server, tools in definitions.items():
        pinned = set(pins.get(server, {}))
        for group_id, members in groups.items():
            if server in members:
                pinned |= set(pins.get(group_id, {}))
        others: set[str] = set().union(*(names for other, names in known.items() if other != server)) - set(tools)
        for tool, definition in sorted(tools.items()):
            if tool in pinned:
                continue
            cues = screen_tool(definition, others)
            if cues:
                flagged.setdefault(server, {})[tool] = cues
    return flagged


def observed_definitions(observations: list[Observation]) -> dict[str, dict[str, dict[str, Any]]]:
    """The definitions of the observations that answered, in the shape `screen_first_pins` reads."""
    return {o.mcp_server_id: o.definitions for o in observations if o.ok}


def describe_cues(cues: tuple[DescriptionCue, ...]) -> str:
    """One line naming each cue and the text it matched, for a terminal."""
    return "; ".join(f'{cue.cue}: "{cue.evidence}"' for cue in cues)


def configured_withdrawals(config: dict[str, Any]) -> dict[str, list[str]]:
    """Each server's all-tenants `tool_projection.withdrawn`; one that is no list of names is refused (#2434)."""
    withdrawn: dict[str, list[str]] = {}
    for server_id, spec in (config.get("mcp_servers") or {}).items():
        projection = spec.get("tool_projection") if isinstance(spec, dict) else None
        if isinstance(projection, dict) and "withdrawn" in projection:
            where = f"mcp_servers.{server_id}.tool_projection.withdrawn"
            withdrawn[str(server_id)] = withdrawal_names(where, "tool", projection["withdrawn"])
    return withdrawn


def describe_withheld(server: str, tool: str) -> str:
    """What a first pin did with a flagged tool, and how the operator undoes it (#2339)."""
    return (
        f"{server}.{tool}: pinned, but not listed and refused on call. To serve it, review its description, "
        f"remove its name from mcp_servers.{server}.tool_projection.withdrawn, keep its pin, "
        "and reload or restart Hangar"
    )


def observe_digests(
    config_path: Path,
    mcp_server_ids: list[str] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[Observation]:
    """Start each configured server, read its tools, and digest them.

    Starting is the only way to ask: a tool list is what a server answers, not
    something the configuration knows. Each server is stopped again afterwards --
    this command is not a gateway.

    A group is not a server and is never started: it serves its members' tools.
    Selecting a group (by default every group is selected) observes its members
    instead -- a member declared under `mcp_servers` once, a member defined inline
    from its own entry, as the loader builds it -- so `find_drift` can hold the
    group's own pins against each of them.
    """
    config = load_configuration(str(config_path))
    every_entry: dict[str, Any] = config.get("mcp_servers", {}) or {}
    _stop_what_loading_started(every_entry)

    entries = every_entry
    if mcp_server_ids:
        unknown = [name for name in mcp_server_ids if name not in entries]
        if unknown:
            raise KeyError(", ".join(sorted(unknown)))
        entries = {name: entries[name] for name in mcp_server_ids}

    servers: dict[str, Any] = {}
    for name, spec in entries.items():
        if not is_group(spec):
            servers.setdefault(name, spec)
            continue
        for member in spec.get("members") or []:
            member_id = member.get("id") if isinstance(member, dict) else None
            if not member_id:
                continue
            declared = every_entry.get(member_id)
            # A member naming a declared server is that server; otherwise it is built from its own entry.
            servers.setdefault(str(member_id), declared if declared is not None and not is_group(declared) else member)

    per_server_timeout = max(timeout_s / len(servers), MIN_PER_SERVER_TIMEOUT_SECONDS) if servers else timeout_s
    return [_observe_one(name, spec, per_server_timeout) for name, spec in servers.items()]


def _stop_what_loading_started(entries: dict[str, Any]) -> None:
    """Stop the members a group's `auto_start` started while the file was loaded.

    The loader is the gateway's, and a gateway starts a group's members as it
    builds the group. This command starts each server it asks itself and stops
    it again; the loader's copies would otherwise keep running until it exits.
    """
    from ....server.state import GROUPS

    for group_id, spec in entries.items():
        group = GROUPS.get(group_id) if is_group(spec) else None
        if group is None:
            continue
        try:
            group.stop_all()
        except Exception:  # noqa: BLE001 -- best-effort cleanup; observing does not depend on it
            logger.warning("pin_group_members_not_stopped", group_id=group_id)


def _observe_one(mcp_server_id: str, spec: dict[str, Any], timeout_s: float) -> Observation:
    mcp_server = None
    try:
        mcp_server = build_mcp_server(mcp_server_id, spec)
        mcp_server.ensure_ready()

        deadline = time.time() + timeout_s
        while mcp_server.state != McpServerState.READY and time.time() < deadline:
            time.sleep(0.1)

        if mcp_server.state != McpServerState.READY:
            return Observation(
                mcp_server_id,
                error=f"did not reach READY within {timeout_s:.0f}s (state: {mcp_server.state.value})",
            )

        return Observation(
            mcp_server_id,
            digests=digest_tools(mcp_server),
            upstream=mcp_server.upstream_identity(),
            definitions=tool_definitions(mcp_server),
            skipped=skipped_tools(mcp_server),
        )
    except Exception as exc:  # noqa: BLE001 -- one unreachable server must not hide the others
        return Observation(mcp_server_id, error=str(exc))
    finally:
        if mcp_server is not None:
            try:
                mcp_server.stop()
            except Exception:  # noqa: BLE001 -- best-effort cleanup; the digests are already read
                pass


def configured_pins(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The all-tenants pins already written in the configuration document.

    Per-tenant pins under `tenant_overrides` are deliberately not read: this
    command writes and checks the all-tenants block, which is the one that holds
    every caller (#902). A deployment pinning per tenant is answering a different
    question than "does this file still describe what the server serves".
    """
    pins: dict[str, dict[str, Any]] = {}
    for server_id, spec in (config.get("mcp_servers") or {}).items():
        if not isinstance(spec, dict):
            continue
        projection = spec.get("tool_projection")
        if not isinstance(projection, dict):
            continue
        configured = projection.get("pins")
        if isinstance(configured, dict):
            pins[str(server_id)] = {str(tool): raw for tool, raw in configured.items()}
    return pins


#: The `Drift.tool` of a moved upstream: the pins' own binding changed, not one tool.
UPSTREAM_DRIFT = "(upstream)"


def configured_upstreams(config: dict[str, Any]) -> dict[str, str]:
    """The upstream identity each server's pins are bound to (`tool_projection.upstream`), where written (#1802)."""
    bound: dict[str, str] = {}
    for server_id, spec in (config.get("mcp_servers") or {}).items():
        projection = spec.get("tool_projection") if isinstance(spec, dict) else None
        upstream = projection.get("upstream") if isinstance(projection, dict) else None
        if isinstance(upstream, str) and upstream:
            bound[str(server_id)] = upstream
    return bound


UNREADABLE = "(not a readable pin)"  # what `Drift.expected` says of a pin the gateway cannot read


def _pin_drift(scope: str, tool: str, raw: Any, served: Any, member: str | None = None) -> list[Drift]:
    """How *raw* disagrees with the definition *served*, compared in the pin's own form; None is not served."""
    pin = read_pin(tool, raw)
    expected = pin.sha256 if pin else UNREADABLE
    if served is None:
        return [Drift(scope, tool, expected, None)]
    observed = compute_digest_as(pin.form if pin else PinForm.LEGACY, served)
    if observed == expected:
        return []
    parts = pin.parts if pin else None
    changed = tuple(name for name, sha in three_digest_pin(served).items() if getattr(parts, name, sha) != sha)
    return [Drift(scope, tool, expected, observed, member=member, changed=changed)]


def find_drift(config: dict[str, Any], observations: list[Observation]) -> list[Drift]:
    """Every disagreement between the pins in the file and the servers now.

    A tool that is served but not pinned is NOT drift: an unpinned tool is a
    deliberate state (`pins` is a subset by design), and reporting it would make
    `--check` fail for every deployment that pins some of its surface.
    """
    pins = configured_pins(config)
    groups = group_members(config)
    drift: list[Drift] = []
    for observation in observations:
        if not observation.ok or observation.mcp_server_id in groups:
            continue
        configured = pins.get(observation.mcp_server_id, {})
        bound = configured_upstreams(config).get(observation.mcp_server_id)
        if bound is not None and observation.upstream is not None and bound != observation.upstream:
            # The pins describe another upstream: none of them can be trusted for this one (#1802).
            drift.append(Drift(observation.mcp_server_id, UPSTREAM_DRIFT, bound, observation.upstream))
        for tool, expected in sorted(configured.items()):
            if tool in observation.skipped:
                continue  # served, but not comparable: reported as skipped, not as gone
            drift.extend(_pin_drift(observation.mcp_server_id, tool, expected, observation.definitions.get(tool)))
    for group_id, member_ids in groups.items():
        drift.extend(_group_drift(config, group_id, member_ids, pins.get(group_id, {}), observations))
    return drift


def _group_drift(
    config: dict[str, Any],
    group_id: str,
    member_ids: list[str],
    configured: dict[str, Any],
    observations: list[Observation],
) -> list[Drift]:
    """A group's own pins against each member that answered, as the gateway holds them.

    The gateway applies a pin declared on a group to every member (the pin
    re-check covers each member id, and the call gate compares the serving
    member's digest and upstream). So every member that serves a pinned tool
    must serve it at the pin. A member that does not serve the tool at all is
    not drift -- a call is routed to a member that has it -- but a pinned tool
    no member serves is, as for a server. A group is judged only when every
    member was asked (the group was selected, not just one of its members), and
    absence only when every member answered: one that could not be asked is
    reported unreachable already, and it may be the one serving the tool.
    """
    by_id = {o.mcp_server_id: o for o in observations}
    if not member_ids or any(m not in by_id for m in member_ids):
        return []
    if not (configured or configured_upstreams(config).get(group_id)):
        return []
    members = [by_id[m] for m in member_ids]
    answered = [o for o in members if o.ok]
    drift: list[Drift] = []
    bound = configured_upstreams(config).get(group_id)
    for member in answered:
        if bound is not None and member.upstream is not None and bound != member.upstream:
            drift.append(Drift(group_id, UPSTREAM_DRIFT, bound, member.upstream, member=member.mcp_server_id))
    for tool, expected in sorted(configured.items()):
        serving = [o for o in answered if tool in o.definitions]
        for member in serving:
            drift.extend(_pin_drift(group_id, tool, expected, member.definitions[tool], member.mcp_server_id))
        if not serving and len(answered) == len(members) and not any(tool in o.skipped for o in answered):
            drift.extend(_pin_drift(group_id, tool, expected, None))
    return drift


def approved_from_ledger(config: dict[str, Any]) -> tuple[Any, str | None]:
    """Read approved texts from the event store *config* names, read-only as `mcp-hangar why` does.

    Returns the ledger, and why it is empty when the store cannot be read here.
    A change then gets the stricter class (ADR-033 §3).
    """
    events: list[Any] = []
    unavailable: str | None = None
    try:
        rows = _read_rows(event_store_path(config), ("ToolPinRecorded",), order="ASC")
        events = [EventSerializer().deserialize(event_type, data) for event_type, data in rows]
    except (EventStoreNotReadable, EventSerializationError) as exc:
        unavailable = str(exc).partition("; pass --db")[0]  # an option of `why`, not of `pin`

    class Ledger:
        def read_stream(self, stream_id: str) -> list[Any]:
            return [event for event in events if stream_id_for_event(event) == stream_id]

    return Ledger(), unavailable


@dataclass(frozen=True)
class PinResult:
    """What `--write` or `--upgrade` did with one pin already in the file (ADR-033 §7)."""

    mcp_server_id: str
    tool: str
    #: Why a pin `--write` replaced has no class, or why `--upgrade` left one; None otherwise.
    note: str | None = None
    #: The class of the change `--write` approved, for a pin that had three digests.
    change: PinChange | None = None
    tenant: str | None = None


def find_repins(config: dict[str, Any], observations: list[Observation], ledger: Any) -> list[PinResult]:
    """Every server pin in the file that `merge_pins` replaces with a different one, or drops."""
    pins, bound = configured_pins(config), configured_upstreams(config)
    repins: list[PinResult] = []
    for observation in observations:
        server = observation.mcp_server_id
        for tool, raw in sorted(pins.get(server, {}).items()) if observation.ok else []:
            if tool in observation.skipped:
                continue  # it keeps its pin
            definition, pin = observation.definitions.get(tool), read_pin(tool, raw)
            note, change = None, None
            if definition is None:
                note = "no longer served, so its pin is removed"
            elif pin is None or pin.parts is None:
                note = f"the old pin was {'a single digest' if pin else 'not readable'}, so the change has no class"
            else:
                text = approved_definition(ledger, server, tool, pin)
                change = classify_pin_change(
                    pin.parts,
                    compute_three_digests(definition),
                    definition,
                    approved_description=text.description,
                    approved_annotations=text.annotations,
                    pinned_upstream=bound.get(server) if observation.upstream is not None else None,
                    served_upstream=observation.upstream,
                )
            if note or change:
                repins.append(PinResult(server, tool, note, change))
    return repins


def describe_change(change: PinChange) -> str:
    """The class and its reason on one line. Text the upstream wrote is quoted and escaped as JSON."""
    line = f"{change.change.value}: {change.cause.value.replace('_', ' ')}"
    if change.subject is not None:
        line += f" in {json.dumps(change.subject)}"
    if change.cue is not None:
        line += f", {change.cue} {json.dumps(change.evidence)}"
    if change.old is not None or change.new is not None:
        old, new = (json.dumps(value) if value is not None else "(absent)" for value in (change.old, change.new))
        line += f", {old} -> {new}"
    return line


def upgrade_pins(config: dict[str, Any], observations: list[Observation]) -> tuple[dict[str, Any], list[PinResult]]:
    """*config* with each single-digest pin converted that says all a three-digest one would (ADR-033 §7).

    Server, group and tenant pins alike. A group's pin must hold for every member.
    A scope is left out of the result when not every server behind it was asked.
    """
    by_id = {o.mcp_server_id: o for o in observations}
    groups, bound = group_members(config), configured_upstreams(config)
    done: list[PinResult] = []

    def converted(scope: str, block: dict[str, Any], tenant: str | None) -> dict[str, Any]:
        if not isinstance(block.get("pins"), dict):
            return block
        pins = dict(block["pins"])
        for tool, raw in block["pins"].items():
            pin = read_pin(str(tool), raw)
            if pin is not None and pin.parts is not None:
                continue
            sources = [by_id[name] for name in groups.get(scope, [scope])]
            left = _why_not_upgraded(str(tool), pin, sources, bound.get(scope))
            if left is None:
                pins[tool] = next(o.pins[str(tool)] for o in sources if str(tool) in o.definitions)
            done.append(PinResult(scope, str(tool), left, tenant=tenant))
        return {**block, "pins": pins}

    servers = dict(config.get("mcp_servers") or {})
    for scope, spec in servers.items():
        projection = spec.get("tool_projection") if isinstance(spec, dict) else None
        if not isinstance(projection, dict) or any(name not in by_id for name in groups.get(scope, [scope])):
            continue
        projection = dict(converted(scope, projection, None))
        if isinstance(tenants := projection.get("tenant_overrides"), dict):
            projection["tenant_overrides"] = {
                tenant: converted(scope, block, str(tenant)) if isinstance(block, dict) else block
                for tenant, block in tenants.items()
            }
        servers[scope] = {**spec, "tool_projection": projection}
    return {**config, "mcp_servers": servers}, done


def _why_not_upgraded(tool: str, pin: ToolDigest | None, sources: list[Observation], bound: str | None) -> str | None:
    """Why the single-digest *pin* cannot be converted without approving something new, or None when it can."""
    if pin is None:
        return "it is not a readable pin"
    if unasked := [o.mcp_server_id for o in sources if not o.ok]:
        return f"{', '.join(unasked)} could not be asked"
    if any(tool in o.skipped for o in sources):
        return "its definition cannot be served"
    serving = [o for o in sources if tool in o.definitions]
    if not serving:
        return "the tool is no longer served"
    if bound is not None and any(o.upstream is not None and o.upstream != bound for o in serving):
        return "it is served from another upstream than the pin names"
    definitions = [o.definitions[tool] for o in serving]
    if any(compute_tool_digest(definition).sha256 != pin.sha256 for definition in definitions):
        return "the served definition no longer matches it"
    if any(definition.get("outputSchema") == {} for definition in definitions):
        return "the tool serves outputSchema {}, which a single digest does not tell from none"
    if any(definition.get("annotations") for definition in definitions):
        return "the tool serves annotations, which a single digest never covered"
    return None


def merge_pins(
    config: dict[str, Any], observations: list[Observation], flagged: Flagged | None = None
) -> dict[str, Any]:
    """Return *config* with observed digests merged into each server's pins.

    Each tool in *flagged* (from `screen_first_pins`) is also added to its server's
    `tool_projection.withdrawn`, after the names already there: withheld from every
    caller until the operator removes it (#2339). The pin is what remembers that
    removal, since a tool that has one is not screened again.

    Only servers that answered are touched, and only their `tool_projection` pins,
    upstream and withdrawals: a server that failed to start keeps whatever pin it had, because
    replacing it with nothing would silently unpin a tool the operator pinned.
    For the same reason a skipped tool keeps its pin (#2405).

    Raises:
        ConfigurationError: A `withdrawn` list in *config* is not a list of names.
    """
    withdrawn = configured_withdrawals(config)
    merged = dict(config)
    servers = dict(merged.get("mcp_servers") or {})
    for observation in observations:
        if not observation.ok or observation.mcp_server_id not in servers:
            continue
        spec = dict(servers[observation.mcp_server_id])
        projection = dict(spec.get("tool_projection") or {})
        previous = projection.get("pins")
        kept = {t: pin for t, pin in previous.items() if t in observation.skipped} if isinstance(previous, dict) else {}
        projection["pins"] = {**kept, **observation.pins}
        if observation.upstream is not None:
            # Binds the pins to where they were read from: they stop holding for a
            # server of the same name that points somewhere else (#1802).
            projection["upstream"] = observation.upstream
        listed = withdrawn.get(observation.mcp_server_id, [])
        held = [tool for tool in (flagged or {}).get(observation.mcp_server_id, {}) if tool not in listed]
        if held:
            projection["withdrawn"] = [*listed, *held]
        spec["tool_projection"] = projection
        servers[observation.mcp_server_id] = spec
    merged["mcp_servers"] = servers
    return merged


def write_config_with_pins(config_path: Path, merged: dict[str, Any]) -> Path:
    """Write *merged* back over the config file, keeping the previous one.

    PyYAML round-trips values, not comments or key order, so the rewritten file
    is semantically identical and textually normalized. That is a real cost, and
    the backup beside it is the answer chosen over adding a round-tripping YAML
    dependency for one command (see #1191). `mcp-hangar pin` with no flags
    prints the same pins to stdout for anyone who would rather paste them.
    """
    backup = config_path.with_name(config_path.name + ".bak")
    # A copy, not a rewrite, so the backup keeps the config's mode: a 0600 file's
    # previous version was written 0644 under the umask (#2048).
    shutil.copy2(config_path, backup)
    config_path.write_text(
        yaml.safe_dump(merged, default_flow_style=False, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return backup
