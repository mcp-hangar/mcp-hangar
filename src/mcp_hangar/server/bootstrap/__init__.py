"""Application Bootstrap - Composition Root.

This module is responsible for wiring up all dependencies and initializing
application components. It is the composition root of the application.

The bootstrap process:
1. Load configuration
2. Initialize observability (tracing, audit export)
3. Initialize runtime (event bus, command bus, query bus)
4. Initialize event store (for event sourcing)
5. Register event handlers
6. Register CQRS handlers
7. Initialize sagas
8. Load mcp_servers from config
9. Initialize discovery (if enabled)
10. Create MCP server with tools
11. Create background workers (DO NOT START)

Key principle: Bootstrap returns a fully configured but NOT running application.
Starting is handled by the lifecycle module.
"""

import os
import socket
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp_hangar import __version__
from mcp_hangar._sdk_compat import FastMCP, new_mcp_server

from ...application.commands.load_handlers import LoadMcpServerHandler, UnloadMcpServerHandler
from ...application.discovery import DiscoveryOrchestrator
from ...domain.events import set_instance_id
from ...domain.exceptions import ConfigurationError
from ...fastmcp_server.flat_tool_projection import maybe_register_flat_tool_handlers
from ...fastmcp_server.governance_extensions import advertise_governance_extensions
from ...fastmcp_server.modern_surface import register_modern_surface
from ...fastmcp_server.prompt_proxy import maybe_register_prompt_proxy
from ...fastmcp_server.resource_link_read_through import maybe_register_resource_read_through
from ...fastmcp_server.served_capabilities import withdraw_unserved_capabilities
from ...fastmcp_server.subscription_relay import maybe_register_subscription_relay
from ...gc import BackgroundWorker
from ...infrastructure.saga_manager import SagaManager, get_saga_manager
from ...logging_config import get_logger
from ...protocol import HANGAR_SERVER_NAME
from ...stdio_client import shared_input_end_wait
from ..config import apply_configuration, load_config, load_configuration, restore_stored_groups, typed_config
from ..context import get_context, init_context
from ..state import GROUPS, get_runtime
from .components import ServerComponents, get_auth_compat_exports, load_components
from .composition import close_what_bootstrap_started, release_process_wiring, set_running_config_path
from .coordination import init_event_tailer, init_lease_keeper
from .cqrs import init_auth_cqrs, init_cqrs, init_saga
from .discovery import _auto_add_volumes, create_discovery_orchestrator, forget_what_a_reload_removes
from .event_handlers import init_event_handlers
from .event_store import init_event_store, recover_undelivered_events
from .hot_loading import init_hot_loading
from .logs import init_log_buffers
from .observability import (
    init_l7_verdict_observer,
    init_metrics_publisher,
    init_observability,
    shutdown_observability,
)
from .reachability import (
    SubsystemRequirement,
    check_subsystem_reachability,
    collect_subsystem_requirements,
    enforce_subsystem_reachability,
)
from .retry_config import init_retry_config
from .tools import register_all_tools
from .truncation import init_truncation
from .workers import (
    GC_WORKER_INTERVAL_SECONDS,
    HEALTH_CHECK_INTERVAL_SECONDS,
    create_background_workers,
    stop_background_workers,
)

WorkerLike = BackgroundWorker | Any

if TYPE_CHECKING:
    from ...application.discovery.discovery_registry import DiscoveryRegistry
    from ...bootstrap.runtime import Runtime

logger = get_logger(__name__)


