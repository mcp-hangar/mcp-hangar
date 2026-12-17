"""A ``tasks/update``'s ``input_responses`` pass the controls a ``tools/call`` retry's answers pass (#2388).

Two paths carry a caller's answers to an upstream: a SEP-2322 ``tools/call``
retry's ``inputResponses``, which the argument-level controls read since #2342,
and a SEP-2663 ``tasks/update``'s ``input_responses``. The second was relayed
without them, so an L7 policy on the task's server never saw its answers. Now
an update's answers get the same reading, for the task's server and tool:

- the L7 secret patterns and ``arguments.maxPayloadBytes``, the policy's
  argument rules (its tool-name rules are the task's tool access, #1473, and an
  update is new input for a call already made, not a new call);
- the validators that opt in to ``inputResponses`` (``inspects_input_responses``).

A deny in Enforce refuses the update before the upstream is asked anything, so
before the consent gate opens. Audit records the would-be verdict and relays the
update. An allowed update reaches the upstream exactly as the caller sent it.

The served path over streamable HTTP is
``tests/live/test_t0_a_task_updates_answers_are_inspected.py``.

Naming: neutral placeholders only.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_hangar._sdk_compat import McpError
from mcp_hangar.application.services.validator_pipeline import ValidatorPipeline
from mcp_hangar.application.tasks.governed_task_store import GovernedTaskStore
from mcp_hangar.application.validators.payload_size import PayloadSizeValidator
from mcp_hangar.context import identity_context_var
from mcp_hangar.domain.contracts.validator import ValidationContext, ValidationResult
from mcp_hangar.domain.events import EgressPolicyEnforced, EgressPolicyViolationObserved
from mcp_hangar.domain.model.mcp_server import McpServer
from mcp_hangar.domain.policies.egress_l7 import L7Policy
from mcp_hangar.domain.services.task_consent import TaskConsentGate
from mcp_hangar.domain.services.task_ownership import TaskOwner
from mcp_hangar.domain.value_objects.identity import CallerIdentity, IdentityContext
from mcp_hangar.domain.value_objects.security import PrincipalType
from mcp_hangar.fastmcp_server.task_relay_handlers import _UpdateTaskParams, register_task_relay_handlers
from mcp_hangar.server.tools import batch
from mcp_hangar.server.tools.batch import executor
from mcp_hangar.server.tools.batch.executor import BatchExecutor
from mcp_hangar.tasks_wire import EXTENSION_ID

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlLXZhbHVl"
ANSWERS = {"q": {"action": "accept", "content": {"item": "first"}}}
SECRET_ANSWERS = {"q": {"action": "accept", "content": {"item": JWT}}}
MEMBER, TOOL = "S1", "job"


class _Router:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, target_server_id: str, method: str, params: dict[str, Any], timeout: float) -> Any:
        self.calls.append((method, params))
        if method == "tasks/get":
            return {"result": _task("input_required")}
        return {"result": _task()}

    @property
    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]


class _Bus:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def publish(self, event: Any) -> None:
        self.events.append(event)

    def publish_aggregate_events(self, _type: str, _id: str, events: list[Any]) -> None:
        self.events.extend(events)


@contextmanager
def _as(tenant_id: str, principal_id: str) -> Iterator[None]:
    caller = CallerIdentity(
        user_id=principal_id, agent_id=None, session_id=None, principal_type="user", tenant_id=tenant_id
    )
    token = identity_context_var.set(IdentityContext(caller=caller))
    try:
        yield
    finally:
        identity_context_var.reset(token)


def _ctx() -> Any:
    """A modern, extension-declaring caller in the SDK v2 request shape."""
    principal = SimpleNamespace(
        is_anonymous=lambda: False, id=SimpleNamespace(value="alice"), type=PrincipalType.USER, tenant_id="tenant-a"
    )
    return SimpleNamespace(
        request=SimpleNamespace(
            state=SimpleNamespace(auth=SimpleNamespace(principal=principal)), headers={"mcp-name": "T1"}
        ),
        session=SimpleNamespace(
            protocol_version="2026-07-28",
            client_params=SimpleNamespace(capabilities=SimpleNamespace(extensions={EXTENSION_ID: {}})),
        ),
    )


def _task(status: str = "working") -> dict[str, Any]:
    return {
        "taskId": "T1",
        "status": status,
        "createdAt": "2020-01-01T00:00:00Z",
        "lastUpdatedAt": "2020-01-01T00:00:00Z",
        "ttl": 60_000,
    }


def _store(named: str) -> GovernedTaskStore:
    """A task on ``S1``, created by a call of ``job`` that named *named*, as the relay seam records it."""
    store = GovernedTaskStore()
    with _as("tenant-a", "alice"):
        task = store.mint_from_upstream(_task())
        store.relay_and_govern(
            target_server_id=MEMBER,
            task=task,
            expected_owner=TaskOwner("tenant-a", "alice"),
            correlation_id="c1",
            mcp_server_id=named,
            tool_name=TOOL,
        )
    return store


class _Relay:
    """The served ``tasks/update`` handler, over a server that may carry an L7 policy."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, policy: dict[str, Any] | None, *, named: str = MEMBER) -> None:
        self.router = _Router()
        self.bus = _Bus()
        l7 = L7Policy.from_dict(policy) if policy is not None else None
        self.server = McpServer(mcp_server_id=MEMBER, mode="subprocess", command=["echo"], l7_policy=l7)
        self.server.collect_events()  # the policy-set event, recorded at construction
        servers = {MEMBER: self.server}
        app = SimpleNamespace(get_mcp_server=servers.get, event_bus=self.bus)
        monkeypatch.setattr(executor, "get_context", lambda: app)
        monkeypatch.setattr(executor, "current_tool_access_refusal", lambda *_a, **_k: None)
        handlers: dict[str, Any] = {}
        low = SimpleNamespace(add_request_handler=lambda method, _p, handler: handlers.__setitem__(method, handler))
        register_task_relay_handlers(SimpleNamespace(_mcp_server=low), _store(named), TaskConsentGate(), self.router)
        self._update = handlers["tasks/update"]

    async def update(self, answers: dict[str, Any]) -> Any:
        return await self._update(_ctx(), _UpdateTaskParams(task_id="T1", input_responses=answers))

    def events(self, kind: type) -> list[Any]:
        return [event for event in self.bus.events if isinstance(event, kind)]


