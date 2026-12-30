"""ToolProjection read-model and ToolProjectionRegistry.

Provides a central, tenant-aware catalog of all backend tools across all
mcp_servers.  The registry is built from the discovery layer (tool schemas
already stored in the domain model) and cached; the cache is invalidated on
config reload so that status changes (active / withdrawn) propagate without a
process restart.

Thread-safe: uses RLock throughout.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property, partial
from typing import TYPE_CHECKING, Any, Literal

from ..._sdk_compat import Tool as MCPTool
from ...domain.contracts.withdrawals import IWithdrawalOverlay
from ...domain.services.digest_computation import compute_three_digests, compute_tool_digest
from ...domain.services.digest_validator import PinVerdict, judge_pin
from ...domain.value_objects.tool_digest import (
    UNREADABLE_PIN_SHA256,
    DescriptionChanges,
    DigestEnforcement,
    DigestPolicy,
    DigestUnknownPolicy,
    PinForm,
    ToolDigest,
)
from ..services.pin_ledger import ApprovedDefinition, approved_definition

if TYPE_CHECKING:
    from ...domain.model.tool_catalog import ToolSchema

logger = logging.getLogger(__name__)

#: Called with no arguments after a mutation that can change what a tenant is
#: projected (#1366). Module-level rather than per instance, so it survives a
#: registry reset. Called outside the registry lock, on the mutating thread, so a
#: listener must hand off rather than do work: the front door's publisher
#: schedules a comparison on its serving loop and returns.
_change_listeners: list[Callable[[], None]] = []


def add_change_listener(listener: Callable[[], None]) -> None:
    """Call *listener* after every projection-changing mutation. Idempotent."""
    if listener not in _change_listeners:
        _change_listeners.append(listener)


def remove_change_listener(listener: Callable[[], None]) -> None:
    """Stop calling *listener*. A listener that was never added is ignored."""
    if listener in _change_listeners:
        _change_listeners.remove(listener)


#: The upstream a server fronts now, and the event store the pin ledger is in: what a
#: pin is judged against besides the served definition. Wired by bootstrap, module-level
#: as the listeners are. Unwired, a pin bound to an upstream matches nothing.
_upstream_of: Callable[[str], str | None] | None = None
_ledger_store: Callable[[], Any] | None = None


def set_pin_sources(upstream_of: Callable[[str], str | None], ledger_store: Callable[[], Any]) -> None:
    """Say where a pin's upstream and its approved text are read from."""
    global _upstream_of, _ledger_store
    _upstream_of, _ledger_store = upstream_of, ledger_store


def projection_changed() -> None:
    """Tell every listener; one that raises is logged and does not stop the rest."""
    for listener in tuple(_change_listeners):
        try:
            listener()
        except Exception:  # noqa: BLE001 -- fault-barrier: a listener must not fail the mutation that fired it
            logger.warning("tool_projection_change_listener_failed", exc_info=True)


#: Removed servers whose last entries are kept for `restore_server` (#2088). The
#: oldest go first past it, so discovery with per-pod names cannot grow the
#: store without bound; one evicted is simply not restored, and its start
#: projects it as any new server.
MAX_REMOVED_SERVERS = 1024

#: Why a listing withholds a tool whose definition drifted from a blocking pin (#1776).
WITHHELD_DIGEST_DRIFT = "digest_drift"

#: Why an operator listing withholds a tool a call of it is refused as withdrawn
#: for every caller: a config or runtime withdrawal for all tenants, or a tool
#: the server's pins do not admit under ``new_tools: withhold`` (#2033).
WITHHELD_WITHDRAWN = "withdrawn"

#: Why a listing withholds a tool whose upstream definition cannot be served (#2398, #2399).
WITHHELD_INVALID_DEFINITION = "invalid_definition"

#: The fields of an upstream tool definition a legacy ``block`` pin vouches for:
#: exactly the ones `compute_tool_digest` hashes (SEP-1766). An allow-list, so a field the
#: spec adds later is withheld from a pinned tool until a pin covers it.
PINNED_TOOL_FIELDS = ("name", "description", "inputSchema", "outputSchema")


def pinned_definition(tool: Mapping[str, Any], *, annotations: bool = False) -> dict[str, Any]:
    """*tool* cut down to what its pin vouches for: :data:`PINNED_TOOL_FIELDS`.

    With *annotations*, its ``annotations`` too, which a three-digest pin covers
    (ADR-033 §2).

    A legacy pin digests four fields, so an upstream can change ``title``,
    ``annotations``, ``execution``, ``icons`` or ``_meta`` under a matching
    digest: put instructions in ``title``, or flip ``readOnlyHint`` on to skip a
    client's confirmation. Served without them, a client falls back to the
    spec's defaults, which are the cautious ones. The MCP schema (2025-11-25,
    ``Tool`` and ``ToolAnnotations``,
    https://modelcontextprotocol.io/specification/2025-11-25/schema#toolannotations)
    takes the display name from ``title``, then ``annotations.title``, then
    ``name``, and gives absent hints as ``readOnlyHint: false``,
    ``destructiveHint: true``, ``idempotentHint: false`` and ``openWorldHint:
    true``.

    Applied to the upstream's definition before Hangar adds its own fields
    (the flat name on the front door, ``digest`` and ``pinned_digest`` on
    ``hangar_tools`` and REST), which therefore stay.
    """
    fields = (*PINNED_TOOL_FIELDS, "annotations") if annotations else PINNED_TOOL_FIELDS
    return {key: tool[key] for key in fields if key in tool}


def definition_fault(tool: Mapping[str, Any]) -> str | None:
    """Why *tool* cannot be served, as the error type that said so, or None when it can (#2398, #2399).

    A definition is served when it encodes as UTF-8 JSON, validates as an MCP
    ``Tool`` and has the digests of either pin form. A lone surrogate in any field has no UTF-8
    encoding, so no response can carry it and no digest covers it; a
    description that is not a string is not a ``Tool``. The whole definition is
    checked, not only the fields a pin serves (ADR-033: such a tool fails
    closed alone, in every enforcement mode, pinned or not).
    """
    try:
        json.dumps(tool, ensure_ascii=False).encode("utf-8")
        MCPTool.model_validate(dict(tool))
        compute_tool_digest(dict(tool))
        compute_three_digests(dict(tool))
    except (ValueError, TypeError) as exc:  # pydantic's ValidationError is a ValueError
        return type(exc).__name__
    return None


def shown_name(name: object) -> str:
    """*name* as a listing or a log may carry it: a lone surrogate as its ``\\ud800`` escape (#2398)."""
    return str(name).encode("utf-8", "backslashreplace").decode("utf-8")


