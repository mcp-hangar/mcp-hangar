# pyright: reportExplicitAny=false

"""Capability, egress and behavioural enforcement events."""

from dataclasses import dataclass, field
from typing import Any

from ..value_objects.compat import accepts_legacy_provider_id
from .base import DomainEvent

# Capability enforcement events (Phase 1 — PRODUCT_ARCHITECTURE.md)
# ---------------------------------------------------------------------------


@accepts_legacy_provider_id
@dataclass
class CapabilityViolationDetected(DomainEvent):
    """Published when a mcp_server exceeds its declared capabilities.

    Emitted by the enforcement engine whenever runtime behavior deviates
    from the capability declaration. The enforcement_action field records
    what Hangar did in response (alert/block/quarantine).

    Attributes:
        mcp_server_id: McpServer that violated its capabilities.
        violation_type: Category of violation. One of:
            "egress_undeclared" -- outbound connection to undeclared destination.
            "egress_blocked" -- blocked outbound connection.
            "filesystem_write" -- write to path not in write_paths.
            "filesystem_read" -- read from path not in read_paths.
            "env_undeclared" -- access to undeclared environment variable.
            "tool_count_exceeded" -- mcp_server advertised more tools than declared.
            "tool_schema_drift" -- tool schema changed between restarts.
            "resource_limit_exceeded" -- memory or CPU exceeded declared limit.
        violation_detail: Human-readable description with specifics.
        enforcement_action: What Hangar did: "alert", "block", or "quarantine".
        destination: For egress violations, the blocked/unexpected destination.
        schema_version: Event schema version.
    """

    mcp_server_id: str
    violation_type: str = ""
    violation_detail: str = ""
    enforcement_action: str = ""
    destination: str | None = None
    severity: str = "high"
    schema_version: int = 2
    # Process attribution (populated by the Tetragon backend / hangar-agent; #331/#333).
    process_pid: int | None = None
    container_id: str | None = None
    pod_name: str | None = None
    pod_namespace: str | None = None
    node_name: str | None = None


@accepts_legacy_provider_id
@dataclass
class EgressPolicyViolationObserved(DomainEvent):
    """Published when an Audit-mode MCPEgressPolicy would have blocked a call.

    In Audit mode (ADR-013) the L7 policy verdict is recorded but NOT enforced:
    the call proceeds. This event captures what Enforce mode *would* have done,
    so an operator can see the impact of a policy before switching it on.

    Attributes:
        mcp_server_id: McpServer whose tool call tripped the policy.
        tool_name: The MCP tool that was invoked.
        would_be_action: The verdict Enforce mode would have applied:
            "deny" or "require_approval".
        reasons: Human-readable reasons for the verdict (audit-friendly).
        correlation_id: Correlation id of the observed invocation, if any.
        identity_context: Caller identity context (tenant/subject), if any.
        policy_id: Content hash of the policy that produced the verdict
            (``L7Policy.policy_id``), so a record says *which* policy would have
            blocked and not only that one would (#1129). ``None`` on a verdict
            produced before this field existed.
        schema_version: Event schema version.
    """

    mcp_server_id: str
    tool_name: str = ""
    would_be_action: str = ""
    reasons: list[str] = field(default_factory=list)
    correlation_id: str | None = None
    identity_context: dict[str, Any] | None = None
    policy_id: str | None = None
    schema_version: int = 1

    def __post_init__(self):
        # The hand-written constructor this replaces coerced None to [], and every
        # consumer iterates `reasons` without a None check.
        if self.reasons is None:
            self.reasons = []
        super().__post_init__()  # bounds `reasons`


