### `mcp_hangar_tool_calls` has a third `status`, `input_required`

A call whose upstream answered with a SEP-2322 `InputRequiredResult` used to be recorded as a success. It is now recorded as `input_required`, on `hangar_call` and on the front door:

- `mcp_hangar_tool_calls_total` counts it with `status="input_required"`. A sum over every `status` gives the same total as before, and an error rate from `mcp_hangar_tool_call_errors_total` does not change. A success rate of the form `status="success"` over all calls drops by these calls: divide by `status=~"success|error"` instead. A panel that draws one series per `status` value needs a third one to show them.
- `mcp_hangar_tool_call_duration_seconds` still observes such a call, so its count is `success` plus `input_required`.
- The OTLP audit record has `input_required` as its tool status.
- The compliance export writes the new event type `ToolInvocationInputRequired`: CEF signature `104` (severity 1), LEEF event id `104`, syslog MSGID `104` (informational), and `"event_type": "ToolInvocationInputRequired"` with `"status": "input_required"` in JSON lines. Add it to a SIEM rule that lists the event types it accepts.
- `ToolInvocationCompleted` carries `outcome`, `success` or `input_required`, in the event stream and the tool history. An event stored before the upgrade reads as `success`, whatever its upstream answered.

A deployment whose upstreams never ask for input sees no new series and no new records.
