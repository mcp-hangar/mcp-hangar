"""Declarative tool-to-permission table for the MCP control-plane surface (#909).

Why this exists
---------------
The REST API resolves authorization from the route
(:mod:`mcp_hangar.server.api.route_permissions`), fail-closed, since 2.2.0. The
MCP tool surface got none of that. ``hangar_call`` authorizes every call it
dispatches -- ``_authorize_calls`` checks ``tool:invoke`` per call -- and the
other twenty-one ``hangar_*`` tools authorized nothing at all.

So with auth on, one identity in one process was refused
``POST /api/mcp_servers/{id}/stop`` and accepted on ``hangar_stop`` over MCP.
Authentication was enforced on both; authorization on one. That is the same
failure the route table was written to end, reached through the other door.

The same decision is taken here, for the same reason: authorization is resolved
from the **tool name**, not from the tool body, and a name absent from this
table is DENIED. A tool added without an entry is unreachable rather than
public, and ``tests/unit/test_tool_permissions_cover_the_surface.py`` fails the
build when one appears -- because "the author remembers to add a guard" is the
assumption that produced this issue.

Permission choices
------------------
Each entry mirrors what the REST route performing the same operation already
requires, so no role migration is needed and no permission is invented:

* lifecycle operations (``hangar_start`` / ``hangar_stop`` / ``hangar_warm``)
  take ``mcp_servers:lifecycle``, as ``/mcp_servers/{id}/start`` does.
* ``hangar_load`` / ``hangar_unload`` add and remove a server, so they take
  ``mcp_servers:write`` like ``POST`` and ``DELETE /mcp_servers``. This is what
  the ``provider:load`` / ``provider:unload`` entries in ``UNENFORCED_BY_DESIGN``
  were standing in for; those are legacy vocabulary and stay deleted rather than
  wired up.
* ``hangar_reload_config`` takes ``config:reload``, admin-only, because reload
  re-applies the configuration file's governance -- tool-access policies,
  withdrawals, digest pins, ``header_exposure``, validators, the ``ui://`` allow
  list -- and launches servers. It keeps the topology mode, and refuses a file
  that changes it (#1424).
* the discovery tools split the way the discovery routes do: reads are
  ``discovery:read``, a scan is ``discovery:trigger``, and approving or
  quarantining is ``discovery:approve``.
* the continuation tools take ``tool:invoke``. They hand back the truncated tail
  of a tool result, so whoever may invoke a tool may read the rest of what it
  returned. Only the rest of what it returned *them*: a continuation answers
  only the tenant and principal whose call produced it.

Tenant-scoped grants
--------------------
A role bound at ``tenant:<id>`` is a grant within that tenant, and every entry
here is checked against ``resource_id="*"``. So the authorizer's scope is read
as well as its verdict. A management tool acts on the whole fleet -- servers,
groups, discovery, configuration, metrics -- so it requires a **global** grant,
exactly as the REST route performing the same operation does. Only the names in
``TENANT_SCOPED_GRANT_TOOLS`` accept a grant held within a tenant, and the list
and the call agree on that as they agree on everything else.

Self-scoped tools
-----------------
``SELF_SCOPED_TOOLS`` (``hangar_whoami``, #1363) take no parameters and read only
the caller's own identity, so no permission is required and none is invented:
any authenticated caller may call them, a tenant-scoped grant or no grant at
all included, because a caller whose roles are wrong is the one who needs the
answer. They still need an *authenticated* caller. With auth off, or for an
anonymous caller, there is no identity to report, so they are absent from the
front door's management surface like every other management tool and refused
if called anyway -- unlike the table, which allows everything with auth off.
"""

from __future__ import annotations

from typing import Any

from ..._sdk_compat import SdkToolError
from ...domain.contracts.authorization import GrantScope
from ...logging_config import get_logger
from ..session_guard import refuse_if_session_suspended

logger = get_logger(__name__)

