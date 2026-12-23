"""Event handlers registration."""

import functools
import importlib
import os
from typing import TYPE_CHECKING

from ...application.event_handlers import (
    DetectionEnforcementHandler,
    LoggingEventHandler,
    get_alert_handler,
    get_audit_handler,
)
from ...application.event_handlers.audit_event_handler import OTLPAuditEventHandler
from ...application.event_handlers.cost_handler import CostAttributionEventHandler
from ...application.event_handlers.risk_scoring_handler import RiskScoringEventHandler
from ...application.event_handlers.tool_projection_handler import ToolProjectionPopulationHandler
from ...application.ports.observability import IAuditExporter, NullAuditExporter
from ...domain.contracts.cost import NullCostAttributor
from ...domain.contracts.event_bus import HandlerKind
from ...domain.contracts.risk import NullRiskScorer
from ...domain.events import (
    BehavioralDeviationDetected,
    CapabilityViolationDetected,
    ConfigurationReloaded,
    DetectionRuleMatched,
    McpServerDeregistered,
    McpServerHotUnloaded,
    McpServerRegistered,
    McpServerStarted,
    McpServerStateChanged,
    McpServerUpdated,
    SessionSuspended,
    SessionUnsuspended,
    ToolCallRefused,
    ToolInvocationCompleted,
    ToolInvocationFailed,
    ToolRestored,
    ToolWithdrawn,
)
from ...domain.exceptions import ConfigurationError
from ...domain.model.mcp_server_group import (
    GroupCreated,
    GroupDeleted,
    GroupMemberAdded,
    GroupMemberRemoved,
    GroupUpdated,
)
from ...domain.repository import IMcpServerRepository
from ...domain.services import tool_catalogue_changes
from ...infrastructure.event_bus import EventBus
from ...infrastructure.observability.metrics_event_handler import MetricsEventHandler, remove_series_of_deregistered
from ...infrastructure.observability.otlp_audit_exporter import OTLPAuditExporter, audit_log_export_configured
from ...logging_config import get_logger
from ...observability.health import set_compliance_export_status
from ..api.sessions import get_session_suspension_registry
from .group_circuit_metric import observe_created_group
from .reload_warm_up import subscribe_reload_warm_up

if TYPE_CHECKING:
    from ...bootstrap.runtime import Runtime

logger = get_logger(__name__)


def subscribe_tool_projection(event_bus: EventBus, repository: IMcpServerRepository) -> ToolProjectionPopulationHandler:
    """Wire the tool-projection handler to both of its triggers and return it.

    A start (``McpServerStarted``) and an upstream's own ``tools/list_changed``
    after start (#1366), announced on ``tool_catalogue_changes``. One function,
    so bootstrap and a test harness cannot wire only one of them.

    LOCAL_VIEW, not PROJECTION: the handler reads the local aggregate, not the
    event, so a peer's tailed start had it rebuild from nothing and delete a
    catalogue this replica was serving. See `HandlerKind.LOCAL_VIEW` and #922.
    The reason it was a projection -- no replica may serve a third of the
    catalogue -- is answered by every replica starting the fleet itself (#885).
    An upstream's ``list_changed`` arrives only on the replica holding its GET
    stream, so the announcement is local by construction.

    A server that leaves the fleet takes its projections with it (#2088). A
    delete (REST or discovery) is a PROJECTION: the event names the server, and
    the fleet drops it on every replica on that same event. A reload's removals
    and a hot unload are this replica's own fleet, so LOCAL_VIEW. Registering
    one again restores its last entries: see `subscribe_tool_projection_restore`,
    which has to be subscribed later.
    """
    from ...application.read_models.tool_projection import set_pin_sources
    from ..tools.batch.executor import _upstream_of, owners_by_member

    # What a pin is judged against on every listing, as on a call (ADR-033 §3).
    set_pin_sources(lambda server: _upstream_of(repository.get(server)), lambda: event_bus.event_store)
    tool_projection_handler = ToolProjectionPopulationHandler(
        repository=repository,
        event_bus=event_bus,
        owning_groups=lambda mcp_server_id: owners_by_member().get(mcp_server_id, ()),
    )
    event_bus.subscribe(McpServerStarted, tool_projection_handler.handle, kind=HandlerKind.LOCAL_VIEW)
    tool_catalogue_changes.register_listener(tool_projection_handler.project)
    event_bus.subscribe(McpServerDeregistered, tool_projection_handler.handle_deregistered, kind=HandlerKind.PROJECTION)
    event_bus.subscribe(ConfigurationReloaded, tool_projection_handler.handle_left_locally, kind=HandlerKind.LOCAL_VIEW)
    event_bus.subscribe(McpServerHotUnloaded, tool_projection_handler.handle_left_locally, kind=HandlerKind.LOCAL_VIEW)
    # What a pin approved is recorded from what this replica serves (#2445).
    for changed in (ConfigurationReloaded, GroupMemberAdded):
        event_bus.subscribe(changed, tool_projection_handler.handle_pins_or_groups_changed, kind=HandlerKind.LOCAL_VIEW)
    return tool_projection_handler