def _policy(mode: str = "Enforce", **arguments: Any) -> dict[str, Any]:
    return {"arguments": arguments or {"secretPatterns": ["jwt"]}, "defaultAction": "Allow", "mode": mode}


def _as_sent(answers: dict[str, Any]) -> dict[str, Any]:
    """The update's params as the caller sent them, which the relay forwards verbatim."""
    return _UpdateTaskParams(task_id="T1", input_responses=answers).model_dump(by_alias=True)


def _assert_refused(exc: pytest.ExceptionInfo[McpError], error_type: str) -> None:
    assert exc.value.error.code == -32602
    assert exc.value.error.data == {"error_type": error_type}


class TestTheL7ArgumentRulesReadTheAnswers:
    async def test_a_secret_in_the_answers_is_refused_in_enforce_before_the_upstream_is_asked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        relay = _Relay(monkeypatch, _policy())

        with pytest.raises(McpError) as exc:
            await relay.update(SECRET_ANSWERS)

        _assert_refused(exc, "EgressPolicyDeniedError")
        assert exc.value.error.message == "Refused by MCP Hangar (l7): deny"
        # Before the probe, so before the consent gate opens and before any answer is relayed.
        assert relay.router.calls == []
        (enforced,) = relay.events(EgressPolicyEnforced)
        assert enforced.action == "deny"
        assert enforced.tool_name == TOOL
        assert enforced.rule_kind == "arguments"
        assert enforced.reasons == ["inputResponses contain a secret matching 'jwt'"]

    async def test_a_task_a_group_call_created_is_read_against_its_members_policy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The call named the group; the task lives on the member it selected,
        # whose policy is the one that reads the answers. The group has none.
        relay = _Relay(monkeypatch, _policy(), named="grp")

        with pytest.raises(McpError) as exc:
            await relay.update(SECRET_ANSWERS)

        _assert_refused(exc, "EgressPolicyDeniedError")
        assert relay.router.calls == []

    async def test_a_secret_in_the_answers_is_observed_in_audit_and_relayed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        relay = _Relay(monkeypatch, _policy("Audit"))

        await relay.update(SECRET_ANSWERS)

        assert relay.router.methods == ["tasks/get", "tasks/update"]
        (observed,) = relay.events(EgressPolicyViolationObserved)
        assert observed.would_be_action == "deny"
        assert observed.tool_name == TOOL
        assert observed.reasons == ["inputResponses contain a secret matching 'jwt'"]
        assert relay.events(EgressPolicyEnforced) == []

    async def test_answers_over_the_payload_limit_are_refused_in_enforce(self, monkeypatch: pytest.MonkeyPatch) -> None:
        relay = _Relay(monkeypatch, _policy(maxPayloadBytes=16))

        with pytest.raises(McpError) as exc:
            await relay.update(ANSWERS)

        _assert_refused(exc, "EgressPolicyDeniedError")
        assert relay.router.calls == []
        (enforced,) = relay.events(EgressPolicyEnforced)
        assert "exceeds limit of 16" in enforced.reasons[0]

    async def test_answers_within_the_payload_limit_are_relayed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        relay = _Relay(monkeypatch, _policy(maxPayloadBytes=4096))

        await relay.update(ANSWERS)

        assert relay.router.methods == ["tasks/get", "tasks/update"]

    async def test_an_allowed_update_reaches_the_upstream_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        relay = _Relay(monkeypatch, _policy(secretPatterns=["jwt"], maxPayloadBytes=4096))

        await relay.update(ANSWERS)

        assert relay.router.calls[-1] == ("tasks/update", _as_sent(ANSWERS))
        assert relay.events(EgressPolicyEnforced) == relay.events(EgressPolicyViolationObserved) == []

    async def test_the_tool_name_rules_do_not_decide_an_update(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The task's tool is gated for approval; the call that created it was
        # approved. An update is new input for that call, not a new call, so
        # only the argument rules read it; tool access is #1473's question.
        policy = {"tools": {"requireApproval": [TOOL]}, "defaultAction": "Allow", "mode": "Enforce"}
        relay = _Relay(monkeypatch, policy)

        await relay.update(ANSWERS)

        assert relay.router.methods == ["tasks/get", "tasks/update"]

    async def test_a_server_without_a_policy_relays_as_before(self, monkeypatch: pytest.MonkeyPatch) -> None:
        relay = _Relay(monkeypatch, None)

        await relay.update(SECRET_ANSWERS)

        assert relay.router.calls[-1] == ("tasks/update", _as_sent(SECRET_ANSWERS))
        assert relay.bus.events == []


class _Recording:
    """A validator that records every context it judged and answers with *result*."""

    priority_hint = 0
    applies_to = frozenset({"tools/call"})
    fail_open = False

    def __init__(self, result: ValidationResult, *, opts_in: bool) -> None:
        self._result = result
        self.inspects_input_responses = opts_in
        self.seen: list[ValidationContext] = []

    def validate(self, context: ValidationContext) -> ValidationResult:
        self.seen.append(context)
        return self._result


def _configure(monkeypatch: pytest.MonkeyPatch, *validators: Any) -> None:
    pipeline = ValidatorPipeline()
    for validator in validators:
        pipeline.register(validator)
    monkeypatch.setattr(batch, "_executor", BatchExecutor(validator_pipeline=pipeline))


class TestTheValidatorsThatOptInReadTheAnswers:
    async def test_an_opted_in_validator_sees_the_answers_and_can_refuse(self, monkeypatch: pytest.MonkeyPatch) -> None:
        validator = _Recording(ValidationResult.deny("answer refused"), opts_in=True)
        _configure(monkeypatch, validator)
        relay = _Relay(monkeypatch, None)

        with pytest.raises(McpError) as exc:
            await relay.update(ANSWERS)

        _assert_refused(exc, "ValidatorDenied")
        assert exc.value.error.message == "answer refused"
        assert relay.router.calls == []
        (seen,) = validator.seen
        assert seen.method == "tools/call"
        assert seen.part == "inputResponses"
        assert seen.payload == {"name": TOOL, "arguments": {}, "inputResponses": ANSWERS}

    async def test_a_validator_that_does_not_opt_in_is_not_asked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # No arguments pass either: an update carries none, and a validator that
        # judges arguments would judge an empty object the call never sent.
        validator = _Recording(ValidationResult.deny("arguments refused"), opts_in=False)
        _configure(monkeypatch, validator)
        relay = _Relay(monkeypatch, None)

        await relay.update(ANSWERS)

        assert validator.seen == []
        assert relay.router.methods == ["tasks/get", "tasks/update"]

    async def test_the_payload_size_validator_counts_the_answers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _configure(monkeypatch, PayloadSizeValidator(max_bytes=16))
        relay = _Relay(monkeypatch, None)

        with pytest.raises(McpError) as exc:
            await relay.update(ANSWERS)

        _assert_refused(exc, "ValidatorDenied")
        assert relay.router.calls == []

    async def test_a_validator_refusal_comes_before_the_l7_rules(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The order a tools/call retry meets them in: the executor's validators, then the aggregate's policy.
        _configure(monkeypatch, _Recording(ValidationResult.deny("answer refused"), opts_in=True))
        relay = _Relay(monkeypatch, _policy())

        with pytest.raises(McpError) as exc:
            await relay.update(SECRET_ANSWERS)

        _assert_refused(exc, "ValidatorDenied")
        assert relay.events(EgressPolicyEnforced) == []