#: Tool name -> (resource_type, action) required to call it.
TOOL_PERMISSIONS: dict[str, tuple[str, str]] = {
    # --- Fleet reads ---------------------------------------------------------
    "hangar_list": ("mcp_servers", "read"),
    "hangar_status": ("mcp_servers", "read"),
    "hangar_details": ("mcp_servers", "read"),
    "hangar_tools": ("mcp_servers", "read"),
    "hangar_health": ("mcp_servers", "read"),
    # --- Fleet lifecycle -----------------------------------------------------
    "hangar_start": ("mcp_servers", "lifecycle"),
    "hangar_stop": ("mcp_servers", "lifecycle"),
    "hangar_warm": ("mcp_servers", "lifecycle"),
    # --- Fleet membership ----------------------------------------------------
    "hangar_load": ("mcp_servers", "write"),
    "hangar_unload": ("mcp_servers", "write"),
    # --- Configuration -------------------------------------------------------
    "hangar_reload_config": ("config", "reload"),
    # --- Discovery -----------------------------------------------------------
    "hangar_discover": ("discovery", "trigger"),
    "hangar_discovered": ("discovery", "read"),
    "hangar_sources": ("discovery", "read"),
    "hangar_approve": ("discovery", "approve"),
    "hangar_quarantine": ("discovery", "approve"),
    # --- Groups --------------------------------------------------------------
    "hangar_group_list": ("group", "read"),
    "hangar_group_rebalance": ("group", "update"),
    # --- Metrics -------------------------------------------------------------
    # Distinct from the `/metrics` scrape endpoint, which is deliberately
    # unauthenticated (it is on the auth skip list). This tool is reached
    # through the authenticated MCP surface, so the permission applies.
    "hangar_metrics": ("metrics", "read"),
    # --- Continuations -------------------------------------------------------
    "hangar_fetch_continuation": ("tool", "invoke"),
    "hangar_delete_continuation": ("tool", "invoke"),
}

#: Table-gated tools a tenant-scoped grant may call. Everything else in
#: ``TOOL_PERMISSIONS`` needs a global grant.
#:
#: These two are the invoke path, not the control plane (see
#: ``INVOKE_PATH_TOOLS``). A tenant-scoped ``tool:invoke`` is how a tenant's
#: agents call tools -- ``hangar_call`` accepts one -- and these return the rest
#: of a result that call truncated. What confines them is the cache, not the
#: id. Each continuation records the tenant and principal whose call produced
#: it, and any other caller is answered exactly as for an id that does not
#: exist. So a grant held within a tenant reaches only
#: that caller's own continuations, even when an id leaks.
TENANT_SCOPED_GRANT_TOOLS: frozenset[str] = frozenset({"hangar_fetch_continuation", "hangar_delete_continuation"})

#: Tools that read only the caller's own identity: callable by any authenticated
#: caller, refused to every other. See "Self-scoped tools" above.
SELF_SCOPED_TOOLS: frozenset[str] = frozenset({"hangar_whoami"})

#: Tools that authorize themselves and must NOT be gated by the table.
#:
#: ``hangar_call`` checks ``tool:invoke`` for each call in the batch
#: (``_authorize_calls``), which is finer than anything a single entry here
#: could express: one batch may carry calls the principal may make and calls it
#: may not, and the per-call check denies only the latter. A second, coarser
#: check in front of it would be a different rule that could drift from that
#: one.
SELF_AUTHORIZING_TOOLS: frozenset[str] = frozenset({"hangar_call"})

#: Tools that belong to the invoke path rather than the control plane (#904).
#:
#: The front-door management surface is "what an operator uses to run the
#: gateway", and these are not that. `hangar_call` is the `egress` way to invoke
#: a tool; the continuation tools hand back the tail of a truncated *tool result*
#: and are reached by whoever made the call, not by whoever administers the
#: fleet. Projecting them as management would put invoke-path plumbing in an
#: operator's list and still leave it out of an agent's, which is backwards.
#:
#: (A front-door client that receives a truncated result has no way to fetch the
#: rest today, because the flat surface projects neither. That gap predates this
#: and is not closed here.)
INVOKE_PATH_TOOLS: frozenset[str] = SELF_AUTHORIZING_TOOLS | frozenset(
    {"hangar_fetch_continuation", "hangar_delete_continuation"}
)