@dataclass
class ApplicationContext:
    """Fully initialized application context.

    Contains all components needed to run the server.
    Components are initialized but not started.
    """

    runtime: "Runtime"
    """Runtime instance with buses and repository."""

    mcp_server: FastMCP
    """FastMCP server instance with registered tools."""

    background_workers: list[WorkerLike] = field(default_factory=list)
    """Background workers (GC, health check) - not started."""

    discovery_orchestrator: DiscoveryOrchestrator | None = None
    """Discovery orchestrator if enabled - not started."""

    auth_components: Any = None
    """Authentication and authorization components."""

    config: dict[str, Any] = field(default_factory=dict)
    """Full configuration dictionary."""

    load_mcp_server_handler: LoadMcpServerHandler | None = None
    """Handler for loading mcp_servers at runtime."""

    unload_mcp_server_handler: UnloadMcpServerHandler | None = None
    """Handler for unloading mcp_servers at runtime."""

    discovery_registry: "DiscoveryRegistry | None" = None
    """Discovery source registry (wraps DiscoveryOrchestrator)."""

    approval_service: Any = None
    """Approval gate service (when approvals are configured)."""

    saga_manager: SagaManager | None = None
    """Saga manager whose scheduled commands shutdown cancels."""

    @property
    def mcp_servers(self):
        """Get mcp_servers mapping for easy access."""
        return self.runtime.repository

    def cancel_scheduled_commands(self) -> None:
        """Cancel every command a saga scheduled on a timer and has not sent.

        Nothing called this before #1389, so a recovery retry armed before
        shutdown could fire during it and start a server being stopped.
        """
        if self.saga_manager is None:
            return
        cancelled = self.saga_manager.cancel_all_scheduled_commands()
        if cancelled:
            logger.info("scheduled_commands_cancelled", count=cancelled)

    def shutdown(self) -> None:
        """Graceful shutdown of all components.

        Stops background workers, discovery orchestrator, observability, and cleans up resources.
        """
        logger.info("application_context_shutdown_start")

        # Stop the background workers and wait for their threads, so none is
        # still mid-cycle on a server the loop below stops, and none outlives
        # the context: the `Hangar` facade stops them here too (#1435).
        stop_background_workers(self.background_workers)

        # After the workers, whose health checks are what degrade a server and
        # arm a retry; before the servers stop, so no retry restarts one.
        self.cancel_scheduled_commands()

        # Stop all mcp_servers
        with shared_input_end_wait():
            for mcp_server_id, mcp_server in self.runtime.repository.get_all().items():
                try:
                    mcp_server.stop()
                except Exception as e:  # noqa: BLE001 -- fault-barrier: shutdown must complete even if individual mcp_server stop fails
                    logger.warning(
                        "mcp_server_stop_failed",
                        mcp_server_id=mcp_server_id,
                        error=str(e),
                    )

        # The threads kept for batches of one call (#2347): idle once the
        # servers are stopped, and nothing else would end them before exit.
        from ..tools.batch.executor import release_idle_lone_call_threads

        release_idle_lone_call_threads()

        # The refused calls still waiting to be recorded, while the event store
        # and the audit export can take them (#2517).
        from ...fastmcp_server import withheld_calls

        withheld_calls.flush()

        # Shutdown observability (tracing, audit export)
        shutdown_observability()

        # Last: the fleet writer's loop has to outlive every server's stop.
        close_what_bootstrap_started()
        release_process_wiring()

        logger.info("application_context_shutdown_complete")


def _ensure_data_dir() -> None:
    """Ensure data directory exists for persistent storage."""
    data_dir = Path("./data")
    if not data_dir.exists():
        try:
            data_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
            logger.info("data_directory_created", path=str(data_dir.absolute()))
        except OSError as e:
            logger.warning("data_directory_creation_failed", error=str(e))


def build_serving_mcp_server() -> FastMCP:
    """Build the MCP server the CLI serves: control-plane tools + modern surface.

    Extracted from :func:`bootstrap` so the protocol surface the shipped
    ``mcp-hangar serve`` exposes can be constructed — and probed — without
    standing up the whole application (bootstrap registers process-global command
    handlers, so tests cannot call it). The absence of that seam is why #560 went
    unnoticed: the modern surface was unit-tested through ``MCPServerFactory``,
    which has no production call site, while the served server quietly lacked it.

    ``name``/``version`` are the INBOUND ``serverInfo`` reported to our own
    clients, and are shared with the factory path so ``initialize`` and
    ``server/discover`` agree on one identity (#560). ``version`` must be passed
    explicitly: left unset the SDK reports ITS OWN version as the server's, so
    ``initialize`` advertised the mcp SDK's version while ``server/discover``
    reported Hangar's.

    Does NOT wire the ADR-014 task relay: that publishes onto the
    ApplicationContext and so belongs to :func:`bootstrap`, after the context
    exists.
    """
    mcp_server = new_mcp_server(HANGAR_SERVER_NAME, version=__version__)
    register_all_tools(mcp_server)
    # Topology decides the tool surface: front_door swaps the hangar_* meta-API
    # for flat backend names. Gate must run here, not only in the unused factory,
    # or the configured mode silently does nothing on the shipped path (#596).
    maybe_register_flat_tool_handlers(mcp_server)
    # SEP-2133 governance descriptors, advertised on both the handshake and the
    # stateless discovery surface (#595).
    advertise_governance_extensions(mcp_server)
    # SEP-2575 `server/discover`. Without this the shipped `serve --http` surface
    # 404s the modern/stateless discovery entrypoint the 2.x line depends on.
    register_modern_surface(mcp_server)
    # Last, after every registration above: the SDK derives `prompts` and
    # `resources` from handlers it registers unconditionally, so both were
    # advertised and neither served (#888). Runs here as well as in the factory
    # -- wiring only the factory is dead on the shipped path (#596).
    withdraw_unserved_capabilities(mcp_server)
    # AFTER the withdrawal, which would pop these handlers as unserved: the
    # front-door resources projection -- the tenant's upstream catalogue plus
    # the read-through for handed-out resource_link references (#1021, #1025).
    maybe_register_resource_read_through(mcp_server)
    # Same ordering rule: registering the prompt handlers after the withdrawal
    # is what re-advertises the `prompts` capability exactly when the proxy is
    # active (#1024, #888 "derived, not inverted").
    maybe_register_prompt_proxy(mcp_server)
    # Last of the three, because it advertises what they serve: the modern
    # subscription flags all derive from `subscriptions/listen`, so the
    # front-door relay installs it and every other mode withdraws it (#1027).
    maybe_register_subscription_relay(mcp_server)
    return mcp_server