@dataclass
class EgressPolicyEnforced(DomainEvent):
    """Published when an Enforce-mode MCPEgressPolicy actually refused a call.

    The sibling of :class:`EgressPolicyViolationObserved`, and it exists because
    the enforcing verdict used to be the least auditable one in the product
    (#1128). Audit mode -- which by definition changes nothing -- recorded an
    event, a warning and a metric; Enforce mode, refusing the call for real,
    recorded a ``logger.debug`` line carrying the generic caller-facing message,
    with the reason the policy computed dropped on the way out. An operator
    could not answer "which calls did this policy refuse yesterday" from
    anything Hangar wrote.

    The fields deliberately mirror the observed event, plus ``action``, so an
    exporter written for one works for the other and the two can be read as one
    series: what a policy *would* block in Audit and what it *did* block in
    Enforce are the same question asked either side of a switch.

    One difference from the observed event: no ``__post_init__`` coercing a
    ``None`` ``reasons`` to ``[]``. That one exists because it replaced a
    hand-written constructor that did ``x or []``; this event never had one, and
    its only producer passes a list.

    Attributes:
        mcp_server_id: McpServer whose tool call the policy refused.
        tool_name: The MCP tool that was invoked.
        action: The verdict applied: "deny" or "require_approval". The second is
            a refusal too: it is raised when the approval gate is not
            configured, refused, or timed out -- the fail-closed default.
        reasons: Human-readable reasons for the verdict (audit-friendly).
        correlation_id: Correlation id of the refused invocation, if any.
        identity_context: Caller identity context (tenant/subject), if any.
        policy_id: Content hash of the policy that produced the verdict (#1129).
        rule_kind: Which part of the policy decided -- "header", "tool" or
            "arguments". Carried as a field rather than left to be parsed out of
            ``reasons``, because it is what the counter labels and prose is not
            an interface.
        schema_version: Event schema version.
    """

    mcp_server_id: str
    tool_name: str = ""
    action: str = ""
    reasons: list[str] = field(default_factory=list)
    correlation_id: str | None = None
    identity_context: dict[str, Any] | None = None
    policy_id: str | None = None
    rule_kind: str = ""
    schema_version: int = 1


@dataclass
class EgressPolicySet(DomainEvent):
    """Published when an L7 egress policy is attached to or replaced on a server.

    Changing this policy changes what the enforcement plane will block, so the
    change itself belongs in the audit trail -- otherwise the only record that
    enforcement was narrowed or widened is a log line. The policy body is
    summarised rather than embedded: an auditor needs to see that enforcement
    moved and in which direction, and the full rule set can be large and is
    already retrievable from the server.

    Attributes:
        mcp_server_id: McpServer whose policy changed.
        source: Who set it -- "operator" (compiled from an MCPEgressPolicy) or
            "api" (the REST channel, which requires policy:write).
        mode: Policy mode as applied, "Enforce" or "Audit".
        default_action: Verdict for a tool no rule matches, "allow" or "deny".

    Note the casing difference between ``mode`` and ``default_action``: both
    carry their enum value verbatim, and ``PolicyMode`` is spelled in the CRD's
    capitalised form while ``ToolAction`` is lower-case. The values are passed
    through rather than normalised, so an audit record matches what the policy
    document says; normalising here would invent a third vocabulary.
        allow_rules: Number of allow globs in the policy.
        deny_rules: Number of deny globs.
        require_approval_rules: Number of globs gated on human approval.
        secret_pattern_groups: Secret-detection groups the policy activates.
        max_payload_bytes: Argument payload ceiling, if any.
        policy_id: Content hash of the policy now in force
            (``L7Policy.policy_id``). The same id the verdicts carry, so "which
            policy decided this call" and "when did that policy change" join on
            a value rather than on adjacent timestamps (#1129).
        schema_version: Event schema version.
    """

    mcp_server_id: str
    source: str
    mode: str
    default_action: str
    allow_rules: int = 0
    deny_rules: int = 0
    require_approval_rules: int = 0
    secret_pattern_groups: list[str] = field(default_factory=list)
    max_payload_bytes: int | None = None
    policy_id: str | None = None
    schema_version: int = 1


@dataclass
class EgressPolicyCleared(DomainEvent):
    """Published when an L7 egress policy is removed from a server.

    Separated from :class:`EgressPolicySet` because clearing is the direction
    that widens what the server may do, and an audit trail should not require
    reading a boolean field to notice that.

    Attributes:
        mcp_server_id: McpServer whose policy was removed.
        source: Who cleared it -- "operator" or "api".
        schema_version: Event schema version.
    """

    mcp_server_id: str
    source: str
    schema_version: int = 1


@accepts_legacy_provider_id
@dataclass
class EgressBlocked(DomainEvent):
    """Published when an outbound connection from a mcp_server is blocked.

    This is a specialization of CapabilityViolationDetected for the
    common case of network egress enforcement.

    Attributes:
        mcp_server_id: McpServer whose egress was blocked.
        destination_host: Blocked destination hostname or IP.
        destination_port: Blocked destination port.
        protocol: Connection protocol (tcp/udp/https/etc.).
        enforcement_source: "networkpolicy" (K8s) or "iptables" (Docker).
        schema_version: Event schema version.
    """

    mcp_server_id: str
    destination_host: str = ""
    destination_port: int = 0
    protocol: str = ""
    enforcement_source: str = "networkpolicy"
    schema_version: int = 1
    # Process attribution (populated by the Tetragon backend / hangar-agent; #331/#333).
    process_pid: int | None = None
    container_id: str | None = None
    pod_name: str | None = None
    pod_namespace: str | None = None
    node_name: str | None = None