def _stdio_management_tools() -> frozenset[str] | None:
    """The management surface a declared stdio principal may see (ADR-026).

    Returns None when no stdio principal was declared, which leaves every other
    caller on the path below unchanged.

    The permission check is `Role.has_permission` against the same
    ``TOOL_PERMISSIONS`` entries the authorizer uses, so this narrows the
    surface by the declared roles rather than inventing a second vocabulary.
    It cannot widen anything: with auth off :func:`authorize_tool` already
    permits every management tool, and today a stdio caller is shown none of
    them, so a declaration can only take that list from empty to a subset.
    Only built-in roles resolve -- a role defined in the role store belongs to a
    deployment that has auth on, and that deployment is served by the path
    below.
    """
    from ...auth.roles import BUILTIN_ROLES
    from ...auth.stdio_principal import get_stdio_principal

    principal = get_stdio_principal()
    if principal is None:
        return None

    roles = [BUILTIN_ROLES[name] for name in _stdio_role_names(principal) if name in BUILTIN_ROLES]
    permitted = {
        tool_name
        for tool_name, (resource_type, action) in TOOL_PERMISSIONS.items()
        if tool_name not in INVOKE_PATH_TOOLS and any(role.has_permission(resource_type, action, "*") for role in roles)
    }
    # A declared principal is an identity, whatever roles it holds (#1363).
    return frozenset(permitted) | SELF_SCOPED_TOOLS


def _stdio_role_names(principal: Any) -> list[str]:
    """Role names carried on the declared stdio principal's metadata."""
    metadata = getattr(principal, "metadata", None) or {}
    names = metadata.get("roles", [])
    return [name for name in names if isinstance(name, str)] if isinstance(names, list) else []


def _configured_authz() -> Any:
    """The authorization middleware when auth is configured and on, else None."""
    try:
        from ..context import get_context

        auth_components = getattr(get_context(), "auth_components", None)
    except Exception:  # noqa: BLE001 -- no app context (stdio/local) -> auth off
        return None
    authz = getattr(auth_components, "authz_middleware", None)
    if authz is None or not getattr(auth_components, "enabled", False):
        return None
    return authz


def resolve_caller(mcp_ctx: Any) -> tuple[Any, Any] | None:
    """The authenticated caller and the authorizer that decides for it, or None (#1363).

    The principal is read as ``hangar_call`` reads it, from
    ``request.state.auth`` -- the ambient contextvar defaults silently in the SDK's
    per-session task. A declared stdio principal is decided by its declared
    roles, as :func:`authorize_tool` decides it. None when there is no identity:
    auth off with no declared principal, or an anonymous or missing principal.
    """
    from ...auth.stdio_principal import get_stdio_authorizer, get_stdio_principal
    from .batch import _request_principal

    principal = _request_principal(mcp_ctx)
    if principal is None or principal.is_anonymous():
        return None
    if principal is get_stdio_principal():
        return principal, get_stdio_authorizer()
    authz = _configured_authz()
    return (principal, authz) if authz is not None else None


