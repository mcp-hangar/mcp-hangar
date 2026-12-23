### a call through a group checks the member's digest pin in the member's own mode

This concerns you if a group member has pins under its `tool_projection` (`pins`, or `tenant_overrides.<tenant>.pins`) and is called through its group, with `hangar_call` or on the front door. Pins only on groups, and pins on servers in no group, work as before.

A group call used to read the member's pin only when the group had no pin for the tool, and used the group's `digest_enforcement` for it. It now checks the group's pin and the pin of the member the call is routed to, each in the mode of its own scope, as the listings and a call naming the member do. When a tool no longer matches the member's pin:

| Member's mode | Group | Before | Now |
|---|---|---|---|
| `block` (the default) | `digest_enforcement: audit` or `warn`, with or without a pin | served | refused, `ToolDigestMismatchError` |
| `block` (the default) | a pin the tool matches | served | refused, `ToolDigestMismatchError` |
| `audit` or `warn` | no pin, and `block` or no mode | refused | served, and the mismatch is recorded |

Before upgrading, run `mcp-hangar pin --check`. For each member it reports as drifted, review the change and refresh the pin with `mcp-hangar pin --write --server <member>` (by hand for a member defined inside the group, which `--write` does not edit). If a tool should keep being served through the group while it differs from the member's pin, set `digest_enforcement: audit` on the member, not only on the group. If a member in `audit` or `warn` was relied on to refuse calls through its group, set `block` on the member, or declare the pin on the group.
