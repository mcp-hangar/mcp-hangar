"""McpServer endpoint handlers for the REST API.

Implements GET/POST endpoints for mcp_server CRUD operations,
routing through the CQRS dispatch helpers.
"""

# pyright: reportAny=false, reportUnknownMemberType=false

import json
from typing import Any

from starlette.requests import Request
from starlette.routing import Route

from ...application.commands.commands import StartMcpServerCommand, StopMcpServerCommand
from ...application.commands.crud_commands import (
    CreateMcpServerCommand,
    DeleteMcpServerCommand,
    ForgetPeerKeyNameCommand,
    SetL7PolicyCommand,
    UpdateMcpServerCommand,
)
from ...application.queries.queries import (
    GetL7PolicyQuery,
    GetMcpServerHealthQuery,
    GetMcpServerQuery,
    GetMcpServerToolsQuery,
    GetToolInvocationHistoryQuery,
    ListMcpServersQuery,
)
from ...application.read_models.tool_projection import (
    WITHHELD_INVALID_DEFINITION,
    WITHHELD_WITHDRAWN,
    get_tool_projection_registry,
)
from ...domain.exceptions import McpServerDeclaredInConfigError, MissingCredentialsError
from ...domain.policies.egress_l7 import L7Policy
from ...domain.security.ssrf import SsrfBlocked
from ...domain.value_objects.mcp_server import McpServerMode
from ...infrastructure.persistence.log_buffer import get_log_buffer
from ..context import get_context
from .middleware import dispatch_command, dispatch_query
from .request_body import json_body, missing_fields
from .serializers import HangarJSONResponse
from .tenant_scope import confined_tenant


def _principal(request: Request) -> Any:
    """The authenticated caller, for a command that needs it; never read from the body (ADR-030 §9)."""
    return getattr(getattr(request.state, "auth", None), "principal", None)


def _check_permission(request: Request, resource_type: str, action: str) -> None:
    """Authorize a REST call, or allow it outright when auth is disabled.

    Auth off must mean off. ``NullAuthComponents`` reports ``enabled=False`` but
    still ships a real ``authz_middleware``, so testing only ``is None`` left the
    guard armed with nobody able to satisfy it: the API router deliberately does
    not mount authentication when auth is disabled, so no principal is ever
    attached and every REST call -- read and write -- answered 401
    ``MissingCredentialsError``. There is no credential a caller could present to
    get past it; auth is off, so there is no issuer and no key store to mint one.

    That silently disarmed the enforcement plane: the operator delivers compiled
    L7 egress policies over this API, so on an auth-off gateway the CRD would
    reconcile, report ``Compiled``, and enforce nothing. Failing closed on the API
    meant failing OPEN on enforcement (#600).

    Same fix shape as #590, which corrected the identical mistake on the
    tool-invoke path. Auth-off exposure stays bounded by the server refusing to
    bind a non-loopback interface without auth unless ``--unsafe-no-auth`` is
    passed explicitly.
    """
    context = get_context()
    auth_components = getattr(context, "auth_components", None)
    authz_middleware = getattr(auth_components, "authz_middleware", None)

    if authz_middleware is None or not getattr(auth_components, "enabled", False):
        return

    auth_context = getattr(request.state, "auth", None)
    principal = getattr(auth_context, "principal", None)

    if principal is None or principal.is_anonymous():
        raise MissingCredentialsError("Authentication required")

    authz_middleware.authorize(
        principal=principal,
        action=action,
        resource_type=resource_type,
        resource_id="*",
    )


def _launches_locally(mode: Any) -> bool:
    """Whether a server of *mode* is a process or container the gateway starts on its own host.

    Anything that is not recognisably `remote` counts, so a mode string the
    domain refuses later is still checked here rather than let through (#2025).
    """
    try:
        return McpServerMode.normalize(mode) is not McpServerMode.REMOTE
    except ValueError:
        return True


