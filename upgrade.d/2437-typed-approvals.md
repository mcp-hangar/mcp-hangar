### the `approvals` section refuses an unknown key or an invalid value

`approvals` decides whether a gated call is held and who hears of it, so a key
or value in it that Hangar cannot read now refuses the configuration, as in
`auth`: the gateway does not start, a reload keeps what is running, and
`mcp-hangar config check` exits 1. `HANGAR_CONFIG_STRICT` does not change that.
Run `mcp-hangar config check` with the gateway's environment before you upgrade;
it names every problem by its path. It now loads the approval channel plugins
the file names, so run it where they are installed.

These used to start, with a warning or without a word:

- an unknown key, such as `approvals.enabledd` or `approvals.delivery.requird`.
  Correct or delete it. The block of a channel is a known key when `channel` or
  an `approval_channel` in the file names it, or its plugin is installed.
  `slack` and `webhook` are always known;
- `enabled` or `delivery.required` that is not a plain `true` or `false`. The
  text `"false"` was read as true;
- `stdio_wait_seconds` that is not a positive whole number, or one from
  `${VAR}`. It was replaced with 50. Write the number in the file;
- `channel` that is not text, or `delivery` that is not a mapping;
- a key with nothing after it, `approvals` itself included. Delete the key to
  get its default;
- a setting for `event_stream`, `noop` or `dashboard`. They take none.

A channel plugin can now register a pydantic model of its block, as the
`config_model` attribute of the callable its entry point names. It then gets an
instance of the model, and an extra key or an invalid value in the block refuses
too. A plugin that registers none works as before, with a warning at start;
`mcp-hangar config check` reports it, `HANGAR_CONFIG_STRICT=1` refuses its
block, and so will 3.0.0.

A channel that is not installed, or whose plugin does not load, still notifies
nobody and does not stop the gateway. Its calls are held as before, its block is
not checked, and `mcp-hangar config check` reports it. The exception is a channel
that only a policy stored over REST names: once its plugin is uninstalled, the
gateway refuses to start until you remove the channel's block from the file.

`HANGAR_CONFIG_STRICT=1` used to refuse the block of every channel but `slack`,
`webhook` and the one `channel` names. It now accepts the block of an installed
plugin when the plugin's model does, the unchecked block of a plugin that does
not load or of a channel only an `approval_channel` names, and an empty block of
`event_stream`, `noop` or `dashboard`.
