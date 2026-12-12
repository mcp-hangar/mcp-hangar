### a boolean `auth` setting must be a YAML boolean

These settings now accept only `true` or `false` written as a YAML boolean:

- `auth.allow_anonymous`
- `auth.enabled`
- `auth.rate_limit.enabled`
- `auth.api_key.enabled`
- `auth.oidc.enabled`
- `auth.oidc.require_tenant` and `auth.oidc.issuers[].require_tenant`
- `auth.oidc.strict_tenant_audience` and `auth.oidc.issuers[].strict_tenant_audience`
- `auth.opa.enabled` (`auth.opa.require_both` already did)

Any other value refuses the configuration at boot, on reload and from `mcp-hangar config check`, and the error names the key. That includes a quoted string such as `"false"`, `"no"`, `"off"`, `"0"` or `"true"`, a number such as `0` or `1`, an empty value (null), and an interpolated `${VAR}`, because interpolation always yields a string. Before, these settings were read by truthiness, so any non-empty string, `"false"` included, turned the setting on.

Write the value unquoted:

```yaml
auth:
  enabled: true
  allow_anonymous: false
```

A value that came from the environment through `${VAR}` has to be written into the file as a literal `true` or `false` for now. ADR-032 lets an interpolated `true` or `false` convert from 3.0.0.
