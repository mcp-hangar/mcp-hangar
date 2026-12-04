"""A SEP-2322 retry reaches the server that issued its state, and only from its caller (#2313).

The upstream's ``requestState`` is readable only by the server that minted it,
so a retry through a group must reach the same member and no other, even when
the group's strategy would pick another. And the state is trusted only because
the SDK's ``RequestStateBoundary`` sealed it: where none is installed, nothing
is relayed and every state is refused.

The executor half is driven through ``BatchExecutor.execute`` with real
``McpServer`` and ``McpServerGroup`` objects in ``GROUPS``; the over-the-wire
half is ``tests/integration/test_an_upstreams_input_required_result_reaches_the_caller.py``.

Naming: neutral placeholders only (pool, member-a, member-b, tenant-a).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from mcp_types import InputRequiredResult

from mcp_hangar._sdk_compat import McpError, lowlevel_server
from mcp_hangar.application.commands import InvokeToolCommand
from mcp_hangar.application.read_models.tool_projection import (
    get_tool_projection_registry,
    reset_tool_projection_registry,
)
from mcp_hangar.context import identity_context_var
from mcp_hangar.domain.model.mcp_server import McpServer, _tool_call_params
from mcp_hangar.domain.model.mcp_server_group import LoadBalancerStrategy, McpServerGroup
from mcp_hangar.domain.model.tool_catalog import ToolSchema
from mcp_hangar.domain.services.tool_access_resolver import reset_tool_access_resolver
from mcp_hangar.domain.value_objects.identity import CallerIdentity, IdentityContext
from mcp_hangar.fastmcp_server import input_required_relay as relay
from mcp_hangar.server.tools.batch import BatchExecutor, CallSpec

_GROUP = "pool"
_A, _B = "member-a", "member-b"  # member-a is the strategy's first choice
_TOOL = "ask"
_TENANT = "tenant-a"


@pytest.fixture(autouse=True)
def _reset_singletons():
    reset_tool_projection_registry()
    reset_tool_access_resolver()
    yield
    reset_tool_projection_registry()
    reset_tool_access_resolver()


@pytest.fixture()
def world():
    servers = {sid: McpServer(mcp_server_id=sid, mode="subprocess", command=["unused"]) for sid in (_A, _B)}
    group = McpServerGroup(group_id=_GROUP, strategy=LoadBalancerStrategy.PRIORITY, auto_start=False)
    for priority, server in enumerate(servers.values(), start=1):
        group.add_member(server, priority=priority)
        member = group.get_member(str(server.id))
        assert member is not None
        member.in_rotation = True
    for server_id in servers:
        get_tool_projection_registry().build_from_tools(
            server_id, [ToolSchema(name=_TOOL, description="", input_schema={})]
        )
    context = Mock()
    context.command_bus.send.return_value = {"content": []}
    context.governed_task_store = None
    context.approval_gate = None
    context.auth_components = None
    context.get_mcp_server.side_effect = servers.get
    context.mcp_server_exists.side_effect = servers.__contains__
    groups = {_GROUP: group}
    with (
        patch("mcp_hangar.server.tools.batch.executor.get_context", return_value=context),
        patch("mcp_hangar.server.tools.batch.validator.get_context", return_value=context),
        patch("mcp_hangar.server.tools.batch.executor.GROUPS", groups),
        patch("mcp_hangar.server.tools.batch.validator.GROUPS", groups),
    ):
        yield SimpleNamespace(context=context, group=group)


def _identity(tenant: str = _TENANT, agent: str = "agent-a") -> IdentityContext:
    caller = CallerIdentity(user_id=None, agent_id=agent, session_id=None, principal_type="agent", tenant_id=tenant)
    return IdentityContext(caller=caller)


def _call(pinned: str | None = None, upstream_input: dict[str, Any] | None = None) -> Any:
    token = identity_context_var.set(_identity())
    try:
        spec = CallSpec(
            index=0,
            call_id="c-1",
            mcp_server=_GROUP,
            tool=_TOOL,
            arguments={},
            pinned_member=pinned,
            upstream_input=upstream_input,
        )
        return (
            BatchExecutor()
            .execute(batch_id="b", calls=[spec], max_concurrency=1, global_timeout=30.0, fail_fast=False)
            .results[0]
        )
    finally:
        identity_context_var.reset(token)


def _sent(context: Mock) -> list[InvokeToolCommand]:
    return [c.args[0] for c in context.command_bus.send.call_args_list if isinstance(c.args[0], InvokeToolCommand)]


class TestTheGroupRoutesARetryToItsIssuer:
    def test_an_unpinned_call_reports_the_member_that_served_it(self, world):
        result = _call()

        assert result.success is True
        assert result.served_by == _A

    def test_a_pinned_call_reaches_its_member_where_the_strategy_picks_another(self, world):
        retry = {"requestState": "upstream-state", "inputResponses": {"q": {"action": "accept"}}}
        result = _call(_B, retry)

        assert result.success is True
        assert result.served_by == _B
        (command,) = _sent(world.context)
        assert command.mcp_server_id == _B
        assert command.upstream_input == retry

    def test_a_pinned_member_out_of_rotation_is_not_replaced_by_another(self, world):
        member = world.group.get_member(_B)
        member.in_rotation = False

        result = _call(_B)

        assert result.success is False
        assert _sent(world.context) == []


class TestTheRetryParams:
    def test_only_the_retry_keys_join_the_upstream_call(self):
        params = _tool_call_params(
            "t", {"x": 1}, None, {"requestState": "s", "inputResponses": {}, "name": "other", "arguments": {}}
        )

        assert params == {"name": "t", "arguments": {"x": 1}, "requestState": "s", "inputResponses": {}}


def _ctx(params: dict[str, Any], version: str = "2026-07-28") -> Any:
    return SimpleNamespace(params=params, protocol_version=version)


@pytest.fixture()
def sealed_low() -> Any:
    from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity

    return SimpleNamespace(middleware=[RequestStateBoundary(RequestStateSecurity.ephemeral(), default_audience="x")])


def _as_caller(identity: IdentityContext) -> Any:
    return identity_context_var.set(identity)


class TestTheEnvelope:
    def test_the_served_server_installs_the_sdks_boundary(self):
        """The relay's integrity rests on it; an SDK that stops installing it must fail here."""
        from mcp_hangar.server.bootstrap import build_serving_mcp_server

        assert relay.boundary_installed(lowlevel_server(build_serving_mcp_server()))

    def test_a_state_round_trips_to_its_issuer_for_its_caller(self, sealed_low):
        token = _as_caller(_identity())
        try:
            out = relay.relayed({"resultType": "input_required", "requestState": "s-1"}, _B)
            assert isinstance(out, InputRequiredResult)
            forwarded, issuer = relay.retry_input(_ctx({"requestState": out.request_state}), sealed_low)
        finally:
            identity_context_var.reset(token)

        assert (forwarded, issuer) == ({"requestState": "s-1"}, _B)
        assert relay.pinned_member(issuer, _GROUP, SimpleNamespace(get_member={_B: object()}.get)) == _B

    @pytest.mark.parametrize(
        "identity",
        [_identity(tenant="tenant-b"), _identity(agent="agent-b")],
        ids=["another tenant", "another principal"],
    )
    def test_another_caller_is_refused(self, sealed_low, identity):
        token = _as_caller(_identity())
        try:
            state = relay.relayed({"resultType": "input_required", "requestState": "s-1"}, _A).request_state
        finally:
            identity_context_var.reset(token)
        token = _as_caller(identity)
        try:
            with pytest.raises(McpError, match=relay.REFUSED):
                relay.retry_input(_ctx({"requestState": state}), sealed_low)
        finally:
            identity_context_var.reset(token)

    def test_an_issuer_the_name_does_not_route_to_is_refused(self):
        with pytest.raises(McpError, match=relay.REFUSED):
            relay.pinned_member("elsewhere", _GROUP, SimpleNamespace(get_member={_B: object()}.get))
        with pytest.raises(McpError, match=relay.REFUSED):
            relay.pinned_member("elsewhere", "solo", None)
        assert relay.pinned_member("solo", "solo", None) is None

    @pytest.mark.parametrize("state", ["upstream-raw", "{}", json.dumps({"k": "x", "v": 1}), "[1]"])
    def test_a_state_that_is_no_envelope_is_refused(self, sealed_low, state):
        with pytest.raises(McpError, match=relay.REFUSED):
            relay.retry_input(_ctx({"requestState": state}), sealed_low)

    @pytest.mark.parametrize("bad", [None, 123, "bad", []], ids=["null", "int", "str", "list"])
    def test_null_or_non_object_input_responses_is_refused(self, sealed_low, bad):
        token = _as_caller(_identity())
        try:
            state = relay.relayed({"resultType": "input_required", "requestState": "s-1"}, _A).request_state
            for params in ({"inputResponses": bad}, {"inputResponses": bad, "requestState": state}):
                with pytest.raises(McpError) as exc_info:
                    relay.retry_input(_ctx(params), sealed_low)
                assert exc_info.value.error.code == -32602
        finally:
            identity_context_var.reset(token)

    def test_without_the_boundary_no_state_is_trusted_and_nothing_is_relayed(self):
        unsealed = SimpleNamespace(middleware=[])
        token = _as_caller(_identity())
        try:
            forged = relay.relayed({"resultType": "input_required", "requestState": "s-1"}, _B).request_state
            with pytest.raises(McpError, match=relay.REFUSED):
                relay.retry_input(_ctx({"requestState": forged}), unsealed)
        finally:
            identity_context_var.reset(token)
        assert not relay.relays_to(_ctx({}), unsealed)

    def test_a_non_string_upstream_state_is_not_relayed(self):
        answer = {"resultType": "input_required", "requestState": 7}

        assert relay.relayed(answer, _A) is answer

    def test_only_input_capabilities_are_declared_for_the_caller(self):
        caps = {"sampling": {}, "elicitation": {"form": {}}, "experimental": {}, "extensions": {"x.example/a": {}}}
        meta = {"io.modelcontextprotocol/clientCapabilities": caps}

        assert relay.input_capabilities(_ctx({"_meta": meta})) == {"sampling": {}, "elicitation": {"form": {}}}

    def test_a_legacy_caller_is_not_relayed_to(self, sealed_low):
        assert relay.relays_to(_ctx({}), sealed_low)
        assert not relay.relays_to(_ctx({}, version="2025-11-25"), sealed_low)