def management_tools_for(mcp_ctx: Any) -> frozenset[str]:
    """Which management tools this caller may see, because it may call them (#904).

    The front door serves flat upstream names and no control plane, for everyone,
    which means an operator on a front-door gateway has no management surface
    over MCP at all -- and turning the mode off to get one hands every agent the
    whole meta-API. This is what makes the surface a property of the caller
    instead of the instance.

    The set is exactly what :func:`authorize_tool` would permit, so the list and
    the invoke agree by construction rather than by two rules kept in step. A
    tool shown here is callable; a tool not shown is refused if called anyway.
    Showing is not calling, so the answer is taken without recording a refusal
    for every tool the caller lacks (#2345); see :func:`_decide_quietly`.

    **Stricter than :func:`authorize_tool` in one respect**, deliberately: that
    function allows everything when auth is off, which is the backward-compatible
    behaviour ``--unsafe-no-auth`` depends on. Projecting on the same rule would
    conjure a control-plane surface for an unauthenticated caller on a front door
    that today shows it nothing. So with no configured auth, or no authenticated
    principal, this is empty -- and the tools stay unreachable too, because the
    call path only dispatches what this returned.

    ``INVOKE_PATH_TOOLS`` are excluded. They are how a tool is called rather than
    how the gateway is administered, and on a front door the flat names already
    are the invoke path.

    Args:
        mcp_ctx: The MCP request Context, carrying the authenticated principal on
            ``request.state.auth``.

    Returns:
        The names this caller may both see and call. Empty when auth is off or
        the caller is anonymous.
    """
    # A stdio session has no request to carry a principal, so the declared one
    # (ADR-026) answers instead, resolved as `authorize_tool` resolves it: only
    # for a caller with no request, so an HTTP request never borrows it. Its
    # roles are checked against the same table `authorize_tool` uses.
    from ...auth.stdio_principal import get_stdio_principal
    from .batch import _request_principal

    declared = get_stdio_principal()
    if declared is not None and _request_principal(mcp_ctx) is declared:
        return _stdio_management_tools() or frozenset()

    authz = _configured_authz()
    if authz is None:
        return frozenset()

    try:
        inner = getattr(mcp_ctx, "request_context", None) or mcp_ctx
        auth_state = getattr(getattr(inner, "request", None), "state", None)
        principal = getattr(getattr(auth_state, "auth", None), "principal", None)
    except Exception:  # noqa: BLE001 -- fault barrier: identity lookup must not break listing
        principal = None

    if principal is None or principal.is_anonymous():
        return frozenset()

    # Any authenticated caller sees the self-scoped tools, whatever its grants.
    permitted: set[str] = set(SELF_SCOPED_TOOLS)
    candidates = {name: needed for name, needed in TOOL_PERMISSIONS.items() if name not in INVOKE_PATH_TOOLS}
    decisions = _decide_quietly(authz, principal, set(candidates.values()))
    for tool_name, (resource_type, action) in candidates.items():
        if decisions is not None:
            decision = decisions[(resource_type, action)]
            if not decision.allowed:
                continue
        else:
            try:
                decision = authz.authorize(
                    principal=principal,
                    action=action,
                    resource_type=resource_type,
                    resource_id="*",
                )
            except Exception:  # noqa: BLE001 -- a denial is the normal answer here, not an error
                continue
        if GrantScope.of(decision).confined:
            # Same rule as authorize_tool: a management tool acts on the whole
            # fleet, so a grant held within one tenant does not show it.
            continue
        permitted.add(tool_name)
    return frozenset(permitted)


def _decide_quietly(authz: Any, principal: Any, permissions: set[tuple[str, str]]) -> dict[tuple[str, str], Any] | None:
    """The authorizer's answers for *permissions* without recording a refusal, or None (#2345).

    Showing a caller the tools it may call is not an attempt to call them, so a
    permission it lacks must not log ``authorization_denied`` or publish
    ``AuthorizationDenied`` (nor an allow publish ``AuthorizationGranted``).
    The answers come from the RBAC authorizer's own decision step, roles looked
    up once, so they are the ones :func:`authorize_tool` gets.

    None when that would not be the whole answer: with an OPA policy configured
    the verdict is not RBAC's alone (OPA may refuse more or admit more), and any
    other authorizer is unknown here. The caller then asks ``authorize`` per tool,
    as before, so the list and the call still agree.
    """
    from ...auth.infrastructure.opa_authorizer import CombinedAuthorizer
    from ...auth.infrastructure.rbac_authorizer import RBACAuthorizer

    authorizer = getattr(authz, "authorizer", None)
    if isinstance(authorizer, CombinedAuthorizer) and authorizer.opa_effect is None:
        authorizer = authorizer.rbac
    if not isinstance(authorizer, RBACAuthorizer):
        return None
    return authorizer.decide_quietly(principal, permissions, resource_id="*")


def record_unshown_management_call(tool_name: str, mcp_ctx: Any) -> None:
    """Decide a call of a management tool the caller was not shown, as a call (#2345).

    The front door answers such a call as an unknown name and never dispatches
    it, so it never reaches the tool's guard. The listing used to leave a denial
    for every tool on every probe; it no longer does. So the attempt is decided
    here by :func:`authorize_tool`, which logs and publishes exactly what a
    refused call of the registered tool does, once. The caller's answer does not
    change: this records, it does not dispatch.
    """
    if tool_name not in TOOL_PERMISSIONS or tool_name in INVOKE_PATH_TOOLS:
        return
    try:
        authorize_tool(tool_name, mcp_ctx)
    except ToolAccessNotAuthorizedError:
        pass


class ToolAccessNotAuthorizedError(PermissionError, SdkToolError):
    """The caller may not invoke this tool.

    ``PermissionError`` so it is distinguishable from the tool's own failures and
    is not swallowed by the value-error handling in the tool bodies, and the SDK's
    ``ToolError`` so the client is shown why (mcp 2.3.0 reports any other
    exception as ``Error executing tool <name>`` and nothing more).
    """