async def list_mcp_servers(request: Request) -> HangarJSONResponse:
    """List all mcp_servers, optionally filtered by state.

    Query params:
        state: Optional state filter (cold, ready, degraded, dead)

    Returns:
        JSON with {"mcp_servers": [...]} array of mcp_server summaries. Each
        carries `dead`: null unless its state is dead, then why, since when and
        what starts it again (`DeadInfo` in `application.read_models`, #1418).
    """
    _check_permission(request, resource_type="mcp_servers", action="read")
    state = request.query_params.get("state")
    result = await dispatch_query(ListMcpServersQuery(state_filter=state))
    return HangarJSONResponse({"mcp_servers": [p.to_dict() for p in result]})


async def get_mcp_server(request: Request) -> HangarJSONResponse:
    """Get details for a single mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        JSON with mcp_server details including tools and health, and `dead`:
        null unless its state is dead, then why, since when and what starts it
        again (`DeadInfo` in `application.read_models`, #1418). A tool withheld
        for drift is shown as on the `/tools` route: name, digests and reason,
        without its description (#1776), and so is a withdrawn one
        (``withheld: "withdrawn"``). Any other tool under a blocking pin
        shows only the fields the pin covers.
    """
    _check_permission(request, resource_type="mcp_servers", action="read")
    mcp_server_id = request.path_params["mcp_server_id"]
    result = (await dispatch_query(GetMcpServerQuery(mcp_server_id=mcp_server_id))).to_dict()
    registry = get_tool_projection_registry()
    scopes = _pin_scopes(mcp_server_id)
    # A withheld tool shows its name, digests and reason only; any other tool under a
    # blocking pin shows only the fields the pin covers, as on every listing.
    result["tools"] = [
        shown
        if "withheld" in (shown := tool_with_digest(tool, mcp_server_id))
        else registry.served_definition(tool, None, scopes, any_tenant=True)
        for tool in result["tools"]
    ]
    return HangarJSONResponse(result)


async def start_mcp_server(request: Request) -> HangarJSONResponse:
    """Start a mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        JSON with start result.
    """
    _check_permission(request, resource_type="mcp_servers", action="lifecycle")
    mcp_server_id = request.path_params["mcp_server_id"]
    result = await dispatch_command(StartMcpServerCommand(mcp_server_id=mcp_server_id))
    return HangarJSONResponse(result)


async def stop_mcp_server(request: Request) -> HangarJSONResponse:
    """Stop a mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.

    Request body (optional JSON):
        reason: Reason for stopping (default: "user_request").

    Returns:
        JSON with stop result.
    """
    _check_permission(request, resource_type="mcp_servers", action="lifecycle")
    mcp_server_id = request.path_params["mcp_server_id"]
    reason = "user_request"
    try:
        body = await request.json()
        reason = body.get("reason", reason)
    except (json.JSONDecodeError, ValueError):  # empty body or invalid JSON
        pass

    result = await dispatch_command(StopMcpServerCommand(mcp_server_id=mcp_server_id, reason=reason))
    return HangarJSONResponse(result)


async def block_mcp_server(request: Request) -> HangarJSONResponse:
    """Block a mcp_server permanently for detection enforcement.

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        JSON with mcp_server block result.
    """
    _check_permission(request, resource_type="mcp_servers", action="lifecycle")
    mcp_server_id = request.path_params["mcp_server_id"]
    await dispatch_command(StopMcpServerCommand(mcp_server_id=mcp_server_id, reason="detection_enforcement:block"))
    return HangarJSONResponse({"mcp_server_id": mcp_server_id, "blocked": True})


async def get_mcp_server_tools(request: Request) -> HangarJSONResponse:
    """Get tool list for a mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        JSON with {"tools": [...]} array of tool info. Each tool carries its
        ``digest`` and, when it has an all-tenants pin, ``pinned_digest`` (#1528);
        one that drifted from a pin in block mode, which ``tools/list`` and
        ``hangar_tools`` withhold, is ``{name, digest, pinned_digest?,
        withheld: "digest_drift"}``, without its description (#1776). One
        withdrawn for every caller, or not admitted by the pins, is shown the
        same way with ``withheld: "withdrawn"``.
    """
    _check_permission(request, resource_type="mcp_servers", action="read")
    mcp_server_id = request.path_params["mcp_server_id"]
    result = await dispatch_query(GetMcpServerToolsQuery(mcp_server_id=mcp_server_id))
    return HangarJSONResponse({"tools": [tool_with_digest(t.to_dict(), mcp_server_id) for t in result]})