def subscribe_tool_projection_restore(event_bus: EventBus, handler: ToolProjectionPopulationHandler) -> None:
    """Restore a re-registered server's last entries, on every replica (#2088).

    A PROJECTION like the delete, because the replica that starts the server may
    be another one. Subscribed AFTER `FleetProjection`'s ``McpServerRegistered``:
    the restore lists only a server the local fleet holds, and on a peer it is
    `FleetProjection` that adds it -- or declines it (a peer-key contradiction,
    an unreadable record, no row), in which case nothing may be listed. Handlers
    run in subscription order, on a tailed event and a local one alike.
    """
    event_bus.subscribe(McpServerRegistered, handler.handle_registered, kind=HandlerKind.PROJECTION)


def init_event_handlers(runtime: "Runtime") -> None:
    """Register all event handlers.

    Args:
        runtime: Runtime instance with event bus.
    """
    # Every subscription below states its kind, and the four subscribe-to-all
    # handlers are where getting it wrong multiplies by the number of replicas.
    # They are effects: this replica's log lines, this replica's Prometheus
    # counters (three replicas each counting every event would triple every
    # total when the scrapes are summed), alerts, and the audit trail.
    logging_handler = LoggingEventHandler()
    runtime.event_bus.subscribe_to_all(logging_handler.handle, kind=HandlerKind.EFFECT)

    metrics_handler = MetricsEventHandler()
    runtime.event_bus.subscribe_to_all(metrics_handler.handle, kind=HandlerKind.EFFECT)
    # Except a deleted server's gauges, which go on every replica: a projection,
    # because the tailer hands a peer's deletion to projections only (#1361).
    runtime.event_bus.subscribe(McpServerDeregistered, remove_series_of_deregistered, kind=HandlerKind.PROJECTION)
    # A group created through the API gets its circuit gauge (#1357). A local
    # view: it reads this replica's `GROUPS`, not the event, and no peer loads a
    # group another replica created.
    runtime.event_bus.subscribe(GroupCreated, observe_created_group, kind=HandlerKind.LOCAL_VIEW)

    alert_handler = get_alert_handler()
    runtime.event_bus.subscribe_to_all(alert_handler.handle, kind=HandlerKind.EFFECT)

    audit_handler = get_audit_handler()
    runtime.event_bus.subscribe_to_all(audit_handler.handle, kind=HandlerKind.EFFECT)

    runtime.event_bus.subscribe_to_all(runtime.security_handler.handle, kind=HandlerKind.EFFECT)

    # Populate the tool-projection registry from discovered tools on server start
    # (#248), and again on an upstream's own `tools/list_changed` (#1366).
    tool_projection_handler = subscribe_tool_projection(runtime.event_bus, runtime.repository)
    # On a front door, a server a reload adds or rebuilds is started as boot
    # starts every configured one, so its tools are projected and announced.
    subscribe_reload_warm_up(runtime)

    # A revoked key or role ends that principal's list_changed streams, so the
    # reconnect authenticates again (#1366).
    from ...fastmcp_server.tool_list_changed_stream import subscribe_revocations

    subscribe_revocations(runtime.event_bus)

    # The decision that built the audit log pipeline in `init_observability`: an
    # OTLP endpoint in the env or the file. The env var alone used to decide
    # here, so a file-only endpoint left audit export off (#1289).
    otlp_audit_exporter: IAuditExporter
    if audit_log_export_configured():
        otlp_audit_exporter = OTLPAuditExporter()
    else:
        otlp_audit_exporter = NullAuditExporter()

    cost_attributor = getattr(runtime, "cost_attributor", None) or NullCostAttributor()

    otlp_audit_handler = OTLPAuditEventHandler(
        audit_exporter=otlp_audit_exporter,
        cost_attributor=cost_attributor,
    )
    # Exports spans and audit records outward. One invocation, one export; one
    # refusal, one export (#1582). `ToolApprovalDenied`, `AuthorizationDenied`
    # and `EgressPolicyEnforced` stay unsubscribed: each is a refusal
    # `ToolCallRefused` already records, and would count it twice.
    runtime.event_bus.subscribe(ToolInvocationCompleted, otlp_audit_handler.handle, kind=HandlerKind.EFFECT)
    runtime.event_bus.subscribe(ToolInvocationFailed, otlp_audit_handler.handle, kind=HandlerKind.EFFECT)
    runtime.event_bus.subscribe(ToolCallRefused, otlp_audit_handler.handle, kind=HandlerKind.EFFECT)
    runtime.event_bus.subscribe(McpServerStateChanged, otlp_audit_handler.handle, kind=HandlerKind.EFFECT)

    compliance_format = os.getenv("MCP_COMPLIANCE_FORMAT", "").strip().lower()
    if not compliance_format and os.getenv("MCP_COMPLIANCE_OUTPUT", "").strip():
        # An output with no format was ignored without a word: an operator who
        # meant to turn SIEM export on ran with none. Refused, like an unknown
        # format (#1701, #1723).
        raise ConfigurationError(
            "MCP_COMPLIANCE_OUTPUT is set but MCP_COMPLIANCE_FORMAT is not, so no SIEM export would run. "
            f"Set MCP_COMPLIANCE_FORMAT to one of: {', '.join(sorted(_COMPLIANCE_FORMATS))}, "
            "or unset MCP_COMPLIANCE_OUTPUT."
        )
    # Cleared first: a status left by an earlier boot in this process would
    # report a feed this one does not have.
    set_compliance_export_status(None)
    if compliance_format:
        compliance_output = os.getenv("MCP_COMPLIANCE_OUTPUT")
        compliance_exporter = _create_compliance_exporter(compliance_format, compliance_output)
        # The file feed's write health, for readiness and `hangar_health` (#1701).
        set_compliance_export_status(getattr(compliance_exporter, "export_status", None))
        compliance_handler = OTLPAuditEventHandler(
            audit_exporter=compliance_exporter,
            cost_attributor=cost_attributor,
        )
        # The SIEM feed. The reason this taxonomy exists at all: without
        # it, three replicas send three CEF records for one tool call.
        runtime.event_bus.subscribe(ToolInvocationCompleted, compliance_handler.handle, kind=HandlerKind.EFFECT)
        runtime.event_bus.subscribe(ToolInvocationFailed, compliance_handler.handle, kind=HandlerKind.EFFECT)
        runtime.event_bus.subscribe(ToolCallRefused, compliance_handler.handle, kind=HandlerKind.EFFECT)
        runtime.event_bus.subscribe(McpServerStateChanged, compliance_handler.handle, kind=HandlerKind.EFFECT)
        logger.info(
            "compliance_exporter_registered",
            format=compliance_format,
            output=compliance_output or "stderr",
        )

    detection_enforcement_handler = DetectionEnforcementHandler(
        event_bus=runtime.event_bus,
        command_bus=runtime.command_bus,
        # The SAME instance the HTTP suspend/unsuspend routes use. Two instances
        # would silently disagree: a session suspended by a detection rule would
        # stay servable, and one suspended over HTTP would be invisible here.
        session_registry=get_session_suspension_registry(),
    )
    # An effect: it suspends sessions, stops servers and emits
    # `EnforcementActionTaken`. Classifying it as a projection would have every
    # replica take the action and emit the event, which multiplies both.
    #
    # Known limit, and it is a security one: the suspension it applies is local,
    # so the same session reaching a different replica is not suspended. Closing
    # that means making the suspension *registry* shared rather than making this
    # handler run everywhere -- #790, phase 3.2.
    runtime.event_bus.subscribe(DetectionRuleMatched, detection_enforcement_handler.handle, kind=HandlerKind.EFFECT)

    # One fleet, seen from every replica. A server registered on one of them --
    # by an operator, or by whichever is running discovery -- was invisible to
    # the others until they restarted (#790, phase 2.3). A projection: every
    # replica needs it, for every event, whoever produced it.
    #
    # Only with a durable shared record, because the event names the server and
    # the record describes it. Without one there is nothing to read, and also no
    # peers to learn from.
    config_repository = getattr(runtime, "config_repository", None)
    if config_repository is not None and type(config_repository).__name__ != "InMemoryMcpServerConfigRepository":
        from ...application.event_handlers.fleet_projection import FleetProjection, GroupRules
        from ...infrastructure.async_bridge import BackgroundLoop
        from .composition import close_at_shutdown

        runner = BackgroundLoop()
        close_at_shutdown(runner.close)
        from ...infrastructure.async_executor import AsyncExecutor
        from ..config import (
            StoredServerPolicies,
            declared_group_members,
            declared_in_config,
            drop_stored_group,
            restore_stored_groups,
        )
        from ..state import GROUPS

        fleet_projection = FleetProjection(
            runtime.repository,
            config_repository,
            runner,
            closer=AsyncExecutor.get_instance(),
            declared_in_config=declared_in_config,
            groups=GROUPS,
            group_rules=GroupRules(
                restore=functools.partial(restore_stored_groups, repository=runtime.repository),
                drop=drop_stored_group,
                declared_members=declared_group_members,
            ),
            stored_policies=StoredServerPolicies(),
        )
        runtime.event_bus.subscribe(McpServerRegistered, fleet_projection.handle, kind=HandlerKind.PROJECTION)
        # A key-pinned server's key list or endpoint changed elsewhere: its copy
        # is replaced on every replica rather than at the next restart (ADR-030 §8).
        runtime.event_bus.subscribe(McpServerUpdated, fleet_projection.handle, kind=HandlerKind.PROJECTION)
        runtime.event_bus.subscribe(McpServerDeregistered, fleet_projection.handle, kind=HandlerKind.PROJECTION)
        # L7 policy changes have to reach every replica the same way (#991):
        # the setting replica saved the row before publishing, peers re-read it
        # off the tailed event. Without this, exactly one replica enforced.
        from ...domain.events.enforcement import EgressPolicyCleared, EgressPolicySet

        runtime.event_bus.subscribe(EgressPolicySet, fleet_projection.handle, kind=HandlerKind.PROJECTION)
        runtime.event_bus.subscribe(EgressPolicyCleared, fleet_projection.handle, kind=HandlerKind.PROJECTION)
        # A group change reaches running replicas the same way (#2172): the
        # handler stored the row first, and each peer reads it back.
        for group_event in (GroupCreated, GroupUpdated, GroupDeleted, GroupMemberAdded, GroupMemberRemoved):
            runtime.event_bus.subscribe(group_event, fleet_projection.handle, kind=HandlerKind.PROJECTION)
        # Not `fleet_projection_registered`: that name belongs to the
        # projection applying a server, and two different events under one name
        # is a log an operator cannot read. `_configured` matches
        # `fleet_writer_configured` next door.
        logger.info("fleet_projection_configured")

    # After `FleetProjection`, which decides whether a peer's server joins this
    # replica's fleet at all; the restore lists only one that did (#2088).
    subscribe_tool_projection_restore(runtime.event_bus, tool_projection_handler)

    # Suspension has to reach every replica: a session refused here and served
    # by the other two is a block a caller walks past by retrying. A projection,
    # so the tail applies it on peers as well as here (#790, phase 3.2).
    from ...application.event_handlers.session_suspension_projection import SessionSuspensionProjection
    from ..api.sessions import get_session_suspension_registry as _session_registry

    suspension_projection = SessionSuspensionProjection(_session_registry())
    runtime.event_bus.subscribe(SessionSuspended, suspension_projection.handle, kind=HandlerKind.PROJECTION)
    runtime.event_bus.subscribe(SessionUnsuspended, suspension_projection.handle, kind=HandlerKind.PROJECTION)

    # A withdrawal has to reach every replica for the same reason a suspension
    # does: withdrawn here and served by the other two is a control a caller
    # walks past by retrying (#1165). The startup half of it -- rebuilding the
    # overlay a restart would otherwise drop -- is `restore_runtime_withdrawals`.
    from ...application.event_handlers.withdrawal_projection import WithdrawalProjection
    from ...application.read_models.tool_projection import get_tool_projection_registry

    withdrawal_projection = WithdrawalProjection(get_tool_projection_registry())
    runtime.event_bus.subscribe(ToolWithdrawn, withdrawal_projection.handle, kind=HandlerKind.PROJECTION)
    runtime.event_bus.subscribe(ToolRestored, withdrawal_projection.handle, kind=HandlerKind.PROJECTION)

    # Cost attribution -- computes cost per tool invocation
    cost_handler = CostAttributionEventHandler(
        cost_attributor=cost_attributor,
        event_bus=runtime.event_bus,
    )
    # Charges for work done here, and publishes `CostReportGenerated`. A
    # handler that publishes cannot be a projection: the event it raises while
    # applying a tailed event would itself be tailed, on every replica.
    runtime.event_bus.subscribe(ToolInvocationCompleted, cost_handler.handle, kind=HandlerKind.EFFECT)

    # Risk scoring -- aggregates behavioral signals into risk scores
    risk_scorer = getattr(runtime, "risk_scorer", None) or NullRiskScorer()
    risk_handler = RiskScoringEventHandler(risk_scorer=risk_scorer)
    # A projection: it records scored signals and publishes nothing. A risk
    # score assembled from one replica's share of the signals is not a risk
    # score, and the decisions taken on it would differ per replica.
    runtime.event_bus.subscribe(BehavioralDeviationDetected, risk_handler.handle, kind=HandlerKind.PROJECTION)
    runtime.event_bus.subscribe(DetectionRuleMatched, risk_handler.handle, kind=HandlerKind.PROJECTION)
    runtime.event_bus.subscribe(CapabilityViolationDetected, risk_handler.handle, kind=HandlerKind.PROJECTION)

    logger.info(
        "event_handlers_registered",
        handlers=[
            "logging",
            "metrics",
            "alert",
            "audit",
            "security",
            "tool_projection_population",
            "otlp_audit",
            "compliance" if compliance_format else None,
            "detection_enforcement",
            "cost_attribution",
            "risk_scoring",
        ],
    )


