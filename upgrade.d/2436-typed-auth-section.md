### the `auth` section refuses an unknown key or an invalid value

`auth` decides who gets in, so a key or value in it that Hangar cannot read now
refuses the configuration: the gateway does not start, a reload keeps what is
running, and `mcp-hangar config check` exits 1. `HANGAR_CONFIG_STRICT` does not
change that. Run `mcp-hangar config check` with the gateway's environment before
you upgrade; it names every problem by its path.

These used to start, with a warning or without a word:

- an unknown key anywhere under `auth`, such as `auth.enabledd` or
  `auth.oidc.issuers.0.audiance`. Correct or delete it;
- a text setting that is not text, such as `storage.password: 12345` or
  `oidc.client_id: 12345`. Put it in quotes;
- a number in quotes, such as `storage.port: "5432"`, a fraction where a whole
  number belongs, or a number out of range: a negative one, a port above 65535,
  or `0` for `rate_limit.window_seconds`, `storage.port`,
  `storage.max_connections` or `opa.timeout`. Write a plain number; one from
  `${VAR}` is still read, except in `opa.timeout`. To turn off the token lifetime limit write `0`, not a
  negative number. An invalid `oidc.max_token_lifetime_seconds` refuses even
  while `MCP_JWT_MAX_TOKEN_LIFETIME` overrides it;
- a key with nothing after it. Delete the key to get its default. `auth`,
  `auth.stdio`, `jwks_uri` and `client_id` may still be empty;
- an entry of `role_assignments` without a principal or a role, or with a scope
  other than `global` or `tenant:<id>`. It was skipped;
- `oidc.issuers` or `role_assignments` that is not a list, or an entry in it that
  is not a mapping. It was skipped;
- `tenant_audiences` that is not a mapping, or an entry in it with an empty or
  non-text tenant or audience. It was dropped, which refused that tenant's
  tokens;
- an `auth.stdio` without a `principal`, a principal without an `id` or a
  `tenant_id`, or `roles` that is not a list of names. The block was ignored and the caller was anonymous, or
  the roles were dropped;
- an unknown `storage.driver` while `auth.enabled` is false or
  `persistence.backend` is set. It was not read.

A principal from a variable that may be empty, such as `${ADMIN_PRINCIPAL:-}`, is
one of these. Leave the entry out where there is no principal.

A number from `${VAR}` in an issuer's `max_token_lifetime_seconds` used to refuse
every token of that issuer. It now works as the limit, so tokens within it are
accepted. One in `rate_limit` used to fail with an error after a failed login, and
now works as the limit too. Check that the variable holds the limit you want.

`auth.opa.timeout` from `${VAR}` refuses. It stayed text before, so every OPA
evaluation failed and OPA denied everything. Read as a number, OPA would start to
answer, and with `require_both: false` it could allow a caller RBAC refuses, with
nobody having decided that. Check the policy, then write the number in the file.

In Python, `parse_auth_config` takes the typed section, or `None` for no section,
instead of a `dict`.