@dataclass
class McpServerCapabilityQuarantined(DomainEvent):
    """Published when a mcp_server is quarantined due to capability violations.

    Recorded when ``enforcement_mode: quarantine`` finds a tool outside the
    declared ``expected_tools``, at the start or after it. The server goes DEAD
    for a capability block and serves nothing: no call starts it again, and a
    deliberate start checks its tools again. Its connection is closed at once,
    so a request still in flight on it fails.

    Attributes:
        mcp_server_id: McpServer that was quarantined.
        reason: Human-readable reason for quarantine.
        violation_count: Number of violations that triggered quarantine.
        schema_version: Event schema version.
    """

    mcp_server_id: str
    reason: str
    violation_count: int = 1
    schema_version: int = 1


@dataclass
class McpServerCapabilityQuarantineReleased(DomainEvent):
    """Published when a capability-quarantined mcp_server is released by the operator.

    Attributes:
        mcp_server_id: McpServer released from quarantine.
        released_by: Identity of the operator who released the mcp_server.
        schema_version: Event schema version.
    """

    mcp_server_id: str
    released_by: str
    schema_version: int = 1


@accepts_legacy_provider_id
class ProviderCapabilityQuarantined(McpServerCapabilityQuarantined):
    """Deprecated alias for :class:`McpServerCapabilityQuarantined`, kept for pre-rename callers."""


@accepts_legacy_provider_id
class ProviderCapabilityQuarantineReleased(McpServerCapabilityQuarantineReleased):
    """Deprecated alias for :class:`McpServerCapabilityQuarantineReleased`, kept for pre-rename callers."""


@dataclass
class DigestMismatchEvent(DomainEvent):
    """Published when a tool's observed digest does not match the expected digest.

    Emitted by the digest validator during tool invocation or tool list refresh.
    The enforcement field records what action was taken (audit/warn/block).

    Attributes:
        mcp_server_id: McpServer that served the tool.
        tool_name: Name of the tool with mismatched digest.
        expected_digest: The digest from the allowlist, or None if tool had no entry.
        observed_digest: The computed digest of the tool's current schema.
        enforcement: The DigestEnforcement value applied.
        correlation_id: Request correlation ID for audit trail linkage.
        tenant_id: Tenant whose pin was evaluated (per-tenant pinning, #278); None
            for non-tenant-scoped digest checks.
        schema_version: Event schema version.
        expected_upstream: The upstream identity the pin was bound to, when the
            mismatch is the upstream having changed (#1802); None otherwise.
        observed_upstream: The upstream identity that served the tool then.
        refused: Whether the change is refused and the tool withheld. Under ``block``
            a plain description change can be served (``description_changes: record``).
            None on an event older than the field.
        change: What changed (ADR-033 §3): ``class``, ``reason`` and what it names,
            ``screen_version``, and the three digests ``expected`` and ``observed``.
            The class of a single-digest or unreadable pin is None, and the reason says
            which it is. Holds text the upstream wrote: a sink escapes it, and it
            goes to no client.
    """

    mcp_server_id: str
    tool_name: str
    expected_digest: str | None
    observed_digest: str | None
    enforcement: str
    correlation_id: str
    tenant_id: str | None = None
    schema_version: int = 1
    expected_upstream: str | None = None
    observed_upstream: str | None = None
    refused: bool | None = None
    change: dict[str, Any] | None = None


@dataclass
class ToolAdmissionRequested(DomainEvent):
    """Published when a tool appears on a server after its pins were taken and is withheld (#1801).

    The server declares ``tool_projection.new_tools: withhold`` and has pins; the
    tool is in none of them, so it is neither listed nor callable until it is
    pinned (``mcp-hangar pin --write``), which is the admission. One event for
    each tool and definition, not one for each listing.

    Attributes:
        mcp_server_id: The server that now serves the tool.
        tool_name: The new tool.
        observed_digest: The digest of the definition the server serves, which is
            what pinning it would approve.
    """

    mcp_server_id: str
    tool_name: str
    observed_digest: str
    schema_version: int = 1


