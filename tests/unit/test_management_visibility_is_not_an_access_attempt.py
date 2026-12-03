"""Deciding which ``hangar_*`` tools a caller is shown records no refusal (#2345).

``management_tools_for`` asked ``authorize`` once per management tool and read a
raised denial as "not shown". For a caller with no management grant, one listing
made 19 ``authorize`` calls, 38 role-store reads, 19 ``authorization_denied``
WARNINGs and 19 ``AuthorizationDenied`` events, none of them an access attempt.

The visible set is now decided from the caller's roles, looked up once, by the
RBAC authorizer's own decision step, without logging or publishing anything. What
is pinned here:

1. the set is unchanged: for every built-in role, held globally or within a
   tenant, a custom role, a group role and the system principal, it equals both
   the old per-tool ``authorize`` loop and what ``authorize_tool`` permits;
2. a listing makes no ``authorize`` call, at most two role-store reads, and no
   ``authorization_denied`` record or ``AuthorizationDenied`` event;
3. a real call is decided as before: one ``authorize``, and a denied one still
   logs ``authorization_denied`` and publishes ``AuthorizationDenied`` once. On
   the front door a management name the caller is not shown is answered as
   unknown, as before, and decided once as a call, so the attempt is on record;
4. with an OPA policy configured the verdict is not RBAC's alone, so the
   listing still asks ``authorize`` per tool.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from structlog.testing import capture_logs

from mcp_hangar._sdk_compat import METHOD_NOT_FOUND
from mcp_hangar.auth.infrastructure.middleware import AuthorizationMiddleware
from mcp_hangar.auth.infrastructure.opa_authorizer import CombinedAuthorizer
from mcp_hangar.auth.infrastructure.rbac_authorizer import InMemoryRoleStore, RBACAuthorizer
from mcp_hangar.auth.roles import BUILTIN_ROLES
from mcp_hangar.auth.stdio_principal import clear_stdio_principal
from mcp_hangar.context import identity_context_var
from mcp_hangar.domain.contracts.authorization import AuthorizationResult, GrantScope
from mcp_hangar.domain.events import AuthorizationDenied, AuthorizationGranted
from mcp_hangar.domain.value_objects.security import Permission, Principal, PrincipalId, PrincipalType, Role
from mcp_hangar.fastmcp_server import flat_tool_projection
from mcp_hangar.server.api.sessions import get_session_suspension_registry
from mcp_hangar.server.tools.tool_permissions import (
    INVOKE_PATH_TOOLS,
    SELF_SCOPED_TOOLS,
    TOOL_PERMISSIONS,
    ToolAccessNotAuthorizedError,
    authorize_tool,
    management_tools_for,
)

_CALLER = "svc:operator"
_TENANT = "t1"
_GROUP = "ops"
_MANAGEMENT = sorted((set(TOOL_PERMISSIONS) - INVOKE_PATH_TOOLS) | SELF_SCOPED_TOOLS)

#: A role defined in the role store rather than built in: reads discovery and
#: rebalances groups, nothing else.
_CUSTOM_ROLE = Role(
    name="fleet-gardener",
    permissions=frozenset({Permission("discovery", "read"), Permission("group", "update")}),
    description="A custom role from the role store",
)


class _CountingStore(InMemoryRoleStore):
    """The in-memory role store, counting the per-principal lookups an authorizer makes."""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    def get_roles_for_principal(self, principal_id: str, scope: str = "*") -> list[Role]:
        self.reads += 1
        return super().get_roles_for_principal(principal_id, scope)


class _Gateway:
    """Auth on, the shipped RBAC authorizer behind the shipped middleware, every effect recorded."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, wrap: Any = None) -> None:
        self.store = _CountingStore()
        self.store.add_role(_CUSTOM_ROLE)
        self.events: list[Any] = []
        rbac = RBACAuthorizer(self.store)
        self.authz = AuthorizationMiddleware(
            authorizer=wrap(rbac) if wrap else rbac, event_publisher=self.events.append
        )
        self.authorize_calls: list[tuple[str, str]] = []
        real_authorize = self.authz.authorize

        def counted(**kwargs: Any) -> Any:
            self.authorize_calls.append((kwargs["resource_type"], kwargs["action"]))
            return real_authorize(**kwargs)

        monkeypatch.setattr(self.authz, "authorize", counted)
        components = SimpleNamespace(enabled=True, authz_middleware=self.authz)
        monkeypatch.setattr(
            "mcp_hangar.server.context.get_context", lambda: SimpleNamespace(auth_components=components)
        )

    def reset(self) -> None:
        self.store.reads = 0
        self.events.clear()
        self.authorize_calls.clear()

    def events_of(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]


