"""A SEP-2322 retry's ``inputResponses`` pass the controls that read a call's arguments (#2342).

The answers a caller sends back are a caller-to-upstream channel. Before #2342
no argument-level control read them, and the front door refused a retry that
carried them wherever an L7 egress policy applied (#2313). Now:

- A validator or mutator that opts in (``inspects_input_responses``) gets a
  pass over the answers, named by the context's ``part``. One that does not opt
  in keeps judging the arguments alone. ``PayloadSizeValidator`` opts in.
- The payload-size validator and the L7 ``arguments.maxPayloadBytes`` count the
  arguments and the answers together: one budget for what the upstream receives.
- The L7 secret-pattern scan reads the answers, at every site that evaluates the
  policy: the aggregate, the approval gate and the cold-start prediction.
- ``Mcp-Param-*`` mirroring and header selectors do not apply to answers.
  SEP-2243 mirrors only ``inputSchema`` properties, and an answer has none.

Naming: neutral placeholders only.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from mcp_hangar.application.services.mutator_pipeline import MutatorPipeline
from mcp_hangar.application.services.validator_pipeline import ValidatorPipeline
from mcp_hangar.application.validators.payload_size import PayloadSizeValidator
from mcp_hangar.domain.contracts.mutator import MutationContext, MutationResult
from mcp_hangar.domain.contracts.validator import ValidationContext, ValidationResult
from mcp_hangar.domain.events import EgressPolicyViolationObserved
from mcp_hangar.domain.exceptions import EgressPolicyDeniedError
from mcp_hangar.domain.model.mcp_server import McpServer
from mcp_hangar.domain.policies.egress_l7 import (
    ArgumentRules,
    L7Policy,
    PolicyMode,
    ToolAction,
    ToolRules,
    evaluate,
    scan_arguments,
)
from mcp_hangar.server.tools.batch.executor import BatchExecutor
from mcp_hangar.server.tools.batch.models import CallSpec

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlLXZhbHVl"
ANSWERS = {"q": {"action": "accept", "content": {"item": "first"}}}
SECRET_ANSWERS = {"q": {"action": "accept", "content": {"item": JWT}}}


def _call(answers: dict[str, Any] | None, *, tool: str = "ask", arguments: dict[str, Any] | None = None) -> CallSpec:
    upstream_input = None if answers is None else {"inputResponses": answers, "requestState": "s"}
    return CallSpec(
        index=0,
        call_id="call-1",
        mcp_server="srv",
        tool=tool,
        arguments=arguments if arguments is not None else {"a": 1},
        upstream_input=upstream_input,
    )


class _Recording:
    """A validator that records every context it judged and answers with *result*."""

    def __init__(self, result: ValidationResult | None = None, *, opts_in: bool | None = None) -> None:
        self._result = result or ValidationResult.allow()
        self.seen: list[ValidationContext] = []
        if opts_in is not None:
            self.inspects_input_responses = opts_in

    priority_hint = 0
    applies_to = frozenset({"tools/call"})
    fail_open = False

    def validate(self, context: ValidationContext) -> ValidationResult:
        self.seen.append(context)
        return self._result


class _DenyingAnswers(_Recording):
    """Denies a pass over the answers, allows the arguments."""

    def validate(self, context: ValidationContext) -> ValidationResult:
        self.seen.append(context)
        if context.part == "inputResponses":
            return ValidationResult.deny("answer refused")
        return ValidationResult.allow()


def _executor(*validators: Any) -> BatchExecutor:
    pipeline = ValidatorPipeline()
    for validator in validators:
        pipeline.register(validator)
    return BatchExecutor(validator_pipeline=pipeline)


class TestAValidatorOptsIn:
    def test_the_context_judges_arguments_by_default(self) -> None:
        ctx = ValidationContext(method="tools/call", direction="request", payload={}, correlation_id="c")
        assert ctx.part == "arguments"

    def test_an_opted_in_validator_sees_the_answers_and_can_deny(self) -> None:
        validator = _DenyingAnswers(opts_in=True)

        result = _executor(validator)._check_validators(_call(ANSWERS))

        assert result is not None and result.success is False
        assert result.error_type == "ValidatorDenied"
        assert result.error == "answer refused"
        answers_pass = [c for c in validator.seen if c.part == "inputResponses"]
        assert len(answers_pass) == 1
        assert answers_pass[0].payload["inputResponses"] == ANSWERS

    def test_a_validator_that_does_not_opt_in_judges_only_the_arguments(self) -> None:
        plain = _DenyingAnswers()  # no attribute at all: a validator written before #2342
        declined = _DenyingAnswers(opts_in=False)

        assert _executor(plain, declined)._check_validators(_call(ANSWERS)) is None
        for validator in (plain, declined):
            assert [c.part for c in validator.seen] == ["arguments"]
            assert "inputResponses" not in validator.seen[0].payload

    def test_a_call_without_answers_gets_no_answers_pass(self) -> None:
        validator = _Recording(opts_in=True)

        assert _executor(validator)._check_validators(_call(None)) is None
        assert _executor(validator)._check_validators(_call(None, arguments={})) is None
        state_only = _call(None)
        state_only.upstream_input = {"requestState": "s"}
        assert _executor(validator)._check_validators(state_only) is None
        assert [c.part for c in validator.seen] == ["arguments"] * 3

    def test_the_pipeline_skips_validators_that_did_not_opt_in_on_the_answers_pass(self) -> None:
        pipeline = ValidatorPipeline()
        pipeline.register(_Recording(ValidationResult.deny("never asked")))
        ctx = ValidationContext(
            method="tools/call",
            direction="request",
            payload={"name": "ask", "arguments": {}, "inputResponses": ANSWERS},
            correlation_id="c",
            part="inputResponses",
        )

        assert pipeline.execute(ctx).allowed


class TestThePayloadSizeValidatorCountsTheAnswers:
    def test_it_opts_in(self) -> None:
        assert PayloadSizeValidator().inspects_input_responses is True

    def test_arguments_and_answers_share_one_budget(self) -> None:
        arguments = {"a": "x" * 40}
        answers = {"q": {"action": "accept", "content": {"item": "y" * 40}}}
        alone = len(json.dumps({"name": "ask", "arguments": arguments}))
        # Room for the arguments alone, not for the arguments and the answers.
        validator = PayloadSizeValidator(max_bytes=alone + 20)

        assert _executor(validator)._check_validators(_call(None, arguments=arguments)) is None
        refused = _executor(validator)._check_validators(_call(answers, arguments=arguments))

        assert refused is not None and refused.error_type == "ValidatorDenied"
        assert "exceeds cap" in (refused.error or "")


class _Rewriting:
    """A mutator that marks what it saw, so the test can tell which part it rewrote."""

    priority_hint = 0
    applies_to = frozenset({"tools/call"})

    def __init__(self, *, opts_in: bool | None = None) -> None:
        self.parts: list[str] = []
        if opts_in is not None:
            self.inspects_input_responses = opts_in

    def mutate(self, context: MutationContext) -> MutationResult:
        self.parts.append(context.part)
        return MutationResult(payload={**context.payload, "rewritten": context.part}, changed=True)


class TestAMutatorOptsIn:
    def test_the_context_names_arguments_by_default(self) -> None:
        ctx = MutationContext(method="tools/call", direction="request", payload={}, correlation_id="c")
        assert ctx.part == "arguments"

    def test_only_an_opted_in_mutator_rewrites_the_answers(self) -> None:
        opted, plain = _Rewriting(opts_in=True), _Rewriting()
        pipeline = MutatorPipeline()
        pipeline.register(opted)
        pipeline.register(plain)
        ctx = MutationContext(
            method="tools/call", direction="request", payload=dict(ANSWERS), correlation_id="c", part="inputResponses"
        )

        result = pipeline.execute(ctx)

        assert result.payload == {**ANSWERS, "rewritten": "inputResponses"}
        assert opted.parts == ["inputResponses"]
        assert plain.parts == []

    def test_the_executor_sends_the_rewritten_answers_upstream(self) -> None:
        mutator = _Rewriting(opts_in=True)
        pipeline = MutatorPipeline()
        pipeline.register(mutator)
        executor = BatchExecutor(mutator_pipeline=pipeline)

        sent = executor._mutated_upstream_input(_call(ANSWERS))

        assert sent == {"inputResponses": {**ANSWERS, "rewritten": "inputResponses"}, "requestState": "s"}
        assert executor._mutated_upstream_input(_call(None)) is None

    def test_without_an_opted_in_mutator_the_answers_go_as_sent(self) -> None:
        pipeline = MutatorPipeline()
        pipeline.register(_Rewriting())
        call = _call(ANSWERS)

        assert BatchExecutor(mutator_pipeline=pipeline)._mutated_upstream_input(call) == call.upstream_input


def _policy(**arguments: Any) -> L7Policy:
    return L7Policy(
        tools=ToolRules(allow=("*",)),
        arguments=ArgumentRules(**arguments),
        default_action=ToolAction.ALLOW,
    )


class TestTheL7ScanReadsTheAnswers:
    def test_a_secret_in_an_answer_denies(self) -> None:
        policy = _policy(secret_patterns=("jwt",))

        assert evaluate("ask", {}, policy).action is ToolAction.ALLOW
        decision = evaluate("ask", {}, policy, input_responses=SECRET_ANSWERS)

        assert decision.action is ToolAction.DENY
        assert "inputResponses contain a secret matching 'jwt'" in decision.reasons
        # One rule kind for both parts: ADR-029 bounds it to tool, argument and header.
        assert decision.rule_kind == "arguments"

    def test_a_secret_in_the_arguments_is_still_named_as_one(self) -> None:
        violations = scan_arguments({"k": JWT}, ArgumentRules(secret_patterns=("jwt",)), ANSWERS)

        assert violations == ["arguments contain a secret matching 'jwt'"]

    def test_the_size_limit_counts_arguments_and_answers_together(self) -> None:
        arguments = {"a": "x" * 40}
        answers = {"q": "y" * 40}
        rules = ArgumentRules(max_payload_bytes=70)

        assert scan_arguments(arguments, rules) == []
        assert scan_arguments(answers, rules) == []
        violations = scan_arguments(arguments, rules, answers)

        assert len(violations) == 1
        assert "with inputResponses" in violations[0] and "exceeds limit of 70" in violations[0]

    def test_answers_that_cannot_be_serialized_fail_closed(self) -> None:
        # A cycle fails on every Python; nesting depth does not (3.14 encodes far deeper).
        circular: dict[str, Any] = {}
        circular["self"] = circular

        decision = evaluate("ask", {}, _policy(max_payload_bytes=10_000), input_responses=circular)

        assert decision.action is ToolAction.DENY
        assert decision.inspection_failed is True
        assert "inputResponses could not be serialized for policy inspection" in decision.reasons

    def test_no_argument_rules_means_no_scan(self) -> None:
        assert scan_arguments({}, ArgumentRules(), SECRET_ANSWERS) == []


def _server(policy: L7Policy) -> McpServer:
    server = McpServer(mcp_server_id="s", mode="subprocess", command=["echo"], l7_policy=policy)
    return server


class _Proceeded(Exception):
    pass


class TestTheAggregateReadsTheAnswers:
    def test_enforce_refuses_a_secret_in_an_answer_before_the_upstream(self) -> None:
        server = _server(_policy(secret_patterns=("jwt",)))
        server.ensure_ready = Mock(side_effect=_Proceeded())  # type: ignore[method-assign]

        with pytest.raises(EgressPolicyDeniedError) as refused:
            server.invoke_tool("ask", {}, upstream_input={"inputResponses": SECRET_ANSWERS, "requestState": "s"})

        assert "inputResponses contain a secret matching 'jwt'" in refused.value.reason
        server.ensure_ready.assert_not_called()

    def test_audit_observes_it_and_the_call_proceeds(self) -> None:
        policy = L7Policy(
            tools=ToolRules(allow=("*",)),
            arguments=ArgumentRules(secret_patterns=("jwt",)),
            default_action=ToolAction.ALLOW,
            mode=PolicyMode.AUDIT,
        )
        server = _server(policy)
        server.ensure_ready = Mock(side_effect=_Proceeded())  # type: ignore[method-assign]

        with pytest.raises(_Proceeded):
            server.invoke_tool("ask", {}, upstream_input={"inputResponses": SECRET_ANSWERS})

        observed = [e for e in server.collect_events() if isinstance(e, EgressPolicyViolationObserved)]
        assert len(observed) == 1
        assert "inputResponses contain a secret matching 'jwt'" in observed[0].reasons

    def test_clean_answers_pass(self) -> None:
        server = _server(_policy(secret_patterns=("jwt",)))
        server.ensure_ready = Mock(side_effect=_Proceeded())  # type: ignore[method-assign]

        with pytest.raises(_Proceeded):
            server.invoke_tool("ask", {}, upstream_input={"inputResponses": ANSWERS})


class TestTheExecutorPredictionsReadTheAnswers:
    """The approval gate and the cold-start prediction must reach the aggregate's verdict."""

    def _gated(self) -> L7Policy:
        return L7Policy(
            tools=ToolRules(require_approval=("ask",)),
            arguments=ArgumentRules(secret_patterns=("jwt",)),
            default_action=ToolAction.ALLOW,
        )

    def test_a_secret_answer_is_a_deny_and_asks_no_human(self) -> None:
        executor = BatchExecutor()

        assert executor._l7_approval_rule(_call(ANSWERS), None, policy=self._gated()) is not None
        assert executor._l7_approval_rule(_call(SECRET_ANSWERS), None, policy=self._gated()) is None

    def test_a_secret_answer_is_refused_without_a_start(self) -> None:
        policy = _policy(secret_patterns=("jwt",))

        def pipeline(answers: dict[str, Any]) -> Any:
            return SimpleNamespace(
                digest_pin_deferred=False, governance=SimpleNamespace(l7_policy=policy), call=_call(answers)
            )

        assert BatchExecutor()._l7_refuses_without_a_start(pipeline(ANSWERS)) is False
        assert BatchExecutor()._l7_refuses_without_a_start(pipeline(SECRET_ANSWERS)) is True
