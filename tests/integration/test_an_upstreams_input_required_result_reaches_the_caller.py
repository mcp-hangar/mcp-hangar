"""An upstream's ``InputRequiredResult`` reaches a 2026-07-28 front-door caller, and its retry goes back (#2313).

Over the real streamable-HTTP transport (``_front_door_harness``), so the SDK's
``RequestStateBoundary`` that ``serve --http`` installs is in the path: a test
that drove the handler with a stand-in context would skip it, and with it every
check below that a forged or replayed ``requestState`` is refused.

The upstream speaks 2026-07-28 statelessly and answers ``ask`` the SEP-2322
way: without ``requestState`` it asks for input, and with its own state and an
answer it completes. Before #2313 the front door turned the first answer into
an ``isError`` tool result ("cannot return as a tool result") and dropped the
caller's ``inputResponses`` and ``requestState`` on a retry.

What the caller holds is the upstream's state sealed by the gateway, bound to
the tool, its arguments and the caller. The upstream gets its own state back,
byte for byte, and only from the caller it issued it to.

Naming: neutral placeholders only (ask, other, tenant:a, tenant:b).
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, ClassVar
from unittest.mock import Mock

from mcp_types.methods import serialize_server_result

from tests.integration._front_door_harness import (
    LEGACY,
    MODERN,
    SERVER,
    TENANT_A,
    TENANT_B,
    Upstream,
    front_door,
    jsonrpc,
)

TOOL = "ask"
OTHER = "other"
PROMPT = "brief"
#: SEP-2243 routing: a modern prompts/get names its prompt in a header too.
NAMED = {"Mcp-Name": PROMPT}
STATE = "upstream-state:round-1"
QUESTION = {
    "method": "elicitation/create",
    "params": {
        "message": "Which item?",
        "requestedSchema": {"type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"]},
    },
}
ANSWER = {"action": "accept", "content": {"item": "first"}}
REFUSED = "Invalid or expired requestState"


class _AskingUpstream(Upstream):
    """A stateless upstream whose tools ask for input once, then complete with what they were told."""

    received: ClassVar[list[dict[str, Any]]] = []
    #: The JSON-RPC id of each call in ``received``, in the same order.
    ids: ClassVar[list[Any]] = []

    def do_POST(self) -> None:  # noqa: N802 -- http.server's handler name
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        request = json.loads(raw)
        method = request.get("method")
        if method == "server/discover":
            self._answer(request, {"supportedVersions": [MODERN], "capabilities": {"tools": {}, "prompts": {}}})
            return
        if method == "prompts/list":
            self._answer(request, {"prompts": [{"name": PROMPT, "description": "asks first"}]})
            return
        if method not in ("tools/call", "prompts/get"):
            self.rfile = io.BytesIO(raw)  # the base reads the same body and answers the rest
            super().do_POST()
            return
        params = request.get("params") or {}
        self.received.append(params)
        self.ids.append(request.get("id"))
        self.called.append(params.get("name"))
        if params.get("requestState") is None:
            self._answer(
                request, {"resultType": "input_required", "inputRequests": {"q": QUESTION}, "requestState": STATE}
            )
            return
        text = json.dumps({"state": params["requestState"], "answers": params.get("inputResponses")}, sort_keys=True)
        if method == "prompts/get":
            self._answer(request, {"messages": [{"role": "user", "content": {"type": "text", "text": text}}]})
            return
        self._answer(request, {"content": [{"type": "text", "text": text}]})

    def _answer(self, request: dict[str, Any], result: dict[str, Any]) -> None:
        self._send(200, json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode())


def _door() -> Any:
    return front_door((TOOL, OTHER), upstream_class=type("_Asking", (_AskingUpstream,), {"received": [], "ids": []}))


def _retry(door: Any, tenant: str, state: Any, *, tool: str = TOOL, arguments: dict[str, Any] | None = None) -> Any:
    params = {"name": tool, "arguments": arguments or {}, "inputResponses": {"q": ANSWER}, "requestState": state}
    return door.post(tenant, "tools/call", params)


def _input_required(door: Any, tenant: str = TENANT_A, **kwargs: Any) -> dict[str, Any]:
    payload = jsonrpc(door.call(tenant, TOOL, **kwargs))
    assert "result" in payload, payload
    return dict(payload["result"])


def test_a_modern_caller_gets_the_input_required_result_with_the_upstreams_requests() -> None:
    with _door() as door:
        result = _input_required(door)

        assert result["resultType"] == "input_required"
        # As the SDK serves any InputRequiredResult on 2026-07-28 (it states the elicitation's `mode`).
        served = serialize_server_result(
            "tools/call", MODERN, {"resultType": "input_required", "inputRequests": {"q": QUESTION}}
        )
        assert result["inputRequests"] == served["inputRequests"]
        assert "isError" not in result
        # Sealed by the gateway: the caller never holds the upstream's own bytes.
        assert isinstance(result["requestState"], str)
        assert STATE not in result["requestState"]


def test_the_retry_reaches_the_upstream_with_its_state_and_the_callers_answers_untouched() -> None:
    with _door() as door:
        sealed = _input_required(door)["requestState"]
        payload = jsonrpc(_retry(door, TENANT_A, sealed))

        assert "error" not in payload, payload
        assert not payload["result"].get("isError"), payload
        retried = door.upstream.received[-1]
        assert retried["requestState"] == STATE
        assert retried["inputResponses"] == {"q": ANSWER}
        assert json.loads(payload["result"]["content"][0]["text"]) == {"answers": {"q": ANSWER}, "state": STATE}


def test_each_round_reaches_the_upstream_with_a_fresh_jsonrpc_id() -> None:
    # SEP-2322: the retry is a new request, so the gateway must not reuse the
    # id of the round that asked (conformance sep-2322-client-jsonrpc-id-different).
    with _door() as door:
        _retry(door, TENANT_A, _input_required(door)["requestState"])

        assert len(door.upstream.ids) == 2
        assert door.upstream.ids[0] != door.upstream.ids[1]


def test_a_call_between_the_rounds_carries_neither_answers_nor_state() -> None:
    # sep-2322-client-parallel-isolation: what one call's round holds never
    # rides along on another call to the same upstream.
    with _door() as door:
        sealed = _input_required(door)["requestState"]
        jsonrpc(door.call(TENANT_A, OTHER))
        _retry(door, TENANT_A, sealed)

        between = door.upstream.received[1]
        assert between["name"] == OTHER
        assert "requestState" not in between
        assert "inputResponses" not in between
        assert door.upstream.received[2]["requestState"] == STATE


def test_a_result_without_a_result_type_is_the_final_answer() -> None:
    # The upstream's last answer names no resultType, which means complete
    # (sep-2322-default-result-type-complete): the gateway sends no further round.
    with _door() as door:
        payload = jsonrpc(_retry(door, TENANT_A, _input_required(door)["requestState"]))

        assert payload["result"].get("resultType", "complete") == "complete"
        assert "inputRequests" not in payload["result"]
        assert len(door.upstream.received) == 2


def test_the_callers_input_capabilities_reach_the_upstream() -> None:
    declared = {"elicitation": {}, "sampling": {}, "roots": {}}
    with _door() as door:
        _input_required(door, capabilities={**declared, "experimental": {"x": {}}})

        forwarded = door.upstream.received[-1]["_meta"]["io.modelcontextprotocol/clientCapabilities"]
        assert forwarded == declared


def test_a_tampered_state_is_refused_and_never_reaches_the_upstream() -> None:
    with _door() as door:
        sealed = _input_required(door)["requestState"]
        before = len(door.upstream.received)
        payload = jsonrpc(_retry(door, TENANT_A, sealed[:-2] + ("AA" if not sealed.endswith("AA") else "BB")))

        assert payload["error"]["code"] == -32602
        assert payload["error"]["message"] == REFUSED
        assert len(door.upstream.received) == before


def test_the_upstreams_raw_state_is_refused() -> None:
    """A caller cannot hand the upstream a state of its own making, the upstream's real one included."""
    with _door() as door:
        _input_required(door)
        before = len(door.upstream.received)
        payload = jsonrpc(_retry(door, TENANT_A, STATE))

        assert payload["error"]["message"] == REFUSED
        assert len(door.upstream.received) == before