def tool_with_digest(tool: dict[str, Any], mcp_server_id: str) -> dict[str, Any]:
    """*tool* with its digest and its all-tenants pin, if any (#1528).

    This route admits only a fleet-wide grant (it is not ``tenant_aware``), so
    the pin shown is the all-tenants one: the block ``mcp-hangar pin --check``
    compares. A per-tenant pin is shown on ``hangar_tools`` to that tenant.

    A tool that drifted from a blocking pin -- for any tenant, on the server or
    a group that owns it -- is withheld from every listing a model reads, and
    is shown here as its name, digests, ``withheld`` reason and, for a pin that
    can be classified, ``change_class`` only (#1776, ADR-033 §3).
    Every role that can read this route sees it, a service account included,
    so the drifted description is not. A tool under a blocking pin for any
    tenant is shown with only the fields the pin covers.

    A tool withdrawn for a caller with no tenant -- withdrawn for every tenant,
    on the server or a group that owns it, or one the pins do not admit under
    ``new_tools: withhold`` (#2033) -- is shown the same way, with ``withheld:
    "withdrawn"``: a call of it is refused, and its description is the text a
    withheld tool must not hand on. The status is the one the access decision
    reads (`withdrawal_status`).

    A tool whose definition cannot be served is shown as its name, escaped,
    and ``withheld: "invalid_definition"`` only, with no digest (#2398, #2399).
    """
    registry = get_tool_projection_registry()
    fields = registry.digest_fields(tool, named=mcp_server_id)
    if fields.get("withheld") == WITHHELD_INVALID_DEFINITION:
        return fields
    fields.pop("withheld", None)
    scopes = _pin_scopes(mcp_server_id)
    name = str(tool.get("name", ""))
    if drifted := registry.drifted_for_any_tenant(tool, mcp_server_id, scopes):
        return {"name": tool.get("name", ""), **fields, **drifted}
    if any(registry.withdrawal_status(scope, name, None) for scope in scopes):
        return {"name": tool.get("name", ""), **fields, "withheld": WITHHELD_WITHDRAWN}
    return {**registry.served_definition(tool, None, scopes, any_tenant=True), **fields}


def _pin_scopes(mcp_server_id: str) -> tuple[str, ...]:
    """The ids whose pins hold *mcp_server_id*'s tools: itself and the groups that own it."""
    from ..tools.batch.executor import owners_by_member

    return (mcp_server_id, *owners_by_member().get(mcp_server_id, ()))


async def get_mcp_server_health(request: Request) -> HangarJSONResponse:
    """Get health info for a mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        JSON with health status information.
    """
    _check_permission(request, resource_type="mcp_servers", action="read")
    mcp_server_id = request.path_params["mcp_server_id"]
    result = await dispatch_query(GetMcpServerHealthQuery(mcp_server_id=mcp_server_id))
    return HangarJSONResponse(result.to_dict())


async def get_mcp_server_logs(request: Request) -> HangarJSONResponse:
    """Get buffered log lines for a mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.
    Query params:
        lines: Number of most recent lines to return (default 100, max 1000).

    Returns:
        JSON with {"logs": [...], "mcp_server_id": str, "count": int}.
        Returns an empty list if the mcp_server exists but has no log buffer yet.
        Returns 404 if the mcp_server is not registered.
    """
    _check_permission(request, resource_type="mcp_servers", action="read")
    mcp_server_id = request.path_params["mcp_server_id"]
    try:
        lines = int(request.query_params.get("lines", 100))
    except ValueError:
        lines = 100
    lines = min(max(1, lines), 1000)

    # Raises McpServerNotFoundError (-> 404) if unknown mcp_server
    await dispatch_query(GetMcpServerQuery(mcp_server_id=mcp_server_id))

    buffer = get_log_buffer(mcp_server_id)
    if buffer is None:
        log_dicts: list[dict[str, object]] = []
    else:
        log_dicts = [line.to_dict() for line in buffer.tail(lines)]

    return HangarJSONResponse({"logs": log_dicts, "mcp_server_id": mcp_server_id, "count": len(log_dicts)})


