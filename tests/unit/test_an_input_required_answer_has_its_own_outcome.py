"""A call answered ``input_required`` is recorded as neither a success nor an error (#2431).

The upstream answered with a SEP-2322 ``InputRequiredResult``: a question, not
the tool's result. ``ToolInvocationCompleted.outcome`` says which it was, and
the metric and the audit export take their status from it. The server answered,
so its health counts the call as an answer.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest

from mcp_hangar import metrics as m
from mcp_hangar.application.event_handlers.audit_event_handler import OTLPAuditEventHandler
from mcp_hangar.domain.events import ToolInvocationCompleted, ToolInvocationFailed
from mcp_hangar.domain.exceptions import ToolInvocationError
from mcp_hangar.domain.model import McpServer
from mcp_hangar.domain.value_objects import McpServerState
from mcp_hangar.infrastructure.observability.metrics_event_handler import MetricsEventHandler
from mcp_hangar.infrastructure.persistence.event_serializer import EventSerializer
from mcp_hangar.server.tools.health import _aggregate_tool_calls

ASKS = {"resultType": "input_required", "inputRequests": {}, "requestState": "s"}


def _server(result: Any) -> McpServer:
    server = McpServer(mcp_server_id=f"store-{uuid4().hex[:8]}", mode="subprocess", command=["unused"])
    server.ensure_ready = Mock()  # type: ignore[method-assign]
    server._client = MagicMock(call=Mock(return_value={"result": result}))
    server._state = McpServerState.READY
    server._tools.update_from_list([{"name": "ask"}])
    return server


def _invocation_event(server: McpServer) -> Any:
    kinds = (ToolInvocationCompleted, ToolInvocationFailed)
    [event] = [e for e in server.collect_events() if isinstance(e, kinds)]
    return event


@pytest.mark.parametrize(
    ("result", "outcome"),
    [
        (ASKS, "input_required"),
        ({"content": [], "resultType": "complete"}, "success"),
        ({"content": []}, "success"),
        ({"content": [], "resultType": ["input_required"]}, "success"),
    ],
)
def test_the_event_names_the_outcome(result: Any, outcome: str) -> None:
    server = _server(result)
    assert server.invoke_tool("ask", {}) == result
    assert _invocation_event(server).outcome == outcome


def test_an_error_that_also_asks_for_input_is_still_a_failure() -> None:
    server = _server({**ASKS, "isError": True, "content": []})
    with pytest.raises(ToolInvocationError):
        server.invoke_tool("ask", {})
    assert isinstance(_invocation_event(server), ToolInvocationFailed)


def test_the_server_that_asked_is_healthy() -> None:
    server = _server(ASKS)
    server.health.record_failure()
    server.invoke_tool("ask", {})
    assert server.health.consecutive_failures == 0
    assert server.health.total_failures == 1


def test_the_metric_and_the_audit_say_input_required() -> None:
    server = f"store-{uuid4().hex[:8]}"
    metrics, exporter = MetricsEventHandler(), Mock()
    for outcome in ("success", "input_required"):
        event = ToolInvocationCompleted(mcp_server_id=server, tool_name="ask", duration_ms=5.0, outcome=outcome)
        metrics.handle(event)
        OTLPAuditEventHandler(exporter).handle(event)

    counted = {s.labels["status"]: s.value for s in m.TOOL_CALLS_TOTAL.collect() if s.labels["mcp_server"] == server}
    assert counted == {"success": 1, "input_required": 1}
    assert not [s for s in m.TOOL_CALL_ERRORS_TOTAL.collect() if s.labels["mcp_server"] == server]
    assert [c.kwargs["status"] for c in exporter.export_tool_invocation.call_args_list] == ["success", "input_required"]

    kept = metrics.get_metrics(server)
    assert kept is not None
    assert (kept.total_invocations, kept.successful_invocations, kept.failed_invocations) == (2, 1, 0)
    assert kept.success_rate == 100.0

    report: dict[str, Any] = {"tool_calls": {}, "mcp_servers": {}}
    _aggregate_tool_calls(report)
    assert report["tool_calls"][f"{server}.ask"] == {"count": 2, "errors": 0}


def test_an_event_persisted_before_the_field_reads_as_a_success() -> None:
    serializer = EventSerializer()
    kind, written = serializer.serialize(ToolInvocationCompleted(mcp_server_id="store", outcome="input_required"))
    assert serializer.deserialize(kind, written).outcome == "input_required"  # type: ignore[attr-defined]

    old = json.loads(written)
    del old["outcome"]
    assert serializer.deserialize(kind, json.dumps(old)).outcome == "success"  # type: ignore[attr-defined]