def _init_instance_identity() -> str:
    """Mint this process's instance identity and log it.

    `HANGAR_INSTANCE_LABEL` is a *label*: it prefixes the identity so an
    operator can recognise which pod wrote a row, and the uniqueness comes from
    the minted suffix instead. Under Kubernetes, set it from the downward API
    (`metadata.name`); the hostname is that same pod name, which is why it is
    the fallback.

    Logged at startup because it is the only place the value is visible before
    it starts appearing on events.
    """
    label = os.environ.get("HANGAR_INSTANCE_LABEL") or socket.gethostname()
    instance_id = set_instance_id(label)
    logger.info("instance_identity_minted", instance_id=instance_id, label=label)
    return instance_id


def _register_configured_sources(registry: Any, full_config: dict[str, Any]) -> None:
    """Give the sources the orchestrator holds an identity in the registry.

    There were two registries and a source only ever reached one of them. A
    source declared in configuration went to the orchestrator, which runs it;
    the UUID-keyed registry was created empty and only the REST API ever wrote
    to it. So `POST /api/discovery/sources/<id>/scan` answered 404 for every id
    an operator could obtain -- and `GET /api/discovery/sources`, which reads
    the orchestrator, returned no `id` to try in the first place.

    The membership comes from the orchestrator rather than from a second read of
    `config.yaml`, because the two do not agree and each disagreement is the
    original defect wearing a different hat. A source whose `mode` is misspelt
    is built anyway -- the builder resolves anything that is not
    `authoritative` to additive -- so it appears in the listing with an id,
    while `DiscoveryMode(...)` here refused it and the scan answered 404. A
    source that failed to build is absent from the listing, while a config-only
    reading registered it regardless and the scan answered 200 for something
    that does not exist. One list, one answer.

    Configuration is still where the spec's `config` payload comes from: it is
    the source's own settings, which the orchestrator hands to the source and
    does not keep.

    The id is derived from the source type rather than generated, because the
    orchestrator keys its sources by type and a random id would change on every
    restart. Registering here does not start anything: the orchestrator already
    owns the running source, and this only makes it addressable.
    """
    from ...domain.value_objects.discovery import DiscoverySourceSpec, config_source_id

    declared = {
        str(source_config["type"]): source_config
        for source_config in (full_config.get("discovery") or {}).get("sources", []) or []
        if source_config.get("type")
    }

    for source in registry.orchestrator.get_sources():
        source_type = str(source.source_type)
        source_config = declared.get(source_type, {})
        registry.register_source(
            DiscoverySourceSpec(
                source_id=config_source_id(source_type),
                source_type=source_type,
                mode=source.mode,
                enabled=True,
                config={k: v for k, v in source_config.items() if k not in ("type", "mode")},
            )
        )