def test_another_tenant_cannot_replay_a_callers_state() -> None:
    with _door() as door:
        sealed = _input_required(door, TENANT_A)["requestState"]
        before = len(door.upstream.received)
        payload = jsonrpc(_retry(door, TENANT_B, sealed))

        assert payload["error"]["code"] == -32602
        assert payload["error"]["message"] == REFUSED
        assert len(door.upstream.received) == before


def test_a_state_issued_for_one_tool_does_not_reach_another() -> None:
    with _door() as door:
        sealed = _input_required(door)["requestState"]
        before = len(door.upstream.received)

        assert jsonrpc(_retry(door, TENANT_A, sealed, tool=OTHER))["error"]["message"] == REFUSED
        assert jsonrpc(_retry(door, TENANT_A, sealed, arguments={"x": "changed"}))["error"]["message"] == REFUSED
        assert len(door.upstream.received) == before


def test_a_retry_is_governed_like_any_call() -> None:
    """A deny that lands between the rounds refuses the retry; the state is no pass."""
    from mcp_hangar.domain.services.tool_access_resolver import get_tool_access_resolver
    from mcp_hangar.domain.value_objects import ToolAccessPolicy

    with _door() as door:
        sealed = _input_required(door)["requestState"]
        before = len(door.upstream.received)
        get_tool_access_resolver().set_standalone_member_policy(SERVER, TENANT_A, ToolAccessPolicy(deny_list=(TOOL,)))
        payload = jsonrpc(_retry(door, TENANT_A, sealed))

        assert "error" in payload or payload["result"].get("isError"), payload
        assert len(door.upstream.received) == before


