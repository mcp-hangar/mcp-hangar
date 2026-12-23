# pyright: reportExplicitAny=false

"""Domain events for MCP Hangar.

Events capture important business occurrences and allow decoupled reactions.

This was a single 2197-line module. It is now a package, split along the section
boundaries the file already carried as comments -- so a reader looking for the
approval events no longer scrolls past four hundred lines of authorization ones.

Every name is re-exported here, so ``from mcp_hangar.domain.events import X``
keeps working unchanged. There are 141 such imports across the tree and this
refactor is deliberately not the place to touch them.

The module order below is definition order and it is load-bearing: the
``Provider*`` aliases subclass their ``McpServer*`` counterparts, so a module may
only import from one listed above it.
"""

from .administration import (
    CustomRoleCreated,
    CustomRoleDeleted,
    CustomRoleUpdated,
    McpServerDeregistered,
    McpServerRegistered,
    McpServerUpdated,
    ProviderDeregistered,
    ProviderRegistered,
    ProviderUpdated,
    ToolAccessPolicyCleared,
    ToolAccessPolicySet,
)
from .aliases import (
    ProviderHotLoaded,
    ProviderHotUnloaded,
    ProviderLoadAttempted,
    ProviderLoadFailed,
)
from .analysis import (
    DetectionRuleMatched,
    EnforcementActionTaken,
    SessionSuspended,
    SessionUnsuspended,
)
from .approvals import (
    ToolApprovalCancelled,
    ToolApprovalDenied,
    ToolApprovalExpired,
    ToolApprovalGranted,
    ToolApprovalRequested,
    ToolRestored,
    ToolWithdrawn,
    ToolWithdrawnRejected,
)
from .auth import (
    ApiKeyCreated,
    ApiKeyRevoked,
    AuthenticationFailed,
    AuthenticationSucceeded,
    AuthorizationDenied,
    AuthorizationGranted,
    CostReportGenerated,
    KeyRotated,
    NamespaceCreated,
    NamespaceDeleted,
    QuotaExceeded,
    QuotaUpdated,
    QuotaWarningThresholdReached,
    RateLimitLockout,
    RateLimitUnlock,
    RoleAssigned,
    RoleRevoked,
    TenantCreated,
    TenantReactivated,
    TenantSuspended,
)
from .base import (
    DomainEvent,
)
from .discovery import (
    DiscoveryCycleCompleted,
    DiscoverySourceHealthChanged,
    McpServerApproved,
    McpServerDiscovered,
    McpServerDiscoveryConfigChanged,
    McpServerDiscoveryLost,
    McpServerQuarantined,
    ProviderApproved,
    ProviderDegraded,
    ProviderDiscovered,
    ProviderDiscoveryConfigChanged,
    ProviderDiscoveryLost,
    ProviderIdleDetected,
    ProviderQuarantined,
    ProviderStarted,
    ProviderStateChanged,
    ProviderStopped,
)
from .enforcement import (
    BehavioralDeviationDetected,
    CapabilityViolationDetected,
    DigestMismatchEvent,
    EgressBlocked,
    EgressPolicyCleared,
    EgressPolicyEnforced,
    EgressPolicySet,
    EgressPolicyViolationObserved,
    McpServerCapabilityQuarantined,
    McpServerCapabilityQuarantineReleased,
    ProviderCapabilityQuarantined,
    ProviderCapabilityQuarantineReleased,
    ResponseTruncated,
    ToolAdmissionRequested,
    ToolPinRecorded,
    ToolPinRevoked,
)
from .health import (
    HealthCheckFailed,
    HealthCheckPassed,
    McpServerIdleDetected,
)
from .interceptors import (
    InterceptorInvoked,
)
from .invocation import (
    OUTCOME_INPUT_REQUIRED,
    OUTCOME_SUCCESS,
    ToolCallRefused,
    ToolInvocationCompleted,
    ToolInvocationFailed,
    ToolInvocationRequested,
)
from .lifecycle import (
    DEGRADED_BY_HEALTH_CHECKS,
    DELIBERATE_STOP_REASONS,
    STOPPED_BY_GIVING_UP,
    CircuitBreakerStateChanged,
    McpServerDegraded,
    McpServerStarted,
    McpServerStateChanged,
    McpServerStopped,
)
from .operations import (
    BatchCallCompleted,
    BatchInvocationCompleted,
    BatchInvocationRequested,
    ConfigurationReloaded,
    ConfigurationReloadFailed,
    ConfigurationReloadRequested,
    McpServerHotLoaded,
    McpServerHotUnloaded,
    McpServerLoadAttempted,
    McpServerLoadFailed,
)
from .producer import (
    UNKNOWN_PRODUCER,
    current_instance_id,
    set_instance_id,
)
from .tasks import (
    DigestMismatchInTask,
    TaskCancelled,
    TaskCompleted,
    TaskConsentDecided,
    TaskCreated,
    TaskFailed,
    TaskInputRequired,
)