def _principal(*, tenant: str | None = _TENANT, groups: frozenset[str] = frozenset()) -> Principal:
    return Principal(id=PrincipalId(_CALLER), type=PrincipalType.SERVICE_ACCOUNT, tenant_id=tenant, groups=groups)


def _ctx(principal: Principal) -> SimpleNamespace:
    request = SimpleNamespace(state=SimpleNamespace(auth=SimpleNamespace(principal=principal)), headers={})
    return SimpleNamespace(request_context=SimpleNamespace(request=request), request=request)


def _shown_by_the_old_loop(authz: AuthorizationMiddleware, principal: Principal) -> frozenset[str]:
    """The set the per-tool ``authorize`` loop produced before #2345, kept as the reference."""
    shown = set(SELF_SCOPED_TOOLS)
    for tool, (resource_type, action) in TOOL_PERMISSIONS.items():
        if tool in INVOKE_PATH_TOOLS:
            continue
        try:
            decision = authz.authorize(principal=principal, action=action, resource_type=resource_type, resource_id="*")
        except Exception:  # noqa: BLE001 -- a denial is "not shown"
            continue
        if not GrantScope.of(decision).confined:
            shown.add(tool)
    return frozenset(shown)


def _callable(ctx: Any) -> frozenset[str]:
    """The management tools ``authorize_tool`` lets this caller call."""
    allowed = set()
    for tool in _MANAGEMENT:
        try:
            authorize_tool(tool, ctx)
        except ToolAccessNotAuthorizedError:
            continue
        allowed.add(tool)
    return frozenset(allowed)


@pytest.fixture(autouse=True)
def _clean() -> Any:
    token = identity_context_var.set(None)
    get_session_suspension_registry().clear()
    clear_stdio_principal()
    yield
    clear_stdio_principal()
    identity_context_var.reset(token)


#: (case id, principal factory, [(principal_id, role, scope)]).
_GRANTS: list[tuple[str, Any, list[tuple[str, str, str]]]] = [
    ("no-grants", _principal, []),
    *[(f"{role}-global", _principal, [(_CALLER, role, "global")]) for role in BUILTIN_ROLES],
    *[(f"{role}-in-tenant", _principal, [(_CALLER, role, f"tenant:{_TENANT}")]) for role in BUILTIN_ROLES],
    ("custom-role", _principal, [(_CALLER, _CUSTOM_ROLE.name, "global")]),
    ("custom-role-in-tenant", _principal, [(_CALLER, _CUSTOM_ROLE.name, f"tenant:{_TENANT}")]),
    ("group-role", lambda: _principal(groups=frozenset({_GROUP})), [(f"group:{_GROUP}", "provider-admin", "global")]),
    (
        "global-viewer-tenant-admin",
        _principal,
        [(_CALLER, "viewer", "global"), (_CALLER, "admin", f"tenant:{_TENANT}")],
    ),
    ("no-tenant-developer", lambda: _principal(tenant=None), [(_CALLER, "developer", "global")]),
]