def test_answers_without_a_state_go_to_the_upstream_as_sent() -> None:
    with _door() as door:
        params = {"name": TOOL, "arguments": {}, "inputResponses": {"q": ANSWER}}
        jsonrpc(door.post(TENANT_A, "tools/call", params))

        assert door.upstream.received[-1]["inputResponses"] == {"q": ANSWER}
        assert "requestState" not in door.upstream.received[-1]


def test_a_legacy_caller_gets_a_tool_error_that_says_why() -> None:
    """2025-11-25 has no InputRequiredResult: an honest refusal, the decision recorded on #2313."""
    from mcp_hangar.fastmcp_server.input_required_relay import UNSUPPORTED_TEXT

    with _door() as door:
        payload = jsonrpc(door.call(TENANT_A, TOOL, era=LEGACY, capabilities={"elicitation": {}}))

        assert payload["result"]["isError"] is True, payload
        assert payload["result"]["content"][0]["text"] == UNSUPPORTED_TEXT
        assert "resultType" not in payload["result"] or payload["result"]["resultType"] == "complete"
        forwarded = door.upstream.received[-1]["_meta"].get("io.modelcontextprotocol/clientCapabilities")
        assert not forwarded, forwarded


def test_hangar_call_reports_the_call_as_not_completed_and_carries_no_state() -> None:
    """``hangar_call`` has no second round (#2426): not a success, and no state the caller cannot use (#2429)."""
    upstream = type("_Asking", (_AskingUpstream,), {"received": [], "ids": []})
    calls = [{"mcp_server": SERVER, "tool": TOOL, "arguments": {}}]
    with front_door((TOOL,), topology="egress", upstream_class=upstream) as door:
        response = door.call(TENANT_A, "hangar_call", {"calls": calls})
        payload = jsonrpc(response)

        assert door.upstream.received, payload
        assert STATE not in response.text
        batch = json.loads(payload["result"]["content"][0]["text"])
        assert (batch["success"], batch["succeeded"], batch["failed"]) == (False, 0, 1)
        assert batch["results"][0]["error_type"] == "InputRequiredNotSupported"
        assert batch["results"][0]["result"] is None


