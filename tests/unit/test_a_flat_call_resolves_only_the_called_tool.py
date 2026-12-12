"""A front-door ``tools/call`` of an upstream tool resolves that tool alone (#2343).

mcp 2.3.0 stopped listing the tools before it dispatches a call, so the front
door ran the whole ``tools/list`` itself (#1791) to leave two facts for the
call: the routes, and the called tool's schema, which ``Mcp-Param-*`` headers
are compared against (ADR-025). The listing also built every definition in the
catalogue and decided which ``hangar_*`` tools the caller may see. With an OPA
policy configured that is one ``authorize`` per management tool on every call,
each refusal logged and published, for a caller that asked for none of them.

What is pinned here, for a caller that may invoke tools and holds no management
permission, calling a flat upstream tool with arguments and no ``Mcp-Param-*``
header:

1. exactly one ``authorize`` (``tool:invoke``), no ``authorization_denied``
   record and no ``AuthorizationDenied`` event, under plain RBAC and with an
   OPA policy configured;
2. the management list is not loaded and no other tool's definition is built;
3. the call still reads what the listing left: the called tool's schema, the
   headers that agree with the body, and the routes, built once;
4. a failure to resolve the tool is still counted as ``listing_failed`` and
   marks the request as unchecked, and a tool whose definition cannot be
   served is still ``tool_not_listed``;
5. a name that is not an upstream tool still takes the full listing, so a
   management tool's call is checked as before.

Naming: neutral placeholders only (refund, payments, tenant t1).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from structlog.testing import capture_logs

from mcp_hangar import metrics as prometheus_metrics
from mcp_hangar._sdk_compat import Tool as MCPTool
from mcp_hangar.auth.infrastructure.middleware import AuthorizationMiddleware
from mcp_hangar.auth.infrastructure.opa_authorizer import CombinedAuthorizer
from mcp_hangar.auth.infrastructure.rbac_authorizer import InMemoryRoleStore, RBACAuthorizer
from mcp_hangar.auth.stdio_principal import clear_stdio_principal
from mcp_hangar.context import PARAM_VALIDATED_HEADERS_ATTR, PARAM_VALIDATION_STATE_ATTR, identity_context_var
from mcp_hangar.domain.contracts.authorization import AuthorizationResult
from mcp_hangar.domain.events import AuthorizationDenied
from mcp_hangar.domain.value_objects.security import Principal, PrincipalId, PrincipalType
from mcp_hangar.fastmcp_server import flat_tool_projection as ftp
from mcp_hangar.server.api.sessions import get_session_suspension_registry
from mcp_hangar.server.tools.batch import CallResult
from mcp_hangar.server.tools.tool_permissions import INVOKE_PATH_TOOLS, SELF_SCOPED_TOOLS, TOOL_PERMISSIONS

_CALLER = "svc:agent"
_TENANT = "t1"
_TOOL = "refund"
_ROUTES = {_TOOL: ("payments", _TOOL), "lookup": ("payments", "lookup"), "export": ("ledger", "export")}
_SCHEMA = {"type": "object", "properties": {"region": {"type": "string", "x-mcp-header": "Region"}}}


def _definition(name: str, schema: dict[str, Any] | None = None) -> MCPTool:
    return MCPTool.model_validate({"name": name, "description": "", "inputSchema": schema or _SCHEMA})


class _RbacDefersToPolicy:
    """An OPA policy that agrees with RBAC: what makes the verdict not RBAC's alone (#2345)."""

    def __init__(self, rbac: RBACAuthorizer) -> None:
        self._rbac = rbac

    def authorize(self, request: Any) -> AuthorizationResult:
        return self._rbac.authorize(request)