class TestTheVisibleSetIsUnchanged:
    @pytest.mark.parametrize("wrapped", [False, True], ids=["rbac", "combined-without-opa"])
    @pytest.mark.parametrize(("make", "grants"), [(m, g) for _, m, g in _GRANTS], ids=[c for c, _, _ in _GRANTS])
    def test_shown_is_what_the_old_loop_showed_and_what_may_be_called(self, monkeypatch, make, grants, wrapped):
        gateway = _Gateway(monkeypatch, wrap=(lambda rbac: CombinedAuthorizer(rbac, None)) if wrapped else None)
        for principal_id, role, scope in grants:
            gateway.store.assign_role(principal_id, role, scope=scope)
        principal = make()

        shown = management_tools_for(_ctx(principal))

        assert shown == _shown_by_the_old_loop(gateway.authz, principal)
        assert shown == _callable(_ctx(principal))

    def test_the_system_principal_is_shown_everything(self, monkeypatch):
        gateway = _Gateway(monkeypatch)
        shown = management_tools_for(_ctx(Principal.system()))

        assert shown == frozenset(_MANAGEMENT)
        assert shown == _shown_by_the_old_loop(gateway.authz, Principal.system())


class TestAListingIsNotAnAccessAttempt:
    def test_a_caller_without_grants_leaves_no_denial_and_reads_its_roles_once(self, monkeypatch):
        gateway = _Gateway(monkeypatch)

        with capture_logs() as logs:
            shown = management_tools_for(_ctx(_principal()))

        assert shown == SELF_SCOPED_TOOLS
        assert gateway.authorize_calls == []
        assert [log for log in logs if log["event"] == "authorization_denied"] == []
        assert gateway.events_of(AuthorizationDenied) == []
        # Global and tenant scope, once each, for a caller with a tenant and no groups.
        assert gateway.store.reads == 2

    def test_an_admin_listing_publishes_no_grant_either(self, monkeypatch):
        gateway = _Gateway(monkeypatch)
        gateway.store.assign_role(_CALLER, "admin")

        shown = management_tools_for(_ctx(_principal()))

        assert shown == frozenset(_MANAGEMENT)
        assert gateway.authorize_calls == []
        assert gateway.events == []
        assert gateway.store.reads == 2


class TestARealCallIsDecidedAsBefore:
    def test_a_denied_call_logs_and_publishes_the_denial_once(self, monkeypatch):
        gateway = _Gateway(monkeypatch)
        gateway.store.assign_role(_CALLER, "viewer")

        with capture_logs() as logs, pytest.raises(ToolAccessNotAuthorizedError):
            authorize_tool("hangar_stop", _ctx(_principal()))

        assert gateway.authorize_calls == [("mcp_servers", "lifecycle")]
        [denied] = [log for log in logs if log["event"] == "authorization_denied"]
        assert (denied["resource_type"], denied["action"]) == ("mcp_servers", "lifecycle")
        [event] = gateway.events_of(AuthorizationDenied)
        assert (event.principal_id, event.resource_type, event.action) == (_CALLER, "mcp_servers", "lifecycle")

    def test_a_permitted_call_is_decided_once(self, monkeypatch):
        gateway = _Gateway(monkeypatch)
        gateway.store.assign_role(_CALLER, "viewer")

        authorize_tool("hangar_list", _ctx(_principal()))

        assert gateway.authorize_calls == [("mcp_servers", "read")]
        assert len(gateway.events_of(AuthorizationGranted)) == 1

    def test_a_front_door_call_of_a_permitted_management_name_is_authorized_once(self, monkeypatch):
        """The flat call path's management branch: shown, then dispatched through the tool's own guard."""
        gateway = _Gateway(monkeypatch)
        gateway.store.assign_role(_CALLER, "viewer")

        with capture_logs() as logs:
            outcome, dispatched = _front_door_call(monkeypatch, "hangar_list")

        assert not isinstance(outcome, Exception)
        assert dispatched == ["hangar_list"]
        assert gateway.authorize_calls == [("mcp_servers", "read")]
        assert [log for log in logs if log["event"] == "authorization_denied"] == []
        assert gateway.events_of(AuthorizationDenied) == []

    def test_a_front_door_call_of_an_unshown_management_name_is_refused_and_recorded_once(self, monkeypatch):
        """Answered as an unknown name, as before, and decided as a call: one denial on record."""
        gateway = _Gateway(monkeypatch)
        gateway.store.assign_role(_CALLER, "viewer")

        with capture_logs() as logs:
            outcome, dispatched = _front_door_call(monkeypatch, "hangar_stop")

        assert isinstance(outcome, Exception)
        assert getattr(outcome, "code", None) == METHOD_NOT_FOUND
        assert dispatched == []
        assert gateway.authorize_calls == [("mcp_servers", "lifecycle")]
        [denied] = [log for log in logs if log["event"] == "authorization_denied"]
        assert (denied["resource_type"], denied["action"]) == ("mcp_servers", "lifecycle")
        [event] = gateway.events_of(AuthorizationDenied)
        assert (event.principal_id, event.resource_type, event.action) == (_CALLER, "mcp_servers", "lifecycle")

    def test_an_unknown_name_is_not_an_access_attempt_on_a_management_tool(self, monkeypatch):
        gateway = _Gateway(monkeypatch)

        outcome, _ = _front_door_call(monkeypatch, "hangar_no_such_tool")

        assert getattr(outcome, "code", None) == METHOD_NOT_FOUND
        assert gateway.authorize_calls == []
        assert gateway.events == []


