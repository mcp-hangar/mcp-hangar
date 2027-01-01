### the gateway-wide trust settings refuse an unknown key or an invalid value

These settings decide who reaches what, so a key or value in them that Hangar
cannot read now refuses the configuration, as in `auth`: the gateway does not
start, a reload keeps what is running, and `mcp-hangar config check` exits 1.
`HANGAR_CONFIG_STRICT` does not change that. Run `mcp-hangar config check` with
the gateway's environment before you upgrade; it names every problem by its path.

The settings are `tool_access`, `ssrf`, `headers.param_validation`,
`ui_resources.tenants`, `interceptors.validators`, and under `hot_loading`
`trusted_namespaces`, `allow_force_unverified`, `inherit_env` and `secrets`.

These used to start, with a warning or without a word:

- an unknown key in one of them, such as `ssrf.trusted_network` or
  `ui_resources.tenants.<tenant>.require_consent`. Correct or delete it;
- `tool_access.rules`, which never restricted anything. Delete it, and restrict
  tools with the `tools:` lists of a server or a group;
- a key with nothing after it. Delete the key to get its default.
  `tool_access.required_catalogue` may still be empty;
- `tool_access` that is not a mapping. It was read as `mode: egress`;
- `required_catalogue.retry_for_s: .nan`;
- `headers.param_validation` that is not a mapping. It was read as
  `required: false`;
- `ui_resources.tenants` that is not a mapping, or an entry in it that cannot be
  read. The entry was skipped, which denied that tenant everything. An
  empty `csp`, or one that is not text, was replaced with the default;
- a tenant id that is not text, such as `7`. Put it in quotes;
- `interceptors.validators` that is not a list. No validator ran;
- a fraction or a boolean in a validator's `max_bytes` or `priority_hint`.

A misspelled name directly under `headers`, `ui_resources`, `interceptors` or
`hot_loading` still only warns, because it is not inside one of these settings.
