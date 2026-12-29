### a front-door call of a hidden tool leaves a `denied` record

A front door answers a call of a tool it hides from the caller with `-32601`. Before, only the `front_door_tool_call` log line showed that call. It now also writes one `ToolCallRefused` per call to the event store, and the OTLP and SIEM exports carry it as `denied`, as they do for a call `hangar_call` refuses. The gate is `digest_pin`, `withdrawal`, `tool_access`, `definition` or `header_exposure`.

If an alert counts `denied` records, expect more of them from clients that call tools hidden from them, and check its threshold. Nothing is written for a name the gateway does not hold, for a tool that is only left out of `tool_projection.flat`, or while a group has no member to select. The answer to the caller is unchanged.