def test_a_legacy_prompt_caller_gets_an_error_that_says_why() -> None:
    from mcp_hangar.fastmcp_server.input_required_relay import UNSUPPORTED_TEXT

    with _door() as door:
        payload = jsonrpc(door.post(TENANT_A, "prompts/get", {"name": PROMPT}, era=LEGACY))

        assert payload["error"]["message"] == UNSUPPORTED_TEXT, payload


#: A JWT-shaped value, which the L7 ``jwt`` secret-pattern group matches.
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlLXZhbHVl"
SECRET_ANSWER = {"action": "accept", "content": {"item": JWT}}


def _retry_with(door: Any, state: Any, answer: dict[str, Any]) -> Any:
    params = {"name": TOOL, "arguments": {}, "inputResponses": {"q": answer}, "requestState": state}
    return jsonrpc(door.post(TENANT_A, "tools/call", params))


def test_an_egress_policy_reads_the_answers_and_passes_the_ones_it_allows() -> None:
    """#2342 lifts the #2313 refusal: the L7 scan reads inputResponses, in Enforce and in Audit."""
    from mcp_hangar.domain.policies.egress_l7 import ArgumentRules, L7Policy, PolicyMode, ToolAction
    from mcp_hangar.server.context import get_context

    for mode in (PolicyMode.ENFORCE, PolicyMode.AUDIT):
        with _door() as door:
            policy = L7Policy(
                arguments=ArgumentRules(secret_patterns=("jwt",)), default_action=ToolAction.ALLOW, mode=mode
            )
            get_context().get_mcp_server(SERVER).set_l7_policy(policy)

            allowed = _retry_with(door, _input_required(door)["requestState"], ANSWER)
            assert allowed["result"].get("isError") is not True, allowed
            assert door.upstream.received[-1]["inputResponses"] == {"q": ANSWER}

            before = len(door.upstream.received)
            secret = _retry_with(door, _input_required(door)["requestState"], SECRET_ANSWER)
            if mode is PolicyMode.ENFORCE:
                assert secret["result"]["isError"] is True, secret
                assert secret["result"]["content"][0]["text"].startswith("Refused by MCP Hangar (l7): deny")
                # Only the first round reached the upstream; the retry did not.
                assert len(door.upstream.received) == before + 1
                assert JWT not in json.dumps(door.upstream.received[-1])
            else:
                assert secret["result"].get("isError") is not True, secret
                assert door.upstream.received[-1]["inputResponses"] == {"q": SECRET_ANSWER}


def test_the_l7_size_limit_counts_the_answers() -> None:
    from mcp_hangar.domain.policies.egress_l7 import ArgumentRules, L7Policy, ToolAction
    from mcp_hangar.server.context import get_context

    with _door() as door:
        # Room for the empty arguments, not for the arguments and the answer.
        policy = L7Policy(arguments=ArgumentRules(max_payload_bytes=16), default_action=ToolAction.ALLOW)
        get_context().get_mcp_server(SERVER).set_l7_policy(policy)
        before = len(door.upstream.received)

        state = _input_required(door)["requestState"]
        payload = _retry_with(door, state, ANSWER)

        assert payload["result"]["isError"] is True, payload
        assert payload["result"]["content"][0]["text"].startswith("Refused by MCP Hangar (l7): deny")
        assert len(door.upstream.received) == before + 1


def test_the_payload_size_validator_counts_the_answers() -> None:
    from mcp_hangar.domain.config_model import PayloadSizeBlock
    from mcp_hangar.server.tools.batch import configure_interceptors

    with _door() as door:
        configure_interceptors([PayloadSizeBlock(type="payload_size", max_bytes=64)])
        try:
            first = _input_required(door)  # name and empty arguments fit
            before = len(door.upstream.received)
            payload = _retry_with(door, first["requestState"], {"action": "accept", "content": {"item": "x" * 64}})
        finally:
            configure_interceptors()

        assert payload["result"]["isError"] is True, payload
        assert "exceeds cap 64" in payload["result"]["content"][0]["text"]
        assert len(door.upstream.received) == before