class _AllTenants:
    """Sentinel type: a withdrawal entry that applies to ALL tenants."""


# Sentinel value: marks a withdrawal that applies to ALL tenants.
# An overlay entry is therefore `set[str] | _AllTenants`; narrow with
# `isinstance(entry, set)` to operate on the per-tenant set.
_ALL_TENANTS = _AllTenants()


# ---------------------------------------------------------------------------
# Read-model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolProjection:
    """Immutable read-model for a single backend tool.

    Attributes:
        mcp_server: Owning mcp_server identifier.
        tool: Tool name as reported by the backend.
        schema: Full JSON-Schema dict (name, description, inputSchema, …).
        digest: SEP-1766 SHA-256 fingerprint of the canonical schema.
        status: Base status – "active" (default) or "withdrawn".
        tenant_overrides: Per-tenant status overrides keyed by tenant_id.
    """

    mcp_server: str
    tool: str
    schema: dict
    digest: ToolDigest
    status: Literal["active", "withdrawn"] = "active"
    tenant_overrides: Mapping[str, str] = field(default_factory=dict)

    @cached_property
    def three_digest(self) -> str:
        """What a three-digest pin's ``sha256`` is compared with (`DigestParts.sha256`).

        A tool not discovered yet has no definition, and answers the placeholder
        of ``digest``, which no pin matches.
        """
        return compute_three_digests(self.schema).sha256 if self.schema else self.digest.sha256

    def digest_as(self, form: PinForm) -> str:
        """The digest of this definition that a pin of *form* is compared with."""
        return self.three_digest if form is PinForm.THREE_DIGEST else self.digest.sha256

    def effective_status(self, tenant_id: str | None = None) -> str:
        """Return the status that applies for *tenant_id*.

        If *tenant_id* is ``None`` or has no override, the base ``status``
        is returned.
        """
        if tenant_id is not None and tenant_id in self.tenant_overrides:
            return self.tenant_overrides[tenant_id]
        return self.status

    def is_withdrawn_for(self, tenant_id: str | None = None) -> bool:
        """Return ``True`` when this tool is withdrawn for *tenant_id*."""
        return self.effective_status(tenant_id) == "withdrawn"


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class ToolProjectionRegistry(IWithdrawalOverlay):
    """Central, cached, tenant-aware catalog of all backend tools.

    Built from the domain repository (tool schemas already discovered);
    cached for the lifetime of a config epoch; invalidated on config reload
    via :meth:`invalidate`.

    Thread-safe: uses RLock.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # Primary store: (mcp_server, tool) -> ToolProjection
        self._projections: dict[tuple[str, str], ToolProjection] = {}
        # Tracks whether the registry has been populated at least once
        self._built: bool = False
        # Every server whose catalogue has been projected at least once in this
        # process, an empty catalogue included (#1446). Never shrinks: a stop
        # does not remove a projection, so an idle server still counts.
        self._projected: set[str] = set()
        # The entries of each server that left the fleet, as they were (#2088):
        # not listed, and put back by `restore_server` when a server is
        # registered again under that name. A build for the server discards them.
        self._removed: dict[str, dict[tuple[str, str], ToolProjection]] = {}
        # Tools discovered with a definition that cannot be served, and the error
        # type that said so (#2398, #2399): projected nowhere, refused on a call.
        # Replaced per server with its projections.
        self._invalid: dict[tuple[str, str], str] = {}
        # Config-withdrawal overlay: (mcp_server, kind, name) -> set of tenant_ids
        # or _ALL_TENANTS sentinel. Populated at config-load time; re-applied on
        # every reload. _ALL_TENANTS means withdrawn for every tenant.
        #
        # `kind` is "tool", "prompt" or "resource" (#1028): a prompt and a
        # resource are withdrawable exactly the way a tool is, and the overlay
        # they share is the same one the reload/runtime split is already correct
        # for. Only tools carry a discovered projection (schema + digest) --
        # prompts and resources are relayed live -- so `_projections` below stays
        # tool-keyed and the kinds meet again at `is_withdrawn`.
        self._config_withdrawals: dict[tuple[str, str, str], set[str] | _AllTenants] = {}
        # Runtime-withdrawal overlay: survives config reloads (clear_config_withdrawals does NOT touch this).
        # Same shape as _config_withdrawals.
        self._runtime_withdrawals: dict[tuple[str, str, str], set[str] | _AllTenants] = {}
        # Config-pin overlay: (mcp_server, tool) -> {tenant_id -> pinned ToolDigest}.
        # Populated at config-load time; re-applied on every reload (#233).
        self._config_pins: dict[tuple[str, str], dict[str, ToolDigest]] = {}
        # All-tenants config-pin overlay: (mcp_server, tool) -> pinned ToolDigest.
        # The counterpart of the `_ALL_TENANTS` withdrawal sentinel, and the only
        # pin an unauthenticated caller can be held to: `resolve_pin` keys the
        # per-tenant map by a tenant id, so with auth off -- where the caller is
        # anonymous and `tenant_id` is always None -- every per-tenant pin missed
        # and the digest capability enforced nothing at all (#902).
        self._config_pins_all_tenants: dict[tuple[str, str], ToolDigest] = {}
        # Per-mcp_server digest-enforcement mode for pin mismatches; an unset
        # server defaults to the strictest (block). Scoped per server so one
        # server's `audit` cannot downgrade another server's pins (#278).
        self._digest_enforcement: dict[str, DigestEnforcement] = {}
        # Scopes that serve a plain description change under `block`
        # (`description_changes: record`), each with the tenants that refuse it (ADR-033 §4).
        self._record_changes: dict[str, frozenset[str]] = {}
        # What each pin approved, once the ledger proved both halves. Never stale: a digest says it.
        self._approved: dict[tuple[str, ToolDigest], ApprovedDefinition] = {}
        # Servers whose tools that appear after their pins were taken are withheld
        # (`tool_projection.new_tools: withhold`, #1801). Absent: served unpinned.
        self._withhold_new_tools: set[str] = set()
        # The tools each scope projects under their own names on a front door
        # (`tool_projection.flat`, #1372). A scope absent here declared none and
        # projects nothing: flattening is opt-in per tool.
        self._flat: dict[str, frozenset[str]] = {}

    # ------------------------------------------------------------------
    # Population (called by bootstrap / config-reload)
    # ------------------------------------------------------------------

    def build_from_tools(
        self,
        mcp_server: str,
        tools: list[ToolSchema],
        *,
        status_overrides: Mapping[str, Literal["active", "withdrawn"]] | None = None,
        tenant_overrides: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        """Populate projections for *mcp_server* from its discovered tools.

        Existing projections for *mcp_server* are replaced atomically. A tool
        whose definition cannot be served (:func:`definition_fault`) is not
        projected and is recorded for :meth:`invalid_definition`; every other
        tool is projected as discovered, so one such tool does not keep the
        server's catalogue at its last good refresh (#2398).

        Args:
            mcp_server: Owning mcp_server identifier.
            tools: Discovered :class:`~domain.model.tool_catalog.ToolSchema` list.
            status_overrides: Optional per-tool base-status overrides,
                keyed by tool name.  Values must be "active" or "withdrawn".
            tenant_overrides: Optional per-tool tenant overrides, keyed by
                tool name then by tenant_id.
        """
        status_overrides = status_overrides or {}
        tenant_overrides = tenant_overrides or {}

        new_projections: dict[tuple[str, str], ToolProjection] = {}
        invalid: dict[tuple[str, str], str] = {}
        for tool_schema in tools:
            tool_dict = tool_schema.to_dict()
            fault = definition_fault(tool_dict)
            if fault is not None:
                invalid[(mcp_server, tool_schema.name)] = fault
                continue
            digest = compute_tool_digest(tool_dict)
            base_status: Literal["active", "withdrawn"] = status_overrides.get(tool_schema.name, "active")
            per_tenant = dict(tenant_overrides.get(tool_schema.name, {}))
            projection = ToolProjection(
                mcp_server=mcp_server,
                tool=tool_schema.name,
                schema=tool_dict,
                digest=digest,
                status=base_status,
                tenant_overrides=per_tenant,
            )
            new_projections[(mcp_server, tool_schema.name)] = projection

        with self._lock:
            # Remove stale entries for this server, add new ones
            stale_keys = [k for k in self._projections if k[0] == mcp_server]
            for k in stale_keys:
                del self._projections[k]
            self._projections.update(new_projections)
            known = {key: self._invalid.pop(key) for key in [k for k in self._invalid if k[0] == mcp_server]}
            self._invalid.update(invalid)
            self._removed.pop(mcp_server, None)
            self._built = True
            self._projected.add(mcp_server)
            logger.debug(
                "tool_projection_registry_built",
                extra={
                    "mcp_server": mcp_server,
                    "tool_count": len(new_projections),
                },
            )
        for (server, tool), fault in invalid.items():
            if known.get((server, tool)) != fault:
                # Once per change, never the definition: it is the text that could not be served.
                logger.warning(
                    "tool_definition_withheld mcp_server_id=%s tool=%s error_type=%s",
                    server,
                    shown_name(tool),
                    fault,
                    extra={"mcp_server_id": server, "tool": shown_name(tool), "error_type": fault},
                )
        projection_changed()

    def invalid_definition(self, mcp_server: str, tool: str) -> str | None:
        """The error type that kept *tool* of *mcp_server* out of the projection, or None (#2398, #2399)."""
        with self._lock:
            return self._invalid.get((mcp_server, tool))

    def servers_naming(self, tool: str) -> list[str]:
        """Every id this gateway holds *tool* under: discovered, served with a broken definition, or withdrawn (#2517).

        Names an upstream listed or an operator wrote, never one a caller made
        up. It does not ask `withdrawal_status`, which calls any name withdrawn on
        a server that withholds what its pins do not admit (#2033). The work is
        the same whether *tool* is held or not.
        """
        with self._lock:
            keys = [*self._projections, *self._invalid]
            for overlay in (self._config_withdrawals, self._runtime_withdrawals):
                keys += [(server, name) for server, kind, name in overlay if kind == "tool"]
        return list(dict.fromkeys(server for server, name in keys if name == tool))

    def forget_server(self, mcp_server: str) -> bool:
        """Drop *mcp_server*'s projections, because it left the fleet (#2088).

        Only the projections go. Withdrawals, pins, digest enforcement and the
        new-tools policy are keyed by name and stay, so a server added back under
        the same name is withdrawn and pinned as before: clearing them would let
        it back in ungoverned. ``was_projected`` stays true too, as for a stopped
        server, so a required catalogue's readiness is what it was.

        The entries are kept aside for :meth:`restore_server`.

        Returns:
            Whether anything was dropped. Listeners are told only then.
        """
        with self._lock:
            # A verdict is not kept aside: a copy added back is judged on its own start.
            for key in [k for k in self._invalid if k[0] == mcp_server]:
                del self._invalid[key]
            stale_keys = [k for k in self._projections if k[0] == mcp_server]
            if stale_keys:
                self._removed.pop(mcp_server, None)  # re-inserted as the newest
                self._removed[mcp_server] = {k: self._projections.pop(k) for k in stale_keys}
                while len(self._removed) > MAX_REMOVED_SERVERS:
                    del self._removed[next(iter(self._removed))]
        if not stale_keys:
            return False
        logger.debug(
            "tool_projection_server_forgotten", extra={"mcp_server": mcp_server, "tool_count": len(stale_keys)}
        )
        projection_changed()
        return True

    def restore_server(self, mcp_server: str) -> bool:
        """Put back what :meth:`forget_server` dropped for *mcp_server*, unless it has entries again.

        For a server registered again under that name and not started here: the
        entries list it, under the overlays its name still has, and route the
        first call to the new copy, which starts it. Its start replaces them.

        Returns:
            Whether anything was put back. Listeners are told only then.
        """
        with self._lock:
            removed = self._removed.pop(mcp_server, None)
            if not removed or any(k[0] == mcp_server for k in self._projections):
                return False
            self._projections.update(removed)
        logger.debug("tool_projection_server_restored", extra={"mcp_server": mcp_server, "tool_count": len(removed)})
        projection_changed()
        return True

    # ------------------------------------------------------------------
    # Config-withdrawal overlay (populated at config-load time)
    # ------------------------------------------------------------------

    def set_config_withdrawal(
        self,
        mcp_server: str,
        tool: str,
        tenant_id: str | None = None,
        *,
        kind: str = "tool",
    ) -> None:
        """Mark a tool, prompt or resource as withdrawn via config.

        Args:
            mcp_server: Owning mcp_server identifier.
            tool: Tool name, prompt name, or upstream resource URI.
            tenant_id: If ``None``, it is withdrawn for ALL tenants.
                Otherwise only for the given tenant.
            kind: What *tool* names -- "tool" (default), "prompt" or "resource".
        """
        key = (mcp_server, kind, tool)
        with self._lock:
            current = self._config_withdrawals.get(key)
            if tenant_id is None:
                # ALL-tenants sentinel — overrides any per-tenant set.
                self._config_withdrawals[key] = _ALL_TENANTS
            elif isinstance(current, set):
                current.add(tenant_id)
            elif current is None:
                self._config_withdrawals[key] = {tenant_id}
            # else: current is _ALL_TENANTS — already the broader rule, keep it.
        logger.debug(
            "config_withdrawal_set",
            extra={"mcp_server": mcp_server, "tool": tool, "tenant_id": tenant_id},
        )

    def clear_config_withdrawals(self) -> None:
        """Remove all config-declared withdrawals.

        Called before re-applying config on reload so that removing a
        withdrawal from the config file actually restores the tool.

        IMPORTANT: Does NOT touch ``_runtime_withdrawals`` — runtime
        withdrawals are intentionally reload-safe (issue #235).
        """
        with self._lock:
            self._config_withdrawals.clear()
        logger.debug("config_withdrawals_cleared")
        projection_changed()

    def _is_unadmitted(self, mcp_server: str, tool: str, tenant_id: str | None) -> bool:
        """A tool that appeared after the server's pins were taken, on a server that withholds those (#1801).

        The baseline is the server's own pins: a server with none has no baseline
        and withholds nothing, and a tool pinned for this caller (for its tenant
        or for all tenants) is admitted. Called with the lock held.
        """
        if mcp_server not in self._withhold_new_tools:
            return False
        has_baseline = any(scope == mcp_server for scope, _tool in self._config_pins) or any(
            scope == mcp_server for scope, _tool in self._config_pins_all_tenants
        )
        if not has_baseline:
            return False
        key = (mcp_server, tool)
        everyone = self._config_pins_all_tenants.get(key)
        if everyone is not None and everyone.sha256 != UNREADABLE_PIN_SHA256:
            return False
        if tenant_id is None:
            return True
        theirs = self._config_pins.get(key, {}).get(tenant_id)
        # A pin the loader could not read admits nothing (#2036).
        return theirs is None or theirs.sha256 == UNREADABLE_PIN_SHA256

    def is_unadmitted(self, mcp_server: str, tool: str, tenant_id: str | None = None) -> bool:
        """Is *tool* withheld on *mcp_server* because it is not among the pins (#1801)?"""
        with self._lock:
            return self._is_unadmitted(mcp_server, tool, tenant_id)

    def _is_config_withdrawn_for(self, mcp_server: str, tool: str, tenant_id: str | None, kind: str = "tool") -> bool:
        """Return True if (mcp_server, kind, tool) is config-withdrawn for tenant_id."""
        if kind == "tool" and self._is_unadmitted(mcp_server, tool, tenant_id):
            return True
        entry = self._config_withdrawals.get((mcp_server, kind, tool))
        if entry is None:
            return False
        if entry is _ALL_TENANTS:
            return True
        # entry is a set[str]
        return tenant_id is not None and tenant_id in entry  # type: ignore[operator]

    # ------------------------------------------------------------------
    # Config-pin overlay (populated at config-load time)
    # ------------------------------------------------------------------

    def set_config_pin(
        self,
        mcp_server: str,
        tool: str,
        tenant_id: str | None,
        digest: ToolDigest,
    ) -> None:
        """Pin a tool to a specific digest via config.

        Args:
            mcp_server: Owning mcp_server identifier.
            tool: Tool name.
            tenant_id: Tenant the pin applies to. ``None`` pins the tool for
                ALL tenants, including callers that carry no tenant identity --
                the same meaning ``None`` has in :meth:`set_config_withdrawal`.
            digest: The :class:`~domain.value_objects.tool_digest.ToolDigest`
                the tool is expected to match.
        """
        with self._lock:
            if tenant_id is None:
                self._config_pins_all_tenants[(mcp_server, tool)] = digest
            else:
                self._config_pins.setdefault((mcp_server, tool), {})[tenant_id] = digest
        logger.debug(
            "config_pin_set",
            extra={"mcp_server": mcp_server, "tool": tool, "tenant_id": tenant_id},
        )

    def set_digest_enforcement(self, mcp_server: str, mode: DigestEnforcement) -> None:
        """Set the digest-enforcement mode applied to *mcp_server*'s pin mismatches."""
        with self._lock:
            self._digest_enforcement[mcp_server] = mode
        logger.debug("digest_enforcement_set", extra={"mcp_server": mcp_server, "mode": mode.value})

    def record_description_changes(self, scope: str, refused_for: Iterable[str] = ()) -> None:
        """Serve a plain description change under *scope*'s ``block`` pins, except for the tenants *refused_for*."""
        with self._lock:
            self._record_changes[scope] = frozenset(refused_for)

    def pin_policy(self, scope: str, pin: ToolDigest, tenant_id: str | None) -> DigestPolicy:
        """What *scope* does with a tool that differs from *pin*, for *tenant_id*."""
        with self._lock:
            refused_for = self._record_changes.get(scope)
            records = refused_for is not None and tenant_id not in refused_for
            return DigestPolicy(
                enforcement=self._digest_enforcement.get(scope, DigestEnforcement.BLOCK),
                unknown=DigestUnknownPolicy.BLOCK,
                allowlist=frozenset({pin}),
                description_changes=DescriptionChanges.RECORD if records else DescriptionChanges.REFUSE,
            )

    def approved(self, scope: str, pin: ToolDigest) -> ApprovedDefinition:
        """What *pin* of *scope* approved, from the ledger. Empty when it cannot be read: the class is then stricter."""
        held = self._approved.get((scope, pin))
        if held is None:
            try:
                held = approved_definition(_ledger_store and _ledger_store(), scope, pin.tool_name, pin)
            except Exception:  # noqa: BLE001 -- fault-barrier: an unreadable ledger must not fail a call or a listing
                logger.warning("approved_definition_not_read", exc_info=True)
                return ApprovedDefinition()
            if held.description is not None and held.annotations is not None:
                self._approved[(scope, pin)] = held
        return held

    def judge(
        self, served: ToolProjection, scope: str, pin: ToolDigest, tenant_id: str | None, *, classify: bool = True
    ) -> PinVerdict | None:
        """What *pin* of *scope* says of *served* for *tenant_id*, or None when it matches (ADR-033 §3).

        Call without the lock: it can read the ledger. Without *classify* it reads it only where
        the refusal depends on it, and the class can be a stricter one that is refused alike.
        """
        policy = self.pin_policy(scope, pin, tenant_id)
        read = classify or policy.description_changes is DescriptionChanges.RECORD
        return judge_pin(
            policy,
            pin,
            served.digest_as(pin.form),
            served.schema,
            upstream=_upstream_of(served.mcp_server) if pin.upstream is not None and _upstream_of else None,
            approved=partial(self.approved, scope, pin) if read else None,
        )

    def resolve_pin(self, mcp_server: str, tool: str, tenant_id: str | None) -> ToolDigest | None:
        """Return the pinned digest for *(mcp_server, tool)* and *tenant_id*.

        Resolution is narrowest-first, the same order the tool-access policies
        use: a pin declared for this tenant wins over one declared for all
        tenants. An all-tenants pin applies to a caller with no tenant identity
        -- that is the whole point of it, and it is why this no longer returns
        ``None`` on sight of a ``None`` tenant (#902). A caller with no identity
        still matches no per-tenant pin, which is correct: those pins name a
        tenant this caller has not been shown to be.

        Returns ``None`` only when no pin covers the tool for this caller.
        """
        key = (mcp_server, tool)
        with self._lock:
            if tenant_id is not None:
                tenant_pin = self._config_pins.get(key, {}).get(tenant_id)
                if tenant_pin is not None:
                    return tenant_pin
            return self._config_pins_all_tenants.get(key)

    def config_pins(self) -> list[tuple[str, str, str | None, ToolDigest]]:
        """Every pin as ``(scope id, tool, tenant id or None for all tenants, digest)`` (#1693)."""
        with self._lock:
            found: list[tuple[str, str, str | None, ToolDigest]] = [
                (scope, tool, None, digest) for (scope, tool), digest in self._config_pins_all_tenants.items()
            ]
            for (scope, tool), by_tenant in self._config_pins.items():
                found.extend((scope, tool, tenant_id, digest) for tenant_id, digest in by_tenant.items())
        return found

    def set_new_tools_policy(self, mcp_server: str, policy: str) -> None:
        """Set what happens to a tool that appears after *mcp_server*'s pins: ``withhold`` or ``allow`` (#1801)."""
        if policy not in ("withhold", "allow"):
            raise ValueError(f"new_tools must be 'withhold' or 'allow', got {policy!r}")
        with self._lock:
            if policy == "withhold":
                self._withhold_new_tools.add(mcp_server)
            else:
                self._withhold_new_tools.discard(mcp_server)
        projection_changed()

    def set_flat(self, scope: str, names: frozenset[str]) -> None:
        """Declare the tools *scope* projects under their own names on a front door (#1372)."""
        with self._lock:
            self._flat[scope] = frozenset(names)
        projection_changed()

    def flat_names(self, scope: str) -> frozenset[str] | None:
        """The tools *scope* declared in ``tool_projection.flat``, or None when it declared none."""
        with self._lock:
            return self._flat.get(scope)

    def new_tools_policy(self, mcp_server: str) -> str:
        """``withhold`` or ``allow`` for *mcp_server*."""
        with self._lock:
            return "withhold" if mcp_server in self._withhold_new_tools else "allow"

    def digest_enforcement(self, mcp_server: str) -> DigestEnforcement:
        """Return the digest-enforcement mode for *mcp_server* (block if unset)."""
        with self._lock:
            return self._digest_enforcement.get(mcp_server, DigestEnforcement.BLOCK)

    def clear_config_pins(self) -> None:
        """Remove all config-declared pins and reset enforcement to block.

        Called before re-applying config on reload so that removing a pin (or
        the ``digest_enforcement`` setting) from the config file actually
        reverts to the strict default (#233).
        """
        with self._lock:
            self._config_pins.clear()
            self._config_pins_all_tenants.clear()
            self._digest_enforcement.clear()
            self._record_changes.clear()
            self._withhold_new_tools.clear()
            self._flat.clear()
        logger.debug("config_pins_cleared")
        projection_changed()

    def adopt_config_overlays(self, staged: ToolProjectionRegistry, *, replace: bool) -> None:
        """Take the withdrawals, pins and enforcement modes a configuration registered on *staged*.

        The configuration registers them on a fresh registry, and they are taken
        from it here under this registry's lock. A concurrent resolve sees the
        previous overlays or the new ones, never the empty ones a reload used to
        leave between clearing and re-registering (#1424).

        With *replace*, which is what a reload asks for, the config overlays
        become exactly *staged*'s, so deleting a withdrawal or a pin from the
        file restores the tool and the strict default (#233). Without it they
        are added to what is there, which is what a first load does. Runtime
        withdrawals are never touched either way (#235).

        The caller calls `projection_changed` once the servers are swapped too: a
        pin is judged against the upstream its server has, and the new file's pins
        beside the old file's servers would report a change nobody made.
        """
        with staged._lock:
            withdrawals = {
                key: set(entry) if isinstance(entry, set) else entry
                for key, entry in staged._config_withdrawals.items()
            }
            pins = {key: dict(by_tenant) for key, by_tenant in staged._config_pins.items()}
            pins_all_tenants = dict(staged._config_pins_all_tenants)
            enforcement = dict(staged._digest_enforcement)
            record_changes = dict(staged._record_changes)
            withhold = set(staged._withhold_new_tools)
            flat = dict(staged._flat)
        with self._lock:
            if replace:
                self._withhold_new_tools = withhold
                self._flat = flat
                self._config_withdrawals = withdrawals
                self._config_pins = pins
                self._config_pins_all_tenants = pins_all_tenants
                self._digest_enforcement = enforcement
                self._record_changes = record_changes
            else:
                # Added through the setters, so a merge means what registering
                # the same entries one by one has always meant.
                for (mcp_server, kind, name), entry in withdrawals.items():
                    for tenant_id in sorted(entry) if isinstance(entry, set) else [None]:
                        self.set_config_withdrawal(mcp_server, name, tenant_id, kind=kind)
                for (mcp_server, tool), by_tenant in pins.items():
                    for tenant_id, digest in by_tenant.items():
                        self.set_config_pin(mcp_server, tool, tenant_id, digest)
                for (mcp_server, tool), digest in pins_all_tenants.items():
                    self.set_config_pin(mcp_server, tool, None, digest)
                self._digest_enforcement.update(enforcement)
                self._record_changes.update(record_changes)
                self._withhold_new_tools |= withhold
                self._flat.update(flat)

    # ------------------------------------------------------------------
    # Runtime-withdrawal overlay (survives config reloads)
    # ------------------------------------------------------------------

    def withdraw(
        self,
        mcp_server: str,
        tool: str,
        tenant_id: str | None = None,
        *,
        kind: str = "tool",
    ) -> None:
        """Mark a tool, prompt or resource as withdrawn at runtime (survives config reload).

        Args:
            mcp_server: Owning mcp_server identifier.
            tool: Tool name, prompt name, or upstream resource URI.
            tenant_id: If ``None``, it is withdrawn for ALL tenants.
                Otherwise only for the given tenant.
            kind: What *tool* names -- "tool" (default), "prompt" or "resource".
        """
        key = (mcp_server, kind, tool)
        with self._lock:
            current = self._runtime_withdrawals.get(key)
            if tenant_id is None:
                self._runtime_withdrawals[key] = _ALL_TENANTS
            elif isinstance(current, set):
                current.add(tenant_id)
            elif current is None:
                self._runtime_withdrawals[key] = {tenant_id}
            # else: current is _ALL_TENANTS — already covers all tenants, keep it.
        logger.debug(
            "runtime_withdrawal_set",
            extra={"mcp_server": mcp_server, "tool": tool, "tenant_id": tenant_id},
        )
        projection_changed()

    def restore(
        self,
        mcp_server: str,
        tool: str,
        tenant_id: str | None = None,
        *,
        kind: str = "tool",
    ) -> None:
        """Remove a runtime withdrawal for a tool, prompt or resource.

        Affects ONLY the runtime overlay; a config-declared withdrawal
        independently persists (effective = config OR runtime).

        Args:
            mcp_server: Owning mcp_server identifier.
            tool: Tool name, prompt name, or upstream resource URI.
            tenant_id: If ``None``, removes the runtime withdrawal for ALL
                tenants (clears the entire key). Otherwise removes the given
                tenant from the per-tenant set.
            kind: What *tool* names -- "tool" (default), "prompt" or "resource".
        """
        key = (mcp_server, kind, tool)
        with self._lock:
            current = self._runtime_withdrawals.get(key)
            if current is None:
                return  # Nothing to restore.
            if tenant_id is None:
                # Remove the entire entry → no runtime withdrawal remains.
                del self._runtime_withdrawals[key]
            elif isinstance(current, set):
                current.discard(tenant_id)
                if not current:
                    del self._runtime_withdrawals[key]
            # else: current is _ALL_TENANTS — can't partially remove from an
            # ALL-tenants entry; do nothing to avoid re-enabling other tenants.
        logger.debug(
            "runtime_withdrawal_restored",
            extra={"mcp_server": mcp_server, "tool": tool, "tenant_id": tenant_id},
        )
        projection_changed()

    def is_withdrawn_for_all_tenants(self, mcp_server: str, name: str, *, kind: str = "tool") -> bool:
        """Is there a runtime withdrawal of *name* that covers every tenant?

        The one entry a per-tenant :meth:`restore` leaves in place. Config
        withdrawals are not consulted, because restore never touches them either.
        """
        with self._lock:
            return self._runtime_withdrawals.get((mcp_server, kind, name)) is _ALL_TENANTS

    def _is_runtime_withdrawn_for(self, mcp_server: str, tool: str, tenant_id: str | None, kind: str = "tool") -> bool:
        """Return True if (mcp_server, kind, tool) is runtime-withdrawn for tenant_id."""
        entry = self._runtime_withdrawals.get((mcp_server, kind, tool))
        if entry is None:
            return False
        if entry is _ALL_TENANTS:
            return True
        return tenant_id is not None and tenant_id in entry  # type: ignore[operator]

    def _is_withdrawn_for(self, mcp_server: str, tool: str, tenant_id: str | None, kind: str = "tool") -> bool:
        """Return True if config OR runtime withdraws (mcp_server, kind, tool) for tenant_id."""
        return self._is_config_withdrawn_for(mcp_server, tool, tenant_id, kind) or self._is_runtime_withdrawn_for(
            mcp_server, tool, tenant_id, kind
        )

    def withdrawal_status(
        self, mcp_server: str, name: str, tenant_id: str | None, *, kind: str = "tool"
    ) -> bool | None:
        """The overlay as the access decision reads it (:class:`IWithdrawalOverlay`, #1784).

        A tool answers as :meth:`resolve` does, so the decision and the
        executor's withdrawal gate read one status: ``None`` for a tool the
        catalogue does not know, which blocks nothing. A prompt or a resource
        answers as :meth:`is_withdrawn` does.

        The exception is a tool the server's pins do not admit (#2033): it is
        withdrawn whether or not the catalogue holds it yet. Before the cold
        start that builds the catalogue, and for an upstream that answers a
        call of a tool it leaves out of ``tools/list``, ``resolve`` knows no
        such tool, and the first call of it ran.
        """
        if kind != "tool":
            return self.is_withdrawn(mcp_server, name, kind=kind, tenant_id=tenant_id)
        with self._lock:
            projection = self.resolve(mcp_server, name, tenant_id)
            if projection is None:
                return True if self._is_unadmitted(mcp_server, name, tenant_id) else None
            return projection.is_withdrawn_for(tenant_id)

    def is_withdrawn(
        self,
        mcp_server: str,
        name: str,
        *,
        kind: str = "tool",
        tenant_id: str | None = None,
    ) -> bool:
        """Is *name* withdrawn for *tenant_id* by config or at runtime?

        The public form of the overlay, for the surfaces that have no projection
        to read a status off: a prompt and a resource are relayed live, so
        :meth:`resolve` -- which returns a schema and a digest -- has nothing to
        say about them. Tools keep going through :meth:`resolve`, whose answer
        also folds in the base status set at discovery time.
        """
        with self._lock:
            return self._is_withdrawn_for(mcp_server, name, tenant_id, kind)

    # ------------------------------------------------------------------
    # Query API (read-only)
    # ------------------------------------------------------------------

    def resolve(
        self,
        mcp_server: str,
        tool: str,
        tenant_id: str | None = None,
    ) -> ToolProjection | None:
        """Return the :class:`ToolProjection` for *(mcp_server, tool)*.

        Consults the config-withdrawal overlay first.  If the tool is
        config-withdrawn for *tenant_id* (or for ALL tenants), a projection
        marked ``withdrawn`` is returned even when the tool has not yet been
        discovered (no ``build_from_tools`` call).  A placeholder digest with
        all-zero hex is used for undiscovered tools — it is valid per the
        :class:`~domain.value_objects.tool_digest.ToolDigest` schema (64 hex
        chars) and carries no semantic meaning.

        Returns ``None`` only when the tool is completely unknown (not in the
        discovered store AND not config-withdrawn for this tenant).

        Args:
            mcp_server: Owning mcp_server identifier.
            tool: Tool name.
            tenant_id: Optional tenant identifier (informational — the full
                projection is returned regardless so callers can re-check for
                other tenants without a second lookup).

        Returns:
            The matching :class:`ToolProjection`, or ``None``.
        """
        with self._lock:
            discovered = self._projections.get((mcp_server, tool))
            withdrawn = self._is_withdrawn_for(mcp_server, tool, tenant_id)

            if not withdrawn:
                # Neither config nor runtime overlay applies — return discovered as-is.
                return discovered

            # At least one overlay applies: build a withdrawn projection.
            # Collect ALL tenants withdrawn by either overlay for per-tenant synthesis.
            config_entry = self._config_withdrawals.get((mcp_server, "tool", tool))
            runtime_entry = self._runtime_withdrawals.get((mcp_server, "tool", tool))

            # Is it a blanket (ALL-tenants) withdrawal from either source?
            all_tenants_withdrawn = config_entry is _ALL_TENANTS or runtime_entry is _ALL_TENANTS

            if config_entry is None and runtime_entry is None:
                # Withheld only because it is in none of the server's pins (#1801), for
                # this caller: a tool the catalogue does not know stays unknown, and a
                # known one reads withdrawn for this tenant (or for all, with no tenant).
                if discovered is None:
                    return None
                if tenant_id is None:
                    return replace(discovered, status="withdrawn")
                return replace(discovered, tenant_overrides={**discovered.tenant_overrides, tenant_id: "withdrawn"})

            if discovered is not None:
                # Discovered projection exists — augment it so is_withdrawn_for() fires.
                if all_tenants_withdrawn:
                    return ToolProjection(
                        mcp_server=discovered.mcp_server,
                        tool=discovered.tool,
                        schema=discovered.schema,
                        digest=discovered.digest,
                        status="withdrawn",
                        tenant_overrides=discovered.tenant_overrides,
                    )
                else:
                    # Merge per-tenant sets from both overlays.
                    merged_overrides = dict(discovered.tenant_overrides)
                    for entry in (config_entry, runtime_entry):
                        if isinstance(entry, set):
                            for tid in entry:
                                merged_overrides[tid] = "withdrawn"
                    return ToolProjection(
                        mcp_server=discovered.mcp_server,
                        tool=discovered.tool,
                        schema=discovered.schema,
                        digest=discovered.digest,
                        status=discovered.status,
                        tenant_overrides=merged_overrides,
                    )

            # Tool not yet discovered — synthesize a minimal withdrawn projection.
            # Placeholder digest: 64 zeros (valid hex, no semantic meaning).
            placeholder_digest = ToolDigest(tool_name=tool, sha256="0" * 64)
            if all_tenants_withdrawn:
                return ToolProjection(
                    mcp_server=mcp_server,
                    tool=tool,
                    schema={},
                    digest=placeholder_digest,
                    status="withdrawn",
                )
            else:
                # Collect union of per-tenant entries from both overlays.
                merged_tenants: set[str] = set()
                for entry in (config_entry, runtime_entry):
                    if entry is not None and entry is not _ALL_TENANTS:
                        merged_tenants.update(entry)  # type: ignore[arg-type]
                overrides = dict.fromkeys(merged_tenants, "withdrawn")
                return ToolProjection(
                    mcp_server=mcp_server,
                    tool=tool,
                    schema={},
                    digest=placeholder_digest,
                    status="active",
                    tenant_overrides=overrides,
                )

    def digest_fields(
        self,
        tool: Mapping[str, Any],
        *,
        named: str,
        served_by: str | None = None,
        tenant_id: str | None = None,
        groups: Iterable[str] = (),
    ) -> dict[str, str]:
        """The digest fields a listing shows next to *tool* (#1528).

        ``digest`` is the SEP-1766 fingerprint of *tool* exactly as listed,
        from :func:`compute_tool_digest` -- the function ``mcp-hangar pin``
        uses. The projection's digest is reused when its schema is the listed
        one, so a listing does not hash again what discovery already hashed. Next
        to a three-digest pin, ``digest`` is in that pin's form instead, so the two
        fields can be compared (ADR-033 §2).

        ``pinned_digest`` is the pin :meth:`resolve_pin` finds for *tenant_id*
        on the id the caller *named*, then on the server *served_by* (a group's
        selected member) -- the order the call path resolves a call's own pin
        in. It is omitted when there is none, as a tool object omits every unset
        optional field. Pins a member inherits from the groups that own it are
        not shown here.

        A tool whose definition cannot be served (:func:`definition_fault`)
        gets ``withheld``: :data:`WITHHELD_INVALID_DEFINITION`, no digest, and
        its ``name`` as :func:`shown_name` gives it (#2398, #2399).

        ``withheld`` is :data:`WITHHELD_DIGEST_DRIFT` when the tool drifted from
        a blocking pin on *named*, *served_by* or one of *groups* (the groups
        that own the server named), as :meth:`drifted_pin` decides (#1776). A
        listing a model reads drops such a tool; one an operator reads shows
        it with this reason.

        Callers pass only the tools the caller was allowed to list, so a tool
        the caller cannot see gets no digest and no pin.
        """
        name = str(tool.get("name", ""))
        server = served_by or named
        served = self._as_listed(tool, server)
        if served is None:
            return {"name": shown_name(name), "withheld": WITHHELD_INVALID_DEFINITION}
        fields = {"digest": served.digest.sha256}
        pin = self.resolve_pin(named, name, tenant_id)
        if pin is None and server != named:
            pin = self.resolve_pin(server, name, tenant_id)
        if pin is not None:
            fields = {"digest": served.digest_as(pin.form), "pinned_digest": pin.sha256}
        scopes = dict.fromkeys((named, server, *groups))
        if self.drifted_pin(served, tenant_id, scopes):
            fields["withheld"] = WITHHELD_DIGEST_DRIFT
        return fields

    def _as_listed(self, tool: Mapping[str, Any], server: str) -> ToolProjection | None:
        """*tool* exactly as listed, with its digests, or None when it cannot be served."""
        name = str(tool.get("name", ""))
        with self._lock:
            projection = self._projections.get((server, name))
        if projection is not None and projection.schema == dict(tool):
            return projection
        if definition_fault({"description": "", "inputSchema": {}, **tool}) is not None:  # the catalogue's defaults
            return None
        return ToolProjection(server, name, schema=dict(tool), digest=compute_tool_digest(dict(tool)))

    def drifted_pin(
        self, served: ToolProjection, tenant_id: str | None, scopes: Iterable[str]
    ) -> tuple[str, ToolDigest] | None:
        """The first ``(scope, pin)`` on *scopes* that *served* drifted from and that refuses the change (#1776).

        A listing withholds such a tool. The digest gate refuses the call
        already, and listing the tool still put the drifted description -- the
        rug pull's instruction -- in front of the model on every listing. The
        gate and this ask one question, `judge_pin`, so a listing shows what can
        be called: a tool under ``warn`` and ``audit``, and a plain description
        change where the scope records it (ADR-033 §4).

        No event and no log: a front-door projection is generated for every
        channel on every change.

        Args:
            served: The tool as the listing would show it.
            tenant_id: The caller's tenant; each pin resolves as for the call.
            scopes: Each id whose pins hold the tool: the server, and the groups
                that own it or the group the listing was made through.
        """
        with self._lock:
            resolved = [(scope, self.resolve_pin(scope, served.tool, tenant_id)) for scope in scopes]
        for scope, pin in resolved:
            if pin is not None and (verdict := self.judge(served, scope, pin, tenant_id, classify=False)):
                if verdict.refused:
                    return scope, pin
        return None

    def served_definition(
        self,
        tool: Mapping[str, Any],
        tenant_id: str | None,
        scopes: Iterable[str],
        *,
        any_tenant: bool = False,
    ) -> dict[str, Any]:
        """The definition of *tool* a listing may serve: :func:`pinned_definition` under a ``block`` pin.

        Every surface that serves a tool definition calls this, with the
        scopes its drift check uses. A pin in ``block`` mode on any of
        *scopes*, resolved for *tenant_id* as for the call, cuts the tool down
        to the fields the pin covers, drifted or not. Its ``annotations`` stay only
        when every such pin has the three-digest form (ADR-033 §7). With *any_tenant* (a
        fleet-wide surface such as REST) a pin for any tenant counts. A tool no
        such pin covers, or one under ``warn`` or ``audit``, is served whole.
        """
        name = str(tool.get("name", ""))
        pins: list[ToolDigest] = []
        with self._lock:
            for scope in scopes:
                if self._digest_enforcement.get(scope, DigestEnforcement.BLOCK) != DigestEnforcement.BLOCK:
                    continue
                if any_tenant:
                    pins.extend(pin for _scope, _tenant, pin in self._pins_for_any_tenant(scope, name))
                elif (pin := self.resolve_pin(scope, name, tenant_id)) is not None:
                    pins.append(pin)
        if not pins:
            return dict(tool)
        return pinned_definition(tool, annotations=all(pin.form is PinForm.THREE_DIGEST for pin in pins))

    def _pins_for_any_tenant(self, scope: str, tool: str) -> list[tuple[str, str | None, ToolDigest]]:
        """Every pin *scope* declares for *tool*, with the tenant it is judged for. Called with the lock held.

        The pin for all tenants is judged for none, and for each tenant it holds that tightens the scope.
        """
        by_tenant = self._config_pins.get((scope, tool), {})
        pins: list[tuple[str, str | None, ToolDigest]] = [(scope, tenant, pin) for tenant, pin in by_tenant.items()]
        if (everyone := self._config_pins_all_tenants.get((scope, tool))) is not None:
            tightened = sorted(self._record_changes.get(scope, frozenset()) - set(by_tenant))
            pins.extend((scope, tenant, everyone) for tenant in (None, *tightened))
        return pins

    def drifted_for_any_tenant(
        self, tool: Mapping[str, Any], server: str, scopes: Iterable[str]
    ) -> dict[str, str] | None:
        """What a fleet-wide surface such as REST adds to *tool* when a pin on *scopes* refuses it for anyone (#1776).

        Such a surface has no tenant to resolve a pin for: a tool withheld from
        any tenant is shown withheld there too. ``change_class`` is there when the
        pin can be classified, and never the reason, which names upstream text
        (ADR-033 §3). None for a tool no pin refuses.
        """
        served = self._as_listed(tool, server)
        with self._lock:
            pins = [found for scope in scopes for found in self._pins_for_any_tenant(scope, str(tool.get("name", "")))]
        if served is None:
            return None
        for scope, tenant_id, pin in pins:
            verdict = self.judge(served, scope, pin, tenant_id)
            if verdict is not None and verdict.refused:
                change = {"change_class": verdict.change.change.value} if verdict.change else {}
                return {"withheld": WITHHELD_DIGEST_DRIFT, **change}
        return None

    def list_for_server(self, mcp_server: str) -> list[ToolProjection]:
        """Return all projections for *mcp_server* (snapshot)."""
        with self._lock:
            return [p for (s, _), p in self._projections.items() if s == mcp_server]

    def all(self) -> list[ToolProjection]:
        """Return a snapshot of all projections across all servers."""
        with self._lock:
            return list(self._projections.values())

    # ------------------------------------------------------------------
    # Cache invalidation
    # ------------------------------------------------------------------

    def invalidate(self) -> None:
        """Discard all cached projections, overlays, and pin state.

        Full reset — intended for testing only.  In production, config reload
        calls :meth:`clear_config_withdrawals` (which preserves runtime
        withdrawals) and :meth:`clear_config_pins` rather than this method.
        """
        with self._lock:
            self._projections.clear()
            self._removed.clear()
            self._invalid.clear()
            self._config_withdrawals.clear()
            self._runtime_withdrawals.clear()
            self._config_pins.clear()
            self._config_pins_all_tenants.clear()
            self._digest_enforcement.clear()
            self._record_changes.clear()
            self._approved.clear()
            self._built = False
            self._projected.clear()
            logger.debug("tool_projection_registry_invalidated")

    def was_projected(self, mcp_server: str) -> bool:
        """Whether *mcp_server*'s catalogue has been projected at least once on this replica.

        True from its first ``McpServerStarted`` handled here, even when it
        discovered no tools, and it stays true when the server stops: this is
        what a front-door replica's readiness waits for (#1446), and what the
        catalogue retry never restarts a server after. A peer's start does not
        count, since the handler that projects is a local view (#922).
        """
        with self._lock:
            return mcp_server in self._projected

    @property
    def is_built(self) -> bool:
        """``True`` if the registry has been populated at least once."""
        with self._lock:
            return self._built


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_registry: ToolProjectionRegistry | None = None
_registry_lock = threading.Lock()


def get_tool_projection_registry() -> ToolProjectionRegistry:
    """Return the process-global :class:`ToolProjectionRegistry` singleton."""
    global _registry
    if _registry is None:
        with _registry_lock:
            if _registry is None:
                _registry = ToolProjectionRegistry()
    return _registry


def reset_tool_projection_registry() -> None:
    """Reset the singleton (useful for testing)."""
    global _registry
    with _registry_lock:
        if _registry is not None:
            _registry.invalidate()
        _registry = None