@dataclass
class ToolPinRecorded(DomainEvent):
    """A pin was created, or re-approved with another digest (#1800).

    One line of a tool's pin history, kept in the server's pin-ledger stream. The
    pins live in the configuration; this is how the log learns of them, when a
    configuration is loaded or reloaded, so the history of a tool's pin can be
    read from the log alone, after a restart and on another replica.

    Attributes:
        mcp_server_id: The server the pin is declared for.
        tool_name: The pinned tool.
        sha256: The pinned digest: of the definition as a whole, or for a
            three-digest pin of the three digests together (`DigestParts.sha256`).
        tenant_id: The tenant the pin is for; None for all tenants.
        previous_sha256: The digest this pin replaced; None for a first pin.
        upstream: The upstream identity the pin is bound to, if it is (#1802).
        structure_sha256: Digest of the name and schemas alone, when the tool is
            served with this digest as the pin is recorded; None otherwise. A
            three-digest pin always has it, from the pin itself.
        description_sha256: Digest of the description alone, on the same terms.
        annotations_sha256: Digest of the annotations; None for a legacy pin.
        form: The pin's form, ``legacy`` or ``three_digest`` (ADR-033). It names
            what ``sha256`` is a digest of. A record written before it is legacy.
        approved_by: Who approved it. A pin comes from the configuration file, which
            carries no author, so this is ``config``; the file is the authority.
        source: Where the pin was read from (``config``).
        approved_definition: The approved ``description`` and ``annotations`` of a
            three-digest pin (ADR-033 §3), each left out when it is longer than the
            ledger keeps. Set only on a backfill: a line that adds this text to a
            pin and changes no pin. Text the upstream wrote, so a sink escapes it.
            One field of a known event, not an event of its own, because an older
            replica drops an unknown field and cannot read an unknown event.
    """

    mcp_server_id: str
    tool_name: str
    sha256: str
    tenant_id: str | None = None
    previous_sha256: str | None = None
    upstream: str | None = None
    structure_sha256: str | None = None
    description_sha256: str | None = None
    annotations_sha256: str | None = None
    form: str = "legacy"
    approved_by: str = "config"
    source: str = "config"
    approved_definition: dict[str, Any] | None = None
    schema_version: int = 1

    @property
    def pin_ledger_of(self) -> str:
        """The server whose pin-ledger stream this belongs to."""
        return self.mcp_server_id


@dataclass
class ToolPinRevoked(DomainEvent):
    """A pin the ledger held is no longer in the configuration (#1800).

    Attributes:
        mcp_server_id: The server the pin was declared for.
        tool_name: The tool that is no longer pinned.
        sha256: The digest it was pinned to.
        tenant_id: The tenant the pin was for; None for all tenants.
        revoked_by: Who revoked it: ``config``, for the same reason as the approval.
        source: Where the removal was read from (``config``).
    """

    mcp_server_id: str
    tool_name: str
    sha256: str
    tenant_id: str | None = None
    revoked_by: str = "config"
    source: str = "config"
    schema_version: int = 1

    @property
    def pin_ledger_of(self) -> str:
        """The server whose pin-ledger stream this belongs to."""
        return self.mcp_server_id


# ---------------------------------------------------------------------------
# Mutator Events (SEP-1763)
# ---------------------------------------------------------------------------


@dataclass
class ResponseTruncated(DomainEvent):
    """Published when a mutator truncates an oversized response.

    Attributes:
        method: MCP method name (e.g. "tools/call").
        correlation_id: Request correlation ID.
        original_size: Payload size in bytes before truncation.
        truncated_size: Payload size in bytes after truncation.
        max_size: Configured maximum size that triggered truncation.
        schema_version: Event schema version.
    """

    method: str
    correlation_id: str
    original_size: int
    truncated_size: int
    max_size: int
    schema_version: int = 1


# ---------------------------------------------------------------------------
# Behavioral Profiling Events
# ---------------------------------------------------------------------------


@dataclass
class BehavioralDeviationDetected(DomainEvent):
    """Published when the deviation detector flags abnormal mcp_server behavior.

    Emitted during ENFORCING mode when an observation does not match the
    learned baseline profile. The deviation_type field classifies the
    deviation (new_destination, frequency_anomaly, protocol_drift).

    Follows the same pattern as CapabilityViolationDetected.

    Attributes:
        mcp_server_id: McpServer whose behavior deviated from baseline.
        deviation_type: Category of deviation (value from DeviationType enum).
        observed: Description of the observed behavior (e.g. "1.2.3.4:443/tcp").
        baseline_expected: Description of the baseline expectation.
        severity: Severity level ("critical", "high", "medium", "low").
        schema_version: Event schema version.
    """

    mcp_server_id: str
    deviation_type: str
    observed: str
    baseline_expected: str
    severity: str = "high"
    schema_version: int = 1


# ---------------------------------------------------------------------------
