"""McpServer aggregate root - the main domain entity."""

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from ..._sdk_compat import HANDSHAKE_PROTOCOL_VERSIONS, is_modern_protocol_version
from ...errors import OTHER_ERROR_TYPE, bounded_error_type
from ...logging_config import get_logger
from ...protocol import (
    HANGAR_CLIENT_INFO,
    SESSION_TERMINATED_REASON,
    SUPPORTED_PROTOCOL_VERSION,
    UNSUPPORTED_PROTOCOL_VERSION_CODE,
)

if TYPE_CHECKING:
    from ..policies.egress_l7 import L7Policy

from ...lock_hierarchy import LockLevel, TrackedLock
from ..contracts.l7_verdict_observer import L7Verdict, L7VerdictKind, get_default_l7_verdict_observer
from ..contracts.launcher import TransportClient
from ..contracts.log_buffer import IMcpServerLogBuffer
from ..contracts.metrics_publisher import IMetricsPublisher, get_default_metrics_publisher
from ..contracts.startup_observer import get_startup_observer
from ..events import (
    DEGRADED_BY_HEALTH_CHECKS,
    OUTCOME_INPUT_REQUIRED,
    OUTCOME_SUCCESS,
    STOPPED_BY_GIVING_UP,
    CapabilityViolationDetected,
    DomainEvent,
    EgressPolicyEnforced,
    EgressPolicyViolationObserved,
    HealthCheckFailed,
    HealthCheckPassed,
    McpServerCapabilityQuarantined,
    McpServerDegraded,
    McpServerIdleDetected,
    McpServerStarted,
    McpServerStateChanged,
    McpServerStopped,
    McpServerUpdated,
    ToolInvocationCompleted,
    ToolInvocationFailed,
    ToolInvocationRequested,
)
from ..exceptions import (
    CannotStartMcpServerError,
    CapabilityBlockedError,
    ClientError,
    EgressPolicyApprovalRequiredError,
    EgressPolicyDeniedError,
    InvalidStateTransitionError,
    McpServerNotHereError,
    McpServerNotReadyError,
    McpServerStartError,
    ParamHeaderRefusedError,
    ResponseTooLarge,
    ToolDefinitionChangedError,
    ToolInvocationError,
    ToolNotFoundError,
    UpstreamPeerKeyMismatchError,
)
from ..security.argument_redaction import redact_arguments, redact_http_headers
from ..security.server_output_redaction import server_output_redactor
from ..services.error_diagnostics import collect_startup_diagnostics
from ..value_objects import CorrelationId, HealthCheckInterval, IdleTTL, McpServerId, McpServerMode, McpServerState
from ..value_objects.capabilities import McpServerCapabilities, ViolationSeverity, ViolationType
from ..value_objects.peer_identity import PeerIdentity, connection_declaration
from ..value_objects.provenance import DiscoveryOrigin, Provenance, source_of_discovered_description
from ..value_objects.refusal import without_refusal_keys
from ..value_objects.tool_digest import JudgedTool
from .aggregate import AggregateRoot
from .health_tracker import HealthTracker
from .mcp_server_config import McpServerConfig
from .session_renewal import SessionRenewal
from .tool_catalog import ToolCatalog, ToolSchema

logger = get_logger(__name__)

#: The health-check interval a server has when its config says nothing about it.
_DEFAULT_HEALTH_CHECK_INTERVAL_S = 60


# SUPPORTED_PROTOCOL_VERSION / HANGAR_CLIENT_INFO live in the leaf `protocol`
# module (re-exported above) so the transport clients can share them without a
# domain -> transport import. Re-export keeps existing import sites working.

# JSON-RPC "method not found". A stateless MCP server (SEP-2575) removed the
# `initialize` handler and answers with this code; we treat it as "this upstream
# is stateless, skip the handshake" rather than a startup failure.
_JSONRPC_METHOD_NOT_FOUND = -32601

#: The last of a process's stderr kept beside its log, to take a start error's suggestion from.
_STDERR_TAIL_LINES = 50
_STDERR_TAIL_CHARS = 2000

#: How long the ``server/discover`` probe waits before reading the upstream as
#: legacy: the SDK client's ``DISCOVER_TIMEOUT_SECONDS`` (#2009).
_DISCOVER_TIMEOUT_S = 10.0

#: The enforcement modes that refuse a server serving a tool outside its
#: `expected_tools`: it serves nothing, and goes DEAD for a capability block
#: (`DEAD_CAPABILITY_BLOCKED`). `quarantine` is documented to stop a server
#: serving new requests, and does.
_REFUSING_MODES = frozenset({"block", "quarantine"})


# Why a server is DEAD (#1361). Each means it failed and is not running, and
# the health worker, the recovery saga and the GC leave it there. They differ
# in what may start it again:
#
# - DEAD_GIVEN_UP: the recovery saga ran out of retries. A deliberate start
#   revives it, and so does a call that names it once its backoff has passed.
#   A group never routes a call to it.
# - DEAD_CAPABILITY_BLOCKED: block or quarantine mode found a tool outside its
#   `expected_tools`. Only a deliberate start revives it, and that start checks
#   the tools again. A group never routes a call to it, and a call naming it is
#   refused.
# - DEAD_CRASHED, DEAD_START_FAILED: any call starts it again once its backoff
#   has passed, including one a group routes to it.
#
# Deliberate starts, which revive any of them: hangar_start, the REST start and
# StartMcpServerCommand; a group's start_all and add_member(auto_start);
# hangar_warm naming the server; and the deprecated failover saga starting the
# backup it was configured with, which nothing in Hangar configures (#2092).
# Bulk warm-ups -- the front door's at boot, hangar_warm() with no names -- skip
# every DEAD server, and hangar_tools lists one without starting it.
#
# `dead_status()` reports the reason, with when the server went DEAD, to
# hangar_details, hangar_list, hangar_status and the REST server endpoints
# (#1418). The values are part of that API: rename none of them.
DEAD_GIVEN_UP = "given_up"
DEAD_CRASHED = "crashed"
DEAD_START_FAILED = "start_failed"
DEAD_CAPABILITY_BLOCKED = "capability_blocked"

#: Why-dead reasons a group does not route a call to.
DEAD_NOT_ROUTED_BY_GROUPS = frozenset({DEAD_GIVEN_UP, DEAD_CAPABILITY_BLOCKED})
#: Why-dead reasons a call does not revive: only a deliberate start does.
DEAD_NOT_REVIVED_BY_CALLS = frozenset({DEAD_CAPABILITY_BLOCKED})
#: Every why-dead reason. `dead_status()` reports one of these, or `DEAD_UNKNOWN`.
DEAD_REASONS = frozenset({DEAD_GIVEN_UP, DEAD_CRASHED, DEAD_START_FAILED, DEAD_CAPABILITY_BLOCKED})
#: What `dead_status()` reports for a DEAD server whose reason is not one of
#: `DEAD_REASONS`: one restored from a record written before the reason was kept.
DEAD_UNKNOWN = "unknown"


@dataclass(frozen=True)
class DeadStatus:
    """Why a server is DEAD, since when, and when a call may start it again (#1418).

    What the read surfaces report. Every field is a bounded value or a time,
    never text an upstream sent.

    Attributes:
        reason: One of `DEAD_REASONS`, or `DEAD_UNKNOWN`.
        since: When it went DEAD, in epoch seconds; None if that was not recorded.
        retry_allowed_at: When its backoff has ended at the latest, jitter
            included, in epoch seconds. From then on a call is not refused for
            backoff; it may be earlier. A time in the past means a call may
            start it now. None when no call starts it (`DEAD_NOT_REVIVED_BY_CALLS`)
            or no failure is recorded, so no backoff applies.
    """

    reason: str
    since: float | None
    retry_allowed_at: float | None

    @property
    def revived_by_call(self) -> bool:
        """Whether a call may start it again, or only a deliberate start."""
        return self.reason not in DEAD_NOT_REVIVED_BY_CALLS


# Valid state transitions. DEAD -> INITIALIZING is the way out of DEAD, through
# `ensure_ready()`.
VALID_TRANSITIONS = {
    McpServerState.COLD: {McpServerState.INITIALIZING},
    McpServerState.INITIALIZING: {
        McpServerState.READY,
        McpServerState.DEAD,
        McpServerState.DEGRADED,
    },
    McpServerState.READY: {
        McpServerState.COLD,
        McpServerState.DEAD,
        McpServerState.DEGRADED,
    },
    # DEAD: the recovery saga ran out of retries (`give_up`).
    McpServerState.DEGRADED: {McpServerState.INITIALIZING, McpServerState.COLD, McpServerState.DEAD},
    McpServerState.DEAD: {McpServerState.INITIALIZING, McpServerState.DEGRADED},
}