def _front_door_call(monkeypatch: pytest.MonkeyPatch, name: str) -> tuple[Any, list[str]]:
    """One front-door ``tools/call`` of *name* by the default caller: (result or raised error, dispatched names)."""
    dispatched: list[str] = []

    async def call_tool(tool: str, arguments: dict[str, Any], *, context: Any) -> Any:
        authorize_tool(tool, context)  # what `mcp_tool_wrapper` runs before the body
        dispatched.append(tool)
        return {"content": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(flat_tool_projection, "_build_flat_map", lambda _tenant: {"refund": ("payments", "refund")})
    monkeypatch.setattr(flat_tool_projection, "_member_to_group", lambda: {})
    handlers: dict[str, Any] = {}

    class _Low:
        def add_request_handler(self, method: str, _params_type: Any, handler: Any) -> None:
            handlers[method] = handler

    flat_tool_projection.register_flat_tool_handlers(SimpleNamespace(_mcp_server=_Low(), call_tool=call_tool))
    request = _ctx(_principal()).request

    async def _run() -> Any:
        ctx = SimpleNamespace(request=request, meta=None, session=None)
        try:
            return await handlers["tools/call"](ctx, SimpleNamespace(name=name, arguments={}))
        except Exception as exc:  # noqa: BLE001 -- the refusal is the outcome under test
            return exc

    return anyio.run(_run), dispatched


class TestAnOpaPolicyKeepsThePerToolAnswer:
    @pytest.mark.parametrize("require_both", [False, True], ids=["may-admit-more", "may-refuse-more"])
    def test_the_listing_asks_authorize_per_tool(self, monkeypatch, require_both):
        """RBAC's verdict is not the whole answer, so nothing is decided without the policy."""

        class _Opa:
            def authorize(self, _request: Any) -> AuthorizationResult:
                return AuthorizationResult.deny(reason="policy")

        gateway = _Gateway(monkeypatch, wrap=lambda rbac: CombinedAuthorizer(rbac, _Opa(), require_both=require_both))  # type: ignore[arg-type]
        gateway.store.assign_role(_CALLER, "viewer")
        principal = _principal()

        shown = management_tools_for(_ctx(principal))

        assert len(gateway.authorize_calls) == len(set(TOOL_PERMISSIONS) - INVOKE_PATH_TOOLS)
        gateway.reset()
        assert shown == _shown_by_the_old_loop(gateway.authz, principal) == _callable(_ctx(principal))