async def get_mcp_server_tool_history(request: Request) -> HangarJSONResponse:
    """Get tool invocation history for a mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.
    Query params:
        limit: Max records to return (default 100, max 500).
        from_position: Event store version to start from (default 0).

    Returns:
        JSON with {"mcp_server_id": ..., "history": [...], "total": int}.
        A caller whose grant is tenant-scoped gets only invocations made in its
        own tenant; a global grant gets every tenant's.
    """
    _check_permission(request, resource_type="mcp_servers", action="read")
    tenant_id = confined_tenant(request)
    mcp_server_id = request.path_params["mcp_server_id"]
    try:
        limit = int(request.query_params.get("limit", 100))
    except ValueError:
        limit = 100
    try:
        from_position = int(request.query_params.get("from_position", 0))
    except ValueError:
        from_position = 0
    result = await dispatch_query(
        GetToolInvocationHistoryQuery(
            mcp_server_id=mcp_server_id,
            limit=limit,
            from_position=from_position,
            tenant_id=tenant_id,
        )
    )
    return HangarJSONResponse(result)


async def create_mcp_server(request: Request) -> HangarJSONResponse:
    """Create a new mcp_server.

    Request body (JSON):
        mcp_server_id: Unique mcp_server identifier (required).
        mode: McpServer mode -- subprocess, docker, remote (required).
        command: Subprocess command list (for subprocess mode).
        image: Docker image name (for docker mode).
        endpoint: HTTP endpoint URL (for remote mode).
        env: Environment variables dict.
        idle_ttl_s: Idle TTL in seconds (default 300).
        health_check_interval_s: Health check interval in seconds (default 60).
        description: Human-readable description.
        tls: TLS block (for remote mode); with `peer_identity` the server is
            key-pinned, needs `mcp_servers:peer_identity`, and may omit `endpoint`.
        volumes: Volume mounts list (for docker mode).
        network: Docker network name (default "none").
        read_only: Read-only filesystem flag (default True).

    Returns:
        JSON with {"mcp_server_id": ..., "created": true}, status 201.

    Raises:
        ValidationError: If mcp_server_id already exists (-> 422).
    """
    _check_permission(request, resource_type="mcp_servers", action="write")
    body = await json_body(request)
    if (invalid := missing_fields(body, "mcp_server_id", "mode")) is not None:
        return invalid
    # A local server runs the caller's command or image on the gateway host, so
    # registering one needs more than `mcp_servers:write` (#2025).
    if _launches_locally(body["mode"]):
        _check_permission(request, resource_type="mcp_servers", action="local_launch")
    try:
        result = await dispatch_command(
            CreateMcpServerCommand(
                principal=_principal(request),
                mcp_server_id=body["mcp_server_id"],
                mode=body["mode"],
                command=body.get("command"),
                image=body.get("image"),
                endpoint=body.get("endpoint"),
                env=body.get("env", {}),
                idle_ttl_s=body.get("idle_ttl_s", 300),
                health_check_interval_s=body.get("health_check_interval_s", 60),
                description=body.get("description"),
                tls=body.get("tls"),
                source="api",
            )
        )
    except SsrfBlocked:
        # Matched by type, not by message. This used to compare `str(exc)` to one
        # exact sentence, so the moment the check grew a second refusal reason
        # -- link-local, a metadata hostname -- that caller got a 500 instead of
        # the 400 it already knew how to produce.
        return HangarJSONResponse({"error": "ssrf_blocked"}, status_code=400)
    return HangarJSONResponse(result, status_code=201)


async def forget_peer_key_name(request: Request) -> HangarJSONResponse:
    """Remove a deleted key-pinned server's name from the peer-key name record.

    Path params:
        mcp_server_id: The name to forget.

    The name keeps its entry after the server is deleted, so it cannot come
    back as a plain server (ADR-030 §9). Forgetting it needs
    `mcp_servers:peer_identity`, and the server must be deleted first.

    Returns:
        JSON with {"mcp_server_id": ..., "forgotten": true}, status 200.
    """
    _check_permission(request, resource_type="mcp_servers", action="peer_identity")
    result = await dispatch_command(
        ForgetPeerKeyNameCommand(
            principal=_principal(request),
            mcp_server_id=request.path_params["mcp_server_id"],
            source="api",
        )
    )
    return HangarJSONResponse(result)