def _declare_stdio_principal(full_config: dict[str, Any], stdio: bool) -> None:
    """Bind the configured stdio principal for this process (ADR-026).

    The spawning process is the trust boundary on stdio -- there is no channel
    to carry a credential and no credential that the OS user who launched this
    could not read out of the same file. So the declaration is trusted, and what
    the caller may do is still resolved from its roles.

    A no-op over HTTP, which has its own credential channel, and a no-op when
    the block is absent: the caller stays anonymous and the front door stays
    empty, exactly as before.
    """
    from mcp_hangar.auth.stdio_principal import clear_stdio_principal, set_stdio_principal

    clear_stdio_principal()
    if not stdio:
        return

    principal = declared_stdio_principal(full_config)
    if principal is None:
        return

    set_stdio_principal(principal)
    logger.info(
        "stdio_principal_declared",
        principal_id=principal.id.value,
        tenant_id=principal.tenant_id,
        roles=principal.metadata["roles"],
    )
    _warn_if_the_declared_roles_bind_nothing(full_config, principal)


def _warn_if_the_declared_roles_bind_nothing(full_config: dict[str, Any], principal: Any) -> None:
    """Say so when the declared roles have no effect on what the stdio caller may manage (#2079).

    The roles bound the management tools on the front door, and with auth on.
    With auth off in `egress` mode every management tool is allowed before the
    declared principal is consulted -- the long-standing auth-off behaviour --
    so a `viewer` stdio caller can reload, stop and start. That is unchanged
    here; what changes is that the operator is told.
    """
    from mcp_hangar.auth.config import parse_auth_config

    tool_access = full_config.get("tool_access")
    mode = tool_access.get("mode", "egress") if isinstance(tool_access, dict) else "egress"
    if parse_auth_config(typed_config(full_config).auth).enabled or mode == "front_door":
        return
    logger.warning(
        "stdio_principal_roles_not_enforced",
        principal_id=principal.id.value,
        roles=principal.metadata["roles"],
        detail=(
            "auth is disabled and tool_access.mode is egress, so every hangar_* management tool is "
            "allowed to this stdio caller whatever its roles"
        ),
        hint="set tool_access.mode: front_door, or auth.enabled: true, for the roles to bound what it may manage",
    )


def declared_stdio_principal(full_config: dict[str, Any]) -> Any:
    """The principal ``auth.stdio.principal`` declares, or None when it declares none (ADR-026).

    One construction for the gateway and for ``mcp-hangar approvals`` (#1778):
    the approval a stdio gateway records carries this principal's tenant, and a
    decision the CLI writes names it, so the two must be the same principal.
    """
    from mcp_hangar.auth.config import parse_auth_config
    from mcp_hangar.domain.value_objects import Principal, PrincipalId, PrincipalType

    declared = parse_auth_config(typed_config(full_config).auth).stdio
    if declared is None:
        return None
    return Principal(
        id=PrincipalId(declared.id),
        type=PrincipalType.USER,
        tenant_id=declared.tenant_id,
        metadata={"roles": list(declared.roles), "source": "auth.stdio.principal"},
    )


def _read_configuration(config_path: str | None, config_dict: dict[str, Any] | None) -> dict[str, Any]:
    """The configuration this boot runs, checked and with its process-wide sections applied.

    A file and a dict go through the same `apply_configuration` (#1415). What
    differs is only what a file has and a dict does not: something to read,
    and something to watch. Asking a dict for reload is refused rather than
    accepted: the watcher would be built with no file and do nothing, which is
    the silent drop this function exists to end.
    """
    if config_dict is None:
        return load_configuration(config_path, load_servers=False)

    if config_path is not None:
        # Both used to be accepted: the dict ran, and the file was what reload
        # watched, so the first reload replaced the dict's servers with the file's.
        raise ValueError("bootstrap() takes config_path or config_dict, not both")

    reload_config = config_dict.get("config_reload")
    if isinstance(reload_config, dict) and reload_config.get("enabled", True):
        raise ConfigurationError(
            "config_reload asks for a configuration file to be watched, and a config_dict has none. "
            "Set config_reload.enabled: false, or pass the configuration as config_path."
        )

    return apply_configuration(config_dict, source="config_dict", load_servers=False)