class _FrontDoor:
    """Auth on, the shipped authorizer behind the shipped middleware, a recorded upstream, every effect counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, opa: bool = False) -> None:
        store = InMemoryRoleStore()
        store.assign_role(_CALLER, "service-account")
        rbac = RBACAuthorizer(store)
        authorizer: Any = CombinedAuthorizer(rbac, _RbacDefersToPolicy(rbac), require_both=True) if opa else rbac  # type: ignore[arg-type]
        self.events: list[Any] = []
        authz = AuthorizationMiddleware(authorizer=authorizer, event_publisher=self.events.append)
        self.authorize_calls: list[tuple[str, str]] = []
        real_authorize = authz.authorize

        def counted(**kwargs: Any) -> Any:
            self.authorize_calls.append((kwargs["resource_type"], kwargs["action"]))
            return real_authorize(**kwargs)

        monkeypatch.setattr(authz, "authorize", counted)
        components = SimpleNamespace(enabled=True, authz_middleware=authz)
        monkeypatch.setattr(
            "mcp_hangar.server.context.get_context", lambda: SimpleNamespace(auth_components=components)
        )
        monkeypatch.setattr(
            "mcp_hangar.server.tools.batch.get_context", lambda: SimpleNamespace(auth_components=components)
        )

        self.maps_built = 0
        self.definitions_built: list[list[str]] = []
        self.management_loaded = 0
        self.dispatched: list[tuple[str, str, dict[str, Any]]] = []
        self.definitions = {name: _definition(name) for name in _ROUTES}

        def build_map(_tenant: str | None) -> dict[str, tuple[str, str]]:
            self.maps_built += 1
            return dict(_ROUTES)

        def build_definitions(routes: Any, _tenant: str | None) -> list[MCPTool]:
            self.definitions_built.append(list(routes))
            return [self.definitions[name] for name in routes if name in self.definitions]

        from mcp_hangar.server.tools import tool_permissions

        real_management = tool_permissions.management_tools_for

        def management(ctx: Any) -> frozenset[str]:
            self.management_loaded += 1
            return real_management(ctx)

        def execute(**kwargs: Any) -> Any:
            [call] = kwargs["calls"]
            self.dispatched.append((call.mcp_server, call.tool, call.arguments))
            answer = {"content": [{"type": "text", "text": "ok"}]}
            return SimpleNamespace(
                results=[CallResult(index=0, call_id=call.call_id, success=True, result=answer, served_by="payments")]
            )

        monkeypatch.setattr(ftp, "_build_flat_map", build_map)
        monkeypatch.setattr(ftp, "_build_mcp_tool_list", build_definitions)
        monkeypatch.setattr(ftp, "_member_to_group", lambda: {})
        monkeypatch.setattr(ftp, "_groups", lambda: {})
        monkeypatch.setattr(tool_permissions, "management_tools_for", management)
        monkeypatch.setattr(
            "mcp_hangar.server.tools.batch.configured_executor", lambda: SimpleNamespace(execute=execute)
        )

        handlers: dict[str, Any] = {}
        self.handlers = handlers

        class _Low:
            def add_request_handler(self, method: str, _params_type: Any, handler: Any) -> None:
                handlers[method] = handler

        async def call_tool(tool: str, _arguments: dict[str, Any], *, context: Any) -> Any:
            return {"content": [{"type": "text", "text": tool}]}

        async def list_tools() -> list[MCPTool]:
            return [_definition(name, {"type": "object"}) for name in (*TOOL_PERMISSIONS, *SELF_SCOPED_TOOLS)]

        ftp.register_flat_tool_handlers(SimpleNamespace(_mcp_server=_Low(), call_tool=call_tool, list_tools=list_tools))

    def call(
        self, name: str = _TOOL, arguments: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> tuple[Any, Any]:
        """One ``tools/call`` by the caller: (result or raised error, the request it was made on)."""
        arguments = {"region": "eu-west-1"} if arguments is None else arguments
        principal = Principal(id=PrincipalId(_CALLER), type=PrincipalType.SERVICE_ACCOUNT, tenant_id=_TENANT)
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        request = SimpleNamespace(
            state=SimpleNamespace(auth=SimpleNamespace(principal=principal)),
            _body=json.dumps(body).encode(),
            headers={"mcp-protocol-version": "2026-07-28", **(headers or {})},
        )
        ctx = SimpleNamespace(request=request, meta=None, session=None)

        async def _run() -> Any:
            try:
                return await self.handlers["tools/call"](ctx, SimpleNamespace(name=name, arguments=arguments))
            except Exception as exc:  # noqa: BLE001 -- a refusal is an outcome under test
                return exc

        return anyio.run(_run), request


def _skips() -> dict[str, float]:
    return {
        sample.labels["reason"]: sample.value
        for sample in prometheus_metrics.PARAM_HEADER_VALIDATION_SKIPPED_TOTAL.collect()
        if "reason" in sample.labels
    }


def _new_skips(before: dict[str, float]) -> dict[str, float]:
    return {
        reason: value - before.get(reason, 0.0) for reason, value in _skips().items() if value != before.get(reason)
    }


@pytest.fixture(autouse=True)
def _clean() -> Any:
    token = identity_context_var.set(None)
    get_session_suspension_registry().clear()
    clear_stdio_principal()
    yield
    clear_stdio_principal()
    identity_context_var.reset(token)


class TestACallIsOneAccessDecision:
    @pytest.mark.parametrize("opa", [False, True], ids=["rbac", "opa-policy"])
    def test_one_authorize_and_no_denial_on_record(self, monkeypatch: pytest.MonkeyPatch, opa: bool) -> None:
        door = _FrontDoor(monkeypatch, opa=opa)

        with capture_logs() as logs:
            outcome, _ = door.call()

        assert not isinstance(outcome, Exception), outcome
        assert door.dispatched == [("payments", _TOOL, {"region": "eu-west-1"})]
        assert door.authorize_calls == [("tool", "invoke")]
        assert [log for log in logs if log["event"] == "authorization_denied"] == []
        assert [event for event in door.events if isinstance(event, AuthorizationDenied)] == []

    def test_the_management_list_is_not_loaded_and_no_other_definition_is_built(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        door = _FrontDoor(monkeypatch)

        door.call()

        assert door.management_loaded == 0
        assert door.definitions_built == [[_TOOL]]
        assert door.maps_built == 1, "the call must route on the map its schema was resolved from"


class TestTheCallReadsWhatTheListingLeft:
    def test_a_header_that_agrees_with_the_body_is_recorded_as_checked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        door = _FrontDoor(monkeypatch)
        before = _skips()

        outcome, request = door.call(headers={"mcp-param-region": "eu-west-1"})

        assert not isinstance(outcome, Exception), outcome
        assert getattr(request.state, ftp._CHECKED_SCHEMA_ATTR) == _SCHEMA
        assert getattr(request.state, PARAM_VALIDATED_HEADERS_ATTR) == frozenset({"mcp-param-region"})
        assert not getattr(request.state, PARAM_VALIDATION_STATE_ATTR, False)
        assert _new_skips(before) == {}

    def test_a_header_that_disagrees_with_the_body_is_not(self, monkeypatch: pytest.MonkeyPatch) -> None:
        door = _FrontDoor(monkeypatch)

        _, request = door.call(headers={"mcp-param-region": "us-east-1"})

        assert getattr(request.state, PARAM_VALIDATED_HEADERS_ATTR) == frozenset()

    def test_an_undeclared_header_is_refused_under_required(self, monkeypatch: pytest.MonkeyPatch) -> None:
        door = _FrontDoor(monkeypatch)
        monkeypatch.setattr(ftp, "_param_validation_required", True)

        outcome, _ = door.call(headers={"mcp-param-tier": "gold"})

        assert getattr(outcome, "code", None) == ftp.HEADER_MISMATCH
        assert door.dispatched == []

    def test_an_invalid_annotation_on_the_called_tool_is_counted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        door = _FrontDoor(monkeypatch)
        invalid = {"type": "object", "properties": {"region": {"type": "object", "x-mcp-header": "Region"}}}
        door.definitions[_TOOL] = _definition(_TOOL, invalid)
        before = _skips()

        _, request = door.call()

        assert _new_skips(before) == {"invalid_annotation": 1.0}
        assert not hasattr(request.state, ftp._CHECKED_SCHEMA_ATTR)

    def test_a_definition_that_cannot_be_served_is_tool_not_listed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Routed, and gone or drifted by the time its definition is read (#1776)."""
        door = _FrontDoor(monkeypatch)
        del door.definitions[_TOOL]
        before = _skips()

        _, request = door.call(headers={"mcp-param-region": "eu-west-1"})

        assert _new_skips(before) == {"tool_not_listed": 1.0}
        assert getattr(request.state, PARAM_VALIDATED_HEADERS_ATTR) == frozenset()

    def test_a_failure_marks_the_request_unchecked_and_is_counted_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        door = _FrontDoor(monkeypatch)

        def boom(_routes: Any, _tenant: str | None) -> list[MCPTool]:
            raise RuntimeError("definition exploded")

        monkeypatch.setattr(ftp, "_build_mcp_tool_list", boom)
        monkeypatch.setattr(ftp, "_param_validation_required", True)
        before = _skips()

        outcome, request = door.call(headers={"mcp-param-region": "eu-west-1"})

        assert _new_skips(before) == {"listing_failed": 1.0}
        assert getattr(request.state, PARAM_VALIDATION_STATE_ATTR) is True
        assert getattr(outcome, "code", None) == ftp.HEADER_MISMATCH
        assert door.dispatched == []


class TestANameThatIsNotAnUpstreamToolTakesTheFullListing:
    def test_an_unknown_name_is_still_tool_not_listed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        door = _FrontDoor(monkeypatch)
        before = _skips()

        outcome, _ = door.call("no_such_tool")

        assert getattr(outcome, "code", None) == ftp.METHOD_NOT_FOUND
        assert _new_skips(before) == {"tool_not_listed": 1.0}
        assert door.management_loaded >= 1

    def test_a_management_tool_is_still_checked_against_its_own_schema(self, monkeypatch: pytest.MonkeyPatch) -> None:
        door = _FrontDoor(monkeypatch)
        before = _skips()

        _, request = door.call("hangar_whoami", {"verbose": True})

        assert getattr(request.state, ftp._CHECKED_SCHEMA_ATTR) == {"type": "object"}
        assert _new_skips(before) == {}

    def test_the_management_surface_is_what_a_call_of_one_decides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Sanity for the fixture: the OPA case does ask per tool when the listing runs."""
        door = _FrontDoor(monkeypatch, opa=True)

        door.call("no_such_tool")

        assert len(door.authorize_calls) >= len(set(TOOL_PERMISSIONS) - INVOKE_PATH_TOOLS)
