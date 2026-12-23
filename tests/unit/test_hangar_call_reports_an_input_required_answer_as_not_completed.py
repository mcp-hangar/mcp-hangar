"""A ``hangar_call`` call whose upstream asks for input did not complete, and says so (#2429).

``hangar_call`` has no second round (#2426), so an upstream's SEP-2322
``InputRequiredResult`` is nothing its caller can act on. It used to come back
as ``"success": true`` with the upstream's own ``requestState`` in ``result``.
The front door's flat call hands such an answer on (#2313), so it asks the
executor for it, and still gets it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock, patch

import pytest
from structlog.testing import capture_logs

from mcp_hangar.domain.events import BatchCallCompleted
from mcp_hangar.domain.exceptions import ToolInvocationError
from mcp_hangar.domain.services.tool_access_resolver import reset_tool_access_resolver
from mcp_hangar.metrics import BATCH_CALLS_TOTAL
from mcp_hangar.server.tools.batch import BatchExecutor, BatchResult, CallSpec
from mcp_hangar.server.tools.batch import executor as executor_module
from mcp_hangar.server.tools.batch.executor import format_result_dict
from mcp_hangar.server.tools.batch.member_health import MemberOutcome

STATE = "upstream-state:round-1"
ASKS = {
    "resultType": "input_required",
    "inputRequests": {"q": {"method": "elicitation/create", "params": {"message": "Which item?"}}},
    "requestState": STATE,
}


@pytest.fixture(autouse=True)
def _fresh_resolver() -> Iterator[None]:
    reset_tool_access_resolver()
    yield
    reset_tool_access_resolver()


@pytest.fixture
def ctx() -> Iterator[Any]:
    context = Mock()
    context.get_mcp_server.return_value = Mock(
        state=Mock(value="ready"), has_tools=False, health=Mock(should_degrade=Mock(return_value=False))
    )
    context.mcp_server_exists.return_value = True
    context.governed_task_store = None
    context.command_bus.send.return_value = ASKS
    with (
        patch.object(executor_module, "get_context", return_value=context),
        patch.object(executor_module, "GROUPS") as groups,
    ):
        groups.get.return_value = None
        yield context


def _execute(**spec: Any) -> BatchResult:
    call = CallSpec(index=0, call_id="c", mcp_server="store", tool="ask", arguments={}, **spec)
    return BatchExecutor().execute(batch_id="b", calls=[call], max_concurrency=1, global_timeout=30.0, fail_fast=False)


def _batches() -> dict[str, float]:
    return {sample.labels["result"]: sample.value for sample in BATCH_CALLS_TOTAL.collect()}


@pytest.mark.parametrize("attempts", [None, 3])
def test_the_call_is_not_a_success_and_carries_no_state(ctx: Any, attempts: int | None) -> None:
    batch = _execute(max_retries=attempts)
    answer = format_result_dict(batch.results[0])

    assert answer["success"] is False
    assert answer["result"] is None
    assert STATE not in json.dumps(answer)
    assert answer["error_type"] == "InputRequiredNotSupported"
    assert "needs input" in answer["error"]
    assert "tools/call" in answer["error"]
    assert (batch.success, batch.succeeded, batch.failed) == (False, 0, 1)
    # The upstream answered: asking it again would only ask the same question.
    ctx.command_bus.send.assert_called_once()


def test_it_is_counted_and_logged_as_not_completed(ctx: Any) -> None:
    before = _batches()
    with capture_logs() as logs:
        _execute()

    after = _batches()
    assert after.get("failure", 0) == before.get("failure", 0) + 1
    assert after.get("success", 0) == before.get("success", 0)
    events = [c.args[0] for c in ctx.event_bus.publish.call_args_list if isinstance(c.args[0], BatchCallCompleted)]
    assert [(e.success, e.error_type) for e in events] == [(False, "InputRequiredNotSupported")]
    names = [line["event"] for line in logs]
    assert "batch_call_completed" not in names
    failed = next(line for line in logs if line["event"] == "batch_call_failed")
    assert failed["error_type"] == "InputRequiredNotSupported"
    assert STATE not in repr(logs)


def test_the_member_that_asked_is_healthy(ctx: Any) -> None:
    """It answered: a question is no evidence against the member (#1409)."""
    assert _execute().results[0].member_outcome is MemberOutcome.HEALTHY


def test_a_tool_error_that_also_asks_for_input_carries_no_state(ctx: Any) -> None:
    """An ``isError`` answer reaches the caller as sent (#1900), all but the state."""
    sent = {**ASKS, "isError": True, "content": [{"type": "text", "text": "no"}], "_meta": {"hint": "x"}}
    ctx.command_bus.send.side_effect = ToolInvocationError(
        "store", "tool_error: no", {"is_error": True, "result": sent}
    )
    result = _execute().results[0]

    assert format_result_dict(result)["upstream_result"] == {k: v for k, v in sent.items() if k != "requestState"}


def test_a_caller_that_relays_the_answer_still_gets_it(ctx: Any) -> None:
    result = _execute(relays_input_required=True).results[0]

    assert result.success is True
    assert result.result == ASKS


def test_an_ordinary_answer_is_untouched(ctx: Any) -> None:
    ctx.command_bus.send.return_value = {"content": [], "resultType": "complete"}
    answer = format_result_dict(_execute().results[0])

    assert answer["success"] is True
    assert answer["result"] == {"content": [], "resultType": "complete"}