def _tool_call_params(
    tool_name: str,
    arguments: dict[str, Any],
    progress_token: str | None,
    upstream_input: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The upstream ``tools/call`` params; ``_meta.progressToken`` only when asked (#883).

    A SEP-2322 retry adds its ``inputResponses`` and ``requestState`` as sent
    (#2313); nothing else of *upstream_input* can replace a key set here.
    A helper so the branch stays out of ``invoke_tool`` (CC baseline 18).
    """
    params: dict[str, Any] = {
        key: value for key, value in (upstream_input or {}).items() if key in ("inputResponses", "requestState")
    }
    params.update({"name": tool_name, "arguments": arguments})
    if progress_token is not None:
        params["_meta"] = {"progressToken": progress_token}
    return params


def _rpc_error_code(error: dict[str, Any]) -> int | None:
    """An upstream JSON-RPC error's code, or None when it is not an integer.

    The spec's code is an integer. Anything else the upstream sent in its place
    is not copied.
    """
    code = error.get("code")
    return code if type(code) is int else None


#: The errors a transport client makes up itself when a request gets no JSON-RPC
#: answer, as text for the caller. The HTTP client's `HTTP error: <status>` is the other one.
_TRANSPORT_FAILURES = {
    "reader_died": "the server closed its output before it answered",
    "client_closed": "the connection was closed before the server answered",
    "Session terminated": "the server ended the session",
    "SSE response did not contain valid JSON-RPC response": "the server's answer was not valid JSON-RPC",
}


def _transport_failure(error: dict[str, Any]) -> str | None:
    """What the transport reports in *error*, or None when the text is the server's own.

    Matched whole, so a server that sends one of these messages has only that
    fixed text repeated.
    """
    message = str(error.get("message", ""))
    if re.fullmatch(r"HTTP error: \d{3}", message):
        return message
    if message.startswith("Invalid JSON response: "):
        return "the server's answer was not valid JSON"
    return _TRANSPORT_FAILURES.get(message)


#: JSON-RPC ``MissingRequiredClientCapabilityError`` (SEP-2575): the request
#: needs a capability the client did not declare.
_MISSING_REQUIRED_CLIENT_CAPABILITY = -32021

#: How much of an upstream's ``-32021`` message is kept for the caller (#2315).
_MISSING_CAPABILITY_MESSAGE_LIMIT = 500


def _missing_capability_error(error: dict[str, Any]) -> dict[str, Any] | None:
    """An upstream's ``-32021`` as its code, message and ``requiredCapabilities``; None for anything else (#2315).

    Whether the caller is shown it is the front door's decision, made against
    what that caller declared. Only the fields the spec gives the error are
    kept: any other ``data`` the upstream sent is dropped. An error without a
    string message or an object of required capabilities is None.
    """
    if _rpc_error_code(error) != _MISSING_REQUIRED_CLIENT_CAPABILITY:
        return None
    message = error.get("message")
    data = error.get("data")
    required = data.get("requiredCapabilities") if isinstance(data, dict) else None
    if not isinstance(message, str) or not isinstance(required, dict):
        return None
    return {
        "code": _MISSING_REQUIRED_CLIENT_CAPABILITY,
        "message": message[:_MISSING_CAPABILITY_MESSAGE_LIMIT],
        "data": {"requiredCapabilities": required},
    }


def _served_peer_spki(client: Any) -> str | None:
    """The key pin of the connection that served *client*'s last call on this thread, if it has one (ADR-030 §6)."""
    served = getattr(client, "served_peer_spki", None)
    value = served() if callable(served) else None
    return value if isinstance(value, str) else None


def _rpc_error_type(error: dict[str, Any]) -> str:
    """``ToolInvocationFailed.error_type`` for an upstream JSON-RPC error: its code, or ``_OTHER``.

    ``error_type`` is the bounded classifier that summary logs, the security log
    and audit records carry (GHSA-qwq2-7g49-jxc6).
    """
    code = _rpc_error_code(error)
    return str(code) if code is not None else OTHER_ERROR_TYPE


#: The two reasons `ensure_ready()` gives a call it will not start the server
#: for. The batch executor codes such a refusal by them, the way its own check
#: codes the same two conditions (#1446).
START_REFUSED_NOT_REVIVED_BY_CALLS = "a capability block is not revived by a call; start it explicitly"
START_REFUSED_IN_BACKOFF = "backoff not elapsed"


def _start_refusal(reason: str, time_left: float) -> str:
    """What `ensure_ready()` tells a caller it would not start the server for."""
    if reason == "not_revived_by_calls":
        return START_REFUSED_NOT_REVIVED_BY_CALLS
    return f"{START_REFUSED_IN_BACKOFF}, retry in {time_left:.1f}s"


#: How many `tools/list` pages are followed before the rest is left unlisted (#1804).
MAX_TOOLS_LIST_PAGES = 50


def _list_all_tools(call_page: Callable[[dict[str, Any]], dict[str, Any]], mcp_server_id: str) -> dict[str, Any]:
    """Run an upstream's `tools/list` to its last page and return it as one response (#1804).

    `call_page(params)` makes one `tools/list` call. An upstream that paginates
    returns a `nextCursor`; only the first page used to be read, so a tool on
    page two was neither listed, nor pinned, nor checked for drift. The pages
    are joined into the first response's `tools`, `nextCursor` removed. An
    error on any page is returned as that page's response, so the caller fails
    as it does for a failed single call. A repeated cursor, or more than
    `MAX_TOOLS_LIST_PAGES` pages, ends the walk with a warning: a tool left
    unlisted is not served, which is the safe side.
    """
    response = call_page({})
    tools: list[Any] = []
    seen: set[str] = set()
    pages = 0
    while True:
        result = response.get("result")
        if not isinstance(result, dict):
            return response
        tools.extend(result.get("tools") or [])
        cursor = result.get("nextCursor")
        pages += 1
        if not isinstance(cursor, str) or not cursor:
            break
        if cursor in seen or pages >= MAX_TOOLS_LIST_PAGES:
            logger.warning(
                "tools_list_pagination_stopped",
                mcp_server_id=mcp_server_id,
                pages=pages,
                reason="repeated_cursor" if cursor in seen else "page_limit",
            )
            break
        seen.add(cursor)
        response = call_page({"cursor": cursor})
        if "result" not in response:
            return response
    joined: dict[str, Any] = dict(response)
    joined["result"] = {k: v for k, v in response["result"].items() if k != "nextCursor"} | {"tools": tools}
    return joined


#: How long a call waits for another call's renewal of the session, without a timeout of its own.
_RENEWAL_WAIT_S = 30.0


def _session_of(client: Any) -> object | None:
    """The session *client* has now; None for a transport that has none."""
    return client.session if getattr(type(client), "binds_calls_to_session", False) is True else None


def _send(client: Any, method: str, params: dict[str, Any], session: object | None, **timeout: float | None) -> Any:
    """``client.call``, for *session* alone when the transport has sessions."""
    if session is None:
        return client.call(method, params, **timeout)
    return client.call(method, params, session=session, **timeout)


class McpServer(AggregateRoot):
    """
    McpServer aggregate root.

    Manages the complete lifecycle of an MCP mcp_server including:
    - State machine with valid transitions
    - Health tracking and circuit breaker logic
    - Tool catalog management
    - Process/client management

    All public operations are thread-safe using internal locking.
    """

    def __init__(
        self,
        mcp_server_id: str,
        mode: str | McpServerMode,  # Accept both string and enum
        command: list[str] | None = None,
        image: str | None = None,
        endpoint: str | None = None,
        env: dict[str, str] | None = None,
        idle_ttl_s: int | IdleTTL = 300,  # Accept both int and value object
        health_check_interval_s: int
        | HealthCheckInterval
        | None = None,  # None: not declared, 60 s and the worker's pace
        max_consecutive_failures: int = 3,
        # This server's own read limit on one upstream response (#1613); None
        # reads with the process-wide `execution.max_response_bytes`.
        max_response_bytes: int | None = None,
        # Container-specific options
        volumes: list[str] | None = None,
        build: dict[str, str] | None = None,
        resources: dict[str, str] | None = None,
        network: str = "none",
        read_only: bool = True,
        user: str | None = None,  # UID:GID or username
        container_command: list[str] | None = None,  # Override container entrypoint
        container_args: list[str] | None = None,  # Arguments for container command
        description: str | None = None,  # Description/preprompt for AI models
        # Pre-defined tools (allows visibility before mcp_server starts)
        tools: list[dict[str, Any]] | None = None,
        # HTTP transport options (for remote mode)
        auth: dict[str, Any] | None = None,  # Authentication config
        tls: dict[str, Any] | None = None,  # TLS config
        http: dict[str, Any] | None = None,  # HTTP transport config
        # `legacy` never probes `server/discover`: always the initialize handshake (#2009).
        upstream_protocol: str = "auto",
        # Dependencies
        metrics_publisher: IMetricsPublisher | None = None,
        log_buffer: IMcpServerLogBuffer | None = None,
        # Capability declarations (Phase 38)
        capabilities: McpServerCapabilities | None = None,
        # L7 egress policy (MCPEgressPolicy); None = no enforcement
        l7_policy: "L7Policy | None" = None,
        # SSRF provenance policy for a remote endpoint (see below).
        provenance: Provenance = Provenance.HUMAN,
        runtime_addresses: frozenset[str] | None = None,
        # Whether the connect-time SSRF guard applies to this server. On only for
        # endpoints the registration check guarded (created through the command
        # handler); off for config-file / directly-built servers so an
        # intentionally private endpoint is not newly refused at connect.
        enforce_ssrf: bool = False,
        # For a DISCOVERY server, the source that registered it and the
        # definition it reported (#2106); None for everything else.
        discovered_as: DiscoveryOrigin | None = None,
        # The only names a subprocess server takes from the gateway's own
        # environment; None inherits it as the launcher's filters allow. Set for
        # a server loaded from the registry, whose author is not the operator.
        inherit_env_names: frozenset[str] | None = None,
    ):
        super().__init__()

        # Identity
        self._id = McpServerId(mcp_server_id)

        # Mode - normalize to McpServerMode enum (container -> docker)
        self._mode = McpServerMode.normalize(mode)

        self._description = description

        # Configuration - normalize to value objects
        self._command = command
        self._image = image
        self._endpoint = endpoint
        self._env = env or {}
        self._inherit_env_names = None if inherit_env_names is None else frozenset(inherit_env_names)
        self._max_response_bytes = max_response_bytes
        self._upstream_protocol = upstream_protocol

        # Idle TTL - normalize to value object
        if isinstance(idle_ttl_s, IdleTTL):
            self._idle_ttl = idle_ttl_s
        else:
            self._idle_ttl = IdleTTL(idle_ttl_s)

        # Health check interval - normalize to value object
        # Whether the config declared one. A server that did not is checked at the
        # health-check worker's own pace; one that did is checked at its own (#1686).
        self._health_check_interval_declared = health_check_interval_s is not None
        if isinstance(health_check_interval_s, HealthCheckInterval):
            self._health_check_interval = health_check_interval_s
        else:
            self._health_check_interval = HealthCheckInterval(
                60 if health_check_interval_s is None else health_check_interval_s
            )

        # Container-specific configuration
        self._volumes = volumes or []
        self._build = build  # {"dockerfile": "...", "context": "..."}
        self._resources = resources or {"memory": "512m", "cpu": "1.0"}
        self._network = network
        self._read_only = read_only
        self._user = user
        self._container_command = container_command  # Override container entrypoint
        self._container_args = container_args  # Arguments for container command

        # HTTP transport configuration (for remote mode)
        self._auth_config = auth
        self._tls_config = tls
        # Parsed here as well as at load, so a server built any other way is held
        # to the same declaration (ADR-030 §4).
        self._peer_identity = PeerIdentity.from_tls(tls)
        self._http_config = http
        # What the live client was built from, read only while there is one, so
        # an in-place update is not mistaken for what the connection uses (§8).
        self._starting_with: tuple[str | None, str] | None = None
        self._connected_with: tuple[str | None, str] | None = None
        # Set once this copy is replaced in the fleet: it serves nothing again.
        self._retired = False

        # SSRF policy for a remote endpoint, carried to the transport so the
        # connect-time re-check (DNS-rebinding defence) applies the SAME policy
        # the registration-time `validate_no_ssrf` used. `validate_no_ssrf` runs
        # once, when the server is registered; the client that actually connects
        # is created lazily on first use (and rebuilt from a snapshot after a
        # restart), so these have to travel with the aggregate to reach it.
        # HUMAN + None is the strict default: a construction path that does not
        # set them (a config-file server, an older snapshot) gets the human
        # policy, which is the safe direction to fail.
        self._provenance = provenance
        self._runtime_addresses = runtime_addresses
        self._enforce_ssrf = enforce_ssrf
        self._discovered_as = discovered_as if provenance is Provenance.DISCOVERY else None

        # Dependencies (Dependency Inversion Principle)
        self._metrics_publisher = metrics_publisher or get_default_metrics_publisher()
        self._log_buffer = log_buffer

        # Capability declarations (Phase 38)
        self._capabilities = capabilities

        # L7 egress policy (MCPEgressPolicy). None means no L7 enforcement; when
        # set, invoke_tool evaluates every tool call against it.
        self._l7_policy = l7_policy
        if l7_policy is not None:
            self._record_l7_policy_set()

        # State
        self._state = McpServerState.COLD
        # Why it is DEAD, while it is: one of the DEAD_* constants.
        self._dead_reason: str | None = None
        # When it went DEAD, while it is: the time of the event that moved it.
        self._dead_at: float | None = None
        self._health = HealthTracker(max_consecutive_failures=max_consecutive_failures)
        self._tools = ToolCatalog()
        # Typed by the port rather than Any: the domain's whole use of a launched
        # connection is is_alive/close/call, and until TransportClient existed the
        # real type lived in a comment where nothing could check it.
        self._client: TransportClient | None = None
        self._meta: dict[str, Any] = {}
        self._last_used: float = 0.0

        # Pre-load tools from configuration (allows visibility before start).
        #
        # A statically-configured `tools:` list is a PRE-START VISIBILITY
        # PROJECTION only. On start, the provider's dynamic `tools/list` is
        # authoritative and REPLACES this projection (see
        # _perform_mcp_handshake). A statically-listed tool that the provider
        # does not return will be uncallable and raise ToolNotFoundError at
        # invocation. We retain the predefined names so start can warn on any
        # unconfirmed static tool (observability only -- no behavior change).
        self._tools_predefined = False
        self._tools_predefined_names: frozenset[str] = frozenset()
        if tools:
            self._tools.update_from_list(tools)
            self._tools_predefined = True
            self._tools_predefined_names = frozenset(self._tools.list_names())

        # Concurrent startup coordination
        # _ready_event is set initially (no one waiting). Cleared when a thread
        # begins startup (INITIALIZING), set again on success or failure.
        self._ready_event = threading.Event()
        self._ready_event.set()
        self._start_error: Exception | None = None
        #: Redacts what the process started last prints; set when one is started.
        self._redact_output = self._output_redactor()

        # Tool refresh deduplication
        # Prevents concurrent invoke_tool() calls from issuing duplicate
        # tools/list RPCs when the tool is not yet in the catalog.
        self._refresh_in_progress = False

        #: The upstream session `_tools` was listed on, swapped with it under the
        #: lock (#2528): a call checked against the one is sent only on the other.
        self._session: object | None = None
        self._session_renewal = SessionRenewal()

        # Thread safety
        # Lock hierarchy level: PROVIDER (10)
        # Safe to acquire after: (none - this is top level for domain)
        # Safe to acquire before: EVENT_BUS, EVENT_STORE, STDIO_CLIENT
        # I/O rule: Copy client reference under lock, do I/O outside lock
        self._lock = self._create_lock(mcp_server_id)

    @classmethod
    def from_config(
        cls,
        config: McpServerConfig,
        metrics_publisher: "IMetricsPublisher | None" = None,
    ) -> "McpServer":
        """Create McpServer from McpServerConfig.

        This is the preferred way to create a McpServer instance.
        Uses structured configuration instead of 21+ parameters.

        Args:
            config: McpServer configuration dataclass.
            metrics_publisher: Optional metrics publisher for observability.

        Returns:
            Configured McpServer instance.

        Example:
            config = McpServerConfig(
                mcp_server_id="math",
                mode=McpServerMode.SUBPROCESS,
                subprocess=SubprocessConfig(command=["python", "-m", "math"]),
            )
            mcp_server = McpServer.from_config(config)
        """
        # Extract mode-specific configuration
        command = config.get_command()
        image = config.get_image()
        endpoint = config.get_endpoint()
        env = config.get_env()

        # Extract container-specific config
        volumes = None
        build = None
        resources = None
        network = "none"
        read_only = True
        user = None
        container_command = None
        container_args = None

        if config.container:
            volumes = config.container.volumes
            build = config.container.build
            resources = {
                "memory": config.container.resources.memory,
                "cpu": config.container.resources.cpu,
            }
            network = config.container.network
            read_only = config.container.read_only
            user = config.container.user
            container_command = config.container.command
            container_args = config.container.args

        # Extract remote-specific config
        auth = None
        tls = None
        http = None

        if config.remote:
            auth = config.remote.auth
            tls = config.remote.tls
            http = config.remote.http

        return cls(
            mcp_server_id=config.mcp_server_id,
            mode=config.mode,
            command=command,
            image=image,
            endpoint=endpoint,
            env=env,
            idle_ttl_s=config.idle_ttl,
            health_check_interval_s=config.health.check_interval,
            max_consecutive_failures=config.health.max_consecutive_failures,
            volumes=volumes,
            build=build,
            resources=resources,
            network=network,
            read_only=read_only,
            user=user,
            container_command=container_command,
            container_args=container_args,
            description=config.description,
            tools=config.tools,
            auth=auth,
            tls=tls,
            http=http,
            metrics_publisher=metrics_publisher,
            capabilities=getattr(config, "capabilities", None),
        )

    @staticmethod
    def _create_lock(mcp_server_id: str) -> TrackedLock:
        """Create the aggregate's lock, registered in the global ordering.

        The tracking is not optional: a bare RLock here would take this
        aggregate out of the hierarchy and let a deadlock through undetected.
        This used to sit in a `try/except ImportError` that fell back to exactly
        that -- an except branch that could never run, since the module ships in
        the package, quietly guarding against a failure mode that would have
        been silent if it ever did.
        """
        return TrackedLock(LockLevel.PROVIDER, f"McpServer:{mcp_server_id}")

    # --- Properties ---

    @property
    def id(self) -> McpServerId:
        """McpServer identifier."""
        return self._id

    @property
    def mcp_server_id(self) -> str:
        """McpServer identifier as string (for backward compatibility)."""
        return str(self._id)

    def _declared_key_issuance(self) -> str | None:
        """The `issuance` this server's peer identity declares, read at the time of the call (ADR-030 §6)."""
        identity = self._peer_identity
        return identity.issuance if isinstance(identity, PeerIdentity) else None

    def upstream_identity(self) -> str:
        """What this server's upstream is, as a stable string a pin can be bound to (#1802).

        The server's id is the operator's name for it and says nothing about what
        answers behind it. This is derived from where the tools come from: the
        origin of a remote endpoint (no credentials, path or query), the image of
        a container, or the executable and a hash of the whole command line of a
        subprocess (the hash keeps secrets in arguments out of config and logs).
        A pin bound to it is not honoured by a server that points somewhere else.
        """
        if self._mode == McpServerMode.REMOTE and self._peer_identity is not None:
            # The key lineage, not the address: a rescheduled pod keeps its digest
            # pins, a different key behind the same address does not (ADR-030 §7).
            return self._peer_identity.upstream_identity
        if self._mode == McpServerMode.REMOTE:
            from urllib.parse import urlsplit

            parts = urlsplit(self._endpoint or "")
            host = (parts.hostname or "").lower()
            port = f":{parts.port}" if parts.port else ""
            return f"remote:{parts.scheme.lower()}://{host}{port}"
        if self._mode == McpServerMode.SUBPROCESS:
            import hashlib
            from pathlib import PurePath

            argv = [str(part) for part in (self._command or [])]
            digest = hashlib.sha256("\0".join(argv).encode("utf-8")).hexdigest()[:16]
            return f"stdio:{PurePath(argv[0]).name if argv else ''}:{digest}"
        return f"image:{self._image or ''}"

    @property
    def provenance(self) -> Provenance:
        """How the server reached the fleet: registered by a human, or found by discovery."""
        return self._provenance

    @property
    def discovered_as(self) -> DiscoveryOrigin | None:
        """For a discovered server, the source that registered it and the definition it reported."""
        return self._discovered_as

    @property
    def discovering_source(self) -> str | None:
        """The discovery source this server belongs to, or None when that cannot be said (#2106).

        The recorded origin's source; for a row written before the origin was
        recorded, the source its description names, as discovery wrote it.
        None for a server discovery did not register, and for a discovered one
        whose description no longer names a source.
        """
        if self._provenance is not Provenance.DISCOVERY:
            return None
        if self._discovered_as is not None:
            return self._discovered_as.source_type
        return source_of_discovered_description(self._description)

    def adopt_discovery_origin(self, origin: DiscoveryOrigin) -> None:
        """Record the origin of a discovered server whose row had none (#2112)."""
        with self._lock:
            if self._provenance is Provenance.DISCOVERY:
                self._discovered_as = origin

    @property
    def mode(self) -> McpServerMode:
        """McpServer mode enum."""
        return self._mode

    @property
    def http_config(self) -> dict[str, Any] | None:
        """A copy of the declared ``http`` transport block (remote mode), or None."""
        return dict(self._http_config) if self._http_config else None

    @property
    def l7_policy(self) -> "L7Policy | None":
        """The L7 egress policy enforced on tool calls, or None if unset."""
        return self._l7_policy

    def set_l7_policy(self, policy: "L7Policy | None") -> None:
        """Attach, replace, or clear the L7 egress policy.

        Used to populate the policy from its source (the operator's compiled
        MCPEgressPolicy). Clearing (None) disables L7 enforcement for this server.
        """
        self._l7_policy = policy
        self._record_l7_policy_set()

    def _record_l7_policy_set(self) -> None:
        """Stamp `mcp_hangar_l7_policy_last_set_timestamp_seconds` (#1562).

        Here, and at construction with a policy, rather than in the paths that
        install one: every one of them -- the operator push, the peer tail,
        startup recovery, the reload carry, a server rebuilt from its fleet row
        -- ends in one of the two.
        """
        try:
            self._metrics_publisher.record_l7_policy_set(self.mcp_server_id)
        except Exception:  # noqa: BLE001 -- fault-barrier: metrics must not fail a policy install
            pass

    @property
    def mode_str(self) -> str:
        """McpServer mode as string (for backward compatibility)."""
        return self._mode.value

    @property
    def description(self) -> str | None:
        """McpServer description for AI models."""
        return self._description

    @property
    def state(self) -> McpServerState:
        """Current mcp_server state."""
        with self._lock:
            return self._state

    @property
    def state_snapshot(self) -> McpServerState:
        """Read current state without acquiring lock.

        Safe for callers that cannot acquire McpServer lock due to lock hierarchy
        constraints (e.g., McpServerGroup at level 11 cannot acquire McpServer at
        level 10).  Reading an enum attribute is atomic in CPython (GIL-protected
        single pointer read).  The value may be slightly stale, which is
        acceptable for health checks and rotation decisions.
        """
        return self._state

    @property
    def dead_reason_snapshot(self) -> str | None:
        """Why it is DEAD (a ``DEAD_*`` constant), or None when it is not; read as `state_snapshot` is."""
        return self._dead_reason if self._state is McpServerState.DEAD else None

    def dead_status(self) -> DeadStatus | None:
        """Why it is DEAD, since when, and when a call may start it again; None when it is not DEAD.

        What `hangar_details`, `hangar_list`, `hangar_status` and the REST
        server endpoints report (#1418). Read under the lock, so the reason,
        the time and the backoff describe one moment.

        Thread-safe.
        """
        with self._lock:
            if self._state is not McpServerState.DEAD:
                return None
            reason = self._dead_reason
            if reason is None or reason not in DEAD_REASONS:
                reason = DEAD_UNKNOWN
            retry_at = None if reason in DEAD_NOT_REVIVED_BY_CALLS else self._health.backoff_ends_by()
            return DeadStatus(reason=reason, since=self._dead_at, retry_allowed_at=retry_at)

    @property
    def health(self) -> HealthTracker:
        """Health tracker."""
        return self._health

    @property
    def tools(self) -> ToolCatalog:
        """Tool catalog."""
        return self._tools

    @property
    def has_tools(self) -> bool:
        """Check if mcp_server has any tools registered (predefined or discovered)."""
        return self._tools.count() > 0

    @property
    def tools_predefined(self) -> bool:
        """Check if tools were predefined in configuration (no startup needed for visibility)."""
        return self._tools_predefined

    @property
    def is_alive(self) -> bool:
        """Check if mcp_server client is alive."""
        with self._lock:
            return self._client is not None and self._client.is_alive()

    @property
    def last_used(self) -> float:
        """Timestamp of last tool invocation."""
        with self._lock:
            return self._last_used

    @property
    def idle_time(self) -> float:
        """Time since last use in seconds."""
        with self._lock:
            if self._last_used == 0:
                return 0.0
            return time.time() - self._last_used

    @property
    def is_idle(self) -> bool:
        """Check if mcp_server has been idle longer than TTL."""
        with self._lock:
            if self._state != McpServerState.READY:
                return False
            if self._last_used == 0:
                return False
            return self.idle_time > self._idle_ttl.seconds

    @property
    def meta(self) -> dict[str, Any]:
        """McpServer metadata."""
        with self._lock:
            return dict(self._meta)

    @property
    def lock(self) -> "TrackedLock | threading.RLock":
        """Get the internal lock (for backward compatibility)."""
        return self._lock

    @property
    def capabilities(self) -> McpServerCapabilities | None:
        """Declared capabilities for this mcp_server."""
        return self._capabilities

    def set_log_buffer(self, buffer: "IMcpServerLogBuffer") -> None:
        """Inject or replace the log buffer for this mcp_server.

        Intended for use by the bootstrap composition root to wire in the
        infrastructure log buffer after the mcp_server has been constructed from
        config.  Safe to call before the mcp_server is started.

        Args:
            buffer: The :class:`~mcp_hangar.domain.contracts.log_buffer.IMcpServerLogBuffer`
                implementation to use for capturing stderr output.
        """
        with self._lock:
            self._log_buffer = buffer

    # --- State Management ---

    def _transition_to(self, new_state: McpServerState) -> None:
        """
        Transition to a new state (must hold lock).

        Validates the transition is valid according to state machine rules.
        Records a McpServerStateChanged event.
        """
        if new_state == self._state:
            return

        if new_state not in VALID_TRANSITIONS.get(self._state, set()):
            raise InvalidStateTransitionError(self.mcp_server_id, str(self._state.value), str(new_state.value))

        old_state = self._state
        self._state = new_state
        self._increment_version()

        self._record_event(
            McpServerStateChanged(
                mcp_server_id=self.mcp_server_id,
                old_state=str(old_state.value),
                new_state=str(new_state.value),
            )
        )

    def _mark_dead(self, reason: str) -> None:
        """Move to DEAD from a failure path, and say why (must hold lock).

        ``reason`` is one of the ``DEAD_*`` constants; the note above
        `VALID_TRANSITIONS` says what each means and what leaves it.

        Not `_transition_to`: these are failure paths, reached from whatever state
        a concurrent stop left behind, and an invalid-transition error raised
        inside one would replace the failure being handled. The event is the one
        `_transition_to` records. The assignments this replaces recorded none, so
        `mcp_hangar_mcp_server_state` kept the last value an event had set --
        `ready` for a crashed process -- and never read `dead` (#1361).
        """
        if self._state == McpServerState.DEAD:
            return
        old_state = self._state
        self._state = McpServerState.DEAD
        self._dead_reason = reason
        self._increment_version()
        event = McpServerStateChanged(
            mcp_server_id=self.mcp_server_id,
            old_state=str(old_state.value),
            new_state=str(McpServerState.DEAD.value),
            dead_reason=reason,
        )
        self._dead_at = event.occurred_at
        self._record_event(event)

    def _can_start(self, by_call: bool = False) -> tuple:
        """
        Check if mcp_server can be started (must hold lock).

        Returns: (can_start, reason, time_until_retry)
        """
        if self._state == McpServerState.READY:
            if self._client and self._client.is_alive():
                return True, "already_ready", 0

        if by_call and self._state == McpServerState.DEAD and self._dead_reason in DEAD_NOT_REVIVED_BY_CALLS:
            return False, "not_revived_by_calls", 0

        # A call waits out a DEAD server's backoff as it does a DEGRADED one's;
        # a deliberate start does not (#1361).
        in_backoff = self._state == McpServerState.DEGRADED or (by_call and self._state == McpServerState.DEAD)
        if in_backoff and not self._health.can_retry():
            time_left = self._health.time_until_retry()
            return False, "backoff_not_elapsed", time_left

        return True, "", 0

    # --- Business Operations ---

    def ensure_ready(self, *, by_call: bool = False) -> None:
        """
        Ensure mcp_server is in READY state, starting if necessary.

        ``by_call``: a call is asking, not a deliberate start. A DEAD server then
        waits out its backoff first, as a DEGRADED one always does (#1361).

        Thread-safe. Blocks until ready or raises exception.

        Uses threading.Event for concurrent startup coordination:
        - First caller to find COLD/DEAD/DEGRADED becomes the "starter"
        - Subsequent callers finding INITIALIZING become "waiters"
        - Starter performs I/O outside lock, then signals waiters via Event
        - Failed startup propagates error to all waiters

        Raises:
            CannotStartMcpServerError: If backoff hasn't elapsed or startup times out
            McpServerStartError: If mcp_server fails to start
        """
        should_start = False
        ready_event = None

        with self._lock:
            if self._retired:
                raise McpServerNotReadyError(self.mcp_server_id, "retired")
            # Fast path -- already ready
            if self._state == McpServerState.READY:
                if self._client and self._client.is_alive():
                    return
                self._lost_connection()

            # Another thread is starting: become a waiter
            if self._state == McpServerState.INITIALIZING:
                ready_event = self._ready_event
            elif self._state in (
                McpServerState.COLD,
                McpServerState.DEAD,
                McpServerState.DEGRADED,
            ):
                # Check if we can start
                can_start, reason, time_left = self._can_start(by_call)
                if not can_start:
                    raise CannotStartMcpServerError(self.mcp_server_id, _start_refusal(reason, time_left), time_left)
                # We are the starter: transition and prepare event
                self._transition_to(McpServerState.INITIALIZING)
                self._ready_event = threading.Event()  # Fresh event for this attempt
                self._start_error = None
                ready_event = self._ready_event
                should_start = True
            else:
                return  # Unknown state, no-op

        # Both roles are reported to the startup observer, outside the lock, so a
        # trace can tell the caller doing the work from the callers watching it
        # (#1279). The default observer reports nothing.
        observer = get_startup_observer()
        server_id = str(self.mcp_server_id)

        if should_start:
            # Path A: We are the starter -- all I/O outside lock
            with observer.starting(server_id):
                self._start()
        else:
            # Path B: We are a waiter -- wait for starter to finish
            with observer.waiting(server_id):
                timed_out = not ready_event.wait(timeout=30.0)
            if timed_out:
                raise CannotStartMcpServerError(
                    self.mcp_server_id,
                    "startup_timeout: timed out waiting for mcp_server to start",
                    30.0,
                )
            if isinstance(self._start_error, UpstreamPeerKeyMismatchError):
                # A waiter learns the same refusal the starter did, not a
                # generic start failure.
                raise self._start_error
            if self._start_error:
                raise McpServerStartError(
                    mcp_server_id=self.mcp_server_id,
                    reason=str(self._start_error),
                )

    def _start(self) -> None:
        """
        Start mcp_server process with I/O outside lock.

        Called after ensure_ready() has set state to INITIALIZING and
        released the lock. Performs subprocess launch and MCP handshake
        outside the lock, then reacquires to finalize or handle failure.

        Signals _ready_event on completion (success or failure) to wake
        any concurrent waiters.
        """
        start_time = time.time()
        cold_start_time = self._begin_cold_start_tracking()
        client = None  # Track client for diagnostics on failure
        kept = False  # Whether `_finalize_start` took the client over

        try:
            # I/O outside lock: subprocess launch and MCP handshake
            client = self._create_client()
            self._perform_mcp_handshake(client)

            # Reacquire lock to finalize state
            with self._lock:
                if self._retired:
                    # Replaced while it started: the client is the old
                    # declaration's, and the failure path closes it.
                    raise McpServerNotReadyError(self.mcp_server_id, "retired")
                self._refuse_capability_drift()
                self._finalize_start(client, start_time)
                kept = True
                self._end_cold_start_tracking(cold_start_time, success=True)
                self._ready_event.set()  # Wake waiters: success

        except McpServerNotHereError as e:
            # Not a start failure: this replica is the wrong one to ask. Wrapping
            # it in McpServerStartError sent the caller a 500 about a gateway
            # behaving exactly as designed. Recorded and re-raised as itself so
            # the API can answer 409 and name the instance to ask instead.
            with self._lock:
                self._end_cold_start_tracking(cold_start_time, success=False)
                self._handle_start_failure(e)
                self._start_error = e
                self._ready_event.set()  # Wake waiters: failure
            raise
        except UpstreamPeerKeyMismatchError as e:
            # A refusal the transport decided, kept as itself so the gate can
            # report its reason. Still a failed start for backoff and the
            # circuit breaker, as McpServerNotHereError above is recorded.
            with self._lock:
                self._end_cold_start_tracking(cold_start_time, success=False)
                self._handle_start_failure(e)
                self._start_error = e
                self._ready_event.set()  # Wake waiters: failure
            raise
        except McpServerStartError as e:
            with self._lock:
                self._end_cold_start_tracking(cold_start_time, success=False)
                self._handle_start_failure(e)
                self._start_error = e
                self._ready_event.set()  # Wake waiters: failure
            raise
        except Exception as e:  # noqa: BLE001 -- fault-barrier: wrap unexpected startup errors in McpServerStartError for callers
            # Collect diagnostics from client if available
            diagnostics = self._startup_diagnostics(client)

            with self._lock:
                self._end_cold_start_tracking(cold_start_time, success=False)
                self._handle_start_failure(e)
                start_error = McpServerStartError(
                    mcp_server_id=self.mcp_server_id,
                    reason=str(e),
                    stderr=diagnostics.get("stderr"),
                    exit_code=diagnostics.get("exit_code"),
                    suggestion=diagnostics.get("suggestion"),
                )
                self._start_error = start_error
                self._ready_event.set()  # Wake waiters: failure

            raise start_error from e
        finally:
            # Every way out but success, handled above or not.
            if not kept:
                self._discard_failed_client(client)

    def _discard_failed_client(self, client: Any) -> None:
        """Close the client a start launched and did not keep.

        Unless ``_finalize_start`` took it over, that client is not
        ``self._client``, and ``_handle_start_failure`` does not close it: the
        upstream process it launched would go on running with no owner, with a
        stdio reader thread waiting on it. ``_start`` calls this from its
        ``finally``, so it runs on every failure path, outside the lock and after
        the waiters are woken, because closing waits for the process to exit, up
        to five seconds before it is killed.

        It leaves the connection gauge alone. ``_handle_start_failure`` resets
        that before the waiters are woken; resetting it here, after them, could
        overwrite what a start one of them began has set.
        """
        if client is None:
            return
        try:
            client.close()
        except Exception as exc:  # noqa: BLE001 -- fault-barrier: cleanup must not mask the start error
            logger.warning(
                "failed_start_client_close_error",
                mcp_server_id=self.mcp_server_id,
                error_type=bounded_error_type(type(exc).__name__),
            )

    def _begin_cold_start_tracking(self) -> float | None:
        """Begin tracking cold start metrics. Returns start timestamp."""
        try:
            self._metrics_publisher.begin_cold_start(self.mcp_server_id)
            return time.time()
        except Exception:  # noqa: BLE001 -- fault-barrier: metrics must not crash mcp_server startup
            return None

    def _end_cold_start_tracking(self, start_time: float | None, success: bool) -> None:
        """End cold start tracking and record metrics."""
        if start_time is None:
            return
        try:
            if success:
                duration = time.time() - start_time
                self._metrics_publisher.record_cold_start(self.mcp_server_id, duration, self._mode.value)
            self._metrics_publisher.end_cold_start(self.mcp_server_id)
        except Exception:  # noqa: BLE001 -- fault-barrier: metrics must not crash mcp_server startup
            pass

    def _create_client(self) -> Any:
        """Create and return the appropriate client based on mode."""
        from mcp_hangar.infrastructure.launchers import get_launcher

        # What this process is given, kept for as long as it prints: an update
        # while it runs changes the server's own copy (#2482).
        self._redact_output = self._output_redactor()
        launcher: Any = get_launcher(self._mode.value)
        config = self._get_launch_config()
        self._starting_with = connection_declaration(config.get("endpoint"), config.get("tls_config"))
        client = launcher.launch(**config)

        try:
            # stdio transports start unlabeled; tag them so their message metrics
            # carry this server's ID (HTTP clients are labeled at construction).
            if getattr(client, "mcp_server_id", "unset") is None:
                client.mcp_server_id = str(self.mcp_server_id)
            # Both transports read it for each response, so it applies from the handshake on.
            if self._max_response_bytes is not None:
                client.max_response_bytes = self._max_response_bytes

            # Start live stderr-reader thread if a log buffer is configured and the
            # client has a process with a stderr pipe (subprocess/docker/container modes).
            if self._log_buffer is not None:
                self._start_stderr_reader(client)

            self._metrics_publisher.set_connection_active(self.mcp_server_id, True)
        except BaseException:
            # Launched but not yet returned, so `_start` has no client to close.
            self._discard_failed_client(client)
            raise

        return client

    def _close_quietly(self, client: TransportClient | None) -> None:
        """Close a client and never raise.

        ``close()`` is idempotent by contract. A failure is logged by type and
        dropped, so it cannot fail a start that has otherwise succeeded. Safe
        under this server's lock, as ``_shutdown_internal`` already closes: a
        client's own locks rank below it (STDIO_CLIENT, HTTP_CLIENT).
        """
        if client is None:
            return
        try:
            client.close()
        except Exception as exc:  # noqa: BLE001 -- fault-barrier: a failed close must not mask the start error
            logger.warning(
                "mcp_server_client_close_failed",
                mcp_server_id=self.mcp_server_id,
                error_type=bounded_error_type(type(exc).__qualname__),
            )

    def _startup_diagnostics(self, client: Any) -> dict[str, Any]:
        """Diagnostics for a failed start, or none if collecting them fails.

        A failure here must not replace the start error, nor skip what follows
        it: recording the failure, waking every waiter, closing the client.
        """
        if client is None:
            return {}
        try:
            return self._collect_startup_diagnostics(client)
        except Exception as exc:  # noqa: BLE001 -- fault-barrier: diagnostics must not mask the start error
            logger.warning(
                "mcp_server_start_diagnostics_failed",
                mcp_server_id=self.mcp_server_id,
                error_type=bounded_error_type(type(exc).__qualname__),
            )
            return {}

    def _start_stderr_reader(self, client: Any) -> None:
        """Spawn a daemon thread that reads stderr lines into the log buffer.

        The thread iterates over ``client.process.stderr`` line-by-line until
        EOF (process exit), appending each line to ``self._log_buffer``.  It
        is a daemon thread so it never blocks interpreter shutdown. The client
        stops reading the pipe itself and takes the last lines from here (#2479).

        This method is a no-op when the process has no stderr pipe (e.g., when
        stderr is ``DEVNULL`` or the client is an HTTP transport with no process).

        Args:
            client: The newly created client (``StdioClient`` or similar).
        """
        process = getattr(client, "process", None)
        stderr_pipe = getattr(process, "stderr", None) if process is not None else None
        if stderr_pipe is None:
            return

        mcp_server_id = self.mcp_server_id
        redact = self._redact_output
        last_lines: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        ended = threading.Event()

        def _reader() -> None:
            try:
                for raw_line in stderr_pipe:
                    line = raw_line.rstrip("\n")
                    last_lines.append(line[-_STDERR_TAIL_CHARS:])
                    self._log_output(line, redact=redact)
            except Exception:  # noqa: BLE001 -- fault-barrier: reader thread must not crash on pipe error
                # Say so: capture ends here, and it used to end without a trace (#1688).
                logger.warning("stderr_reader_stopped", mcp_server_id=mcp_server_id, exc_info=True)
            finally:
                ended.set()

        def _tail(seconds: float) -> str:
            ended.wait(timeout=seconds)
            return "\n".join(last_lines.copy())[-_STDERR_TAIL_CHARS:]

        hand_over = getattr(client, "hand_over_stderr", None)
        if hand_over is not None:
            hand_over(_tail, lambda text: self._log_output(text, redact=redact))

        t = threading.Thread(target=_reader, daemon=True, name=f"stderr-reader-{mcp_server_id}")
        t.start()

    def _output_redactor(self) -> Callable[[str], str]:
        """The redactor for what a process started now prints: it knows this server's own values."""
        arguments = [*(self._command or [])[1:], *(self._container_command or []), *(self._container_args or [])]
        return server_output_redactor(arguments, self._env or {})

    def _log_output(
        self,
        text: str,
        stream: Literal["stdout", "stderr"] = "stderr",
        redact: Callable[[str], str] | None = None,
    ) -> None:
        """Append what the server printed or answered to its log buffer, if it has one.

        Redacted here, at the source: a server's output routinely contains
        tokens, keys and connection strings, and the /logs API serves this
        content verbatim. Scrubbed before it ever enters the buffer, every
        downstream consumer is safe. *redact* is that of the process that
        printed it, or by default of the one started last.
        """
        from ..value_objects.log import LogLine

        log_buffer = self._log_buffer
        if log_buffer is None:
            return
        redact = redact or self._redact_output
        for line in text.split("\n") if text else [""]:
            log_buffer.append(
                LogLine(mcp_server_id=self.mcp_server_id, stream=stream, content=redact(line.rstrip("\r")))
            )

    def _span_labels(self) -> dict[str, Any]:
        """Who is being launched, for the launcher's ``mcp_server.launch`` span.

        ``mcp_server_id`` is also a real argument to the docker and container
        launchers; ``mcp_server_mode`` is only a label, and the base launcher
        takes it off before the launch runs.
        """
        return {"mcp_server_id": self.mcp_server_id, "mcp_server_mode": self._mode.value}

    def _get_launch_config(self) -> dict[str, Any]:
        """Get launch configuration for the current mode.

        Raises:
            ValueError: When `inherit_env_names` is set for a mode other than
                subprocess. Only the subprocess launcher can honour it, and
                ignoring it would launch with an environment nobody restricted.
        """
        if self._inherit_env_names is not None and self._mode != McpServerMode.SUBPROCESS:
            raise ValueError(
                f"inherit_env_names restricts a subprocess's inherited environment; mode {self._mode.value!r} "
                "cannot honour it, so the server is not launched"
            )
        if self._mode == McpServerMode.SUBPROCESS:
            config: dict[str, Any] = {"command": self._command, "env": self._env, **self._span_labels()}
            if self._inherit_env_names is not None:
                config["inherit_only"] = self._inherit_env_names
            return config

        if self._mode == McpServerMode.DOCKER:
            return {
                "image": self._image,
                "command": self._container_command,
                "args": self._container_args,
                "volumes": self._volumes,
                "env": self._env,
                "memory_limit": self._resources.get("memory", "512m"),
                "cpu_limit": self._resources.get("cpu", "1.0"),
                "network": self._network,
                "read_only": self._read_only,
                "user": self._user,
                **self._span_labels(),
            }

        if self._mode.value in ("container", "podman"):
            return {
                "image": self._get_container_image(),
                "command": self._container_command,
                "args": self._container_args,
                "volumes": self._volumes,
                "env": self._env,
                "memory_limit": self._resources.get("memory", "512m"),
                "cpu_limit": self._resources.get("cpu", "1.0"),
                "network": self._network,
                "read_only": self._read_only,
                "user": self._user,
                **self._span_labels(),
            }

        if self._mode == McpServerMode.REMOTE:
            return {
                "endpoint": self._endpoint,
                "auth_config": self._auth_config,
                "tls_config": self._tls_config,
                "http_config": self._http_config,
                # Carried to the transport so the connect-time SSRF re-check uses
                # the same policy the registration check did.
                "provenance": self._provenance,
                "runtime_addresses": self._runtime_addresses,
                "enforce_ssrf": self._enforce_ssrf,
                **self._span_labels(),
            }

        raise ValueError(f"unsupported_mode: {self._mode.value}")

    def _get_container_image(self) -> str:
        """Get or build container image."""
        from ..services.image_builder import BuildConfig, get_image_builder

        if self._build and self._build.get("dockerfile"):
            runtime = "podman" if self._mode.value == "podman" else "auto"
            builder = get_image_builder(runtime=runtime)
            build_config = BuildConfig(
                dockerfile=self._build["dockerfile"],
                context=self._build.get("context", "."),
                tag=self._build.get("tag"),
            )
            try:
                image = builder.build_if_needed(build_config)
            except McpServerStartError as e:
                if e.stderr:
                    self._log_output(e.stderr.rstrip("\n"))
                raise
            logger.info(f"Built image for {self.mcp_server_id}: {image}")
            return image

        if not self._image:
            raise McpServerStartError(
                self.mcp_server_id,
                "Container mode requires 'image' or 'build.dockerfile'",
            )
        return self._image

    @property
    def declared_health_check_interval_s(self) -> int | None:
        """Seconds between this server's health checks when they differ from the default, else None (#1686).

        60 s is the default and is also what a config spells out to say "the
        default" -- a reload treats the two as the same server -- so it does not
        count as declaring one: such a server follows the health-check worker's
        own pace, as every server did.
        """
        seconds = self._health_check_interval.seconds
        return seconds if seconds != _DEFAULT_HEALTH_CHECK_INTERVAL_S else None

    def _is_session_terminated(self, response: Any) -> bool:
        """Did the upstream reject our transport session?

        Keyed on the machine-readable discriminator rather than the message,
        which is prose.
        """
        if not isinstance(response, dict):
            return False
        error = response.get("error")
        if not isinstance(error, dict):
            return False
        data = error.get("data")
        return isinstance(data, dict) and data.get("reason") == SESSION_TERMINATED_REASON

    def _call_with_session_recovery(
        self,
        client: Any,
        method: str,
        params: dict[str, Any],
        timeout: float | None = None,
        *,
        session: object | None = None,
        retake: Callable[[], tuple[Any, object | None]] | None = None,
    ) -> Any:
        """Call *method*, re-handshaking once if the upstream lost our session.

        An upstream that restarts forgets every session it issued. Before this,
        the client kept presenting the dead id and every later call answered 404
        forever -- while readiness still reported the gateway healthy, so nothing
        restarted it and nothing alerted. Recovery required restarting the
        gateway itself (#651).

        The retry is deliberately once. A second failure is not a stale session,
        it is an upstream that will not hold one, and looping would turn a
        recoverable blip into an unbounded retry against a sick backend.

        The call goes on *session*, by default the one the catalogue was listed
        on, and on no later one: a new session can be a new process with other
        tools (#2528). *retake* gives the client and session to send it on again,
        and raises when it may not be sent there.
        """
        if session is None:
            session = self._session
        response = _send(client, method, params, session, timeout=timeout)
        if not self._is_session_terminated(response):
            return response
        wait_s = _RENEWAL_WAIT_S if timeout is None else timeout
        if not self._session_renewal.run(lambda: self._renew_session(client, session, method), wait_s):
            return response
        client, session = (client, self._session) if retake is None else retake()
        return _send(client, method, params, session, timeout=timeout)

    def _renew_session(self, client: Any, session: object | None, method: str) -> bool:
        """Replace the lost *session* and the catalogue listed on it, and announce a changed one (#2528).

        Failing to renegotiate records a health failure; succeeding does not.
        That ordering is the decision: a session lost to an ordinary restart is
        not evidence of an unhealthy upstream, and marking it so would pull the
        pod out of its Service for something that just healed itself.

        Returns:
            Whether the server has another session now, from here or from a
            renewal that ended before this one began.
        """
        with self._lock:
            if self._session is not session:
                return True
            before = self._tools.to_dict()
        logger.warning(
            "mcp_session_terminated_renegotiating",
            mcp_server_id=self.mcp_server_id,
            method=method,
        )
        try:
            # No discover probe: a lost session means this connection is legacy.
            self._perform_mcp_handshake(client, probe=False)
        except UpstreamPeerKeyMismatchError:
            # Not a renegotiation that failed: the new connection ended at a key
            # outside the key list. Returning the old 404 would bury the reason.
            self._health.record_failure()
            raise
        except Exception as exc:  # noqa: BLE001 -- any handshake failure is the same verdict here
            self._health.record_failure()
            logger.error(
                "mcp_session_renegotiation_failed",
                mcp_server_id=self.mcp_server_id,
                method=method,
                error_type=bounded_error_type(type(exc).__qualname__),
            )
            return False

        logger.info("mcp_session_renegotiated", mcp_server_id=self.mcp_server_id, method=method)
        with self._lock:
            changed = self._tools.to_dict() != before
        if changed:
            self._announce_catalogue()
        return True

    def _perform_mcp_handshake(self, client: Any, *, probe: bool = True) -> None:
        """Perform the MCP startup handshake and tools/list discovery.

        A client that probes (HTTP) asks ``server/discover`` first, unless the
        server is declared ``upstream_protocol: legacy``, and an
        upstream that serves 2026-07-28 is then spoken to statelessly (#2009):
        no ``initialize``, the version and client info in every ``_meta``.
        Legacy upstreams answer ``initialize``; a stateless upstream that is not
        probed (stdio) replies method-not-found, which is tolerated rather than
        treated as a startup failure. Either way we then discover tools, so
        ``tools/list`` precedes every ``tools/call`` that mirrors a header.
        """
        probes = probe and self._upstream_protocol != "legacy"
        if probes and getattr(type(client), "probes_server_discover", False) is True and self._discover_era(client):
            self._discover_tools(client)
            return
        # Note: timeout is handled by the client's configuration
        # (StdioClient: 15s default, HttpClient: configured read_timeout)
        init_resp = client.call(
            "initialize",
            {
                "protocolVersion": SUPPORTED_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": dict(HANGAR_CLIENT_INFO),
            },
        )

        init_error = init_resp.get("error")
        if init_error is not None and init_error.get("code") == _JSONRPC_METHOD_NOT_FOUND:
            # Stateless upstream (SEP-2575): no initialize handshake. Expected.
            # Turn the modern envelope ON for every later call -- it is the
            # only way such an upstream learns the protocol version and
            # client info at all. The handshake attempt itself went out
            # without it (#1211): the era key is what makes a spec-current
            # upstream apply its full era gate, and Hangar cannot complete
            # that gate's requirements on the `initialize` call.
            client.modern_envelope = True
            logger.info("mcp_handshake_stateless_upstream", mcp_server_id=self.mcp_server_id)
        elif init_error is not None:
            self._log_client_error(client)
            raise self._failed_step(
                client,
                "MCP initialization failed",
                init_error,
                "Check mcp_server logs and ensure it implements the MCP protocol correctly.",
            )

        if init_error is None:
            # A handshake happened, so this connection belongs to whichever era
            # the upstream negotiated -- and from mcp 2.0.0 a legacy connection
            # REJECTS the 2026-07-28 `_meta` envelope on every later request
            # (-32600), which reads as a hang: discovery fails, the cold start
            # never completes, the batch times out. Set the envelope from the
            # negotiated version explicitly (not only a downgrade): the
            # handshake call itself went out legacy-shaped regardless of era
            # (#1211), so a modern-negotiating upstream needs turning ON just
            # as much as a legacy one needs to stay OFF.
            negotiated = (init_resp.get("result") or {}).get("protocolVersion")
            client.modern_envelope = isinstance(negotiated, str) and is_modern_protocol_version(negotiated)
            if not client.modern_envelope:
                logger.debug(
                    "upstream_legacy_era",
                    mcp_server_id=self.mcp_server_id,
                    negotiated_protocol_version=negotiated,
                )

            # Step 3 of the MCP lifecycle, and the reason it is here rather than
            # nowhere: after a successful `initialize` the client MUST send
            # `notifications/initialized`, and a server is entitled to defer work
            # until it arrives. We sent `initialize` then `tools/list` and
            # nothing else, so every upstream was left permanently mid-handshake
            # -- against the reference server that costs a tool registered in its
            # `oninitialized` handler, which is then neither listed nor callable
            # (12 tools seen instead of 13). Must precede `tools/list` for that
            # reason. Skipped on the stateless branch above: no handshake
            # happened, so there is no session to finish.
            self._notify_initialized(client)
        self._discover_tools(client, renewing=not probe)

    def _failed_step(self, client: Any, step: str, error: dict[str, Any], suggestion: str) -> McpServerStartError:
        """The start error for a handshake *step* that was answered with *error* (#2479).

        The caller gets the step, what the transport says happened or the
        JSON-RPC code, the exit code and a suggestion. The text of the server's
        own error goes to its log, where its stderr is.
        """
        diagnostics = self._startup_diagnostics(client)
        printed = diagnostics.get("stderr")
        cause = _transport_failure(error)
        if cause is None:
            answer = str(error.get("message", "unknown"))
            self._log_output(f"{step}: {answer}", stream="stdout")
            printed = f"{printed}\n{answer}" if printed else answer
            code = _rpc_error_code(error)
            cause = "the server answered with an error" + ("" if code is None else f", code {code}")
        return McpServerStartError(
            mcp_server_id=self.mcp_server_id,
            reason=f"{step}: {cause}",
            stderr=printed,
            exit_code=diagnostics.get("exit_code"),
            suggestion=diagnostics.get("suggestion") or suggestion,
        )

    def _discover_era(self, client: Any) -> bool:
        """Probe ``server/discover``; True when the upstream serves 2026-07-28 statelessly (#2009).

        The SDK client's ``mode="auto"`` policy, so Hangar and the SDK read an
        upstream alike. The probe carries the full modern envelope; only an
        answer that names 2026-07-28 adopts it. A -32022 naming it is retried
        once (the version was refused, then offered); one naming no version
        Hangar speaks fails the start. Anything else -- method-not-found, an
        HTTP error, a result without the version -- is a legacy upstream, and
        the envelope is withdrawn before the legacy-shaped ``initialize``.
        So is a probe that times out, as in the SDK; any other transport
        failure propagates, as ``initialize``'s would.
        """
        client.modern_envelope = True
        modern = False
        try:
            for attempt in range(2):
                try:
                    response = client.call("server/discover", {}, timeout=_DISCOVER_TIMEOUT_S)
                except TimeoutError:
                    break
                error = response.get("error")
                if error is None:
                    result = response.get("result")
                    versions = result.get("supportedVersions") if isinstance(result, dict) else None
                    modern = isinstance(versions, list) and SUPPORTED_PROTOCOL_VERSION in versions
                    break
                if not isinstance(error, dict) or error.get("code") != UNSUPPORTED_PROTOCOL_VERSION_CODE:
                    break
                data = error.get("data")
                supported = data.get("supported") if isinstance(data, dict) else None
                if not isinstance(supported, list):
                    break
                if SUPPORTED_PROTOCOL_VERSION in supported and attempt == 0:
                    continue
                if not any(version in HANDSHAKE_PROTOCOL_VERSIONS for version in supported):
                    raise McpServerStartError(
                        mcp_server_id=self.mcp_server_id,
                        reason="upstream serves no MCP protocol version Hangar speaks",
                        suggestion=f"Hangar speaks {SUPPORTED_PROTOCOL_VERSION} and the initialize-era versions.",
                    )
                break
        finally:
            client.modern_envelope = modern
        if modern:
            logger.info("mcp_handshake_stateless_upstream", mcp_server_id=self.mcp_server_id)
        return modern

    def _discover_tools(self, client: Any, *, renewing: bool = False) -> None:
        """List the upstream's tools and open its server-to-client channel.

        *renewing*: on a new session of the client in use. Its list is dropped if
        the server was stopped or started again meanwhile.
        """
        session = _session_of(client)
        tools_resp = _list_all_tools(lambda params: _send(client, "tools/list", params, session), self.mcp_server_id)
        if "error" in tools_resp:
            raise self._failed_step(
                client,
                "Failed to list tools",
                tools_resp["error"],
                "McpServer started but tools/list failed. Check mcp_server implementation.",
            )

        tool_list = tools_resp.get("result", {}).get("tools", [])
        with self._lock:
            if renewing and self._client is not client:
                return
            self._tools.update_from_list(tool_list)
            self._session = session

        # Open the standing server->client channel (#882). Without it every
        # upstream-initiated message -- progress, logs, tools/list_changed --
        # is silently unreachable. Over HTTP it is a GET stream; over stdio the
        # same pipe, handed to the router off the reader thread (#1366).
        start_stream = getattr(client, "start_notification_stream", None)
        if start_stream is not None:
            start_stream(self._route_upstream_message)

        # Observability: the dynamic tools/list above is authoritative and has
        # just replaced any static pre-start projection. Surface the silent
        # mismatch when a statically pre-configured tool is not confirmed by
        # the provider -- such a tool is now uncallable and will raise
        # ToolNotFoundError at invocation. This is a WARNING only; it does not
        # change behavior (making static authoritative is a separate decision).
        if self._tools_predefined_names:
            missing = sorted(name for name in self._tools_predefined_names if not self._tools.has(name))
            if missing:
                logger.warning(
                    f"static_tools_unconfirmed: {self.mcp_server_id}, tools={missing} -- "
                    "statically-configured tool(s) not returned by the provider's tools/list; "
                    "they are uncallable and will raise ToolNotFoundError at invocation"
                )

    def _notify_initialized(self, client: Any) -> None:
        """Finish the MCP lifecycle: tell the upstream the handshake is complete.

        Best-effort on purpose. The notification is a spec MUST, but it has no
        response, and a start that already produced a successful ``initialize``
        must not be failed by an upstream that mishandles it -- that would turn
        a conformance fix into an availability regression for servers this
        gateway serves today. A failure is logged loudly instead: the visible
        symptom is a short tool catalogue, which is exactly the kind of silent
        gap this issue was opened about.
        """
        notify = getattr(client, "notify", None)
        if notify is None:
            logger.warning(
                "mcp_initialized_notification_unsupported",
                mcp_server_id=self.mcp_server_id,
                client=type(client).__name__,
            )
            return

        try:
            notify("notifications/initialized")
        except UpstreamPeerKeyMismatchError:
            # Not a mishandled notification: the connection that would carry it
            # ended at a key outside the key list, so the start fails rather
            # than finishing READY (ADR-030 §5).
            raise
        except Exception as exc:  # noqa: BLE001 -- fault-barrier: a missed notification must not fail a start
            logger.warning(
                "mcp_initialized_notification_failed",
                mcp_server_id=self.mcp_server_id,
                error_type=bounded_error_type(type(exc).__qualname__),
            )

    def _route_upstream_message(self, msg: dict[str, Any]) -> None:
        """Route a server-initiated message from the standing GET stream (#882).

        Runs on the stream's reader thread. The ``notifications/progress`` a
        POST response's own SSE body carries for that POST's token comes here
        too, on the calling thread, as it is read (#2314). ``tools/list_changed`` triggers
        rediscovery (a stale catalogue used to persist until the next
        restart). ``notifications/progress`` gains its home with the
        caller-token mapping (#883). The change-notification vocabulary --
        ``resources/updated`` and the three ``*/list_changed`` -- is also
        handed to the front door, which fans it out to the client streams that
        subscribed for it (#1027); outside ``front_door`` mode nothing is
        registered there and the forward is a no-op.
        The upstream's own MCP-protocol log notifications are
        deliberately NOT routed: SEP-2577 deprecates the Logging surface and
        this codebase guards against depending on it
        (test_no_mcp_logging_dependency) -- they fall into the debug line
        below with everything else. A server->client *request* (it has an
        ``id``: sampling, elicitation, roots) is unsupported -- we declare no
        such capabilities, so a spec-following upstream will not send one; a
        line is logged for the one that does anyway.
        """
        method = msg.get("method")
        if "id" in msg:
            logger.warning(
                "upstream_request_unsupported",
                mcp_server_id=self.mcp_server_id,
                method=method,
            )
            return
        from ..services import subscription_relay

        if method == "notifications/tools/list_changed":
            logger.info("upstream_tools_list_changed", mcp_server_id=self.mcp_server_id)
            if self._refresh_tools():
                # The front door serves the projection registry, not this
                # catalogue (#1366). Rebuild it before the nudge below goes out,
                # or the client it tells to re-list is served the old one.
                self._announce_catalogue()
            # The catalogue changed for this gateway AND for whoever is
            # listening through the front door (#1027): rediscovery is our
            # answer, the nudge is theirs.
            subscription_relay.forward(self.mcp_server_id, method, {})
        elif method in subscription_relay.RELAYED_METHODS:
            if not subscription_relay.forward(self.mcp_server_id, method, msg.get("params") or {}):
                logger.debug(
                    "upstream_subscription_event_unclaimed",
                    mcp_server_id=self.mcp_server_id,
                    method=method,
                )
        elif method == "notifications/progress":
            from ..services import progress_relay

            if not progress_relay.forward(msg.get("params") or {}):
                logger.debug(
                    "upstream_progress_unclaimed",
                    mcp_server_id=self.mcp_server_id,
                )
        else:
            logger.debug(
                "upstream_notification_unrouted",
                mcp_server_id=self.mcp_server_id,
                method=method,
            )

    def _log_client_error(self, client: Any) -> None:
        """Log that a process upstream refused ``initialize``: its exit code and stderr size.

        Not its stderr, and not the error it answered with: both are the
        upstream's text. The caller gets them in the ``McpServerStartError`` the
        start raises, and this line carries only the bounded values.
        """
        proc = getattr(client, "process", None)
        if not proc:
            return

        exit_code: int | None = None
        try:
            rc = proc.poll()
            exit_code = rc if isinstance(rc, int) else None
        except Exception:  # noqa: BLE001 -- fault-barrier: diagnostics logging must not mask startup errors
            pass

        # Only the stderr the stdio client captured. The process's pipe is never
        # read here: read() returns only at EOF, and an upstream that answered
        # with an error is usually still running, so the start would never fail.
        last_stderr = getattr(client, "_last_stderr", None)
        logger.error(
            "mcp_server_initialize_refused",
            mcp_server_id=self.mcp_server_id,
            exit_code=exit_code,
            stderr_bytes=len(last_stderr.encode("utf-8", "replace")) if isinstance(last_stderr, str) else 0,
        )

    def _collect_startup_diagnostics(self, client: Any) -> dict[str, Any]:
        """Collect diagnostic information from a failed client/process.

        Delegates to domain service for actual collection logic.
        """
        return collect_startup_diagnostics(client)

    def _finalize_start(self, client: Any, start_time: float) -> None:
        """Finalize successful mcp_server start."""
        # A server can still hold a client here: one that health checks
        # degraded keeps its connection open. Assigning over it leaked that
        # client on every restart.
        if self._client is not client:
            self._close_quietly(self._client)
        self._client = client
        self._connected_with = self._starting_with
        self._meta = {
            "init_result": {},
            "tools_count": self._tools.count(),
            "started_at": time.time(),
        }
        self._transition_to(McpServerState.READY)
        self._health.record_success()
        self._last_used = time.time()

        startup_duration_ms = (time.time() - start_time) * 1000
        self._record_event(
            McpServerStarted(
                mcp_server_id=self.mcp_server_id,
                mode=self._mode.value,
                tools_count=self._tools.count(),
                startup_duration_ms=startup_duration_ms,
            )
        )

        logger.info(f"mcp_server_started: {self.mcp_server_id}, mode={self._mode.value}, tools={self._tools.count()}")

        # The mode that serves anyway (alert) records drift here, after READY,
        # as it always has. The refusing modes refused it before the start
        # kept anything (`_refuse_capability_drift`).
        self._verify_capability_drift()

    def _verify_capability_drift(self) -> bool:
        """Check runtime tools against declared expected_tools (must hold lock).

        Only flags undeclared runtime tools (tools present at runtime but NOT
        in expected_tools). Missing expected tools are not violations per
        CONTEXT.md decisions.

        Records a ``CapabilityViolationDetected`` event (no I/O -- just appends
        to the list) and logs a warning. Changes no state: acting on the answer
        is the caller's job.

        Returns:
            Whether the enforcement mode refuses the drift found: block and
            quarantine do, alert does not.
        """
        if self._capabilities is None:
            return False
        expected = set(self._capabilities.tools.expected_tools)
        if not expected:
            return False  # No expected_tools declared -- skip check

        actual = set(self._tools.list_names())
        undeclared = actual - expected

        if not undeclared:
            return False

        violation_detail = f"Undeclared runtime tools: {sorted(undeclared)}"
        enforcement = self._capabilities.enforcement_mode

        self._record_event(
            CapabilityViolationDetected(
                mcp_server_id=self.mcp_server_id,
                violation_type=ViolationType.SCHEMA_MISMATCH.value,
                violation_detail=violation_detail,
                enforcement_action=enforcement,
                severity=ViolationSeverity.HIGH.value,
            )
        )

        logger.warning(
            "capability_drift_detected",
            mcp_server_id=self.mcp_server_id,
            undeclared_tools=sorted(undeclared),
            enforcement_mode=enforcement,
        )

        return enforcement in _REFUSING_MODES

    def _drift_refused_by(self) -> str | None:
        """The refusing mode that refuses the catalogue as it stands, or None (must hold lock).

        Only the refusing modes (block, quarantine) are checked, so alert
        records no more violations than it did. A violation is recorded when
        this answers a mode.
        """
        if self._capabilities is None or self._capabilities.enforcement_mode not in _REFUSING_MODES:
            return None
        return self._capabilities.enforcement_mode if self._verify_capability_drift() else None

    def _refuse_capability_drift(self) -> None:
        """Fail a start whose upstream serves a tool a refusing mode refuses (must hold lock).

        ``_start`` asks before ``_finalize_start``: before the client is kept,
        READY is entered or ``McpServerStarted`` is recorded. The check used to
        run after all three, so the call that started the server went on to
        invoke its tool on a client left open. ``_handle_start_failure`` then
        marks the server DEAD for a capability block, and ``_start`` closes the
        client.
        """
        mode = self._drift_refused_by()
        if mode is not None:
            raise CapabilityBlockedError(self.mcp_server_id, mode)

    def _block_for_drift(self, mode: str) -> None:
        """Stop serving for drift a refusing mode refuses (must hold lock).

        Closes the connection the server holds, if any: the live one when drift
        turns up in a catalogue refreshed after the start. A start's own client
        is not held yet, and ``_start`` closes it. Then marks the server DEAD for
        a capability block (``DEAD_CAPABILITY_BLOCKED``): no call starts it
        again and no group routes to it, and a deliberate start checks its tools
        again. Quarantine also records ``McpServerCapabilityQuarantined``.

        A capability block never degrades, so the recovery saga, which acts on
        ``McpServerDegraded``, never retries it.
        """
        if mode == "quarantine":
            self._record_event(
                McpServerCapabilityQuarantined(
                    mcp_server_id=self.mcp_server_id,
                    reason="capability_violation: serves tools that are not in its declared expected_tools",
                )
            )
        self._close_client()
        self._mark_dead(DEAD_CAPABILITY_BLOCKED)

    def _check_serving(self) -> None:
        """Refuse unless this server may be handed a request now (must hold lock).

        For every path that takes ``self._client`` to send an upstream request.
        ``ensure_ready()`` returning is not enough. The state can change between
        it and this lock. The catalogue can also gain a tool after the start's
        check, from a refresh or ``tools/list_changed``, and in block or
        quarantine mode that blocks the whole server, as the start would have.

        Raises:
            CapabilityBlockedError: The catalogue drifted, and a refusing mode refuses it.
            McpServerNotReadyError: The server is not READY with a client.
        """
        if self._retired:
            raise McpServerNotReadyError(self.mcp_server_id, "retired")
        if self._state != McpServerState.READY or self._client is None:
            raise McpServerNotReadyError(self.mcp_server_id, self._state.value)
        mode = self._drift_refused_by()
        if mode is not None:
            self._block_for_drift(mode)
            raise CapabilityBlockedError(self.mcp_server_id, mode)

    def _check_judged(self, tool_name: str, judged: JudgedTool | None) -> None:
        """Refuse to send a call judged on another definition than the one served now (must hold lock).

        The gates judge a call's pins before this server is known to be running,
        and `ensure_ready()` can start a new process after them (#2522).
        """
        if judged is None:
            return
        tool = self._tools.get(tool_name)
        if tool is None:
            raise ToolNotFoundError(self.mcp_server_id, tool_name)
        definition = tool.to_dict()
        if definition != judged.definition or judged.upstream not in (None, self.upstream_identity()):
            raise ToolDefinitionChangedError(self.mcp_server_id, tool_name, definition)

    def _handle_start_failure(self, error: Exception | None) -> None:
        """Handle start failure (must hold lock)."""
        # Clean up client if partially started
        if self._client:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001 -- fault-barrier: cleanup must not mask original startup error
                pass
            self._client = None
        # Unconditionally, and before the waiters are woken: the attempt's own
        # client is closed only after them (`_discard_failed_client`), and none
        # of this server's connections is active once a start has failed.
        self._metrics_publisher.set_connection_active(self.mcp_server_id, False)

        self._health.record_failure()

        # The type only, in the log line and in the event: a start failure's text
        # can carry what the upstream printed, and McpServerDegraded reaches the
        # event store, the audit log and every event handler.
        error_type = bounded_error_type(type(error).__qualname__) if error is not None else OTHER_ERROR_TYPE

        if self._state != McpServerState.INITIALIZING:
            # Stopped while it was starting. The stop stands: reading DEAD here
            # would page someone for an operator's own action.
            logger.info(f"mcp_server_start_failed_after_stop: {self.mcp_server_id}, state={self._state.value}")
            return

        # Determine new state
        if isinstance(error, CapabilityBlockedError):
            # Not a failure a retry after backoff could clear, so it never
            # degrades: DEAD for a capability block, which no call revives.
            self._block_for_drift(error.enforcement_mode)
        elif self._health.should_degrade():
            # Use direct assignment to avoid transition validation issues
            self._state = McpServerState.DEGRADED
            self._increment_version()

            logger.warning(f"mcp_server_degraded: {self.mcp_server_id}, failures={self._health.consecutive_failures}")

            self._record_event(
                McpServerDegraded(
                    mcp_server_id=self.mcp_server_id,
                    consecutive_failures=self._health.consecutive_failures,
                    total_failures=self._health.total_failures,
                    reason=error_type,
                )
            )
        else:
            self._mark_dead(DEAD_START_FAILED)

        logger.error("mcp_server_start_failed", mcp_server_id=self.mcp_server_id, error_type=error_type)

    def _enforce_l7_policy(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        l7_approval_id: str | None,
        correlation_id: str,
        identity_context_dict: dict[str, Any] | None,
        input_responses: Any = None,
    ) -> None:
        """Apply the attached MCPEgressPolicy verdict for one tool call.

        A SEP-2322 retry's ``input_responses`` are read by the argument rules
        with its arguments (#2342).

        Extracted from invoke_tool when the approval wiring (#921) pushed it
        over the complexity baseline that told us to split before extending.
        Raises to block, returns to proceed; Audit mode records and returns.
        """
        # L7 egress policy (MCPEgressPolicy): evaluate the tool call before we
        # wake the server or touch the upstream. The verdict (deny / require-
        # approval) is applied per the policy's mode (ADR-013):
        #   - Enforce (default): block -- raise, so a denied or approval-gated
        #     call never reaches the wire (and never cold-starts a server).
        #   - Audit: observe -- record the would-be verdict as a domain event and
        #     let the call proceed. This is the safe adoption path: an operator
        #     sees a policy's impact before switching it on.
        # A policy with no mode (programmatic or a mode-less older-operator
        # payload) resolves to Enforce -- it keeps blocking (fail-closed).
        if self._l7_policy is not None:
            from mcp_hangar.context import get_routing_headers

            from ..policies.egress_l7 import evaluate

            headers = get_routing_headers()
            decision = evaluate(tool_name, arguments, self._l7_policy, headers, input_responses=input_responses)
            self._apply_l7_decision(decision, tool_name, l7_approval_id, correlation_id, identity_context_dict)

    def enforce_l7_on_task_answers(
        self, tool_name: str, input_responses: Any, correlation_id: str, identity_context_dict: dict[str, Any] | None
    ) -> None:
        """Apply the attached policy's argument rules to a ``tasks/update``'s answers (#2388).

        The answers get what a ``tools/call`` retry's answers get (#2342), with
        the same records and mode: Enforce raises ``EgressPolicyDeniedError``,
        Audit records the would-be verdict and returns. Only the argument rules
        decide (see ``evaluate_answers``). The caller publishes the events.
        """
        if self._l7_policy is None:
            return
        from ..policies.egress_l7 import evaluate_answers

        decision = evaluate_answers(input_responses, self._l7_policy)
        self._apply_l7_decision(decision, tool_name, None, correlation_id, identity_context_dict)

    def _apply_l7_decision(
        self,
        decision: Any,
        tool_name: str,
        l7_approval_id: str | None,
        correlation_id: str,
        identity_context_dict: dict[str, Any] | None,
    ) -> None:
        """Apply one L7 verdict per the policy's mode: raise to block, return to proceed."""
        from ..policies.egress_l7 import PolicyMode, ToolAction

        if self._l7_policy is not None:
            would_block = decision.action in (ToolAction.DENY, ToolAction.REQUIRE_APPROVAL)
            if would_block:
                if self._l7_policy.mode is PolicyMode.AUDIT:
                    self._observe_l7_verdict(decision, L7VerdictKind.AUDIT_OBSERVED)
                    self._record_event(
                        EgressPolicyViolationObserved(
                            mcp_server_id=self.mcp_server_id,
                            tool_name=tool_name,
                            would_be_action=decision.action.value,
                            reasons=list(decision.reasons),
                            correlation_id=correlation_id,
                            identity_context=identity_context_dict,
                            # Which policy said so (#1129). Without it, telling
                            # two records apart across a policy change means
                            # joining by timestamp against EgressPolicySet.
                            policy_id=decision.policy_id,
                        )
                    )
                    logger.warning(
                        "egress_policy_violation_observed",
                        mcp_server_id=self.mcp_server_id,
                        tool_name=tool_name,
                        would_be_action=decision.action.value,
                        reasons=list(decision.reasons),
                        policy_id=decision.policy_id,
                        inspection_failed=decision.inspection_failed,
                    )
                    # Audit mode: fall through and proceed with the call.
                elif decision.action is ToolAction.DENY:
                    self._observe_l7_verdict(decision, L7VerdictKind.DENY)
                    self._record_egress_enforcement(decision, tool_name, correlation_id, identity_context_dict, "deny")
                    raise EgressPolicyDeniedError(
                        self.mcp_server_id, tool_name, "; ".join(decision.reasons), policy_id=decision.policy_id
                    )
                elif l7_approval_id is not None:  # REQUIRE_APPROVAL, granted upstream
                    # The approval gate asked a human, got a yes, and
                    # revalidated it at dispatch (#921). The id carries no
                    # authority here -- deny above still wins if the policy
                    # hardened during the hold; this branch only converts the
                    # require-approval verdict the approval was granted FOR.
                    self._observe_l7_verdict(decision, L7VerdictKind.APPROVAL_HONORED)
                    logger.info(
                        "egress_policy_approval_honored",
                        mcp_server_id=self.mcp_server_id,
                        tool_name=tool_name,
                        approval_id=l7_approval_id,
                    )
                else:  # ToolAction.REQUIRE_APPROVAL, nobody asked or nobody answered
                    self._observe_l7_verdict(decision, L7VerdictKind.REQUIRE_APPROVAL)
                    self._record_egress_enforcement(
                        decision, tool_name, correlation_id, identity_context_dict, "require_approval"
                    )
                    raise EgressPolicyApprovalRequiredError(self.mcp_server_id, tool_name, policy_id=decision.policy_id)
            else:
                self._observe_l7_verdict(decision, L7VerdictKind.ALLOW)

    def _record_egress_enforcement(
        self,
        decision: Any,
        tool_name: str,
        correlation_id: str | None,
        identity_context_dict: dict[str, Any] | None,
        action: str,
    ) -> None:
        """Leave a record of a refusal the policy actually applied (#1128).

        Audit mode -- the mode that changes nothing -- recorded an event, a
        warning and a metric. Enforce mode, refusing the call for real, recorded
        a `logger.debug` line in the batch fault barrier carrying the generic
        caller-facing message, with the reasons the policy computed dropped on
        the way out. The enforcing verdict was the least auditable one in the
        product, and it is the one an auditor asks about.

        The event is recorded before the raise, and the invoke handler publishes
        collected events in a `finally`, so the refusal survives the exception
        that carries it to the caller.
        """
        self._record_event(
            EgressPolicyEnforced(
                mcp_server_id=self.mcp_server_id,
                tool_name=tool_name,
                action=action,
                reasons=list(decision.reasons),
                correlation_id=correlation_id,
                identity_context=identity_context_dict,
                policy_id=decision.policy_id,
                rule_kind=decision.rule_kind,
            )
        )
        logger.warning(
            "egress_policy_enforced",
            mcp_server_id=self.mcp_server_id,
            tool_name=tool_name,
            action=action,
            reasons=list(decision.reasons),
            rule_kind=decision.rule_kind,
            policy_id=decision.policy_id,
            inspection_failed=decision.inspection_failed,
        )

    def _observe_l7_verdict(self, decision: Any, verdict: L7VerdictKind) -> None:
        """Hand the verdict this call got to the observer port (#1295), once per call.

        A ``tasks/update``'s answers get one too (#2388): ``rule_kind`` is
        ``arguments`` for every such verdict, ``allow`` included.

        Built from the decision already made; nothing is evaluated again. A
        telemetry failure must not change what the policy decided, so it is
        swallowed here, before the branch that raises.
        """
        try:
            get_default_l7_verdict_observer().observe(
                L7Verdict(
                    verdict=verdict,
                    mode=self._l7_policy.mode.value if self._l7_policy is not None else "",
                    rule_kind=decision.rule_kind,
                    policy_id=decision.policy_id,
                    inspection_failed=decision.inspection_failed,
                )
            )
        except Exception:  # noqa: BLE001 -- fault-barrier: an observer must not change a policy verdict
            pass

    def invoke_tool(  # noqa: C901 -- baseline CC=18 after the L7 split (#921); split further before extending
        self,
        tool_name: str,
        arguments: dict[str, Any],
        timeout: float = 30.0,
        l7_approval_id: str | None = None,
        progress_token: str | None = None,
        logical_target: str = "",
        upstream_input: dict[str, Any] | None = None,
        judged: JudgedTool | None = None,
    ) -> dict[str, Any]:
        """
        Invoke a tool on this mcp_server.

        Thread-safe. Ensures mcp_server is ready before invocation.

        Uses a multi-lock-cycle pattern to avoid holding the lock during I/O:
        - Lock cycle 1: Ensure ready, check tool exists, decide if refresh needed
        - Refresh phase (outside lock): tools/list RPC if needed
        - Lock cycle 2 (if refreshed): Apply results, re-check tool, prepare invocation
        - Invocation phase (outside lock): tools/call RPC
        - Lock cycle 3: Update state based on result

        Args:
            tool_name: Name of the tool to invoke
            arguments: Tool arguments
            timeout: Timeout in seconds
            logical_target: What the caller named -- the group, for a call
                dispatched to this server as a group's member (#1594). Stored
                on ToolInvocationCompleted/Failed, which audit keys on; empty
                when the caller named this server.
            upstream_input: A SEP-2322 retry's ``inputResponses`` and
                ``requestState``, sent with the call as they are (#2313).
            judged: The definition the call's pins were judged on (#2522). It
                is compared with the catalogue under the lock that takes the
                client, so the process checked is the process called.

        Returns:
            Tool result dictionary

        Raises:
            CannotStartMcpServerError: If mcp_server cannot be started
            ToolNotFoundError: If tool doesn't exist
            ToolDefinitionChangedError: If the tool is not the one *judged*
            ToolInvocationError: If invocation fails
        """
        from mcp_hangar.context import get_identity_context

        correlation_id = str(CorrelationId())
        idt_ctx = get_identity_context()
        identity_context_dict = idt_ctx.to_dict() if idt_ctx else None

        self._enforce_l7_policy(
            tool_name,
            arguments,
            l7_approval_id,
            correlation_id,
            identity_context_dict,
            input_responses=(upstream_input or {}).get("inputResponses"),
        )

        # Wait outside the invocation lock so a concurrent starter can finalize
        # state and signal every cold-start waiter. A call, so a DEAD server
        # waits out its backoff (#1361).
        self.ensure_ready(by_call=True)

        # Lock cycle 1: Validation, check tool, maybe prepare refresh
        needs_refresh = False
        tool_found = False
        client = None
        session = None
        with self._lock:
            self._check_serving()
            if self._tools.has(tool_name):
                tool_found = True
            elif not self._refresh_in_progress:
                # We will perform the refresh -- claim the slot
                self._refresh_in_progress = True
                needs_refresh = True
            # else: another thread is refreshing, we skip and re-check later

            if tool_found:
                # Tool exists, proceed directly to invocation
                self._check_judged(tool_name, judged)
                self._health._total_invocations += 1
                client, session = self._client, self._session
                self._record_event(
                    ToolInvocationRequested(
                        mcp_server_id=self.mcp_server_id,
                        tool_name=tool_name,
                        correlation_id=correlation_id,
                        arguments=arguments,
                        identity_context=identity_context_dict,
                    )
                )

        # Refresh phase (outside lock): tools/list RPC
        if needs_refresh:
            refresh_error = None
            refresh_result = None
            # Copy client reference for I/O -- already validated as READY above
            with self._lock:
                refresh_client, listed_on = self._client, self._session

            if refresh_client is None:
                raise ToolInvocationError(self.mcp_server_id, "mcp_server client is None")

            try:
                refresh_result = _list_all_tools(
                    lambda params: _send(refresh_client, "tools/list", params, listed_on, timeout=5.0),
                    self.mcp_server_id,
                )
            except (OSError, TimeoutError, ClientError) as e:
                refresh_error = e
                logger.warning(f"tool_refresh_failed: {self.mcp_server_id}, error={e}")

            # Lock cycle 2: Apply refresh results, clear flag, re-check tool.
            # A refreshed catalogue is announced after the lock is released,
            # found tool or not: the front door serves its projection (#1366).
            refreshed = False
            try:
                with self._lock:
                    self._refresh_in_progress = False

                    if isinstance(refresh_error, UpstreamPeerKeyMismatchError):
                        # The call is refused with the transport's reason, not
                        # reported as a tool the upstream does not list.
                        self._health.record_failure()
                        raise refresh_error

                    # A session renewed meanwhile brought its own, later list (#2528).
                    stale = self._session is not listed_on
                    if refresh_error is None and refresh_result and "result" in refresh_result and not stale:
                        tool_list = refresh_result.get("result", {}).get("tools", [])
                        self._tools.update_from_list(tool_list)
                        refreshed = True

                    # Again: the state may have moved during the refresh, and the
                    # refreshed catalogue has not been checked.
                    self._check_serving()

                    if not self._tools.has(tool_name):
                        raise ToolNotFoundError(self.mcp_server_id, tool_name)

                    self._check_judged(tool_name, judged)
                    tool_found = True
                    self._health._total_invocations += 1
                    client, session = self._client, self._session
                    self._record_event(
                        ToolInvocationRequested(
                            mcp_server_id=self.mcp_server_id,
                            tool_name=tool_name,
                            correlation_id=correlation_id,
                            arguments=arguments,
                            identity_context=identity_context_dict,
                        )
                    )
            finally:
                if refreshed:
                    self._announce_catalogue()
        elif not tool_found:
            # Another thread is refreshing but tool still not found -- raise
            raise ToolNotFoundError(self.mcp_server_id, tool_name)

        # Invocation phase (outside lock): tools/call RPC
        start_time = time.time()
        response = None
        invocation_error = None

        if client is None:
            raise ToolInvocationError(self.mcp_server_id, "mcp_server client is None")

        def retake() -> tuple[Any, object | None]:
            """The client and session to send the call on again: what it was checked for, once more (#2528)."""
            nonlocal client
            with self._lock:
                self._check_serving()
                self._check_judged(tool_name, judged)
                client = self._client
                return client, self._session

        try:
            response = self._call_with_session_recovery(
                client,
                "tools/call",
                _tool_call_params(tool_name, arguments, progress_token, upstream_input),
                timeout=timeout,
                session=session,
                retake=retake,
            )
        except (ResponseTooLarge, ParamHeaderRefusedError):
            # A limit the gateway enforces, or a call its client would not send
            # (#2011), not a fault of the server: each keeps its own type for the
            # caller and does not count against the server.
            raise
        except (OSError, TimeoutError, ClientError) as e:
            invocation_error = e

        # Lock cycle 3: Update state based on result
        with self._lock:
            if invocation_error is not None:
                self._health.record_failure()

                duration_ms = (time.time() - start_time) * 1000
                self._record_event(
                    ToolInvocationFailed(
                        mcp_server_id=self.mcp_server_id,
                        tool_name=tool_name,
                        correlation_id=correlation_id,
                        duration_ms=duration_ms,
                        error_message=str(invocation_error),
                        error_type=type(invocation_error).__name__,
                        identity_context=identity_context_dict,
                        logical_target=logical_target,
                        failure_code=getattr(invocation_error, "failure_code", None),
                        observed_peer_spki=getattr(invocation_error, "observed_peer_spki", None),
                        declared_key_issuance=self._declared_key_issuance(),
                    )
                )

                logger.error(
                    f"tool_invocation_failed: {correlation_id}, "
                    f"mcp_server={self.mcp_server_id}, tool={tool_name}, error={invocation_error}"
                )

                if isinstance(invocation_error, UpstreamPeerKeyMismatchError):
                    # Recorded above like any failed call; raised as itself so the
                    # executor records `deny` with its reason (ADR-030 §5), under
                    # this correlation id: the two events are one refusal.
                    invocation_error.details["correlation_id"] = correlation_id
                    raise invocation_error
                raise ToolInvocationError(
                    self.mcp_server_id,
                    str(invocation_error),
                    {"tool_name": tool_name, "correlation_id": correlation_id},
                ) from invocation_error

            if response is None:
                raise ToolInvocationError(self.mcp_server_id, "No response from mcp_server")

            if "error" in response:
                error_msg = response["error"].get("message", "unknown")
                self._health.record_invocation_failure()

                duration_ms = (time.time() - start_time) * 1000
                self._record_event(
                    ToolInvocationFailed(
                        mcp_server_id=self.mcp_server_id,
                        tool_name=tool_name,
                        correlation_id=correlation_id,
                        duration_ms=duration_ms,
                        error_message=error_msg,
                        error_type=_rpc_error_type(response["error"]),
                        identity_context=identity_context_dict,
                        logical_target=logical_target,
                        upstream_peer_spki=_served_peer_spki(client),
                        declared_key_issuance=self._declared_key_issuance(),
                    )
                )

                raise ToolInvocationError(
                    self.mcp_server_id,
                    f"tool_error: {error_msg}",
                    {
                        "tool_name": tool_name,
                        "correlation_id": correlation_id,
                        # Whether the error answers the request or reports a broken
                        # exchange: a group reads it to judge the member (#1409).
                        "jsonrpc_code": _rpc_error_code(response["error"]),
                        # The one upstream error the front door may answer with (#2315).
                        "missing_capability": _missing_capability_error(response["error"]),
                    },
                )

            # Before anything reads it: no upstream may pass for Hangar (ADR-029 s12.3).
            result = without_refusal_keys(response.get("result", {}))

            # A backend tool result with isError:true is a tool-level failure,
            # even though the JSON-RPC envelope carries no protocol error. Map it
            # to a failure here (the single authoritative point) so downstream
            # health, batch counts, and events all reflect reality. The raw result
            # rides along in the error's details, and the executor hands it to the
            # caller unchanged (#1900).
            if isinstance(result, dict) and result.get("isError"):
                # Tool-level errors live in the content blocks (typically
                # [{"type": "text", "text": ...}]), not the JSON-RPC error
                # envelope. Extract the text for diagnostics.
                content = result.get("content")
                error_msg = "tool reported isError"
                if isinstance(content, list):
                    texts = [str(block["text"]) for block in content if isinstance(block, dict) and block.get("text")]
                    if texts:
                        error_msg = "; ".join(texts)

                self._health.record_invocation_failure()

                duration_ms = (time.time() - start_time) * 1000
                self._record_event(
                    ToolInvocationFailed(
                        mcp_server_id=self.mcp_server_id,
                        tool_name=tool_name,
                        correlation_id=correlation_id,
                        duration_ms=duration_ms,
                        error_message=error_msg,
                        error_type="tool_error",
                        identity_context=identity_context_dict,
                        logical_target=logical_target,
                        upstream_peer_spki=_served_peer_spki(client),
                        declared_key_issuance=self._declared_key_issuance(),
                    )
                )

                raise ToolInvocationError(
                    self.mcp_server_id,
                    f"tool_error: {error_msg}",
                    {
                        "tool_name": tool_name,
                        "correlation_id": correlation_id,
                        "is_error": True,
                        "content": result.get("content"),
                        # The whole answer, so a caller that is owed it unchanged
                        # (`_meta` envelopes, `structuredContent`) can have it (#1900).
                        "result": result,
                    },
                )

            # Answered. A question is an answer too: it counts for the server's
            # health, and only the event's outcome tells it from a result (#2431).
            asks = isinstance(result, dict) and result.get("resultType") == "input_required"
            duration_ms = (time.time() - start_time) * 1000
            self._health.record_success()
            self._last_used = time.time()

            self._record_event(
                ToolInvocationCompleted(
                    mcp_server_id=self.mcp_server_id,
                    tool_name=tool_name,
                    correlation_id=correlation_id,
                    duration_ms=duration_ms,
                    result_size_bytes=len(str(result)),
                    identity_context=identity_context_dict,
                    logical_target=logical_target,
                    upstream_peer_spki=_served_peer_spki(client),
                    declared_key_issuance=self._declared_key_issuance(),
                    outcome=OUTCOME_INPUT_REQUIRED if asks else OUTCOME_SUCCESS,
                )
            )

            logger.debug(f"tool_invoked: {correlation_id}, mcp_server={self.mcp_server_id}, tool={tool_name}")

            return result

    def relay_request(self, method: str, params: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
        """Relay a raw JSON-RPC request to the live upstream client.

        This is the follow-up path for an already-minted governed task (ADR-014
        task relay): a client later sends ``tasks/get`` / ``tasks/result`` /
        ``tasks/cancel`` and Hangar must forward that request verbatim to the
        SAME upstream MCP server that minted the task.

        Unlike ``invoke_tool``, this NEVER cold-starts the server. If the server
        is not already live we fail -- we do not launch it (the task's upstream
        is gone, so there is nothing to relay to). It applies no L7/egress/consent
        logic; it is a thin transport relay. Trace/_meta injection is handled
        inside ``client.call``.

        The client reference is copied under the same lock ``invoke_tool`` uses
        (see the invocation-phase pattern around mcp_server.py:1095), and the
        network ``.call`` is issued OUTSIDE the lock.

        Args:
            method: JSON-RPC method to forward verbatim (e.g. "tasks/get").
            params: JSON-RPC params to forward verbatim.
            timeout: Timeout in seconds.

        Returns:
            The raw JSON-RPC response dict as-is (the ``{"result": ...}`` /
            ``{"error": ...}`` shape). Not unwrapped or interpreted -- the caller
            validates the payload into a typed result.

        Raises:
            ToolInvocationError: If the upstream client is absent or not alive
                (relay-unavailable), or if the transport call fails.
        """
        # Copy the live client under the lock; do NOT cold-start. Mirrors the
        # invoke_tool invocation-phase copy-under-lock-then-call-outside-lock,
        # including its check that the server may be handed a request at all.
        with self._lock:
            try:
                self._check_serving()
            except (CapabilityBlockedError, McpServerNotReadyError) as e:
                raise ToolInvocationError(
                    self.mcp_server_id,
                    f"relay unavailable: {e}",
                    {"method": method},
                ) from e
            client = self._client
            if client is None or not client.is_alive():
                raise ToolInvocationError(
                    self.mcp_server_id,
                    "relay unavailable: mcp_server client is not live",
                    {"method": method},
                )

        # Transport phase (outside lock): forward method + params verbatim.
        try:
            response = client.call(method, params, timeout=timeout)
        except ResponseTooLarge:
            raise
        except UpstreamPeerKeyMismatchError:
            with self._lock:
                self._health.record_failure()
            raise
        except (OSError, TimeoutError, ClientError) as e:
            raise ToolInvocationError(
                self.mcp_server_id,
                str(e),
                {"method": method},
            ) from e

        # Return the raw response dict as-is; the caller validates the payload.
        # No cast needed since the client is typed by TransportClient -- it was
        # only ever there because the attribute was Any.
        return response

    def _announce_catalogue(self) -> None:
        """Tell the application this server's catalogue was refreshed (#1366). Without the lock.

        The listener projects it, and the projection's own listeners tell the
        front door's clients. Fault-barriered: whoever refreshed goes on either way.
        """
        from ..services import tool_catalogue_changes

        try:
            tool_catalogue_changes.announce(self.mcp_server_id)
        except Exception as exc:  # noqa: BLE001 -- fault-barrier: a failed projection must not fail the refresher
            logger.warning(
                "tool_projection_refresh_failed",
                mcp_server_id=self.mcp_server_id,
                error_type=bounded_error_type(type(exc).__qualname__),
            )

    def recheck_catalogue(self) -> bool:
        """Re-list a READY server's tools, and project them if they changed (#1693). Never starts it.

        For the pin re-check worker: an upstream can change a tool without
        sending ``tools/list_changed``, and the digest gate compares a pin with
        the catalogue, not with the upstream. Copy the client under the lock,
        list outside it, swap the catalogue under it only if the server is
        still READY on that client -- the three phases ``health_check`` uses.
        A listing that fails keeps the catalogue it had.

        Returns:
            Whether the catalogue changed and was announced from this listing.
        """
        with self._lock:
            if self._state != McpServerState.READY or self._client is None:
                return False
            client, session = self._client, self._session
        try:
            response = _list_all_tools(
                lambda params: self._call_with_session_recovery(
                    client, "tools/list", params, timeout=5.0, session=session
                ),
                self.mcp_server_id,
            )
        except (OSError, TimeoutError, ClientError) as exc:
            logger.warning(
                "tool_catalogue_recheck_failed",
                mcp_server_id=self.mcp_server_id,
                error_type=bounded_error_type(type(exc).__qualname__),
            )
            return False
        if "result" not in response:
            return False
        with self._lock:
            if self._state != McpServerState.READY or self._client is not client:
                return False
            if self._session is not session:
                return False  # The renewal listed the tools again, and announced a change (#2528).
            before = self._tools.to_dict()
            self._tools.update_from_list(response.get("result", {}).get("tools", []))
            changed = self._tools.to_dict() != before
        if changed:
            self._announce_catalogue()
        return changed

    def _refresh_tools(self) -> bool:
        """Refresh tool catalog from mcp_server.

        Note: This performs I/O (tools/list RPC). Callers should prefer the
        two-lock-cycle pattern in invoke_tool() which performs the RPC outside
        the lock. This method is retained for internal use but should NOT be
        called while holding the mcp_server lock.

        Returns:
            Whether the catalogue was replaced from a fresh listing. ``False``
            when there was no live client or the listing failed, and the
            catalogue is the one it was.
        """
        with self._lock:
            upstream, session = self._client, self._session
        if not upstream or not upstream.is_alive():
            return False

        try:
            tools_resp = _list_all_tools(
                lambda params: self._call_with_session_recovery(
                    upstream, "tools/list", params, timeout=5.0, session=session
                ),
                self.mcp_server_id,
            )
            if "result" in tools_resp:
                tool_list = tools_resp.get("result", {}).get("tools", [])
                with self._lock:
                    if self._session is not session:
                        return True  # A renewal replaced it, from a later listing (#2528).
                    self._tools.update_from_list(tool_list)
                return True
        except (OSError, TimeoutError, ClientError) as e:
            logger.warning(f"tool_refresh_failed: {self.mcp_server_id}, error={e}")
        return False

    def health_check(self) -> bool:
        """
        Perform active health check.

        Thread-safe. Returns True if healthy.

        Note: Follows "copy reference under lock, I/O outside lock" pattern.
        """
        # Phase 1: Check state and get client reference under lock
        with self._lock:
            if self._state != McpServerState.READY:
                return False

            if not self._client or not self._client.is_alive():
                self._lost_connection()
                return False

            # Copy client reference for I/O outside lock
            client, session = self._client, self._session

        # Phase 2: Perform health check I/O outside lock
        start_time = time.time()
        check_error = None
        # What the warning logs: never the error's text, which is upstream's (GHSA-qwq2-7g49-jxc6).
        check_error_type: str | None = None
        response = None

        try:
            # Through the same recovery a call gets: after an upstream restart the
            # probe hit the stale session, failed, and counted against the server
            # until three failures degraded it and a restart reconnected it, minutes
            # after the upstream was back (#1699).
            response = self._call_with_session_recovery(client, "tools/list", {}, timeout=5.0, session=session)
            if "error" in response:
                check_error = Exception(response["error"].get("message", "unknown"))
                check_error_type = _rpc_error_type(response["error"])
        # A ClientError is a probe that got no answer: over HTTP, a refused
        # connection is one (#1698). Caught here, it degrades the server like a
        # timeout does; escaping, it left a stopped upstream READY for good.
        except (OSError, TimeoutError, ClientError) as e:
            check_error = e
            check_error_type = bounded_error_type(type(e).__qualname__)
        duration_ms = (time.time() - start_time) * 1000

        # Phase 3: Update state based on result under lock
        with self._lock:
            # Re-check state in case it changed during I/O
            if self._state != McpServerState.READY:
                return False

            if check_error is not None:
                self._health.record_failure()

                self._record_event(
                    HealthCheckFailed(
                        mcp_server_id=self.mcp_server_id,
                        consecutive_failures=self._health.consecutive_failures,
                        error_message=str(check_error),
                        duration_ms=duration_ms,
                    )
                )

                # The JSON-RPC code, or the transport exception's class: never the text.
                logger.warning(f"health_check_failed: {self.mcp_server_id}, error_type={check_error_type}")

                if self._health.should_degrade():
                    self._state = McpServerState.DEGRADED
                    self._increment_version()

                    logger.warning(f"mcp_server_degraded_by_health_check: {self.mcp_server_id}")

                    self._record_event(
                        McpServerDegraded(
                            mcp_server_id=self.mcp_server_id,
                            consecutive_failures=self._health.consecutive_failures,
                            total_failures=self._health.total_failures,
                            reason=DEGRADED_BY_HEALTH_CHECKS,
                        )
                    )

                return False

            # Success
            self._health.record_success()

            self._record_event(HealthCheckPassed(mcp_server_id=self.mcp_server_id, duration_ms=duration_ms))

            return True

    def maybe_shutdown_idle(self) -> bool:
        """
        Shutdown if idle past TTL.

        Thread-safe. Returns True if shutdown was performed.
        """
        with self._lock:
            if self._state != McpServerState.READY:
                return False

            idle_time = time.time() - self._last_used
            if idle_time > self._idle_ttl.seconds:
                self._record_event(
                    McpServerIdleDetected(
                        mcp_server_id=self.mcp_server_id,
                        idle_duration_s=idle_time,
                        last_used_at=self._last_used,
                    )
                )

                logger.info(f"mcp_server_idle_shutdown: {self.mcp_server_id}, idle={idle_time:.1f}s")
                self._shutdown_internal(reason="idle")
                return True

            return False

    def shutdown(self, reason: str = "shutdown") -> None:
        """Explicit shutdown (public API). Thread-safe.

        ``reason`` is the recorded ``McpServerStopped.reason``. The stop command
        passes its own, so an operator's stop, a failback or a block is not
        recorded as ``shutdown`` (#1466).
        """
        with self._lock:
            self._shutdown_internal(reason=reason)

    def stop(self) -> None:
        """Stop the mcp_server. Alias for shutdown(). Thread-safe."""
        self.shutdown()

    def give_up(self, reason: str) -> bool:
        """Stop trying: close a degraded server's connection and leave it DEAD.

        What the recovery saga does when it runs out of retries (#1361). It used
        to stop the server instead, which returned it to COLD -- the state of a
        server nobody has called yet -- so an outage read as an idle server.
        It is still recorded as a stop, with its own reason,
        ``STOPPED_BY_GIVING_UP`` (#1360), and then as the move to DEAD.

        Only from DEGRADED, the state the saga gives up on. In any other state
        the server moved on after the event the saga acted on -- a call started
        it, an operator stopped it -- and that stands. DEAD is not terminal: a
        deliberate start leaves it through `ensure_ready()`, and so does a call
        naming it once its backoff has passed. A group does not route to it.

        Thread-safe.

        Returns:
            Whether the server was given up on.
        """
        with self._lock:
            if self._state != McpServerState.DEGRADED:
                logger.info(
                    "mcp_server_give_up_skipped",
                    mcp_server_id=self.mcp_server_id,
                    state=self._state.value,
                    reason=reason,
                )
                return False
            self._close_client()
            # As a stop does: nothing should list the tools of a server that is
            # not running. A start lists them again.
            self._tools.clear()
            self._meta.clear()
            # A stop, so the stop counter, the audit log and the stream tell a
            # give-up from an idle reap or an operator's stop. Before the move
            # to DEAD: a stop replays to COLD, and the move that follows leaves
            # the stream, and the state gauge, at DEAD.
            self._record_event(McpServerStopped(mcp_server_id=self.mcp_server_id, reason=STOPPED_BY_GIVING_UP))
            self._mark_dead(DEAD_GIVEN_UP)
        logger.warning("mcp_server_given_up", mcp_server_id=self.mcp_server_id, reason=reason)
        return True

    def _lost_connection(self) -> None:
        """READY, but with no live connection (must hold lock).

        A connection that died is a crash: close what is left of it and go DEAD.
        No connection at all is not: that is READY read back from the event log
        after this process restarted, with nothing ever connected in it, and a
        server that is simply not running is COLD.
        """
        if self._client is None:
            self._transition_to(McpServerState.COLD)
            return
        logger.warning(f"mcp_server_dead: {self.mcp_server_id}")
        self._close_client()
        self._mark_dead(DEAD_CRASHED)

    def _close_client(self) -> None:
        """Close the connection, if there is one (must hold lock)."""
        if self._client:
            try:
                self._client.close()
            except Exception as e:  # noqa: BLE001 -- fault-barrier: shutdown cleanup must not propagate
                logger.warning(f"shutdown_error: {self.mcp_server_id}, error={e}")
            self._client = None
            self._metrics_publisher.set_connection_active(self.mcp_server_id, False)

    def _shutdown_internal(self, reason: str = "shutdown") -> None:
        """Shutdown implementation (must hold lock)."""
        self._close_client()

        self._state = McpServerState.COLD
        self._increment_version()
        self._tools.clear()
        self._meta.clear()

        self._record_event(McpServerStopped(mcp_server_id=self.mcp_server_id, reason=reason))

    # --- Compatibility Methods ---

    def get_tool_names(self) -> list[str]:
        """Get list of available tool names."""
        with self._lock:
            return self._tools.list_names()

    def get_tools_dict(self) -> dict[str, ToolSchema]:
        """Get tools as dictionary (for backward compatibility)."""
        with self._lock:
            return self._tools.to_dict()

    def get_tool_schemas(self) -> list[ToolSchema]:
        """Return a copy of the current tool schemas.

        Returns the tools known to this mcp_server. Thread-safe: takes a
        snapshot under lock and returns it.

        Returns:
            List of ToolSchema value objects.
        """
        with self._lock:
            return list(self._tools.list_tools())

    _SECRET_KEYS = frozenset({"bearer_token", "api_key", "basic_password"})

    @staticmethod
    def _redact_auth_config(auth: dict[str, Any]) -> dict[str, Any]:
        """Return a copy of auth config with secret values redacted.

        Args:
            auth: Authentication configuration dict.

        Returns:
            Copy with sensitive values replaced by [REDACTED].
        """
        redacted = {}
        for k, v in auth.items():
            if k in McpServer._SECRET_KEYS and isinstance(v, str):
                redacted[k] = "[REDACTED]"
            else:
                redacted[k] = v
        return redacted

    def to_config_dict(self) -> dict[str, Any]:
        """Return YAML-compatible config spec dict.

        Returns the minimal representation for round-trip:
        load_config(to_config_dict()) produces an equivalent McpServer.

        Secrets are redacted, because this output is served: `GET /config`,
        `POST /config/export` and `GET /config/diff` all reach it under
        `config:read`, and it is logged. So the output is NOT suitable for a
        lossless round-trip of secrets, and that is deliberate.

        Two things are redacted, not one. The remote `auth` block was, and the
        docstring said so; `env` was not, which is where a SUBPROCESS server's
        credentials live and where the documentation tells an operator to put
        them (`GITHUB_TOKEN: ${GITHUB_TOKEN}`, resolved by the time it reaches
        this aggregate). A principal with a custom `config:read` role -- the
        GitOps drift bot, the config reviewer -- got the resolved value in
        YAML (#1169). Every value of a remote server's `http.headers` is
        redacted as well, whatever the header is called; the names are kept
        (#2393).

        Returns:
            Dictionary of mcp_server configuration fields, omitting optional
            fields that are empty or equal to their defaults.
        """
        spec: dict[str, Any] = {
            "mode": self._mode.value,
            "idle_ttl_s": self._idle_ttl.seconds,
            "health_check_interval_s": self._health_check_interval.seconds,
        }
        if self._command:
            spec["command"] = list(self._command)
        if self._image:
            spec["image"] = self._image
        if self._endpoint:
            spec["endpoint"] = self._endpoint
        if self._env:
            spec["env"] = redact_arguments(dict(self._env))
        if self._description:
            spec["description"] = self._description
        if self._volumes:
            spec["volumes"] = list(self._volumes)
        if self._network and self._network != "none":
            spec["network"] = self._network
        if not self._read_only:
            spec["read_only"] = False
        if self._capabilities is not None:
            spec["capabilities"] = self._capabilities  # Phase 38: serialization in future plan
        if self._mode == McpServerMode.REMOTE:
            if self._auth_config:
                spec["auth"] = self._redact_auth_config(self._auth_config)
            if self._tls_config:
                spec["tls"] = dict(self._tls_config)
            if self._http_config:
                spec["http"] = redact_http_headers(self._http_config)
        return spec

    def _record_event(self, event: Any) -> None:
        # A retired copy shares its stream with the copy that replaced it. A
        # health check or a lost connection on it must not leave that stream
        # saying the server is DEGRADED or DEAD, which a restart would replay.
        if getattr(self, "_retired", False):
            return
        super()._record_event(event)

    def connection_declaration(self) -> tuple[str | None, str]:
        """The endpoint and `tls` block the live client was built from, or the declared ones without a client."""
        with self._lock:
            if self._client is not None and self._connected_with is not None:
                return self._connected_with
            return connection_declaration(self._endpoint, self._tls_config)

    @property
    def is_retired(self) -> bool:
        """Whether this copy was replaced and serves nothing again."""
        return self._retired

    def retire(self) -> Any:
        """Take this copy out of service for good, and hand back its client for closing.

        For the fleet projection, which replaces a key-pinned server's copy when
        its key list or endpoint changed elsewhere (ADR-030 §8). The copy then
        refuses `ensure_ready` and calls; a start already under way refuses too
        and closes its own client. Nothing is closed here and no event is
        recorded: the projection does no I/O and publishes nothing, so the
        caller closes the client off the tail.

        Returns:
            The client this copy held, or None.
        """
        with self._lock:
            self._retired = True
            client, self._client = self._client, None
        logger.info("mcp_server_retired", mcp_server_id=self.mcp_server_id)
        return client

    def reconfigure_connection(self, endpoint: str | None, tls: dict[str, Any] | None) -> None:
        """Change a remote server's endpoint and `tls` block, as an operator declared them (ADR-030 §4b).

        Set over the API, the endpoint is a human's: it is held to the SSRF
        policy at connect time like any registered one. The start backoff and
        the failure count start again, so failures against an old address do
        not hold the new one back. A live client keeps the old declaration
        until the fleet projection replaces this copy. Records no event:
        `update_config` records the one update.
        """
        identity = PeerIdentity.from_tls(tls)
        with self._lock:
            self._endpoint = endpoint
            self._tls_config = tls
            self._peer_identity = identity
            self._provenance = Provenance.HUMAN
            self._discovered_as = None
            self._runtime_addresses = None
            self._enforce_ssrf = endpoint is not None
            self._health.reset()

    def adopt_config(
        self,
        description: str | None,
        env: dict[str, str] | None,
        idle_ttl_s: int,
        health_check_interval_s: int,
    ) -> None:
        """Take the fields another replica changed, as the shared row records them (#1955).

        The projection's half of `update_config`: the change was decided and
        recorded where it was made, so nothing is recorded here, or every
        replica would echo it back.
        """
        with self._lock:
            self._description = description
            self._env = dict(env or {})
            self._idle_ttl = IdleTTL(idle_ttl_s)
            self._health_check_interval = HealthCheckInterval(health_check_interval_s)

    def update_config(
        self,
        description: str | None = None,
        env: dict[str, str] | None = None,
        idle_ttl_s: int | None = None,
        health_check_interval_s: int | None = None,
    ) -> None:
        """Update mutable configuration fields and record a domain event.

        Only non-None arguments are applied; fields not passed are unchanged.
        Acquires self._lock internally -- do NOT call under an external lock.

        Args:
            description: New human-readable description (optional).
            env: New environment variable dict (replaces existing, optional).
            idle_ttl_s: New idle TTL in seconds (optional).
            health_check_interval_s: New health check interval in seconds (optional).
        """
        with self._lock:
            if description is not None:
                self._description = description
            if env is not None:
                self._env = dict(env)
            if idle_ttl_s is not None:
                self._idle_ttl = IdleTTL(idle_ttl_s)
            if health_check_interval_s is not None:
                self._health_check_interval = HealthCheckInterval(health_check_interval_s)
        self._record_event(McpServerUpdated(mcp_server_id=self.mcp_server_id, source="api"))

    # ------------------------------------------------------------------
    # Replay -- rebuilding lifecycle state from this aggregate's stream
    # ------------------------------------------------------------------

    def restore_from_events(self, events: "list[DomainEvent]") -> int:
        """Rebuild lifecycle state by replaying this server's own stream.

        What replay restores and what it deliberately does not is the whole
        design, so it is written down rather than implied:

        * **From the stream:** state, health counters, invocation totals, last
          use. A server that was DEGRADED before a restart comes back DEGRADED.
          Discarding that would hand every process restart a free breaker reset,
          which is the one thing an enforcement plane must not do quietly.
        * **From configuration, not the stream:** mode, command, image,
          endpoint, env, TTLs, thresholds. Those are what the operator asked
          for, and the answer to "what should this be" is not in history.
        * **Never restored:** the live transport client and any process handle.
          Liveness is re-earned by connecting, never assumed from a record.

        Events are applied in stream order; the last one wins. Unknown event
        types are skipped rather than raising -- a stream written by a newer
        version must not stop an older one from booting.

        Args:
            events: This aggregate's events, oldest first.

        Returns:
            How many events changed state.
        """
        applied = 0
        with self._lock:
            for event in events:
                handler = self._replay_handler_for(type(event))
                if handler is None:
                    continue
                handler(self, event)
                applied += 1
        if applied:
            logger.info(
                "lifecycle_state_restored",
                mcp_server_id=self.mcp_server_id,
                events_applied=applied,
                state=str(self._state),
            )
        return applied

    @classmethod
    def _replay_handler_for(cls, event_class: type) -> "Any | None":
        """The replay handler for an event class or the closest base it has.

        Walks the MRO for the same reason bus dispatch does: the deprecated
        `Provider*` aliases subclass their `McpServer*` counterparts, and a
        stream written before the rename replays through exactly this path.
        """
        for klass in event_class.__mro__:
            handler = _REPLAY_HANDLERS.get(klass)
            if handler is not None:
                return handler
        return None

    def _replay_started(self, event: "McpServerStarted") -> None:
        self._state = McpServerState.READY
        # A completed start is a success, as `_finalize_start` records it.
        self._health.restore(consecutive_failures=0, last_success_at=event.occurred_at)
        self._last_used = event.occurred_at

    def _replay_stopped(self, event: "McpServerStopped") -> None:
        self._state = McpServerState.COLD
        # The handle died with the process that held it; a restored aggregate
        # must reconnect rather than believe a record about liveness.
        self._client = None
        self._tools.clear()

    def _replay_degraded(self, event: "McpServerDegraded") -> None:
        self._state = McpServerState.DEGRADED
        self._health.restore(
            consecutive_failures=event.consecutive_failures,
            total_failures=event.total_failures,
        )

    def _replay_state_changed(self, event: "McpServerStateChanged") -> None:
        self._state = McpServerState(event.new_state)
        # A stream written before the reason existed has none: not given up.
        self._dead_reason = event.dead_reason if self._state is McpServerState.DEAD else None
        self._dead_at = event.occurred_at if self._state is McpServerState.DEAD else None

    def _replay_tool_completed(self, event: "ToolInvocationCompleted") -> None:
        self._health.restore(consecutive_failures=0, last_success_at=event.occurred_at)
        self._last_used = event.occurred_at

    def _replay_tool_failed(self, event: "ToolInvocationFailed") -> None:
        self._health.restore(
            consecutive_failures=self._health.consecutive_failures + 1,
            total_failures=self._health.total_failures + 1,
            last_failure_at=event.occurred_at,
        )

    def _replay_health_passed(self, event: "HealthCheckPassed") -> None:
        self._health.restore(consecutive_failures=0, last_success_at=event.occurred_at)

    def _replay_health_failed(self, event: "HealthCheckFailed") -> None:
        self._health.restore(
            consecutive_failures=event.consecutive_failures,
            last_failure_at=event.occurred_at,
        )


# Replay handlers, as a table rather than an isinstance chain: the chain form
# is what the complexity gate caps, and a dict is what lets `_replay_handler_for`
# walk the MRO so a legacy `Provider*` event finds its modern handler.
_REPLAY_HANDLERS: "dict[type, Any]" = {
    McpServerStarted: McpServer._replay_started,
    McpServerStopped: McpServer._replay_stopped,
    McpServerDegraded: McpServer._replay_degraded,
    McpServerStateChanged: McpServer._replay_state_changed,
    ToolInvocationCompleted: McpServer._replay_tool_completed,
    ToolInvocationFailed: McpServer._replay_tool_failed,
    HealthCheckPassed: McpServer._replay_health_passed,
    HealthCheckFailed: McpServer._replay_health_failed,
}

# legacy aliases
Provider = McpServer

ProviderState = McpServerState
