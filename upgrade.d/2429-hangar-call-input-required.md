### `hangar_call` reports a call whose upstream asks for input as failed

When an upstream answers a call with a SEP-2322 `InputRequiredResult`, the call's entry in the `hangar_call` result is now `"success": false`, with `"result": null` and `error_type` `InputRequiredNotSupported`. Before, it was `"success": true` with the upstream's answer in `result`, its `requestState` included. The batch's own `success` and `failed` follow, and with `fail_fast` such a call stops the batch. The Python facade's `invoke` raises `ToolCallFailedError` with the code `InputRequiredNotSupported` instead of returning the answer.

A caller that read `inputRequests` out of a `hangar_call` result has to stop: `hangar_call` cannot send the answers back. Call such a tool through the front door's flat `tools/call` with protocol revision 2026-07-28, which carries the whole exchange. Calls to upstreams that do not ask for input see no change.