def bootstrap(
    config_path: str | None = None,
    config_dict: dict[str, Any] | None = None,
    stdio: bool = False,
) -> ApplicationContext:
    """Bootstrap the application.

    Initializes all components in correct order:
    1. Ensure data directory exists
    2. Initialize runtime (event bus, command bus, query bus)
    3. Initialize event store (for event sourcing)
    4. Initialize application context
    5. Register event handlers
    6. Register CQRS handlers
    7. Initialize sagas
    8. Load configuration and mcp_servers
    9. Initialize retry configuration
    10. Create MCP server with tools
    11. Create background workers (DO NOT START)
    12. Initialize discovery (if enabled, DO NOT START)

    Args:
        config_path: Optional path to config.yaml. Watched for reload.
        config_dict: Optional configuration dictionary, instead of a file. It
            is the whole configuration and is applied exactly as the same
            document read from a file would be: validated, interpolated, every
            section (#1415). No file is read, and relative paths resolve
            against the working directory, as a file's do.
        stdio: Whether this process serves over stdio. Only then is
            `auth.stdio.principal` read (ADR-026); over HTTP the block is ignored.

    Returns:
        Fully initialized ApplicationContext (components not started)

    Raises:
        ValueError: If both `config_path` and `config_dict` are given.
        ConfigurationError: If `config_dict` asks for something only a file
            can have (`config_reload`).
    """
    logger.info("bootstrap_start", config_path=config_path, has_config_dict=config_dict is not None)

    # First, before anything can publish: every event constructed after this
    # point carries the identity, and one constructed before it would carry a
    # different one -- two producers in one process.
    _init_instance_identity()

    # Before `load_config` below, which is where McpServer instances are
    # constructed and where they read the default publisher.
    init_metrics_publisher()
    init_l7_verdict_observer()

    # Load configuration early (needed for runtime rate-limit and event store config)
    # Read the configuration, but do not build the servers it declares yet.
    # Building one reaches for the runtime singleton, and the runtime takes the
    # storage backend at construction because it is frozen afterwards -- so
    # loading servers before the backend is selected leaves the gateway with the
    # in-memory config repository for the rest of its life, and every durable
    # half of the fleet then quietly does nothing.
    full_config = _read_configuration(config_path, config_dict)

    # The working directory's `data/`, for the relative defaults that still live
    # there. Not when the configuration puts the event store at an absolute path,
    # as the one `init` writes does: every client starts Hangar somewhere of its
    # own choosing, and an empty `data/` left in it, or a refusal to start in a
    # directory nobody can write, is what that path exists to avoid (#1772).
    if not Path(str((full_config.get("event_store") or {}).get("path", "data/events.db"))).is_absolute():
        _ensure_data_dir()

    # Initialize runtime and context. The rate_limit section (config > env > default)
    # is applied when the runtime singleton is first constructed.
    # The storage decision comes first, because `Runtime` is frozen once built
    # and its config/audit repositories are part of it. Selecting afterwards
    # would mean either mutating a frozen object or leaving those two on a
    # different backend than everything else.
    from .composition import set_persistence_backend
    from .persistence import (
        read_stored_groups,
        refuse_a_cluster_that_cannot_coordinate,
        refuse_local_modes_in_a_declared_cluster,
        restore_persisted_fleet,
        select_backend,
    )

    # Before the backend, because it reads configuration only: a cluster that
    # declares a child-process server is wrong whether or not its database is
    # reachable, and it should not be told about the database first.
    refuse_local_modes_in_a_declared_cluster(full_config)

    # Before the pin refusal below, which asks whether any caller can carry the
    # tenant those pins name: on stdio a declared principal carries one, and the
    # refusal has to know that before it answers (ADR-026).
    _declare_stdio_principal(full_config, stdio=stdio)

    # Same reason, same place: pins addressed to a tenant no caller can carry
    # are wrong before any of them is parsed, and the operator should hear it
    # from the file rather than from an audit (#902).
    from .pinning import refuse_pins_that_no_caller_can_match

    refuse_pins_that_no_caller_can_match(full_config)

    _backend = select_backend(full_config)
    set_persistence_backend(_backend)
    refuse_a_cluster_that_cannot_coordinate(full_config)

    runtime = get_runtime(rate_limit=full_config.get("rate_limit"), persistence_backend=_backend)
    init_context(runtime)
    # Read at scrape time, so it covers every way a server comes to hold a
    # policy -- including recovery and the peer tail, which run below (#1562).
    from ...metrics import read_l7_policies_from

    read_l7_policies_from(runtime.repository)

    # Now the servers, with a runtime that knows where it persists.
    load_config(full_config.get("mcp_servers", {}))

    # After they are loaded, so the warning describes a fleet that exists. These
    # upstreams are outside the SSRF policy on purpose; the operator just had no
    # way to find that out from anywhere but the source (#903).
    from .unguarded_endpoints import warn_about_endpoints_the_ssrf_policy_does_not_cover

    warn_about_endpoints_the_ssrf_policy_does_not_cover(full_config)

    # Initialize observability (tracing, audit export) early
    init_observability(full_config)

    if _backend is not None:
        # The metric history store is reached through a module-level accessor
        # rather than passed around, so a selected backend has to install it
        # here. Note what the accessor's own docstring says production should do
        # and nobody did: without this, the default is an in-memory store, so
        # metric history has never survived a restart.
        from ...infrastructure.persistence.metrics_history_store import set_metrics_history_store

        set_metrics_history_store(_backend.metrics_history_store())

    # Initialize event store for event sourcing
    init_event_store(runtime, full_config)

    # Initialize event handlers
    init_event_handlers(runtime)
    # Strictly after the handlers exist. Sweeping before them delivers a crash's
    # leftovers to an empty handler table and marks them delivered anyway.
    recover_undelivered_events(runtime)

    # The tailer's cursor is taken here, and the order with the line below is
    # load-bearing: head first, then snapshot. An event that lands between the
    # two is then delivered by the tail rather than falling in the gap between
    # "not in the snapshot yet" and "before my cursor".
    init_event_tailer(runtime)

    # And the fleet itself. After the event store, because each restored server
    # replays its own stream to get its lifecycle state back; before anything
    # serves, because a gateway that answers "no such server" for the first few
    # seconds after every restart is a gateway that lost its fleet.
    stored_groups = read_stored_groups(runtime)
    restore_persisted_fleet(runtime)
    # A restored server is outside its group until this has run, and the group's
    # stored policy is replayed by `load_components` below. Nothing serves until
    # `bootstrap` returns, so no call or listing sees either gap (#2172).
    if stored_groups is not None:
        restore_stored_groups(stored_groups, runtime.repository)

    # And the withdrawals decided before this replica existed. After the tailer
    # for the same head-then-snapshot reason, and after the fleet so the servers
    # a withdrawal names are already here (#1165).
    from .withdrawals import restore_runtime_withdrawals, wire_withdrawal_overlay

    wire_withdrawal_overlay()
    restore_runtime_withdrawals(runtime)

    # And the pins the configuration declares, recorded in the log (#1800): what
    # is new or changed since the log last heard of it. After the withdrawals so
    # the log is in the state the rest of boot reads, and fault-barriered because
    # a ledger that cannot be written must not stop a gateway from serving.
    from .pin_ledger import record_configured_pins

    record_configured_pins(runtime.event_bus)

    # Initialize CQRS (base handlers; discovery handlers registered after DiscoveryRegistry is created)
    init_cqrs(runtime, config_path)
    # What `/config/diff` and `/config/backup` act on: the file this gateway runs on (#1652).
    set_running_config_path(config_path)
    # Initialize saga with persistence
    init_saga(full_config)

    # And the starts of the members a group started while the file loaded, which
    # no handler was subscribed to hear (#2257). After the withdrawals and pins,
    # so the projection they reach is governed as any start's is, and after the
    # sagas, so the groups hear them too.
    from ...application.group_events import publish_member_starts

    publish_member_starts(runtime.event_bus, GROUPS.values())

    # The command bus's rate limit: the budget every caller shares, config.yaml
    # over env, and `rate_limit.per_caller`, each caller's own under it (#1471).
    from ...bootstrap.runtime import install_command_bus_rate_limit

    shared, per_caller = install_command_bus_rate_limit(runtime, full_config)

    logger.info(
        "security_config_loaded",
        rate_limit_rps=shared.requests_per_second,
        burst_size=shared.burst_size,
        per_caller_rps=per_caller.requests_per_second if per_caller is not None else None,
        per_caller_burst=per_caller.burst_size if per_caller is not None else None,
    )

    # Deprecation warning for legacy license key env var
    if os.environ.get("HANGAR_LICENSE_KEY"):
        warnings.warn(
            "HANGAR_LICENSE_KEY is deprecated and has no effect. All features are now available under the MIT license.",
            DeprecationWarning,
            stacklevel=1,
        )

    # Load optional auth / approval components unconditionally
    components = load_components(
        stdio=stdio,
        config=full_config,
        event_bus=runtime.event_bus,
        event_publisher=lambda event: runtime.event_bus.publish(event),
        # The store `init_event_store` just configured, not a second one. The
        # `event_sourcing` auth driver calls `read_stream`, `get_stream_version`
        # and `list_streams` -- the port's API -- and used to be handed a legacy
        # in-memory store that has none of the three.
        event_store=runtime.event_bus.event_store,
    )

    # Wire optional components with null fallbacks
    auth_components = components.auth_components if components.auth_components is not None else NullAuthComponents()

    init_auth_cqrs(runtime, auth_components)

    # Wire auth components onto the global application context so the API
    # permission guard (`_check_permission`, server/api/mcp_servers.py) can reach
    # the authz middleware. `init_context()` ran earlier with no auth_components,
    # so without this the guard reads `auth_components=None`, finds
    # `authz_middleware is None`, and fail-OPENs (returns early) -- disabling RBAC
    # enforcement entirely (any authenticated principal passes every check). (SECURITY)
    get_context().auth_components = auth_components

    # Initialize retry configuration
    init_retry_config(full_config)

    # Initialize truncation system
    init_truncation(full_config)

    # Initialize hot-loading components
    load_handler, unload_handler = init_hot_loading(runtime, full_config)

    # Create the MCP server the CLI serves (tools + modern protocol surface).
    mcp_server = build_serving_mcp_server()

    # Wire the ADR-014 governed task-relay serving surface. This HTTP-serve path
    # builds FastMCP directly (not via MCPServerFactory), so without this call
    # ctx.governed_task_store stays None and every upstream task handle is
    # rejected TaskRelayNotSupported regardless of the kill-switch. Kill-switch
    # defaults True (reactivated 2026-07-28 once the SEP-2663 wire was actually
    # served -- see ServerConfig.relay_tasks_enabled). Set
    # relay_tasks_enabled: false in config to restore the relay-only stance.
    from ...fastmcp_server.task_relay_wiring import (
        advertise_tasks_capability,
        enable_governed_task_relay,
    )

    relay_tasks_enabled = bool(full_config.get("relay_tasks_enabled", True))
    enable_governed_task_relay(mcp_server, relay_tasks_enabled=relay_tasks_enabled)
    advertise_tasks_capability(mcp_server, relay_tasks_enabled=relay_tasks_enabled)

    # Wire log buffers to mcp_servers after configuration populates the shared repository.
    init_log_buffers(runtime.repository.get_all())

    # Before the workers and the orchestrator, which ask it whether they may
    # run. Created here and started by lifecycle: holding the lease before the
    # loops it gates exist would mean being the manager with nothing to manage.
    # A tenure's start asks for a claim pass, run on the claim timer's thread (#2171).
    from .file_claims import install_file_claims, request_claim_pass

    init_lease_keeper(full_config, on_acquired=request_claim_pass)

    # Create background workers (not started)
    workers: list[WorkerLike] = create_background_workers(config=full_config)
    # The rows of the servers the file declares are claimed before anything is
    # served, after a reload, and by the lease holder (#2171).
    claim_worker = install_file_claims(runtime)
    if claim_worker is not None:
        workers.append(claim_worker)

    # Add config reload worker if enabled
    reload_config = full_config.get("config_reload", {})
    if reload_config.get("enabled", True):  # Enabled by default
        from ...gc import ConfigReloadWorker

        config_reload_worker = ConfigReloadWorker(
            config_path=config_path,
            command_bus=runtime.command_bus,
            interval_s=reload_config.get("interval_s", 5),
            use_watchdog=reload_config.get("use_watchdog", True),
        )
        # ConfigReloadWorker has .start() and .stop() compatible with BackgroundWorker
        workers.append(config_reload_worker)
        logger.info("config_reload_worker_created")

    # Initialize discovery (not started)
    discovery_orchestrator = None
    discovery_config = full_config.get("discovery", {})
    if discovery_config.get("enabled", False):
        discovery_orchestrator = create_discovery_orchestrator(full_config)
    if discovery_orchestrator is not None:
        # A server a reload removes is forgotten by discovery too (#2222).
        forget_what_a_reload_removes(runtime.event_bus, runtime.repository, discovery_orchestrator)

    # Create DiscoveryRegistry and register CQRS handlers
    discovery_registry = None
    if discovery_orchestrator is not None:
        from ...application.commands.discovery_handlers import register_discovery_handlers
        from ...application.discovery.discovery_registry import DiscoveryRegistry
        from ...infrastructure.discovery.registry import create_source

        discovery_registry = DiscoveryRegistry(orchestrator=discovery_orchestrator)
        register_discovery_handlers(runtime.command_bus, discovery_registry, source_factory=create_source)
        _register_configured_sources(discovery_registry, full_config)
        logger.info("discovery_registry_created")

    # Log ready state
    mcp_server_ids = runtime.repository.get_all_ids()
    group_ids = list(GROUPS.keys())
    logger.info(
        "bootstrap_complete",
        mcp_servers=mcp_server_ids,
        groups=group_ids,
        discovery_enabled=discovery_orchestrator is not None,
        auth_enabled=auth_components.enabled,
    )

    context = ApplicationContext(
        runtime=runtime,
        mcp_server=mcp_server,
        background_workers=workers,
        discovery_orchestrator=discovery_orchestrator,
        auth_components=auth_components,
        config=full_config,
        load_mcp_server_handler=load_handler,
        unload_mcp_server_handler=unload_handler,
        discovery_registry=discovery_registry,
        approval_service=components.approval_service,
        saga_manager=get_saga_manager(),
    )

    # Update application context for tools to access
    ctx = get_context()
    ctx.groups = GROUPS  # Wire shared GROUPS dict so API reads/writes use same instance
    ctx.load_mcp_server_handler = load_handler
    ctx.unload_mcp_server_handler = unload_handler
    ctx.discovery_orchestrator = discovery_orchestrator
    ctx.discovery_registry = discovery_registry
    ctx.full_config = full_config  # Store for config round-trip serialization
    if components.approval_service is not None:
        ctx.approval_gate = components.approval_service
        # The SEP-1865 `ui://` consent, which the guard mandates and could not
        # satisfy until now: an allowlisted ui:// resource was denied for want of
        # anyone to ask (#1048). Attached here because the gate is an adapter
        # over the approval service, which does not exist earlier.
        from ...approvals.consent import ApprovalConsentGate
        from ...domain.services.ui_resource_guard import get_ui_resource_guard

        get_ui_resource_guard().attach_consent_gate(ApprovalConsentGate(components.approval_service))

    # Last gate before the process serves: every subsystem this configuration
    # asks for must be reachable on the path this process actually took. Placed
    # here because `bootstrap()` is the funnel every entry point goes through --
    # `serve`, `serve --http` and the facade all land in it -- so a subsystem
    # wired on one path and not another cannot start quietly (#678). Checks the
    # singleton context, the same object the executor and the REST routes read.
    enforce_subsystem_reachability(full_config, ctx)

    return context