async def update_mcp_server(request: Request) -> HangarJSONResponse:
    """Update mutable configuration fields on an existing mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.

    Request body (JSON, all fields optional):
        description: New human-readable description.
        env: New environment variables dict (replaces existing).
        idle_ttl_s: New idle TTL in seconds.
        health_check_interval_s: New health check interval in seconds.
        endpoint: New endpoint of a remote server; null clears it.
        tls: New TLS block of a remote server. Changing either on a key-pinned
            server, or adding a peer identity, needs `mcp_servers:peer_identity`.

    Returns:
        JSON with {"mcp_server_id": ..., "updated": true}, status 200.

    Raises:
        McpServerNotFoundError: If mcp_server does not exist (-> 404).
    """
    _check_permission(request, resource_type="mcp_servers", action="write")
    mcp_server_id = request.path_params["mcp_server_id"]
    body = await json_body(request)
    if (invalid := missing_fields(body)) is not None:
        return invalid
    if body.get("env") is not None:
        # A local server reads its environment when it starts, and an
        # interpreter reads startup code from it: changing it is launching
        # code on the gateway host (#2025). A missing server answers 404 here,
        # as the command would.
        server = await dispatch_query(GetMcpServerQuery(mcp_server_id=mcp_server_id))
        if _launches_locally(getattr(server, "mode", None)):
            _check_permission(request, resource_type="mcp_servers", action="local_launch")
    try:
        result = await dispatch_command(
            UpdateMcpServerCommand(
                principal=_principal(request),
                mcp_server_id=mcp_server_id,
                description=body.get("description"),
                env=body.get("env"),
                idle_ttl_s=body.get("idle_ttl_s"),
                health_check_interval_s=body.get("health_check_interval_s"),
                # An explicit null clears the endpoint; an absent key leaves it.
                endpoint=(body.get("endpoint") or "") if "endpoint" in body else None,
                tls=body.get("tls"),
                source="api",
            )
        )
    except SsrfBlocked:
        return HangarJSONResponse({"error": "ssrf_blocked"}, status_code=400)
    except McpServerDeclaredInConfigError as exc:
        return HangarJSONResponse(
            {"error": "declared_in_config", "mcp_server_id": mcp_server_id, "detail": exc.message}, status_code=409
        )
    return HangarJSONResponse(result)


async def delete_mcp_server(request: Request) -> HangarJSONResponse:
    """Delete a mcp_server, stopping it first if running.

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        JSON with {"mcp_server_id": ..., "deleted": true}, status 200.

    Raises:
        McpServerNotFoundError: If mcp_server does not exist (-> 404).

    A server the configuration declares is refused with 409
    ``declared_in_config`` (#1744).
    """
    _check_permission(request, resource_type="mcp_servers", action="lifecycle")
    mcp_server_id = request.path_params["mcp_server_id"]
    try:
        result = await dispatch_command(
            DeleteMcpServerCommand(
                principal=_principal(request),
                mcp_server_id=mcp_server_id,
                source="api",
            )
        )
    except McpServerDeclaredInConfigError as exc:
        # A refusal the caller can act on, not a fault: the server is there and
        # stays there (#1744).
        return HangarJSONResponse(
            {"error": "declared_in_config", "mcp_server_id": mcp_server_id, "detail": exc.message},
            status_code=409,
        )
    return HangarJSONResponse(result)


async def set_l7_policy(request: Request) -> HangarJSONResponse:
    """Attach or replace the L7 egress policy on an mcp_server.

    Path params:
        mcp_server_id: McpServer identifier.

    Request body (JSON): the compiled L7 policy the operator derived from an
    MCPEgressPolicy -- ``tools`` (allow/deny/requireApproval globs),
    ``arguments`` (secretPatterns, maxPayloadBytes), ``defaultAction``.

    Returns:
        JSON with {"mcp_server_id": ..., "l7_policy_set": true, "persisted": ...},
        status 200. ``persisted`` says whether a restart of this gateway gives
        the policy back (#1306).

    Raises:
        McpServerNotFoundError: If mcp_server does not exist (-> 404).

    Authorization is `policy:write`, resolved from `route_permissions` by
    `AuthorizationEnforcementMiddleware`. There is deliberately no
    `_check_permission` call here: this handler used to demand
    `mcp_servers:write` as well, which contradicted the table and refused
    `provider-admin` -- the role that exists to deliver these policies and the
    only non-admin role holding `policy:write`. The operator's push then 403'd
    while the CR reported `Compiled` and `BackstopApplied`, so an
    MCPEgressPolicy enforced its network half and silently dropped its L7 half.
    """
    mcp_server_id = request.path_params["mcp_server_id"]
    body = await json_body(request)
    if (invalid := missing_fields(body)) is not None:
        return invalid
    try:
        policy = L7Policy.from_dict(body)
    except (ValueError, TypeError) as exc:
        return HangarJSONResponse({"error": "invalid_l7_policy", "detail": str(exc)}, status_code=400)
    result = await dispatch_command(SetL7PolicyCommand(mcp_server_id=mcp_server_id, policy=policy, source="operator"))
    return HangarJSONResponse(result)


