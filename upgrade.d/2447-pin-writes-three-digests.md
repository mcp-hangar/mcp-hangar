### `mcp-hangar pin` writes pins an older release cannot read

`pin --write`, `pin --upgrade` and `init` write a pin as a mapping of three digests. An older release withholds a tool pinned that way under `block`. Upgrade every replica before you run them, and restore the previous file, which `pin` keeps as `<config>.bak`, before a rollback.

- **`pin` prints the new form.** A script that reads `digests` from `pin --json` gets a mapping for each tool instead of a string.
- **`annotations` are pinned too.** An upstream that changes only a tool's `annotations` now drifts from a pin written by this release.
- **`pin --upgrade` leaves some pins.** It converts a pin only when the tool still matches it and serves no `annotations` and no `outputSchema: {}`. Review each pin it lists, then approve it with `--write`, or by hand for a group or a tenant.