class TestTheCallersCapabilitiesStayOnItsOwnRequest:
    """Bound for the whole call, declared only on the request whose answer goes back to the caller."""

    _KEY = "io.modelcontextprotocol/clientCapabilities"

    def _declared(self, method: str) -> Any:
        from mcp_hangar.context import caller_input_capabilities_var
        from mcp_hangar.protocol import inject_protocol_meta

        token = caller_input_capabilities_var.set({"sampling": {}, "elicitation": {}})
        try:
            return inject_protocol_meta({}, method=method)["_meta"][self._KEY]
        finally:
            caller_input_capabilities_var.reset(token)

    @pytest.mark.parametrize("method", ["tools/call", "prompts/get"])
    def test_the_relayed_request_declares_them(self, method):
        assert self._declared(method) == {"sampling": {}, "elicitation": {}}

    @pytest.mark.parametrize("method", ["tools/list", "server/discover", "prompts/list", "resources/read", None])
    def test_a_refresh_or_probe_during_the_call_declares_none(self, method):
        """Its answer is Hangar's, shared by every caller: a catalogue no caller's declaration shaped."""
        assert self._declared(method) == {}


class TestTheOwnersDecisions:
    """#2313: a 2025-11-25 caller is refused honestly; answers no L7 rule reads do not pass a policy."""

    def test_the_two_refusals_are_logged_with_their_own_reasons(self):
        from mcp_hangar.fastmcp_server.flat_call_log import (
            OUTCOME_DENIED,
            OUTCOME_TOOL_ERROR,
            _CallNote,
            _outcome_of_result,
        )

        assert _outcome_of_result({}, _CallNote(relay.UNINSPECTED)) == (OUTCOME_DENIED, relay.UNINSPECTED)
        assert _outcome_of_result({}, _CallNote(relay.UNSUPPORTED)) == (OUTCOME_TOOL_ERROR, relay.UNSUPPORTED)

    def _group(self, policies: dict[str, Any]) -> Any:
        def member(server_id: str) -> Any:
            server = SimpleNamespace(id=SimpleNamespace(value=server_id), l7_policy=policies.get(server_id))
            return SimpleNamespace(mcp_server=server)

        return SimpleNamespace(members=[member(_A), member(_B)])

    def test_only_a_carried_answer_is_judged(self):
        assert relay.carries_answers({"inputResponses": {}, "requestState": "s"})
        assert not relay.carries_answers({"requestState": "s"})
        assert not relay.carries_answers(None)

    def test_a_policy_on_any_member_the_call_may_reach_refuses_it(self):
        group = self._group({_B: object()})

        assert relay.answers_uninspected(None, group, None)
        assert relay.answers_uninspected(None, group, _B)
        assert not relay.answers_uninspected(None, group, _A)

    def test_a_standalone_server_is_judged_by_its_own_policy(self):
        assert relay.answers_uninspected(SimpleNamespace(l7_policy=object()), None, None)
        assert not relay.answers_uninspected(SimpleNamespace(l7_policy=None), None, None)