def authorize_tool(tool_name: str, mcp_ctx: Any) -> None:
    """Enforce the table for *tool_name*, fail-closed.

    Semantics deliberately identical to ``_authorize_calls`` on the
    ``hangar_call`` path, so the two cannot disagree about what "auth is off"
    means:

    * no resolvable authz middleware, or auth components present but disabled
      (stdio, local, ``--unsafe-no-auth``) -> allow. Turning this into a denial
      would make an auth-off gateway unusable, which is the regression #600
      corrected on the REST side.
    * auth configured and the principal missing or anonymous -> deny.
    * tool absent from the table and not self-authorizing -> deny. This is the
      fail-closed default that makes a forgotten entry safe.
    * otherwise the authorizer decides, and any error from it is a denial.
    * an allow from a grant held only within a tenant -> deny, unless the tool
      is in ``TENANT_SCOPED_GRANT_TOOLS``. The tool acts on the whole fleet.

    Args:
        tool_name: The registered tool name being invoked.
        mcp_ctx: The MCP request Context the wrapper injected, carrying the
            authenticated principal on ``request.state.auth``. With no request
            (stdio) the caller is the declared principal, decided on its
            declared roles (ADR-026, #1627).

    Before any of that, a caller whose session is suspended is refused, whatever
    its grants and whether or not auth is on. Every tool this function guards
    passes here, the continuation tools included, so this is where the
    management surface enforces a suspension (GHSA-fhwh-fmq2-7m5c).

    Raises:
        ToolAccessNotAuthorizedError: If the call is not authorized.
        SessionSuspendedError: If the caller's session is suspended.
    """
    refuse_if_session_suspended("management_tool", mcp_ctx)

    if tool_name in SELF_AUTHORIZING_TOOLS:
        return

    if tool_name in SELF_SCOPED_TOOLS:
        # No permission, but an identity: with none there is nothing to report,
        # and auth off does not conjure one (#1363).
        if resolve_caller(mcp_ctx) is None:
            logger.warning("tool_authorization_denied", tool=tool_name, reason="no_authenticated_identity")
            raise ToolAccessNotAuthorizedError(f"'{tool_name}' answers only an authenticated caller")
        return

    authz = _configured_authz()
    if authz is None:
        return

    # The principal is read as `hangar_call` reads it, and a declared stdio
    # principal is decided on its declared roles, as the listing is (ADR-026).
    from ...auth.stdio_principal import get_stdio_authorizer, get_stdio_principal
    from .batch import _request_principal

    principal = _request_principal(mcp_ctx)
    if principal is not None and principal is get_stdio_principal():
        authz = get_stdio_authorizer()

    if principal is None or principal.is_anonymous():
        logger.warning("tool_authorization_denied", tool=tool_name, reason="missing_credentials")
        raise ToolAccessNotAuthorizedError(f"Authentication required to call '{tool_name}'")

    permission = TOOL_PERMISSIONS.get(tool_name)
    if permission is None:
        # An unmapped tool is unreachable, not public. See the module docstring.
        logger.warning("tool_authorization_denied", tool=tool_name, reason="no_permission_mapped")
        raise ToolAccessNotAuthorizedError(
            f"'{tool_name}' declares no required permission and is refused. This is a defect in the "
            "tool, not in the request: add it to TOOL_PERMISSIONS."
        )

    resource_type, action = permission
    try:
        decision = authz.authorize(
            principal=principal,
            action=action,
            resource_type=resource_type,
            resource_id="*",
        )
    except Exception as exc:  # noqa: BLE001 -- fail-closed: any denial or authorizer error refuses
        logger.warning("tool_authorization_denied", tool=tool_name, reason=type(exc).__name__)
        raise ToolAccessNotAuthorizedError(
            f"Not authorized to call '{tool_name}': {resource_type}:{action} permission required"
        ) from exc

    if GrantScope.of(decision).confined and tool_name not in TENANT_SCOPED_GRANT_TOOLS:
        logger.warning("tool_authorization_denied", tool=tool_name, reason="tenant_scoped_grant")
        raise ToolAccessNotAuthorizedError(
            f"Not authorized to call '{tool_name}': {resource_type}:{action} is held only within a tenant, "
            "and this tool acts on the whole fleet; a global role grant is required"
        )