def test_a_prompt_that_asks_for_input_is_relayed_and_its_retry_reaches_the_upstream() -> None:
    """SEP-2322 is not only for tools: ``prompts/get`` answers an InputRequiredResult too."""
    with _door() as door:
        first = jsonrpc(door.post(TENANT_A, "prompts/get", {"name": PROMPT}, extra_headers=NAMED))
        assert first["result"]["resultType"] == "input_required", first
        sealed = first["result"]["requestState"]
        assert STATE not in sealed

        retry = {"name": PROMPT, "inputResponses": {"q": ANSWER}, "requestState": sealed}
        done = jsonrpc(door.post(TENANT_A, "prompts/get", retry, extra_headers=NAMED))

        assert "error" not in done, done
        assert door.upstream.received[-1]["requestState"] == STATE
        assert door.upstream.received[-1]["inputResponses"] == {"q": ANSWER}
        text = json.loads(done["result"]["messages"][0]["content"]["text"])
        assert text == {"answers": {"q": ANSWER}, "state": STATE}
        assert jsonrpc(door.post(TENANT_B, "prompts/get", retry, extra_headers=NAMED))["error"]["message"] == REFUSED


MALFORMED_INPUT_RESPONSES: tuple[Any, ...] = (
    None,
    123,
    "not-an-object",
    [],
    {"q": 12345},
    {"q": None},
    {"q": {}},
)


def test_null_and_malformed_input_responses_are_refused_on_tools_call_every_time() -> None:
    """#2356: null and malformed inputResponses get -32602 on tools/call, fresh or after round trips."""
    with _door() as door:
        # Fresh gateway: null inputResponses is refused -32602 without reaching the upstream.
        fresh = jsonrpc(door.post(TENANT_A, "tools/call", {"name": TOOL, "arguments": {}, "inputResponses": None}))
        assert fresh["error"]["code"] == -32602, fresh
        assert len(door.upstream.received) == 0

        # Complete an input-required round trip, then try null and every malformed shape.
        sealed = _input_required(door)["requestState"]
        assert "error" not in jsonrpc(_retry(door, TENANT_A, sealed))
        before = len(door.upstream.received)

        for bad in MALFORMED_INPUT_RESPONSES:
            for extra in ({}, {"requestState": sealed}):
                params = {"name": TOOL, "arguments": {}, "inputResponses": bad, **extra}
                payload = jsonrpc(door.post(TENANT_A, "tools/call", params))
                assert payload["error"]["code"] == -32602, (bad, extra, payload)

        # Repeat null past the InvokeToolCommand burst limit (20) to prove it never reaches
        # the executor or rate limiter and is deterministic across repeated calls.
        for _ in range(30):
            payload = jsonrpc(
                door.post(TENANT_A, "tools/call", {"name": TOOL, "arguments": {}, "inputResponses": None})
            )
            assert payload["error"]["code"] == -32602, payload

        assert len(door.upstream.received) == before


def test_null_and_malformed_input_responses_are_refused_on_prompts_get_every_time() -> None:
    """#2356: null and malformed inputResponses get -32602 on prompts/get, fresh or after round trips."""
    with _door() as door:
        # Fresh gateway: null inputResponses is refused -32602 without reaching the upstream.
        fresh = jsonrpc(
            door.post(TENANT_A, "prompts/get", {"name": PROMPT, "inputResponses": None}, extra_headers=NAMED)
        )
        assert fresh["error"]["code"] == -32602, fresh
        assert len(door.upstream.received) == 0

        # Complete an input-required round trip, then try null and every malformed shape.
        first = jsonrpc(door.post(TENANT_A, "prompts/get", {"name": PROMPT}, extra_headers=NAMED))
        sealed = first["result"]["requestState"]
        retry = {"name": PROMPT, "inputResponses": {"q": ANSWER}, "requestState": sealed}
        assert "error" not in jsonrpc(door.post(TENANT_A, "prompts/get", retry, extra_headers=NAMED))
        before = len(door.upstream.received)

        for bad in MALFORMED_INPUT_RESPONSES:
            for extra in ({}, {"requestState": sealed}):
                params = {"name": PROMPT, "inputResponses": bad, **extra}
                payload = jsonrpc(door.post(TENANT_A, "prompts/get", params, extra_headers=NAMED))
                assert payload["error"]["code"] == -32602, (bad, extra, payload)

        for _ in range(30):
            payload = jsonrpc(
                door.post(TENANT_A, "prompts/get", {"name": PROMPT, "inputResponses": None}, extra_headers=NAMED)
            )
            assert payload["error"]["code"] == -32602, payload

        assert len(door.upstream.received) == before