def _legacy_event_type_names() -> dict[str, str]:
    """Map each deprecated event-type name to the name that supersedes it.

    The `provider` -> `mcp_server` rename (2026-04-22) landed after v1.0.1, so
    event stores written by any earlier release hold rows typed `ProviderStarted`,
    `ProviderDiscovered` and so on. Replaying such a row has to produce the
    modern class, and its schema version has to be looked up under the modern
    name, or the row silently misses both its handlers and its upcasters.

    Derived rather than hand-listed: the aliases come in two shapes -- subclasses
    (`ProviderStarted(McpServerStarted)`) and plain assignments
    (`ProviderHotLoaded = McpServerHotLoaded`) -- and a hand-written table would
    drift the moment one is added or retired. `test_legacy_event_names` pins the
    result against the full alias inventory.
    """
    names: dict[str, str] = {}
    for exported_name, obj in list(globals().items()):
        if not (isinstance(obj, type) and issubclass(obj, DomainEvent) and obj is not DomainEvent):
            continue
        if obj.__name__ != exported_name:
            # An assignment alias: the name it is bound to is not its own.
            names[exported_name] = obj.__name__
        else:
            base = obj.__mro__[1]
            if base is not DomainEvent and issubclass(base, DomainEvent):
                names[exported_name] = base.__name__
    return names


LEGACY_EVENT_TYPE_NAMES: dict[str, str] = _legacy_event_type_names()
"""Deprecated event-type name -> the name that supersedes it. See above."""


def canonical_event_type(event_type: str) -> str:
    """Resolve a possibly-deprecated event-type name to the current one."""
    return LEGACY_EVENT_TYPE_NAMES.get(event_type, event_type)


__all__ = [
    "OUTCOME_INPUT_REQUIRED",
    "OUTCOME_SUCCESS",
    "LEGACY_EVENT_TYPE_NAMES",
    "canonical_event_type",
    "ProviderLoadFailed",
    "ProviderLoadAttempted",
    "ProviderHotUnloaded",
    "ProviderHotLoaded",
    "ApiKeyCreated",
    "ApiKeyRevoked",
    "AuthenticationFailed",
    "AuthenticationSucceeded",
    "AuthorizationDenied",
    "AuthorizationGranted",
    "BatchCallCompleted",
    "BatchInvocationCompleted",
    "BatchInvocationRequested",
    "BehavioralDeviationDetected",
    "CapabilityViolationDetected",
    "CircuitBreakerStateChanged",
    "ConfigurationReloadFailed",
    "ConfigurationReloadRequested",
    "ConfigurationReloaded",
    "CostReportGenerated",
    "CustomRoleCreated",
    "CustomRoleDeleted",
    "CustomRoleUpdated",
    "DetectionRuleMatched",
    "DigestMismatchEvent",
    "ToolPinRecorded",
    "ToolPinRevoked",
    "ToolAdmissionRequested",
    "DigestMismatchInTask",
    "DEGRADED_BY_HEALTH_CHECKS",
    "DELIBERATE_STOP_REASONS",
    "STOPPED_BY_GIVING_UP",
    "DiscoveryCycleCompleted",
    "DiscoverySourceHealthChanged",
    "UNKNOWN_PRODUCER",
    "SessionSuspended",
    "SessionUnsuspended",
    "DomainEvent",
    "current_instance_id",
    "set_instance_id",
    "EgressBlocked",
    "EgressPolicyCleared",
    "EgressPolicyEnforced",
    "EgressPolicySet",
    "EgressPolicyViolationObserved",
    "EnforcementActionTaken",
    "HealthCheckFailed",
    "HealthCheckPassed",
    "InterceptorInvoked",
    "KeyRotated",
    "McpServerApproved",
    "McpServerCapabilityQuarantineReleased",
    "McpServerCapabilityQuarantined",
    "McpServerDegraded",
    "McpServerDeregistered",
    "McpServerDiscovered",
    "McpServerDiscoveryConfigChanged",
    "McpServerDiscoveryLost",
    "McpServerHotLoaded",
    "McpServerHotUnloaded",
    "McpServerIdleDetected",
    "McpServerLoadAttempted",
    "McpServerLoadFailed",
    "McpServerQuarantined",
    "McpServerRegistered",
    "McpServerStarted",
    "McpServerStateChanged",
    "McpServerStopped",
    "McpServerUpdated",
    "NamespaceCreated",
    "NamespaceDeleted",
    "ProviderApproved",
    "ProviderCapabilityQuarantineReleased",
    "ProviderCapabilityQuarantined",
    "ProviderDegraded",
    "ProviderDeregistered",
    "ProviderDiscovered",
    "ProviderDiscoveryConfigChanged",
    "ProviderDiscoveryLost",
    "ProviderIdleDetected",
    "ProviderQuarantined",
    "ProviderRegistered",
    "ProviderStarted",
    "ProviderStateChanged",
    "ProviderStopped",
    "ProviderUpdated",
    "QuotaExceeded",
    "QuotaUpdated",
    "QuotaWarningThresholdReached",
    "RateLimitLockout",
    "RateLimitUnlock",
    "ResponseTruncated",
    "RoleAssigned",
    "RoleRevoked",
    "TaskCancelled",
    "TaskCompleted",
    "TaskConsentDecided",
    "TaskCreated",
    "TaskFailed",
    "TaskInputRequired",
    "TenantCreated",
    "TenantReactivated",
    "TenantSuspended",
    "ToolAccessPolicyCleared",
    "ToolAccessPolicySet",
    "ToolApprovalCancelled",
    "ToolApprovalDenied",
    "ToolApprovalExpired",
    "ToolApprovalGranted",
    "ToolApprovalRequested",
    "ToolCallRefused",
    "ToolInvocationCompleted",
    "ToolInvocationFailed",
    "ToolInvocationRequested",
    "ToolRestored",
    "ToolWithdrawn",
    "ToolWithdrawnRejected",
]