#: `MCP_COMPLIANCE_FORMAT` value -> the exporter class in `mcp_hangar.compliance`.
_COMPLIANCE_FORMATS = {
    "cef": "CEFExporter",
    "leef": "LEEFExporter",
    "jsonlines": "JSONLinesExporter",
    "json-lines": "JSONLinesExporter",
    "syslog": "SyslogExporter",
}


def _create_compliance_exporter(format_name: str, output_path: str | None) -> IAuditExporter:
    """Build the SIEM exporter `MCP_COMPLIANCE_FORMAT` asks for, or refuse startup (#1701).

    An unknown format, an exporter that cannot be imported, and an output path
    that cannot be appended to each used to log a warning (or, for the path,
    one error per record) and serve calls with no export. An operator who
    configured SIEM export ran with none, so each now raises
    `ConfigurationError` naming the value.
    """

    class_name = _COMPLIANCE_FORMATS.get(format_name)
    if class_name is None:
        raise ConfigurationError(
            f"Unknown MCP_COMPLIANCE_FORMAT {format_name!r}; expected one of: {', '.join(sorted(_COMPLIANCE_FORMATS))}"
        )

    try:
        mod = importlib.import_module("mcp_hangar.compliance")
        exporter_cls = getattr(mod, class_name)
    except (ImportError, AttributeError) as e:
        raise ConfigurationError(
            f"MCP_COMPLIANCE_FORMAT {format_name!r} is set, and its exporter cannot be loaded: {e}"
        ) from e

    if output_path:
        from ...compliance.file_output import probe

        try:
            probe(output_path)
        except OSError as e:
            raise ConfigurationError(
                f"MCP_COMPLIANCE_OUTPUT {output_path!r} cannot be appended to: {e}. "
                "Create the directory and make it writable, or unset MCP_COMPLIANCE_OUTPUT to export to stderr."
            ) from e

    exporter: IAuditExporter = exporter_cls(output_path=output_path)
    return exporter