@contextmanager
def _recorded() -> Iterator[tuple[Any, Callable[[], dict[str, float]]]]:
    """An audit exporter and the ``mcp_hangar_tool_calls`` counts by status, both fed inside the block (#2431)."""
    from mcp_hangar.application.event_handlers.audit_event_handler import OTLPAuditEventHandler
    from mcp_hangar.domain.contracts.event_bus import HandlerKind
    from mcp_hangar.domain.events import ToolInvocationCompleted, ToolInvocationFailed
    from mcp_hangar.infrastructure.observability.metrics_event_handler import MetricsEventHandler
    from mcp_hangar.metrics import TOOL_CALLS_TOTAL
    from mcp_hangar.server.context import get_context

    def counts() -> dict[str, float]:
        return {s.labels["status"]: s.value for s in TOOL_CALLS_TOTAL.collect() if s.labels["mcp_server"] == SERVER}

    exporter, bus = Mock(), get_context().event_bus
    handlers = (MetricsEventHandler().handle, OTLPAuditEventHandler(exporter).handle)
    pairs = [(kind, handler) for kind in (ToolInvocationCompleted, ToolInvocationFailed) for handler in handlers]
    before = counts()
    for kind, handler in pairs:
        bus.subscribe(kind, handler, kind=HandlerKind.EFFECT)
    try:
        yield exporter, lambda: {k: v - before.get(k, 0) for k, v in counts().items() if v != before.get(k, 0)}
    finally:  # the bus is the process's own
        for kind, handler in pairs:
            bus.unsubscribe(kind, handler)


def _audited(exporter: Any) -> list[str]:
    return [call.kwargs["status"] for call in exporter.export_tool_invocation.call_args_list]


def test_a_relayed_round_is_recorded_as_input_required_and_its_retry_as_a_success() -> None:
    with _door() as door, _recorded() as (exporter, counted):
        sealed = _input_required(door)["requestState"]
        assert counted() == {"input_required": 1}
        assert _audited(exporter) == ["input_required"]

        assert not jsonrpc(_retry(door, TENANT_A, sealed))["result"].get("isError")
        assert counted() == {"input_required": 1, "success": 1}
        assert _audited(exporter) == ["input_required", "success"]


def test_a_round_refused_to_a_legacy_caller_is_recorded_as_input_required() -> None:
    with _door() as door, _recorded() as (exporter, counted):
        assert jsonrpc(door.call(TENANT_A, TOOL, era=LEGACY))["result"]["isError"] is True
        assert counted() == {"input_required": 1}
        assert _audited(exporter) == ["input_required"]


def test_a_hangar_call_answered_input_required_is_recorded_as_such() -> None:
    upstream = type("_Asking", (_AskingUpstream,), {"received": [], "ids": []})
    calls = [{"mcp_server": SERVER, "tool": TOOL, "arguments": {}}]
    with front_door((TOOL,), topology="egress", upstream_class=upstream) as door, _recorded() as (exporter, counted):
        jsonrpc(door.call(TENANT_A, "hangar_call", {"calls": calls}))
        assert counted() == {"input_required": 1}
        assert _audited(exporter) == ["input_required"]