# Backward compatibility aliases with underscore prefix
_init_event_store = init_event_store
_init_event_handlers = init_event_handlers
_init_cqrs = init_cqrs
_init_saga = init_saga
_init_retry_config = init_retry_config
_init_truncation = init_truncation
_init_hot_loading = init_hot_loading
_init_observability = init_observability
_register_all_tools = register_all_tools
_create_background_workers = create_background_workers
_create_discovery_orchestrator = create_discovery_orchestrator

# Backward compatibility: auth shims for existing code and tests that
# import these names from bootstrap.__init__.
_auth_compat_exports = get_auth_compat_exports()
AuthComponents = _auth_compat_exports.AuthComponents
NullAuthComponents = _auth_compat_exports.NullAuthComponents
bootstrap_auth = _auth_compat_exports.bootstrap_auth
parse_auth_config = _auth_compat_exports.parse_auth_config
_auth_available = _auth_compat_exports.auth_available


# Re-export for backward compatibility
__all__ = [
    "ApplicationContext",
    "ServerComponents",
    "SubsystemRequirement",
    "bootstrap",
    "build_serving_mcp_server",
    "check_subsystem_reachability",
    "collect_subsystem_requirements",
    "enforce_subsystem_reachability",
    "load_components",
    "GC_WORKER_INTERVAL_SECONDS",
    "HEALTH_CHECK_INTERVAL_SECONDS",
    # Initialization functions (with and without underscore prefix)
    "init_cqrs",
    "init_auth_cqrs",
    "init_event_handlers",
    "init_event_store",
    "init_hot_loading",
    "init_log_buffers",
    "init_observability",
    "init_retry_config",
    "init_saga",
    "init_truncation",
    "shutdown_observability",
    "create_background_workers",
    "create_discovery_orchestrator",
    "register_all_tools",
    "_ensure_data_dir",
    "_init_cqrs",
    "_init_event_handlers",
    "_init_event_store",
    "_init_hot_loading",
    "_init_observability",
    "_init_retry_config",
    "_init_saga",
    "_init_truncation",
    "_create_background_workers",
    "_create_discovery_orchestrator",
    "_register_all_tools",
    "_auto_add_volumes",
    # Backward compatibility: auth shims
    "AuthComponents",
    "NullAuthComponents",
    "bootstrap_auth",
    "parse_auth_config",
    "_auth_available",
]