async def get_l7_policy(request: Request) -> HangarJSONResponse:
    """Return the attached L7 egress policy, or 404 when none is attached.

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        The policy in the same wire form POST accepts, status 200; or 404
        {"error": "no_l7_policy"} when the server exists but holds none.

    Authorization is `policy:read`, from `route_permissions` (#991: the route
    table only listed writes, so even admin got 403 "route has no permission
    mapping" and there was no way to tell which replica held a policy).
    """
    mcp_server_id = request.path_params["mcp_server_id"]
    policy = await dispatch_query(GetL7PolicyQuery(mcp_server_id=mcp_server_id))
    if policy is None:
        return HangarJSONResponse({"error": "no_l7_policy", "mcp_server_id": mcp_server_id}, status_code=404)
    return HangarJSONResponse(policy)


async def clear_l7_policy(request: Request) -> HangarJSONResponse:
    """Clear the L7 egress policy on an mcp_server (disables L7 enforcement).

    Path params:
        mcp_server_id: McpServer identifier.

    Returns:
        JSON with {"mcp_server_id": ..., "l7_policy_set": false, "persisted": true},
        status 200.

    Raises:
        McpServerNotFoundError: If mcp_server does not exist (-> 404).

    Authorization is `policy:write`, from `route_permissions` -- see
    `set_l7_policy`. Clearing a policy is the same authority as setting one, and
    gating it on `mcp_servers:write` instead is what let `ROLE_DEVELOPER` clear
    an egress policy while `provider-admin` could not set one.
    """
    mcp_server_id = request.path_params["mcp_server_id"]
    result = await dispatch_command(SetL7PolicyCommand(mcp_server_id=mcp_server_id, policy=None, source="operator"))
    return HangarJSONResponse(result)


# Route definitions for mounting in the API router
mcp_server_routes = [
    Route("/", list_mcp_servers, methods=["GET"]),
    Route("/", create_mcp_server, methods=["POST"]),
    Route("/{mcp_server_id:str}", get_mcp_server, methods=["GET"]),
    Route("/{mcp_server_id:str}", update_mcp_server, methods=["PUT", "PATCH"]),
    Route("/{mcp_server_id:str}", delete_mcp_server, methods=["DELETE"]),
    Route("/{mcp_server_id:str}/peer_identity", forget_peer_key_name, methods=["DELETE"]),
    Route("/{mcp_server_id:str}/l7_policy", get_l7_policy, methods=["GET"]),
    Route("/{mcp_server_id:str}/l7_policy", set_l7_policy, methods=["POST", "PUT"]),
    Route("/{mcp_server_id:str}/l7_policy", clear_l7_policy, methods=["DELETE"]),
    Route("/{mcp_server_id:str}/start", start_mcp_server, methods=["POST"]),
    Route("/{mcp_server_id:str}/stop", stop_mcp_server, methods=["POST"]),
    Route("/{mcp_server_id:str}/block", block_mcp_server, methods=["POST"]),
    Route("/{mcp_server_id:str}/tools", get_mcp_server_tools, methods=["GET"]),
    Route("/{mcp_server_id:str}/health", get_mcp_server_health, methods=["GET"]),
    Route("/{mcp_server_id:str}/logs", get_mcp_server_logs, methods=["GET"]),
    Route("/{mcp_server_id:str}/tools/history", get_mcp_server_tool_history, methods=["GET"]),
]
