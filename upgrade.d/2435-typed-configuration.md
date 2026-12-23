### `config check` needs the gateway's environment, and three sections are checked by value

`mcp-hangar config check` now resolves `${VAR}` as the boot does. A variable
that is not set and has no default is reported and the command exits 1. If you
run it in CI, give it the gateway's variables, or placeholders of the right
kind, or write a default as `${VAR:-default}`.

`execution`, `resource_links` and `http` are now checked down to their leaves.
A configuration that starts on 2.41.0 still starts, with the same limits. These
values were read despite their type, and now log `invalid_config_value` with
their path:

- `execution.max_concurrency` or `execution.default_mcp_server_concurrency` as a
  quoted number, a fraction, a boolean, an empty string or an empty list. Write a whole number,
  and `0` for no limit;
- `execution.max_response_bytes` as a quoted number, or as an invalid value that
  `MCP_MAX_RESPONSE_BYTES` overrides;
- `resource_links` as anything but a mapping, which was ignored.

`config check` exits 1 on them, `HANGAR_CONFIG_STRICT=1` refuses to start on
them, and 3.0.0 will refuse them. A number that comes from `${VAR}` is not one
of them: it is read as before and does not warn.
