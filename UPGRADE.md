# Upgrading MCP Hangar

## Upgrade to 2.45.0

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

### the trust settings of `discovery` refuse an unknown key or an invalid value

These settings decide which discovered servers Hangar may register and what they
may mount, so a key or value in them that Hangar cannot read now refuses the
configuration, also while `discovery.enabled` is false: the gateway does not
start, a reload keeps what is running, and `mcp-hangar config check` exits 1.
`HANGAR_CONFIG_STRICT` does not change that. Run `mcp-hangar config check` with
the gateway's environment before you upgrade; it names every problem by its path.

The settings are `discovery.security`, the `allowed_namespaces` and
`denied_namespaces` of a `kubernetes` source, and the `allowed_mount_paths` of a
`docker` source. These used to start:

- an unknown key under `discovery.security`. Correct or delete it.
  `allowed_namespaces` and `denied_namespaces` still work there, with the
  deprecation warning;
- one of the lists that is not a list, or an entry in it that is empty or not
  text. The gateway refuses it at start as "a discovery source list has to be a
  list" says; a reload and `mcp-hangar config check` now refuse it too;
- a relative path in `allowed_mount_paths`. It was ignored;
- `require_health_check`, `require_mcp_schema` or `quarantine_on_failure` that is
  not a plain `true` or `false`. The text `"false"` was read as true;
- `max_mcp_servers_per_source`, `max_registration_rate` or
  `health_check_timeout_s` in quotes, negative, or a boolean, or a fraction in
  the first two. Write a plain number;
- a key with nothing after it. Delete the key to get its default. An empty
  `denied_namespaces: []` is not the default: it denies nothing.

A number from `${VAR}` in one of the three numeric settings refuses. It stayed
text before, and discovery then registered no server, or quarantined every
remote one. Read as a number, those servers would start to register with nobody
having decided that. Check what the sources report, then write the number in the
file.

In Python, `DiscoveryConfig.from_section` takes the typed section and replaces
`from_dict`.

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

### Repeated non-interactive setup keeps your configuration

`mcp-hangar init -y` now merges new servers into an existing configuration.
If it already has servers, the starter bundle is only added when explicitly
requested with `--bundle starter`.

If your script relies on replacing the configuration, use
`mcp-hangar init -y --reset`. Back up the Hangar config yourself first.
`--reset` replaces it without making a backup.

### a stdio server sees the end of its input before SIGTERM

Hangar stops a stdio server by closing its stdin, as the MCP specification describes. A server that has not exited 0.5 seconds later gets SIGTERM, and SIGKILL 5 seconds after that. Before, SIGTERM came first.

- **A server that cleans up in a SIGTERM handler** may now exit at the end of its input, and the handler then does not run. Do the same cleanup when stdin ends. Keep the handler: a gateway that stops many servers spends at most 2 seconds on these waits in all, and the servers it stops after that get both at once.
- **A server that ignores the end of its input** still gets SIGTERM. Stopping it takes 0.5 seconds longer.
- **A gateway may take up to 2 seconds longer to stop.** Check that `terminationGracePeriodSeconds`, or the stop timeout of your service manager, leaves room for that.

No configuration changes.

### a front-door call of a hidden tool leaves a `denied` record

A front door answers a call of a tool it hides from the caller with `-32601`. Before, only the `front_door_tool_call` log line showed that call. It now also writes one `ToolCallRefused` per call to the event store, and the OTLP and SIEM exports carry it as `denied`, as they do for a call `hangar_call` refuses. The gate is `digest_pin`, `withdrawal`, `tool_access`, `definition` or `header_exposure`.

If an alert counts `denied` records, expect more of them from clients that call tools hidden from them, and check its threshold. Nothing is written for a name the gateway does not hold, for a tool that is only left out of `tool_projection.flat`, or while a group has no member to select. The answer to the caller is unchanged.

### a discovery source list has to be a list

`allowed_namespaces` and `denied_namespaces` of a `kubernetes` source, and
`allowed_mount_paths` of a `docker` source, have to be lists of non-empty
strings. The gateway no longer starts with any other value in one of them, and
`POST /api/discovery/sources` answers 422. The error names the key. The two
namespace lists are also checked where they are still read from
`discovery.security`, when there is a `kubernetes` source.

A text used to be read character by character. Any other value that is not such
a list was accepted, or the gateway started without the source. Write a list,
also for a single name:

```yaml
discovery:
  sources:
    - type: kubernetes
      allowed_namespaces: [team-a]    # not: team-a
```

An empty list and a key that is not set mean what they meant before.

## Upgrade to 2.44.0

### `config check` needs the gateway's environment, and three sections are checked by value

`mcp-hangar config check` now resolves `${VAR}` as the boot does. A variable
that is not set and has no default is reported and the command exits 1. If you
run it in CI, give it the gateway's variables, or placeholders of the right
kind, or write a default as `${VAR:-default}`.

`execution`, `resource_links` and `http` are now checked down to their leaves.
A configuration that started before still starts, with the same limits. These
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

### A pin with three digests cannot be read by an older release

A pin can now be a mapping instead of a single SHA-256:

```yaml
tool_projection:
  pins:
    read_item:
      structure: <sha256>
      description: <sha256>
      annotations: <sha256>
```

Nothing changes until you write one, by hand or with `mcp-hangar pin`. A single-digest pin keeps its value and its behaviour, and nothing converts it for you. Before you write the first mapping:

- **A rollback withholds the tool.** An older release reads a mapping as an unreadable pin. Under `block`, the default, it refuses every call of that tool and leaves it out of the listings. Under `warn` and `audit` it serves the tool and reports a mismatch. Put the single digests back before you roll back.
- **A fleet of mixed versions does the same on its older replicas.** Upgrade every replica first, then write the mapping. An older replica that starts beside newer ones on a shared event store also records the pin in the pin ledger as 64 zeros, and the next newer replica to start records it again.
- **`mcp-hangar pin` of an older release does not know the new form.** Its `pin --write` replaces the mapping with a single digest.

`digest` next to `pinned_digest` on `hangar_tools`, `hangar_details` and REST is in the form of that pin. For a tool pinned with a mapping it is one digest over the three.

One change needs no pin. A tool whose `annotations` hold a value RFC 8785 cannot represent, such as an integer above 2^53 that a double does not hold exactly, is now withheld from every listing and its calls are refused, in every mode and whether or not it is pinned. The log line `tool_definition_withheld` names it.

### A pinned task's result follows its scope, and a pin of another upstream withholds the tool

- **Under `warn` and `audit`, the result of a pinned task is handed out after its tool changed, and the mismatch is recorded.** It was refused in every mode. The mode is the one set when the result is read. To keep refusing it, set `block`.
- **Under `block`, a tool whose pin names another upstream is left out of the listings and shown as withheld on REST.** A call was already refused; on a front door it now gets `-32601`, as for a name that does not exist. The result of its task is refused too. Pin the tool again if the move was meant.
- **A pinned task is held to every pin of its call, those of a group included.** It was held to one. A task created through a group with a pin was always refused its result; it is now handed out while the tool matches.
- **An older release does not know `description_changes`.** It ignores the key and refuses a plain description change, or does not start in strict configuration mode. Remove the key before you roll back.

### `mcp-hangar pin` writes pins an older release cannot read

`pin --write`, `pin --upgrade` and `init` write a pin as a mapping of three digests. An older release withholds a tool pinned that way under `block`. Upgrade every replica before you run them, and restore the previous file, which `pin` keeps as `<config>.bak`, before a rollback.

- **`pin` prints the new form.** A script that reads `digests` from `pin --json` gets a mapping for each tool instead of a string.
- **`annotations` are pinned too.** An upstream that changes only a tool's `annotations` now drifts from a pin written by this release.
- **`pin --upgrade` leaves some pins.** It converts a pin only when the tool still matches it and serves no `annotations` and no `outputSchema: {}`. Review each pin it lists, then approve it with `--write`, or by hand for a group or a tenant.

### The discovery listings hide `env` values, and show the command to approvers only

This concerns you if discovery is enabled and servers wait for approval (`auto_register: false`) or land in quarantine, and their definitions carry credentials in `command` or `env`.

In every release from 1.0.0 to 2.43.0, `GET /api/discovery/pending` and `GET /api/discovery/quarantined` returned the whole definition of a waiting server, its `command` with all arguments and its `env` values included. Since 2.2.0 both routes need `discovery:read`, which the built-in roles `viewer`, `auditor`, `developer`, `provider-admin` and `admin` hold. Now:

- `env` lists the variable names, and every value reads `[REDACTED]`, for every caller.
- `command` is complete only for a caller with `discovery:approve`: `provider-admin`, `admin`, and custom roles that hold it. For anyone else `command` holds the program alone and `argument_count` says how many arguments follow.

**Rotate credentials that others may have read.** If a waiting or quarantined server had a credential in its `command` or `env`, treat it as seen by everyone who held `discovery:read` while it waited, and replace it.

A script that reads the full command from these routes needs a key with `discovery:approve`. One that reads an `env` value has to take it from the source of the definition. Approving with `definition_digest` works as before.

### A failed start no longer returns what the server printed

This concerns you if you run servers as a process or a container (`mode: subprocess`, `docker` or `container`), and callers other than you can call their tools or start them. For the answers a server gives to `initialize` and `tools/list` it also concerns remote servers.

In every release from 1.0.0 to 2.43.0, a caller whose call or start failed could be sent text from the server: the first line of its stderr in the error message, up to 2000 characters of it in `details.stderr`, and the message of an error the server answered with. A failed image build (`build.dockerfile`) returned the first 500 characters of the build output. A program that rejects its command line often prints the argument it rejects, so a credential passed in `args` could be part of it. The same message was stored in `ToolInvocationFailed` and similar events, in the event store and on `/api/ws/events`. Now:

- The caller and the events get a fixed text, the exit code and a suggestion, for example `MCP initialization failed: the server closed its output before it answered (exit code 2)`.
- `details.stderr` is no longer returned. `details.exit_code` and `details.suggestion` are.
- What the server printed is in its log: `GET /api/mcp_servers/{id}/logs`, redacted as before. `mcp-hangar init` still shows the last line to the operator who runs it.

**Rotate credentials that others may have read.** If a server that takes a credential in `args` or `env` has failed to start, or has died during a call, look at its error messages and at the events you store. Treat a credential you find there as seen by the callers of that server and by everyone who reads the events, and replace it. Events already stored are not rewritten.

A client that parses the stderr out of the error has to read the server's log instead. That needs a key that may read the server.

### The configuration routes show a command as program and argument count

This concerns you if you read `GET /api/config`, `GET /api/config/diff` or `POST /api/config/export`, or give someone else a key with `config:read`. Of the built-in roles only `admin` holds it; a custom role can hold it too.

In releases up to and including 2.43.0 these routes returned the whole `command` of every server, arguments included, while the `env` values beside it were redacted. Now `command` holds the program alone and `argument_count` says how many arguments follow.

**An export no longer restores a command.** If you use `POST /api/config/export` to rebuild `config.yaml`, take the commands from your own configuration file, or use `POST /api/config/backup`: the file it writes beside the configuration still holds the whole command. `GET /api/config/diff` still reports `has_diff: true` when only the text of an argument changed, with an empty `diff`, because the changed text is not shown.

Since 2.28.0 a configuration whose `args` was not a list of strings was also refused with a message that repeated the value of `args`, in the answer to the reload, in the log, and in the `ConfigurationReloadFailed` event on `/api/ws/events`. It now names the type only.

**Rotate credentials that others may have read.** If a server takes a credential in `command` or `args`, treat it as seen by everyone who held `config:read`, and replace it. If a reload was refused for its `args`, do the same for whoever could read the log or the events at the time.

### A server's log redacts the arguments and `env` values the server was given

This concerns you if a server takes a credential in `args`, `command` or `env`, and callers other than you can read its log. `GET /api/mcp_servers/{id}/logs` needs a permission to read the server, which the built-in roles `viewer`, `developer`, `kubernetes-operator`, `provider-admin` and `admin` hold.

In releases up to and including 2.43.0 the log redacted only what looks like a credential. A plain value that the server printed, for example in `unknown option --token=<value>`, was served as it was. Now each argument value and each `env` value of four characters or more reads `[REDACTED:<name>]`, for example `unknown option --token=[REDACTED:token]`. The name of the option or variable stays.

This holds for every value, not only for secrets: a path or a mode passed as an argument is replaced in the log as well. A value under eight characters is replaced only where it stands as a word of its own. Variables the server inherits from the gateway's own environment are redacted by shape only, as before.

**Rotate credentials that others may have read.** If a server prints its arguments or its environment, treat the credentials among them as seen by everyone who could read that server's log, and replace them. The log is kept in memory, so a restart of the gateway clears it.

### the `full` extra and the container image no longer install `fpdf2`

`pip install mcp-hangar[full]` used to install `fpdf2`, and with it `pillow` and
`fonttools`. The container image installed them too. Hangar never imported any
of them, so no Hangar feature changes.

`mcp-hangar[full]` still installs, but the extra is now empty and adds nothing
to `mcp-hangar`. If your own code relied on Hangar to bring in `fpdf2` or
`pillow`, declare them yourself:

```bash
pip install mcp-hangar fpdf2
```

If you build on the container image and use either package there, install it in
your own layer.

## Upgrade to 2.43.0

### A server created over REST starts without an earlier server's stored tool-access policy

On shared storage, a server created with `POST /api/mcp_servers` under an id an earlier server had used was governed by the tool-access policy stored for that earlier server, after a restart or a reload. It now starts without it. If you delete a server and create it again under the same id, set its policy again with `POST /api/auth/policies/provider/<id>`; on a local SQLite store without a lease keeper this was already so since 2.40.0. A replica whose configuration file declares the id is not affected, and neither is a server that discovery registers again.

`GET /api/auth/policies/provider/<id>` reads the stored row, so it can still show the earlier server's policy while the new server runs without it. Setting or clearing the policy settles both.

A row that names no server still applies to a server created under the id, and only narrows it: one stored before the server existed, or by a release before 2.41. Remove a leftover one with `DELETE /api/auth/policies/provider/<id>`.

The start adds a nullable `superseded_at` column to `tool_access_policies`, on SQLite and PostgreSQL. A replica on an older release can run next to this one: a policy it stores applies on every replica, but until it is upgraded it still applies the earlier server's row itself, and a server created through it is not kept clear of that row.

### A tool flagged at its first pin is withheld until you release it

`mcp-hangar pin --write` and `mcp-hangar init` screen the description of each tool they pin for the first time. A tool whose description read like an instruction to the agent used to be named in the output and pinned, and was served. It is now also added to `tool_projection.withdrawn` of its server: it is left out of every listing and a call of it is refused, for every caller.

A script that runs `pin --write` or `init` and then expects every tool to be served must read the output. Each such tool is printed as `withheld`, and `pin --write --json` names them under `withheld`. The exit code does not change.

To serve a withheld tool, review its description, remove its name from the list, keep its pin, and reload or restart Hangar:

```yaml
mcp_servers:
  demo:
    tool_projection:
      pins:
        echo: 3b0c1f5e7a9d2c4b6e8f0a1b2c3d4e5f60718293a4b5c6d7e8f9010203040506  # keep
      withdrawn: [echo]  # remove echo
```

The pin records that you decided. A tool that has a pin is not screened, so later runs of `pin --write` do not withhold it again, whether or not its description changed. If you delete the pin, or `pin --write` runs while the server no longer serves the tool and so drops the pin, the next pin is a first pin and the tool is screened again. `init` run over an existing configuration with "backup and overwrite", which `-y` does, starts a new file, so it screens every tool again. Tools pinned before this release are not affected.

### a task update's answers count against the payload limits and the L7 secret patterns

A `tasks/update` (SEP-2663) now passes the answer inspection a `tools/call` retry's `inputResponses` passes. Its `input_responses` are read by the argument rules of the L7 egress policy on the task's server, `secretPatterns` and `maxPayloadBytes`, and by the validators that opt in with `inspects_input_responses`, the `payload_size` validator among them. In Enforce a deny refuses the update with `-32602` and `data.error_type` set to `EgressPolicyDeniedError` or `ValidatorDenied`, and the upstream is not asked anything. In Audit the verdict is recorded and the update goes through. Before, an update was relayed without these checks.

If task updates near a limit are refused after the upgrade, raise `maxPayloadBytes` or the validator's `max_bytes` to cover the answers. A custom `IValidator` that opts in to `inputResponses` now also sees a task update's answers: its payload is `{"name": <tool>, "arguments": {}, "inputResponses": <answers>}` with `method` `tools/call`, the shape of a retry of a call that had no arguments. Gateways without an L7 policy on the task's server and without such validators see no change.

### `jwt_authenticated`, `authentication_succeeded` and the batch lines are logged at DEBUG

At the default `INFO` level a successful call no longer writes `jwt_authenticated`, `authentication_succeeded`, `batch_completed` or the `domain_event` lines for `BatchInvocationRequested`, `BatchCallCompleted` and `BatchInvocationCompleted`. These lines carried fields that no other `INFO` line has: `issuer` and `source_ip` from `jwt_authenticated`, `auth_method` and `source_ip` from `authentication_succeeded`, and the batch id, counts and `elapsed_ms` from `batch_completed`. Each successful authentication still writes the `AuthenticationSucceeded` line, with its `tenant_id`. Each front-door call still writes `front_door_tool_call`, with the principal, the tenant, the outcome and `duration_ms`.

If a dashboard, alert or log query reads one of the lines above, set `MCP_LOG_LEVEL=DEBUG` (or `logging.level: DEBUG`) to get it back, or move the query to `AuthenticationSucceeded` or `front_door_tool_call`. `BatchCallCompleted` and the `ToolInvocation*` events are still written to the event store. An API-key caller still gets `api_key_authenticated` at `INFO`. A failed authentication is logged as before.

### The MCP SDK is 2.4.0 and pydantic requires 2.14.0

`mcp-hangar` now requires `mcp==2.4.0`, `mcp-types==2.4.0`, and
`pydantic>=2.14.0` (previously `mcp==2.3.0`, `mcp-types==2.3.0`, and
`pydantic>=2.12.0`). Both SDK packages stay pinned exactly. Nothing in
`config.yaml` changes.

- A project that pins `mcp` itself, or installs `mcp-hangar` beside a package
  that does, needs `mcp==2.4.0` and `mcp-types==2.4.0`.
- An environment that keeps an older `pydantic` (`2.12.x` or `2.13.x`) must
  upgrade to `pydantic>=2.14.0`, matching the floor `mcp 2.4.0` declares for
  Python 3.15+.
- On the `2026-07-28` Streamable HTTP wire, handler-origin `PARSE_ERROR`,
  `INVALID_REQUEST`, and `INVALID_PARAMS` errors on well-formed envelopes now
  return HTTP `200` (malformed envelopes still return `400`), and stateless
  mode answers non-`POST` methods with HTTP `405` (`Allow: POST`).

### `hangar_call` reports a call whose upstream asks for input as failed

When an upstream answers a call with a SEP-2322 `InputRequiredResult`, the call's entry in the `hangar_call` result is now `"success": false`, with `"result": null` and `error_type` `InputRequiredNotSupported`. Before, it was `"success": true` with the upstream's answer in `result`, its `requestState` included. The batch's own `success` and `failed` follow, and with `fail_fast` such a call stops the batch. The Python facade's `invoke` raises `ToolCallFailedError` with the code `InputRequiredNotSupported` instead of returning the answer.

A caller that read `inputRequests` out of a `hangar_call` result has to stop: `hangar_call` cannot send the answers back. Call such a tool through the front door's flat `tools/call` with protocol revision 2026-07-28, which carries the whole exchange. Calls to upstreams that do not ask for input see no change.

### `mcp_hangar_tool_calls` has a third `status`, `input_required`

A call whose upstream answered with a SEP-2322 `InputRequiredResult` used to be recorded as a success. It is now recorded as `input_required`, on `hangar_call` and on the front door:

- `mcp_hangar_tool_calls_total` counts it with `status="input_required"`. A sum over every `status` gives the same total as before, and an error rate from `mcp_hangar_tool_call_errors_total` does not change. A success rate of the form `status="success"` over all calls drops by these calls: divide by `status=~"success|error"` instead. A panel that draws one series per `status` value needs a third one to show them.
- `mcp_hangar_tool_call_duration_seconds` still observes such a call, so its count is `success` plus `input_required`.
- The OTLP audit record has `input_required` as its tool status.
- The compliance export writes the new event type `ToolInvocationInputRequired`: CEF signature `104` (severity 1), LEEF event id `104`, syslog MSGID `104` (informational), and `"event_type": "ToolInvocationInputRequired"` with `"status": "input_required"` in JSON lines. Add it to a SIEM rule that lists the event types it accepts.
- `ToolInvocationCompleted` carries `outcome`, `success` or `input_required`, in the event stream and the tool history. An event stored before the upgrade reads as `success`, whatever its upstream answered.

A deployment whose upstreams never ask for input sees no new series and no new records.

### A `tool_projection` withdrawal list that is not a list of names is refused

`withdrawn`, `withdrawn_prompts` and `withdrawn_resources`, in the `tool_projection` block of a server or a group and under its `tenant_overrides.<tenant>`, must be lists of names. A string, a mapping, or a list element that is not a string or is an empty string used to be skipped without a word. It now refuses the configuration at boot, on reload and in `mcp-hangar config check`, with or without `HANGAR_CONFIG_STRICT=1`.

Before upgrading, look at these keys in your configuration. Write a single name as a list, and quote a name that YAML reads as a number or a boolean:

```yaml
tool_projection:
  withdrawn: [legacy_add]      # not: withdrawn: legacy_add
  withdrawn_prompts: ["2024"]  # not: [2024]
```

After upgrading, `mcp-hangar config check` names the first such key by its path. An empty key (`withdrawn:` with nothing under it) and an empty list still withdraw nothing. A name that was skipped before is withdrawn once the list is corrected.

### a call through a group checks the member's digest pin in the member's own mode

This concerns you if a group member has pins under its `tool_projection` (`pins`, or `tenant_overrides.<tenant>.pins`) and is called through its group, with `hangar_call` or on the front door. Pins only on groups, and pins on servers in no group, work as before.

A group call used to read the member's pin only when the group had no pin for the tool, and used the group's `digest_enforcement` for it. It now checks the group's pin and the pin of the member the call is routed to, each in the mode of its own scope, as the listings and a call naming the member do. When a tool no longer matches the member's pin:

| Member's mode | Group | Before | Now |
|---|---|---|---|
| `block` (the default) | `digest_enforcement: audit` or `warn`, with or without a pin | served | refused, `ToolDigestMismatchError` |
| `block` (the default) | a pin the tool matches | served | refused, `ToolDigestMismatchError` |
| `audit` or `warn` | no pin, and `block` or no mode | refused | served, and the mismatch is recorded |

Before upgrading, run `mcp-hangar pin --check`. For each member it reports as drifted, review the change and refresh the pin with `mcp-hangar pin --write --server <member>` (by hand for a member defined inside the group, which `--write` does not edit). If a tool should keep being served through the group while it differs from the member's pin, set `digest_enforcement: audit` on the member, not only on the group. If a member in `audit` or `warn` was relied on to refuse calls through its group, set `block` on the member, or declare the pin on the group.

### a `mcp.hangar.volumes` label with a `$` in a host path is refused

This concerns you if a Docker discovery source sets `allowed_mount_paths` and a container it discovers in `container` mode has a `$` in a host path of its `mcp.hangar.volumes` label. Without `allowed_mount_paths` every label volume was refused already, and volumes declared in `config.yaml` still expand `~` and environment variables.

The label's path is now literal. Before, it was compared with `allowed_mount_paths` as written, and the gateway's environment variables were expanded in it when the container was started, so the directory that was mounted could differ from the one that was checked, and could be outside `allowed_mount_paths`. A container with such a label is no longer registered, and `docker_discovery_label_volumes_refused` names it in the log. Labels can come from the image as well as from the command that created the container.

List the labels of your discovered containers with `docker ps -a --filter label=mcp.hangar.enabled=true --format '{{.Names}} {{.Label "mcp.hangar.volumes"}}'`. Where a path has a `$`, write the full path in the label, or declare the server in `config.yaml`. If you did not put the variable there yourself, check which directory was mounted.

### logs from earlier releases may hold the `env` values of container servers

This concerns you if you run servers in `docker` or `container` mode that declare `env`. Servers in `subprocess` and `remote` mode are not affected.

Every release from 0.1.1 up to and including 2.42.0 wrote the container's whole `run` command to the log each time such a server started, at `INFO`, the default level. The line starts with `Container full command:` and held every variable as `-e NAME=value`, with `${VARIABLE}` references already resolved. Recent releases mask a value the log redaction recognises by format, such as a token with a known prefix or a password in a URL. An ordinary password or key was written in plain text. From this release the line holds `-e NAME` only. The container still gets its variables as before.

The upgrade does not change logs already written. Search them, and any system they are shipped to, for `Container full command:`. If anyone other than the operator could read them, replace the passwords, keys and tokens those servers had in `env`, and remove or restrict the old lines. Nothing in the configuration has to change.

### logs from earlier releases may hold the arguments of servers, and DEBUG still shows them

This concerns you if you run servers in `subprocess`, `docker` or `container` mode with a password, key or token in `args` or `command`. Servers in `remote` mode are not affected.

Every release from 0.1.1 up to and including 2.42.0 wrote arguments to the log each time such a server started, at `INFO`, the default level, with `${VARIABLE}` references already resolved. For a container the line starts with `Container full command:` and held all of them. For a subprocess it starts with `Launching subprocess:` and held the first five elements of the command, each cut to 50 characters. From this release the `INFO` lines give the server, its mode, the image or program and `argument_count`.

At `DEBUG` the full command is still logged, in the lines `Container full command:` and `Subprocess full command:`. Values from `env` are not in them at any level, so pass a password, key or token through `env` where the server allows it, and use `DEBUG` only where the arguments may be read.

The upgrade does not change logs already written. Search them, and any system they are shipped to, for the two older lines. If anyone other than the operator could read them, replace the passwords, keys and tokens those servers had in their arguments, and remove or restrict the old lines. A log query or alert that reads the command from an `INFO` line has to change. Nothing in the configuration has to.

## Upgrade to 2.42.0

### a group's REST tool-access policy only narrows the policy the file declares for the group

A policy set over `POST /api/auth/policies/group/{id}` on a group whose configuration file declares a `tools` policy is now merged into the file's policy as a narrowing: the allow lists are intersected and the deny and approval lists combined. Before, it replaced the file's lists. This holds for rows stored by an earlier release and for new ones, on the replica that takes the write and after a restart or a reload. The log names each group whose row would have lifted or widened the file's policy with `tap_stored_group_policy_narrowed`, and the patterns the file kept.

If you used the REST endpoint to widen a group's policy the file declares (to allow a tool the file denies, or to lift an approval gate), make that change in the configuration file instead. A group made over REST, or one whose file entry declares no `tools` policy, keeps its REST policy as before.

A policy set over `POST /api/auth/policies/member/{group_id}:{member_id}` is now stamped with the member's server and applies only to that server, as a server's policy already is. A member row stored by an earlier release only narrows the member policy the file declares; to widen it, set the policy again over REST after the upgrade.

### a retry's answers count against the payload limits and reach a policy-governed upstream

A front-door `tools/call` retry that carries `inputResponses` (SEP-2322) is no longer refused with `input_responses_uninspected` when a server it may reach has an L7 egress policy. The policy reads the answers instead. In Enforce, a secret one of its `secretPatterns` matches denies the retry; in Audit it is recorded and the retry goes through.

The L7 `arguments.maxPayloadBytes` and the `max_bytes` of the `payload_size` validator now count a retry's answers together with its arguments, so the limit bounds what the upstream receives. A call without answers is measured as before. If retries near a limit are refused after the upgrade, raise the limit to cover the arguments and the answers together.

A custom `IValidator` or `IMutator` keeps seeing the arguments only. To inspect or rewrite a retry's answers, give it an `inspects_input_responses` attribute that is `True`. It then gets a second pass with `part == "inputResponses"`: a validator receives the request with its arguments and answers, and a mutator receives the answers.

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

### a tool whose definition does not validate is withheld, including fields a pin does not serve

The gateway now checks every upstream tool definition as a whole when it projects a server's catalogue: the definition must encode as UTF-8 JSON, validate as an MCP `Tool` and have a digest. A tool that fails is withheld from every listing and its calls are refused, in every `digest_enforcement` mode and whether it is pinned or not. The other tools of the server are served as before.

This includes the fields a `block` pin strips before serving (`title`, `annotations`, `execution`, `icons`, `_meta`). A pinned tool whose upstream sends one of those malformed, such as `icons` that is not a list, was served cut down to its pinned fields before; it is now withheld until the upstream sends a valid definition. A `tool_definition_withheld` warning names the server and the tool, and `hangar_details` and the REST listings list it as `withheld: "invalid_definition"`. Fix the definition at the upstream; no configuration change brings the tool back.

### a JWT bound to a key by a `cnf` claim is refused

Hangar accepts only Bearer tokens, and it checks no proof of possession: it reads no `DPoP` header and compares no client certificate. A JWT whose payload carries a `cnf` claim is bound by its issuer to a key, for example `cnf.jkt` for DPoP (RFC 9449) or `cnf["x5t#S256"]` for a client certificate (RFC 8705), so it is now refused with 401 and the message `Token is bound to a key by its cnf claim`. Before, Hangar accepted such a token as a plain Bearer token.

If your identity provider issues bound tokens to clients of Hangar, configure the client or the audience Hangar trusts to receive unbound Bearer tokens instead: turn off DPoP or certificate binding for that client in the provider. Tokens without `cnf` are accepted as before.

## Upgrade to 2.41.0

### a tool-access policy stored before this release only narrows the file's policy

A policy set over `POST /api/auth/policies/provider/{id}` is now stamped with the server it was set for, and applies only to that server. Rows stored by an earlier release carry no stamp. On a server whose configuration file declares a `tools` policy, such a row is now merged into the file's policy as a narrowing: the allow lists are intersected and the deny and approval lists combined. Before, it replaced the file's lists.

If you used the REST endpoint to widen a policy the file declares for a server (to allow a tool the file denies, or to lift an approval gate), set that policy again over REST after the upgrade. The new row is stamped with the server and goes over the file's policy as before. The startup log names each affected id with `tap_stored_policy_unstamped_narrowed`.

A row also stops applying when the server it was set for changes its upstream: a remote endpoint's origin or peer key, a container's image, or a subprocess's command line. The file's policy applies, and the log names the id with `tap_stored_policy_skipped_for_another_server`. Set the policy again for the server as it is now.

### a JSON log record carries its traceback under `exception`

A JSON log record for an exception used to carry `"exc_info": true` and no traceback. It now carries the formatted, redacted traceback as a string under `exception`, and has no `exc_info` key. A log query or alert that matched `exc_info` should match `exception` instead.

The traceback is cut at `MCP_LOG_FIELD_LENGTH_LIMIT` characters (default 2048), the same limit every string in a record has. The cut keeps the start of the traceback. To keep the last frames and the exception line of a deep traceback, raise the limit.

## Upgrade to 2.40.0

### a group created again keeps only the members added to it

A group that `POST /api/groups` creates again, after a configuration file
declared it and then dropped it, no longer takes the members the earlier group
of that id had when this replica restarts. Only the members added after the
create come back; each skipped one logs
`recovery_skipped_member_row_of_an_earlier_group`. Add a member it should keep
with `POST /api/groups/{group_id}/members`. A replica whose file still declares
the group keeps every member, as before.

The group and member rows get a `generation` column, added by the schema
migration on both SQLite and PostgreSQL. Rows written before it read as the
first generation, so nothing changes for a group that was never created again.
During a rolling upgrade, a member that an older release adds to a group
created again is written without a generation, and is skipped by this release
at the next restart; add it again once every replica runs this release.

### a held call the client gives up on is cancelled, not left for a late approval

When a stdio client cancels a `tools/call` that is held for approval -- its
own request timeout, or a `notifications/cancelled` -- the gateway now abandons the
hold, as it does when the batch is cancelled: the approval record moves from
`pending` to `cancelled` at once, with the reason "the held call was cancelled
before a decision; it did not run", and the call never runs. This holds for a
front door's flat call and for `hangar_call`. Before, only the request ended,
the record stayed `pending` until its window closed, and an approval given
meanwhile ran the call although the client had already been told it failed.

What changes for an existing deployment:

- An approval given after the client gave up is refused: `approvals approve`
  exits 1 and REST answers 409, where before they succeeded and the call ran.
  An approver who wants the action done must ask the agent to call again.
- The approval window no longer outlives the client's own request timeout,
  on a client that cancels the request when that timeout passes. The MCP
  Python SDK does, and the TypeScript SDK gives a request 60 s by default, so
  a held call can be cancelled long before `approval_timeout_seconds` ends.
  Raise the client's request timeout to leave the approver more time.
- A call approved before the client gave up is unchanged: it runs once, even
  if the client leaves while the upstream is still answering.
- Over streamable HTTP nothing changes yet: a client's cancel does not reach
  the held call, which stays open for its window (mcp-hangar#2289).

### a held call an HTTP client gave up on is cancelled

When a streamable HTTP client cancels a `tools/call` that is held for approval,
the approval now moves to `cancelled` and the call never runs, as it already
did over stdio. An approver who acts on it afterwards is refused ("was
cancelled: the held call will not run", REST 409).

The approval table gains two columns, `client_request_id` and `batch_id`. They
are added on start-up, on SQLite and PostgreSQL alike. Calls held before the
upgrade have neither, so a cancel does not reach them.

A cancel is matched by the caller's principal, tenant and JSON-RPC request id.
When the same principal and tenant have two held requests with the same id, for
example two agents sharing one API key, the cancel does nothing and both stay
held, as before. Give each agent its own credential if this matters.

## Upgrade to 2.39.2

### an upstream's raw output is logged only at DEBUG

`stdio_client_process_stderr` no longer carries the process's stderr at INFO or ERROR, only its size in `stderr_bytes`. The text is in a new `stdio_client_process_stderr_text` line at DEBUG. Likewise, `stdio_client_malformed_json` carries `length` and `error_type` in place of `preview` and `error`, and `http_client_sse_invalid_json` carries `length` in place of `data`. Their text is in `stdio_client_malformed_json_text` and `http_client_sse_invalid_json_text` at DEBUG.

A log search or an alert that read a crashed server's stderr from `stdio_client_process_stderr` needs `logging.level: DEBUG` for that server's gateway. Alternatively, it can read the server's log buffer (`GET /api/mcp_servers/{id}/logs`), which still records a subprocess server's stderr line by line while it runs.

## Upgrade to 2.39.1

### an approval hold no longer counts against the call's budget

A call held for approval used to spend its batch budget while it waited. Once
the budget passed, the batch was cancelled: an approval that arrived after
that, even inside the approval window, was refused, recorded `cancelled`, and
the call read `CancellationError` without running. On a front door every flat
`tools/call` has a 30 s budget, so the effective approval window was 30 s
whatever `approval_timeout_seconds` and `approvals.stdio_wait_seconds` said.
The same cut applied to `hangar_call`'s `timeout` and to the Python facade's
`invoke(timeout_s=...)`.

The clock of a held call now stops for the hold. What decides the outcome is
the approval window alone: `approval_timeout_seconds`, and over stdio the
shorter of that and `approvals.stdio_wait_seconds`. An approval inside the
window dispatches the call, which then has the budget it had left when the hold
began. A call nobody answers is refused `approval_timeout` when the window
ends, as before.

What changes for an existing deployment:

- An approval given after the call budget but inside the approval window now
  runs the call. Before, it was refused and recorded `cancelled`. An approver
  who relied on "approve late" being a no-op must deny instead.
- A batch with a held call returns when the hold ends, as before, but the
  batch's deadline no longer cancels the batch. Only `fail_fast` and a stop
  that abandons in-flight batches still cancel a held call, and an approval
  after that is still refused and recorded `cancelled`.
- `invoke(timeout_s=...)` no longer raises `TimeoutError` while its call is
  held; it waits for the hold, then for at most the time that was left.
- `batch_cancellations_total{reason="timeout"}` still counts a batch whose
  deadline passed, but that deadline no longer cancels anything. Read it as
  "deadline passed", not "calls cancelled".

The client can still give up first. The gateway keeps the call held for the
whole approval window, but a client with its own request timeout stops waiting
when that timeout passes. The MCP TypeScript SDK gives a request 60 s by
default, which is why `approvals.stdio_wait_seconds` defaults to 50. Over HTTP
no wait limit applies. A client that disconnects does not cancel the held
call, so an approval given after the client has gone still runs the call,
with its side effects, and its result reaches nobody. Before this release the
30 s budget made that unreachable on a front door. Keep
`approval_timeout_seconds` below the request timeout of the clients you serve,
or raise that timeout in the client.

### an abandoned approval hold reads cancelled from the moment it is abandoned

When the batch of a held call is cancelled -- a `fail_fast` sibling fails, or a
bounded HTTP stop abandons the batches in flight -- the gateway now ends the
hold there and records the approval `cancelled` at once. A batch deadline that
passes does not cancel a held call (see the note on the approval hold and the
call budget), so it does not abandon the hold either. Before, the
hold went on to the end of its approval window and the record stayed `pending`
meanwhile, so a resolver in another process could approve a call that would
not run.

Two outcomes read differently:

- A hold nobody answered before it was abandoned reads `cancelled`, not
  `expired`, with the reason "the held call was cancelled before a decision; it
  did not run". The call's result is `CancellationError`, not
  `approval_timeout`, and the batch returns when the hold is abandoned rather
  than when its approval window ends. `ToolApprovalCancelled` is published for
  it with an empty `attempted_by`, and no `ToolApprovalExpired`.
- A denial that arrives after the abandonment is refused like an approval: the
  record stays `cancelled`, `approvals deny` exits 1 and REST answers 409. Only
  a denial that reached the record before the abandonment reads `denied`.

Anything that counted holds of a cancelled batch as `expired`, or read
`approval_timeout` or `approval_denied` for a call whose batch was cancelled,
should count the `cancelled` state and `CancellationError` instead.

## Upgrade to 2.39.0

### an HTTP upstream on 2026-07-28 is spoken to statelessly

Starting a `remote` server now sends `server/discover` before anything else. An upstream that answers with 2026-07-28 in `supportedVersions` gets no `initialize` and no `notifications/initialized`, and holds no `Mcp-Session-Id`. Its upstream log shows one `server/discover` per start in their place. Any other answer, including a method-not-found or an HTTP 400, falls back to the `initialize` handshake exactly as before, so an upstream on 2025-11-25 or earlier sees one extra refused `server/discover` and nothing else.

An SDK 2.x upstream serves both eras, so it now runs stateless. Hangar opens no standing `GET` stream to a stateless upstream, because the 2026-07-28 revision has none. Until Hangar listens with `subscriptions/listen`, it receives no unprompted message from such an upstream: `notifications/tools/list_changed`, `notifications/resources/updated`, the other `*/list_changed` notifications it relays to front-door subscribers, and progress sent outside a response. A changed catalogue is picked up when the server restarts.

To keep those notifications, declare the upstream `legacy`. Hangar then never sends it `server/discover` and always runs the `initialize` handshake, including when it renegotiates a lost session:

```yaml
mcp_servers:
  search:
    mode: remote
    endpoint: https://search.internal/mcp
    upstream_protocol: legacy   # auto (the default) probes server/discover
```

The key takes `auto` or `legacy`. Any other value, and the key on a `subprocess`, `docker` or `container` server, is refused at load.

## Upgrade to 2.38.0

### Annotated arguments now reach HTTP upstreams as `Mcp-Param-*` headers

Hangar, as the client of a remote HTTP upstream, now mirrors every argument a
tool annotates with `x-mcp-header` as an `Mcp-Param-<token>` request header, as
SEP-2243 requires. Until now these values travelled only in the request body.
In a header, every proxy and load balancer between Hangar and the upstream can
read and log them.

A `header_exposure` block with `on_violation: warn`, the default, keeps such a
tool: its value is now mirrored, and the warning is logged. To keep an annotated
argument out of headers, list it under `deny_annotated` with `on_violation:
withdraw`. The tool is then refused instead of called. With such a block in
force, a direct use of the HTTP client that cannot tell which server or group it
serves is refused too.

A call is also refused when a mirrored header would replace one that Hangar
already sends, for example an `api_key_header` or an `extra_headers` key that
starts with `Mcp-Param-`. Rename that header if this applies to you.

## Upgrade to 2.37.1

### `header_exposure` refuses a withheld tool on `hangar_call` too

A `header_exposure` block with `on_violation: withdraw` or `refuse_boot` used to
withhold a tool only from the flat listing. `hangar_call` still invoked it. The
same goes for a tool with an invalid `x-mcp-header` annotation. Such a call is
now refused with `ToolHeaderWithheldError`. If a client calls a tool through
`hangar_call` that the block withholds, change the block or stop calling the
tool. A `warn` block changes nothing.

The verdict needs the tool's schema from the catalogue. Under a block that
withholds, a tool whose schema is still unknown after its cold start is refused
as `schema_unknown`. A group member that starts while the configuration loads
(`auto_start`, the default) is not in the catalogue today, so while a
withholding block governs it, every tool on it is refused through `hangar_call`.
Its tools were already missing from the flat listing for the same reason.

## Upgrade to 2.37.0

### a front door serves only the tools `tool_projection.flat` names

A front door (`tool_access.mode: front_door`) used to project every tool of
every upstream under its own name. It now projects only the tools each server
and group lists in `tool_projection.flat`, and a front door with a server or
group that has no `flat` key does not start:

```text
mcp_servers.github is served on a front door (tool_access.mode: front_door) and has not chosen which of its tools are projected under their own names. That surface must be chosen explicitly: ...
```

Every existing front-door deployment must add the key to every entry in
`mcp_servers`, groups included. A reload of a file without it is refused, and
the gateway keeps serving what it served. `egress` deployments change nothing;
`flat` under `egress` is refused, because egress projects no tool under its own
name.

What the front door served before, in the new shape, is every tool the server
serves:

```yaml
mcp_servers:
  github:
    mode: subprocess
    command: [uvx, mcp-server-github]
    tool_projection:
      flat: [search_repositories, get_file_contents, create_issue]  # every tool tools/list showed
tool_access:
  mode: front_door
```

There is no `flat: all` and no wildcard: each tool is named. To list the tools a
server serves today, do one of these:

- Before upgrading, read `tools/list` from the running front door, or
  `GET /api/mcp_servers/<id>/tools` (`jq -r '.tools[].name'`).
- After upgrading, write `flat: []` on each entry so the gateway starts, run
  `mcp-hangar pin --write`, and copy the tool names it writes under
  `tool_projection.pins` into `flat`. Leave out the ones no client needs.

For a group, list the tools under the group: a member of one group is projected
by its group's list. A name the entry's own `tools:` does not make visible (not
in its `tools:` list, or refused by its `tools:` policy) is refused at load, and
the message names both keys.

What a tool that is not listed becomes:

- It is not in `tools/list`, and a call of it answers `-32601`, as a name that
  does not exist does.
- Until discovery on demand ships (mcp-hangar#1373) it is unreachable on a front
  door by any path: `hangar_call` is not served there. Name every tool a client
  must call.
- `flat: []` is still a front door, not `egress`: it serves only callers with a
  tenant, and still serves the upstream's prompts, resources and subscriptions.

A server registered over `POST /api/mcp_servers` or by discovery has no `flat`
key, so a front door now projects none of its tools; on `egress` it is
unchanged. Who may call a projected tool is unchanged (ADR-028): `tool:invoke`
from the configured authorizer, narrowed by tool-access policy.

`mcp-hangar init` writes `flat` with the tools its smoke test saw. With
`--skip-test` it writes `flat: []`, and the generated config serves no upstream
tool until you name them. `mcp-hangar add` writes no `flat` key: add it to the
new server before the next start.

## Upgrade to 2.36.6

### a server the file dropped no longer comes back after a restart

- A server the configuration file dropped no longer comes back after
  a restart. Its row is kept, claimed by the file, and counted in
  `GET /api/system` as `instance.dormant_file_claimed_rows`.
- A row of a server dropped from the file before the upgrade was never
  claimed, and nothing claims it now, so the server still comes back at a
  restart, and at every one after it. Remove it after that restart with
  `DELETE /api/mcp_servers/{id}`. Before the restart the same call answers 404,
  because the server is not in the fleet.
- Rolling back a file that took over a server created over the API no longer
  restores that server. Create it again with `POST /api/mcp_servers`, which
  replaces the claimed row and keeps its L7 policy.

### a group or member the file dropped no longer comes back after a restart

- A group the configuration file dropped, or a member it no longer names in a
  group, no longer comes back after a restart. Its row is kept, claimed by the
  file, and counted in `GET /api/system` as
  `instance.dormant_file_claimed_rows`. Migration `008_group_row_claims` adds
  the column that records the claim; an older release ignores it.
- A group or member dropped from the file before the upgrade was never
  claimed, and nothing claims it now, so it still comes back at a restart, and
  at every one after it. Remove it after that restart with
  `DELETE /api/groups/{group_id}` or
  `DELETE /api/groups/{group_id}/members/{member_id}`.
- Rolling back a file that took over a group created over the API no longer
  restores that group. Create it again with `POST /api/groups`, which replaces
  the claimed row, and add the members the file named with
  `POST /api/groups/{group_id}/members`. Members added over the API stay in
  their rows and join the group again at the next restart.

## Upgrade to 2.36.4

### a discovered server that came back with a new definition runs that definition

A discovered server could come back under the same name with a different
definition after its deregistration had not applied. The gateway then kept the
old definition while it recorded the new one as running. This mostly affected a
standalone gateway on `persistence.backend: sqlite`, or with
`MCP_PERSISTENCE_ENABLED`. This release applies the new definition from now on.
It does not correct a server already recorded this way, because its record
reads as current.

On a gateway with a persistence backend, act once after upgrading:

- In `GET /api/mcp_servers`, find the servers whose `provenance` is
  `discovery`. A server whose name appears in an earlier
  `discovery_deregistration_fenced` log line is the likeliest to be affected.
- Delete each of them with `DELETE /api/mcp_servers/<id>` or the CLI. On its
  next cycle, discovery registers again every server a source still reports,
  from the current definition.

A gateway with no persistence backend keeps nothing across a restart, so it
needs no action.

## Upgrade to 2.36.2

### a tenant's server listings show fewer servers, and a tenant may not rebalance a group

A caller whose principal has a tenant is no longer shown, in `hangar_list`,
`hangar_status` or `hangar_health`, a group member its calls may not be routed
to, and the group counts it reads there and from `hangar_start` on a group are
over its reachable members only, with no `circuit_open`. `hangar_group_rebalance`
now refuses such a caller with `AccessDeniedError`, whatever its role. An
operator who reads the whole fleet, or rebalances a group, through a
tenant-bound key uses a key without a tenant instead.

### a configuration that declares a server named `_global` is refused

`_global` is now a reserved server id. A configuration file whose
`mcp_servers` section has a server, group or group member with the id
`_global` used to start with that entry skipped and a warning
(`skipping_invalid_mcp_server_id`, or `skipping_invalid_member_id` for a group
member); startup and a reload now refuse the file with a `ConfigurationError`
that names the id. Remove the entry or give it another id. `hangar_load`
likewise refuses a registry entry whose sanitized id is `_global`. A
gateway-wide policy set for `_global` through the tool access policy endpoint
(scope `provider`) is not affected.

## Upgrade to 2.36.0

### Authorization, L7 and rate-limit refusals have a new first line

A `tool:invoke` denial, an L7 refusal, an upstream key mismatch at dispatch and a command-bus rate limit now start with `Refused by MCP Hangar (<layer>): <reason>. <next step>`. The text they had moved to the second line of `error` and of the tool result's text, so a client matching `Not authorized to invoke tool`, `Tool call denied by egress policy` or `RateLimitExceeded:` from the start of the text has to read `_meta["io.mcp-hangar/toolFailure"]` instead. `error_type` is unchanged.

A rate-limited call now writes a `ToolCallRefused` to the event store and one `denied` audit record, so traffic refused at the limit costs a write. The record's `hangar.gate.name` is `rate_limit`.

### Approvals over stdio now end after 50 seconds by default

On a gateway serving stdio, an approval stays open for the shorter of `approval_timeout_seconds` and the new `approvals.stdio_wait_seconds`, which defaults to 50. A human slower than that cannot get the call through: the approve is refused and a retried call opens a new approval. If your client waits longer than the MCP TypeScript SDK's default of 60 seconds, raise `approvals.stdio_wait_seconds` to fit it. A gateway serving HTTP is unchanged.

### A gate refusal's text has a new first line

The message a gate wrote now starts on the second line of `error` and of the tool result's text. Anything matching a refusal's text from its start has to read `_meta["io.mcp-hangar/toolFailure"]` instead, or the second line. `error_type` is unchanged. Do not treat the text as proof Hangar refused: only the `_meta` key will be, once upstream results are stripped of it.

## Upgrade to 2.35.0

### groups and members made over REST come back after a restart

A group created with `POST /api/groups`, and a member added with
`POST /api/groups/{id}/members`, used to last until the next restart, which went
back to the groups in the file. On a durable backend they are now stored and
restored, so nothing needs doing to keep them. A group made over REST after this
upgrade returns at each restart until it is deleted over REST: if a deployment
relied on a restart to clear one, delete it instead.

The new tables are created at startup. Groups made before the upgrade were not
stored, so they are gone after the restart that upgrades, as before: make them
again if they are wanted. An older release ignores the tables.

A gateway whose stored groups cannot be read now refuses to start, as it already
does when the peer-key name record cannot be read.

With `MCP_AUTO_RECOVER=false` the stored groups stay unread, as the stored servers do.

A row made before the file declared the same group or member stays when the file
drops it again, so a restart brings it back where a reload would remove it. After
that restart, delete it over REST.

## Upgrade to 2.34.10

### a reload removes only the servers the file owns

A configuration reload (`POST /api/config/reload`, `hangar_reload`, SIGHUP or a
saved `config.yaml`) used to stop and remove every server the file did not
declare, until the next restart brought it back. It now removes only what the
file declared, so anything that used a reload to clear such a server has to
remove it instead:

```bash
curl -X DELETE http://localhost:8000/api/mcp_servers/<id>
```

A reload now also keeps the groups and group members made over REST, with their
policies. A group the file declares takes its strategy and settings from the
file and keeps the members added with `POST /api/groups/{id}/members`, unless the
file now names them; a member whose server left the fleet leaves its group. To
remove one, use `DELETE /api/groups/{id}/members/{member_id}` or
`DELETE /api/groups/{id}`. These groups and members are not stored, so a restart
still starts from the file's.

A server the file declares is unaffected, and it is still removed by deleting
it from the file. A group the file stops declaring is removed, and the servers
in it keep running.

## Upgrade to 2.34.9

### `ToolAccessResolver` no longer answers access questions

This affects only code that imports `mcp_hangar.domain.services` directly. A
gateway, its configuration and its REST and MCP surfaces behave as before.

The read methods of `ToolAccessResolver` are gone, and
`mcp_hangar.domain.services.decide` replaces them. It takes a typed target and
caller from `mcp_hangar.domain.value_objects.access`:

- `resolver.is_tool_allowed(server, tool, member_id=tenant)` and
  `resolver.is_allowed(server, tool, member_id=tenant)` become
  `decide(Target.server(server), tool, Caller(tenant_id=tenant)).allowed`.
- On a group, `group_id=group, member_server_id=member` becomes
  `Target.group(group, member_server=member)`. A prompt or a resource passes
  `kind=` to `Target.server` or `Target.group`.
- `resolver.filter_tools(...)` and `resolver.filter_tool_dicts(...)` become one
  `decide()` per name.
- `resolver.resolve_effective_policy(...)`, when read for an approval list,
  becomes `decide(...).approval_policy`.

There is no public replacement for reading the merged policy itself. `decide()`
also applies withdrawals, which the old methods did not, and it needs the
withdrawal overlay that server bootstrap wires; outside a bootstrapped server,
pass `withdrawals=`.

The registration API (`set_*_policy`, `remove_*_policy`,
`adopt_config_policies`, `set_topology_mode`, `iter_registered_policies`,
`get_policy_summary`) is unchanged.

## Upgrade to 2.34.8

### a caller with a tenant sees only its own view of a group

`hangar_details`, `hangar_list`, `hangar_group_list`, `GET /api/groups` and
`GET /api/groups/{id}` used to show every caller the whole group. A caller whose
principal has a `tenant_id` now gets a view cut to the members its calls may be
routed to:

- `members` holds only those members, so a pinned tenant sees one member, and a
  tenant in rotation does not see members that are out of rotation.
- `total_members`, `healthy_count`, `members_in_rotation_count`, `state` and
  `is_available` are taken over those members.
- `min_healthy` and `circuit_open` are absent.
- `hangar_list(state_filter=...)` filters on the `state` of that view.
- `GET /api/groups/{id}` answers 200 with an empty `members` list when the
  tenant has no routable member, not 404.

A caller without a tenant, and every caller with auth off, gets the same output
as before.

To move across: a script or dashboard that reads whole-group figures through a
key bound to a tenant, or that reads `min_healthy` or `circuit_open` from these
outputs, should use a principal without a tenant. Code that reads those two keys
for a tenant has to handle their absence.

## Upgrade to 2.34.4

### A failed namespace or unparseable discovery file no longer removes its servers

On an authoritative source, two cases that used to count as a real absence
now keep what they registered, as a scan that fails as a whole already did:

- a Kubernetes namespace whose pod listing fails (forbidden, timeout, API
  error) while the API itself answers;
- a discovery file that still exists but is not valid YAML, or whose content
  fails to load (a port that is not a number).

Such a server stays registered while its part keeps failing, and every cycle
logs `discovery_part_failed_servers_kept` at WARNING with the part, the
servers kept and, under `unreported_past_ttl`, those the source has not
reported for longer than their TTL. Once the part answers again, a server that
is no longer there is removed one TTL later, like any server a source stops
reporting.

What this changes for a setup that relied on the old behaviour:

- Revoking Hangar's permission to list pods in a namespace no longer removes
  that namespace's servers; they stay, with the warning, until you also drop
  the namespace from the source's `namespaces` list.
- Deleting a namespace depends on how Hangar may list pods. With a
  ClusterRole and ClusterRoleBinding (as in
  `examples/discovery/kubernetes-deployment.yaml`) a deleted namespace lists
  as empty and its servers are removed after their TTL, as before. With a
  Role and RoleBinding per namespace, deleting the namespace deletes the
  RoleBinding too, the listing is forbidden from then on, and its servers are
  kept with the warning: drop the namespace from `namespaces` to let them go.
- Breaking a discovery file no longer removes its server; delete the file or
  set `enabled: false` in it to remove the server.
- With `namespaces` unset, a failure to list the namespaces makes the whole
  scan fail, so nothing is removed that cycle (it used to read as every pod
  gone).

Unchanged: a deleted file, a disabled definition and a file refused by the
trust checks (world-writable, outside the discovery path, or a file that
cannot be opened, such as one Hangar may not read) still remove the
server after its TTL. Additive sources never remove anything.

### A changed discovered definition now replaces the running server

When a discovery source reports a new definition for a server it registered
(an edited definition file, changed Docker labels, changed pod annotations),
Hangar now replaces the server on the next cycle: it waits up to 30 seconds
for the calls in flight, stops the server, and registers the new definition.
Before, the change was refused with `McpServer already exists` on every cycle
until the server's TTL ran out; then the server was removed and created again
from the new definition.

What this changes for a setup that relied on the old behaviour:

- An edit takes effect within one refresh interval instead of after a
  TTL-long outage. If you edit definition files in place, the server restarts on
  every edit that changes its definition.
- A changed definition that the control plane refuses (an endpoint the SSRF
  policy refuses, a local mode on a gateway that shares its state) is no longer
  applied after the TTL. The running definition keeps running, and one
  `discovery_change_not_applied` WARNING names the reason. Fix or revert the
  definition.
- With `auto_register: false`, a change waits in `hangar_discovered` until it
  is approved, and the definition approved before keeps running. Approving it
  replaces the server; before, approval reported success and changed nothing.
- A changed definition that fails validation is quarantined while the running
  definition keeps running, and stays registered past its TTL.
- A server that is not registered by discovery is never replaced, even when a
  source reports the same name: a server created over the API, re-pointed over
  the API, or declared in the configuration file.

Unchanged: a definition a source refuses at parse time (a Kubernetes local
mode without `allow_local_modes`, a Docker volume outside
`allowed_mount_paths`, a definition file the trust checks refuse) is not
reported at all. On an additive source the running server stays; on an
authoritative source it is removed after its TTL, as before.

In a cluster that shares a management lease, a manual discovery scan
(`hangar_discover`, `POST /api/discovery/sources/{id}/scan`) and an approval
of a pending or quarantined server (`POST /api/discovery/approve/{name}`,
`hangar_approve`) are refused with `409` on an instance that does not hold the
lease: send them to the instance that does. A standalone gateway, with no
coordination configured, always holds it.

### a bounded HTTP stop abandons the calls still running when the bound runs out

`http.graceful_shutdown_timeout_s` used to bound nothing in practice. On a stop, every MCP call in flight lost its stream at once, so the client saw a transport error such as `peer closed connection without sending complete message body`, and the call ran on upstream to completion, however long that took. The process stayed up until then too.

Now the stop waits for those calls and delivers their responses. Without a bound it waits as long as they take, as before, but now the client gets its result. With a bound, the tool calls still running when the bound runs out (`hangar_call`, and the front door's tool calls) are abandoned. Each caller gets a JSON-RPC error on its own stream instead of a transport error:

```json
{"jsonrpc": "2.0", "id": 7, "error": {"code": -32000, "message": "The gateway is shutting down and abandoned this call before it finished; it may or may not have taken effect upstream", "data": {"reason": "shutdown", "batch_id": "..."}}}
```

Other requests still running at the bound (`hangar_start`, `hangar_warm`, a cold `hangar_tools`, a resource read) get no answer; their connection ends, as before. After that the upstream servers are stopped and the process exits, so an abandoned call may never finish upstream. Before, it always ran to completion.

What to check:

- A client that retries on transport errors only does not see this error as retryable. Treat `error.data.reason == "shutdown"` as "the gateway went away; the call may or may not have run".
- If calls must be allowed to finish, set the bound above your longest call, or leave it unset. In Kubernetes, keep the pod's `terminationGracePeriodSeconds` above the bound plus a few seconds for the component shutdown, so the kubelet's SIGKILL does not land first.

### Discovered servers are no longer protected as static after a restart

Applies only with a durable storage backend (`persistence.backend: sqlite` or
`postgresql`) and discovery enabled.

Before, every server restored from storage at startup was treated as declared
in the configuration, including those discovery had registered. From the first
restart on, discovery could not remove or replace such a server.

Now a server that discovery registered stays with the source that registered
it after a restart. Rows written from this version on record that source and
the definition it reported. For those:

- On an authoritative source, a server the source no longer reports is removed
  one TTL (`discovery.lifecycle.default_ttl_s`, 90 s by default) after the
  instance takes the management lease, including one that went away while the
  gateway was down. Its row is deleted too.
- On an additive source it stays, as it did without a restart.
- A definition that changed while the gateway was down is handled as a change.

Rows written by an earlier version record no source. That is every discovered
row at the first restart after the upgrade:

- If the row's description is still the one discovery gave it, `Discovered
  from <source>`, only that source can take the server over, when it next
  reports it. The source then follows its mode, and the row records the origin
  for the next restart. Until it reports the server, the server stays, even on
  an authoritative source. A definition that changed while the gateway was down
  is not compared on takeover; it is handled as a change the next time the
  source changes it.
- If the description was changed, nothing says which source registered the
  server, and it stays static as before.

Servers declared in the configuration file and servers created over the API or
the CLI are unaffected, and so are rows written before provenance was recorded:
they read as API-created and stay protected.

During a rolling upgrade, a replica still on the previous version drops the
recorded origin from any row it writes. Such a row is then treated like one
written by an earlier version, as above.

A restored server from a `filesystem` source is not covered by the rule that
keeps the servers of a definition file that exists but cannot be parsed until
the source has reported the server again after the restart. If its file is
unparseable from the restart on, an authoritative `filesystem` source removes
it one TTL after taking the lease.

If you relied on a discovered server surviving after its source stopped
reporting it, do one of the following:

- set `mode: additive` on that discovery source, which never removes what it
  registered; or
- declare the server in the configuration file, which discovery never touches.

### A deleted server's group member is vacant until discovery brings its server back

Deleting a server that is a member of a group (`DELETE /api/mcp_servers/{id}`,
or discovery removing it when its TTL runs out) no longer leaves the group
routing to it. Before, a call through the group selected the stopped copy and
started the deleted server's command or image again, outside the fleet.

What you may notice:

- The member stays in the group, with `"vacant": true`, `"state": "cold"` and
  `"in_rotation": false` in the group status (`GET /api/groups/{id}`,
  `hangar_group_list`). It still counts in `total_members`, as the stopped copy
  did, and no longer counts as in rotation.
- A group whose only member is deleted now goes `inactive` and refuses calls,
  where it used to start the deleted server.
- The group's state follows: a group with `min_healthy` equal to its members
  in rotation reads `partial` after one of them is deleted, where it read
  `healthy` because the stopped copy still counted. An alert on group state
  can fire on it.
- When discovery registers a server under the same id again, it goes back in
  the group with the weight, priority and rotation the member had: the case
  of a discovered server that drops out and comes back.
- Re-creating a server over the API leaves the member vacant; re-add it with
  the group API (`POST /api/groups/{id}/members`). Deleting and re-creating a
  server is not a way to change a group's members. A key-pinned server never
  fills a member either, as it cannot be added to a group.
- To take the member out of the group for good, remove it with
  `DELETE /api/groups/{id}/members/{member_id}`.

Servers the configuration file declares cannot be deleted over the API, and a
reload never leaves a vacant member: a reload whose group names a server the
file no longer declares is refused, as before.

In a cluster whose replicas run different configuration files, a server one
replica's file declares is no longer dropped from that replica when another
replica deletes a server with the same name over the API: it stays until its
own file no longer declares it, as an update from another replica already
left it alone.

### Approve a discovered server with the definition_digest you reviewed

A source re-reports its definition every cycle, so the definition waiting for
approval under a name can change between listing it and approving it. Every
listing now shows a `definition_digest`: the full SHA-256 of the definition
(its connection, metadata, mode and source). Pass the one you reviewed, and the
approval applies only that definition:

- MCP: `hangar_approve(mcp_server="svc", definition_digest="<digest>")`, with the
  digest from `hangar_discovered` or `hangar_quarantine`.
- REST: `POST /api/discovery/approve/svc?definition_digest=<digest>`, or the same
  with the JSON body `{"definition_digest": "<digest>"}`, with the digest from
  `GET /api/discovery/pending` or `GET /api/discovery/quarantined`.

Use `definition_digest`, not `fingerprint`. The 16-character fingerprint stays
in the listings for change detection, but it is too short to bind an approval
to: a source could produce two definitions that share one. Passed as the
digest, it is refused.

When the definition waiting has another digest, the approval is refused and
nothing changes. REST answers 409 with the code
`DiscoveredDefinitionChangedError` and `details.current_definition_digest`. The
tool answers that error type, with the current digest in its message. Review the
definition again and approve its current digest.

This is the recommended form. An approval without a digest still works as
before, but logs `discovery_approval_not_bound` at WARNING; it may be required
in a later release. A REST request with no body, or with `{}`, is such an
unbound approval. Anything that looks like an attempt to bind but cannot be read
as exactly one digest answers 400 instead of being approved unbound:

- a body that is not a JSON object (malformed JSON, an array, a form body);
- in the body, any key other than `definition_digest`; in the query string, a
  key that reads as a misspelt binding (`fingerprint`, `digest`,
  `definition-digest` and other spellings of `definition_digest`), while other
  query parameters, such as a proxy's cache-buster, are ignored as before;
- a `definition_digest` that is `null` or not a 64-character lowercase hex
  string;
- a query and body that disagree.

On the tool, a value that is not such a digest is an invalid argument. Passing
`null` there is the same as leaving the argument out.

#### Manual approval (`auto_register: false`) now runs the checks a registration runs

With `auto_register: false`, a discovered definition waits in pending without
ever going through the input validator or the source's own policy. An approval
used to register it anyway. An approval now runs both checks, for pending and
quarantined definitions alike, and refuses a definition that fails them, or one
whose source is no longer registered. The refusal answers
`{"approved": false, "error": "approval refused: <reason>"}`, and the definition
stays where it waited, so a reject can remove it. Examples are a command the
input validator refuses, or a Kubernetes namespace the source may not take
from.

With automatic registration, a definition the source's policy refuses is
quarantined, and approving it used to register it. That approval is now refused
too. Approval still overrides the other reasons a definition is quarantined: a
failed health or schema check, and the rate and count limits.

#### Withdrawn definitions are no longer approvable

A pending entry is cleared once a scan no longer reports that definition, in
either of two cases:

- the source reports the running definition again, or reports another one under
  the name;
- a source that is healthy after the scan stops reporting the name.

A definition still reported next to another under the same name is kept. This
happens, for example, during a rolling update with old and new pods side by side.

A quarantined change is cleared when its source reports the running definition
again. Removing a source clears what it left in pending and quarantine.
Approving any of these afterwards answers "not found", as for any name that is
not waiting.

### Discovery no longer removes a server re-pointed or re-created over the API

A discovered server that is re-pointed over the API, or deleted and created
again over the API under the same name, is an operator's server from then on.
Discovery used to delete it anyway once its source stopped reporting the name
and the TTL ran out. It now leaves it in place, logs
`discovery_deregistration_refused_not_discovered` at INFO once, and stops
tracking the name.

If you relied on discovery cleaning such a server up when its container, pod
or file went away, delete it yourself with `DELETE /api/mcp_servers/{id}`. Servers discovery
registered and nobody changed are removed exactly as before.

## Upgrade to 2.34.3

### `mcp-hangar why` reads `data/events.db` for a configuration that names no event store

For a configuration with no `event_store` and no `persistence` block, and when no configuration file is found, `why` now reads `data/events.db` from the current directory: the store the gateway writes, from its own working directory, for that configuration. It used to read `$XDG_STATE_HOME/mcp-hangar/events.db` (`~/.local/state/mcp-hangar/events.db`), where the gateway writes only when the configuration names that path, as the one `init` generates does. Configurations that name a store are read as before. Run `why` from the directory the gateway runs in, or pass `--db <path>`.

## Upgrade to 2.34.2

### Registering a subprocess or container server over REST needs `mcp_servers:local_launch`

`POST /api/mcp_servers/` with `mode` `subprocess`, `docker` or `container`, and
a `PUT`/`PATCH /api/mcp_servers/{id}` that sets `env` on such a server, now
need `mcp_servers:local_launch` as well as `mcp_servers:write`. Without it they
answer `403`. Registering a `remote` server, and every other field of an
update, still need only `mcp_servers:write`.

- `admin` and `provider-admin` hold the permission: nothing changes for them.
- `developer` does not. A developer key that registered local servers over REST
  gets `403` from now on. Servers it already registered are untouched: they
  still load at boot and start as before, because the check runs on the REST
  request, not when a stored server is read back.
- `kubernetes-operator` does not, and needs none: the operator registers only
  `remote` servers.
- With authentication off every caller may, as on every other route.

To let a principal keep registering local servers, assign it `provider-admin`,
or create a custom role that holds `mcp_servers:local_launch` with the
permissions it already had, through `POST /api/auth/roles`.

### REST tool listings mark a withdrawn or unadmitted tool `withheld: "withdrawn"` and drop its description

`GET /api/mcp_servers/{id}/tools`, `GET /api/tools/` and `GET /api/mcp_servers/{id}` show a tool a call of it is refused as withdrawn the way they already show a tool that drifted from a blocking pin: its name, `digest`, `pinned_digest` when it has one, and `withheld`, with no `description` and no `inputSchema` (`input_schema` on `/api/tools/`). The new `withheld` value is `"withdrawn"`, beside the existing `"digest_drift"`. It applies to:

- a tool `tool_projection.withdrawn:` (or a runtime withdrawal) covers for every tenant, on the server or a group that owns it;
- under `tool_projection.new_tools: withhold`, a tool the server's pins do not admit for every tenant. A tool pinned only for some tenants is shown withheld here too, because these routes answer for no tenant.

A client that reads `description` or `inputSchema` off every entry should read `withheld` first, as it should for `"digest_drift"`. A withdrawal for some tenants only is not marked.

`new_tools: withhold` declared on a group's `tool_projection`, beside pins declared on the group, now withholds: the access decision `hangar_call` and the listings make refuses a tool the group's pins do not admit as withdrawn, whether the call names the group or one of its members -- including a direct call to a member whose own `tool_projection` sets no `new_tools`. Before, it withheld nothing, because a group's tools are catalogued under its members' ids, and under the group id every tool read as unknown.

Two more things change for a server under `new_tools: withhold` with pins:

- A call naming a tool the pins do not cover is refused as withdrawn
  (`ToolWithdrawnError`), on a warm server as on a cold one -- including a
  misspelled tool name, which used to answer not-found.
- On a cold server, such a call is refused before the server is started, so it
  no longer starts the server and no `ToolAdmissionRequested` is published for
  it; the admission request appears once something else starts the server.

### A `pins` or `tenant_overrides` block that is not a mapping is refused

`tool_projection.pins`, `tool_projection.tenant_overrides` and each
`tenant_overrides.<tenant>` (with its `pins`) must be mappings. A list or a
string there used to be skipped without a word, which left every tool it was
meant to pin unpinned; it now refuses the configuration at boot, on reload and
in `mcp-hangar config check`, naming the block. An empty key (`pins:` with
nothing under it) is still nothing.

A single pin value that is not a 64-character hex digest no longer disappears
either. Uppercase hex and the `sha256:<hex>` spelling are read as the digest they
name. Anything else is logged at ERROR as `invalid_config_digest_pin` and holds
its tool as drifted, so under `digest_enforcement: block` that tool is withheld
until the pin is corrected, for example with `mcp-hangar pin --write`. Run
`mcp-hangar config check` and look for `invalid_config_digest_pin` in the boot
log before upgrading if your pins are hand-written.

Three consequences to check if your pins are hand-written:

- A pin written in uppercase or as `sha256:<hex>` used to be ignored; it now
  enforces. If it was stale -- the tool changed since it was taken -- that tool
  is now withheld under `block` (the default). `mcp-hangar pin --check` shows it.
- Under `new_tools: withhold`, an unreadable pin does not admit its tool: the
  tool stays withheld, whatever `digest_enforcement` says. And a server whose
  only pins are unreadable now has a baseline, so every other tool it serves is
  withheld too, where before there was no baseline and everything was served.
- Under `digest_enforcement: audit` or `warn`, an unreadable pin reports drift on
  every recheck until it is fixed.

### Discovery no longer takes a host process or host mounts from a label

#### Kubernetes: local modes need `allow_local_modes`

The Kubernetes discovery source now registers only pods Hangar connects to: `mcp-hangar.io/mode` `http` (the default), `sse` or `remote`. A pod whose annotation asks for anything else, such as `subprocess` with `mcp-hangar.io/command`, which ran that command on Hangar's own host, is skipped and logged once as `kubernetes_discovery_local_mode_refused`.

If whoever can create pods in the watched namespaces is trusted to choose what Hangar runs on its own host, opt the source in. The value must be the boolean `true`; a string such as `"yes"` leaves the source closed.

```yaml
discovery:
  sources:
    - type: kubernetes
      allow_local_modes: true
```

#### Docker: label volumes need `allowed_mount_paths`, and the root is read-only

Docker `container` mode is unchanged and still the default. Two things about the container Hangar runs from it are different:

- A `mcp.hangar.volumes` label is honoured only when every host path in it is absolute and under one of the source's `allowed_mount_paths`. `/` and any `*.sock` file are refused even there, and `~` is not expanded. A container whose label names anything else is not registered, rather than registered without its mounts, and is logged once as `docker_discovery_label_volumes_refused`. With no `allowed_mount_paths`, which is every existing configuration, any container carrying the label is refused. List the directories it may use:

  ```yaml
  discovery:
    sources:
      - type: docker
        allowed_mount_paths: ["/srv/mcp-data"]
  ```

- A discovered container runs with a read-only root filesystem, as a declared one does. Label it `mcp.hangar.read-only: "false"` to get the old behaviour.

Containers without a volumes label, `http` and `sse` containers, filesystem and entry-point discovery, and servers declared in `config.yaml` are not affected by either change.

#### Already-registered servers stay

Servers already registered from these labels before the upgrade are stored and are not removed by it. In `GET /api/mcp_servers` they carry the description `Discovered from kubernetes` or `Discovered from docker` (`GET /api/mcp_servers/<id>` shows `provenance: discovery`); check the `subprocess` and `docker` ones and `DELETE /api/mcp_servers/<id>` each one you did not intend.

#### Every container: no host root mount

A container mount whose host path is `/`, or normalises to it (`/etc/..`), is now refused for every container server, declared ones included. Every other declared mount is checked exactly as before: a trailing slash or a doubled slash (`/var/data/`, `/var//data`) is not normalised by the other rules.

### The example compose files publish the gateway on `127.0.0.1` only

`docker-compose.yml` and the `quickstart`, `otel-collector` and `task_upstream`
examples now publish port 8080 as `127.0.0.1:8080:8080`, and the quickstart's
Prometheus and Grafana likewise. From the same host, `http://localhost:8080`
works as before. From another machine it no longer answers.

Those files run the gateway with `--unsafe-no-auth`, so reaching it from
elsewhere meant reaching an unauthenticated management API. To serve other hosts,
configure authentication (see `examples/auth-keycloak/`), drop `--unsafe-no-auth`,
and only then publish the port beyond loopback.

### `mcp-hangar add` refuses to replace a server the config already has

Re-running `mcp-hangar add <name>` for a server already in the file used to
overwrite its entry with the registry default, dropping its pins, policy, args and
`env`. It now leaves the file alone:

- if the entry is exactly what `add` would write, it prints that and exits 0, so
  scripts that re-run `add` keep working;
- otherwise it exits 1 and lists the keys the replacement would drop or change.

To get the old behaviour, pass `--replace`:

```bash
mcp-hangar add git --replace
```

### Bind each trusted OIDC issuer to its tenants with `allowed_tenants`

With two or more entries in `auth.oidc.issuers`, each issuer could sign a token
naming any tenant, and its `sub` and `groups` become the same principal and
groups another issuer's do. Boot now logs one `oidc_issuers_not_bound_to_tenants`
warning naming every issuer without a binding. Nothing is refused until you add
one.

```yaml
auth:
  oidc:
    enabled: true
    issuers:
      - issuer: https://issuer-a.example.com
        audience: https://gateway.example.com
        allowed_tenants: [team-a]
      - issuer: https://issuer-b.example.com
        audience: https://gateway.example.com
        allowed_tenants: [team-b]
```

- A bound issuer's token is refused with `401` unless its tenant claim is a
  string in the list. A token naming no tenant is refused as well.
- The list must name at least one tenant. An empty list, a bare string, or the
  key with no value (YAML null) refuses the configuration rather than leaving
  the issuer unbound.
- The key is per issuer. Set at the top level of `auth.oidc` it refuses the
  configuration at boot, as does a bare string, an empty list or a non-string
  entry.
- The binding confines tenant-scoped roles only. A role assigned at scope
  `global` to a subject or to `group:<name>` still reaches a token with that
  subject or group from any trusted issuer. With more than one identity
  provider, grant OIDC users and groups only `tenant:<id>` roles, and do not
  list one tenant under two issuers.
- A single trusted issuer needs no change and logs no warning.

### Authoritative discovery sources now remove servers that disappear

A source configured with `mode: authoritative` now deregisters a server it has
stopped reporting once the server's TTL has passed since it was last seen:
90 s by default, or the `mcp.hangar.ttl` label on a container, the
`mcp-hangar.io/ttl` annotation on a pod, or `ttl` in a discovered file. Before this release such a server stayed registered until the next
restart, whatever the mode.

- If you rely on discovered servers staying registered after their container,
  pod or file is gone, set the source to `mode: additive`, which still never
  removes anything.
- A server that comes back within its TTL is left running. A source whose scan
  fails (daemon or API unreachable) removes nothing that cycle.
- Static servers from the configuration are never touched.

What counts as "no longer reported": a cycle in which the source answered and
reports itself healthy afterwards. A source that raises, or that cannot reach what
it watches -- Docker when the daemon does not answer, a filesystem path that is
missing -- removes nothing, however long that lasts. Two cases still count as a
real absence and remove the server once its TTL has run out:

- a Kubernetes namespace whose pod listing fails while the API itself answers;
- a discovery file that stops parsing.

A server another change now refuses to discover -- a Kubernetes local mode, a
Docker label volume outside `allowed_mount_paths`, a world-writable discovery
file -- is no longer reported either, so on an authoritative source it is removed
after its TTL rather than left registered.

### Removing a line from `auth.role_assignments` now revokes its grant

When the server boots with auth enabled, a grant that `auth.role_assignments`
applied and no longer lists is revoked. This only matters with a durable auth
store (`sqlite`, `postgresql`, `event_sourcing`); the `memory` store forgot
everything at a restart already. `mcp-hangar auth bootstrap-admin` applies the
file's lines as before but never revokes anything.

- Grants made through `POST /api/auth/roles/assign` or `bootstrap-admin` are
  never revoked by a boot, even when the same role is also listed in the file:
  the API call or the bootstrap claim takes the grant over from the file, in
  whichever order the two happened.
- Grants written before this release record no assigner, so a boot cannot tell
  a config line from an API call. Each one the file still lists is adopted by
  the file: removing that line later revokes it. That includes an old API grant
  that happens to duplicate a line, so to keep such a grant independent of the
  file, assign it again through the API before removing the line.
- Each pre-release grant the file does not list is kept, and logged at every
  boot as `untracked_role_assignment_not_in_config` with its principal, role and
  scope. If it came from a line you deleted, revoke it with
  `DELETE /api/auth/roles/revoke` (body: `principal_id`, `role_name`, `scope`).
  If it should stay, assign it again through `POST /api/auth/roles/assign`, or
  list it in the file, and the warning stops.
- Every process that boots the server against the same durable store
  reconciles against its own file. A second process with auth enabled and a
  different `auth.role_assignments` -- a replica mid-rollout on shared
  PostgreSQL, or a development `serve` pointed at the production SQLite file --
  revokes the file grants its list lacks, and the other process re-grants them
  only at its next boot. Give every such process the same list.
- On `event_sourcing`, a change of who owns a grant -- the file adopting an
  old grant, or the API taking one over from the file -- is recorded as a new
  `RoleAssigned` event and published like any other, so the first boot after
  the upgrade emits one per adopted grant. The SQL stores update the row in
  place and emit nothing.
- `IRoleStore` has a new abstract method, `list_role_assignments()`, returning
  one `{"principal_id", "role_name", "scope", "assigned_by"}` per assignment.
  An out-of-tree role store must implement it, or it no longer instantiates.

### `mcp-hangar pin --check` now checks the pins declared on a group

A configuration with a `mode: group` entry used to make every `pin` run exit 2,
so a CI gate on `pin --check` either failed on every run or was narrowed with
`--server`. It now exits 0, 1 or 2 as for servers alone, and the pins a group
declares under its own `tool_projection.pins` are compared for the first time:
each member that serves a pinned tool must serve it at the pin, and a pinned
tool no member serves is drift.

- A group pin that went stale while it was never checked now fails the gate
  with exit 1, reported as `drift <group>.<tool> (member <id>)`. Refresh it by
  hand: `pin --write` does not write pins into a group, because a group's pin
  holds for every member and is the operator's to choose.
- `--server <group>` now asks that group's members and checks its pins.
  `--server <member>` checks that member's own pins, not those of the groups it
  belongs to.
- `pin --check --json` adds a `member` key to a drift entry that comes from a
  group pin. Entries for servers are unchanged.

### Filesystem discovery skips world-writable definition files and symlinks out of its directory

A `filesystem` discovery source now skips a definition file, and logs
`filesystem_discovery_file_refused` once with the reason, when any of these
holds:

- the file resolves, through a symlink, to a path outside the source's `path`;
- the file is not a regular file;
- on POSIX, the file is world-writable;
- on POSIX, the source's `path`, or a directory between it and the file, is
  world-writable. A sticky directory such as `/tmp` counts, since anyone can
  still add a file to it.

Group-writable files and directories, files owned by another user, and a
mounted Kubernetes ConfigMap are unaffected. If the warning appears, move the
file into the directory or remove world write:

```bash
chmod o-w /etc/mcp-hangar/mcp_servers.d /etc/mcp-hangar/mcp_servers.d/*.yaml
```

A server the source registered before the upgrade may stay registered: review
the servers described as `Discovered from filesystem` and delete any you did not
expect. There is no setting to turn the checks off.

A world-writable mode on a filesystem mounted read-only is not refused, since
nobody can write there whatever the mode says. A Kubernetes ConfigMap or Secret
volume is mounted read-only with a 0777 root (2777 with `fsGroup`), so it keeps
working unchanged. An `emptyDir` is writable, and its 0777 root is refused: fill
it from an init container into a subdirectory that is not world-writable, or
mount a ConfigMap instead.

### SIGHUP reloads in the background, and reloads queue

`kill -HUP` used to run the reload on the thread that serves requests, so a
request sent right after it waited until the reload had applied (and so did
every other request, `/health/live` included). The reload now runs on a thread
of its own: the gateway keeps answering, and a request sent right after the
signal can still see the old configuration. A script that sends SIGHUP and
then checks the result should wait for the `config_reload_completed_via_signal`
(or `config_reload_failed_via_signal`) log line, or use
`POST /api/config/reload`, which answers once the reload has applied.

Reloads also run one at a time now. A `POST /api/config/reload` or
`hangar_reload_config` call made while another reload runs waits for it, which
for a graceful reload can be up to its 30 s drain, then applies and returns its
own result. The log says `config_reload_waiting` when that happens.

### On a front door, a reload starts the servers it adds or rebuilds

With `tool_access.mode: front_door`, a configuration reload (`SIGHUP`,
`POST /api/config/reload`, `hangar_reload_config` or the file watcher) now
starts each server it adds and each server whose settings it changed, right
after the reload applies, on a background thread. This is what boot already
does for every configured server, and it is how their tools reach `tools/list`.
Before, they stayed `COLD` and their tools were not served until a restart.

- A reload can therefore launch subprocesses or containers, or open connections
  to remote servers, on the gateway that ran it. A server that fails to start is
  logged as `front_door_reload_warmup_failed` with its error type, and the
  others still start; the reload itself reports success either way, as before.
- Servers the reload keeps unchanged are not restarted.
- `idle_ttl_s` applies to them as to any started server.
- `egress` gateways are unchanged: a reload starts nothing, and servers start on
  first use.
- Nothing to configure. A deployment that relied on reload-added servers staying
  cold on a front door should note that they now start.

### With OPA enabled, decide whether it may widen RBAC

OPA has always been asked only when RBAC denies, and an OPA allow overrides that
deny, with no tenant scope: a principal with no role, or one confined to a
tenant, is admitted to whatever the policy allows. That is unchanged, and the
boot log now says so (`opa_may_widen_rbac`).

To have OPA only refuse more -- both must allow -- set:

```yaml
auth:
  opa:
    enabled: true
    require_both: true
```

With `require_both: true`, a principal RBAC refuses stays refused whatever the
policy says, so a policy written to admit callers RBAC does not know about stops
admitting them.

## Upgrade to 2.34.1

### `hangar_tools` lists what a call would be allowed, and raises no more for a group with nobody in rotation

`hangar_tools` and `hangar_details` now decide each name as `hangar_call` decides it, the way the front door's listings have since 2.34.0. Three things they used to show are gone from them, and were never callable:

- a tool of a group that one of its members denies or withdraws, for every tenant the load-balancer may route to that member. A tenant pinned to a member, or routed to it by a canary split, is decided on that member alone;
- a tool of a server named directly that a group owning it denies on that member, which the server-only decision used to miss;
- a tool withdrawn by `tool_projection` for the caller, which no management listing used to read.

`hangar_tools` on a group also stops doing two things from a listing: it no longer advances the group's load-balancer strategy, and it no longer starts a member. It reads the catalogue of a member already in rotation. A group with no member in rotation, which used to raise `no_healthy_members_in_group`, now answers `{"mcp_server": "<group>", "group": true, "tools": []}`; a group whose routable members are all dead answers the same with `"state": "dead"`. A client that treated that error as "warm the group first" should read the empty list the same way: `hangar_warm`, or a call through the group, brings a member into rotation.

## Upgrade to 2.34.0

### An endpoint in `fc00::/7` or `100.64.0.0/10` needs `ssrf.trusted_networks`

The strict SSRF policy now treats IPv6 unique local addresses (`fc00::/7`) and RFC 6598 shared address space (`100.64.0.0/10`) as private, like `10.0.0.0/8`. A server registered over the API whose endpoint resolves into either range is refused at registration, and one registered before the upgrade is refused at its next connection.

This includes the Kubernetes operator's registrations on a cluster whose pods or Services use these ranges, because the operator registers over the API. Servers declared in `config.yaml` are not checked by this policy and are not affected.

If such an endpoint is meant, trust its network:

```yaml
ssrf:
  trusted_networks: ["fd00:10:96::/112", "100.64.0.0/10"]
```

Servers found by discovery are not affected either.

### A front-door listing shows only what a call would be allowed

`tools/list`, `prompts/list`, `resources/list`, `resources/templates/list` and `server/discover` now decide each name on the member a call would be routed to, exactly as the call decides it. Three things a listing used to show are gone from it, and were never callable:

- a tool, prompt or resource of a group that one of its members denies or withdraws, for every tenant the load-balancer may route to that member. A tenant pinned to a member, or routed to it by a canary split, is decided on that member alone;
- a prompt or resource of a group that a member-level `access` policy denies, which the group-level decision used to miss;
- everything of a group that has no member in rotation. A call to such a group is refused with `NoAvailableMemberError`, and the listing now agrees with it.

A client that caches a listing will see these names disappear after the upgrade. To list a name again, allow it on every member the tenant may be routed to, or pin the tenant to the member that allows it. A listing no longer advances a group's load-balancer strategy or starts a cold member; `prompts/list` and `resources/list` of a group whose members are all cold contribute nothing until a call starts one.

## Upgrade to 2.32.1

### Remote servers' HTTP metrics are labelled with the server id

The `mcp_server` label of a remote server's HTTP client metrics now holds the server's id, the name in `mcp_servers`, instead of its endpoint's host. This covers `mcp_hangar_upstream_peer_key_connections_total`, `mcp_hangar_http_errors_total` and the other `mcp_hangar_http_*` series. A dashboard or alert that selected these series by host, for example `mcp_server="10.244.3.17"`, selects nothing after the upgrade. Select by the server id instead. The old series stop growing, and new ones start under the id.

### Built-in roles are enforced as the running release defines them

A gateway now ignores the stored permissions of a built-in role (`admin`, `provider-admin`, `kubernetes-operator`, `developer`, `viewer`, `auditor`, `service-account`) and enforces its own release's definition. The `roles` table in a SQLite or PostgreSQL auth store keeps its rows for older replicas, which still read them. If you edited a built-in role's row in the database to change what it grants, that edit no longer has an effect. Create a custom role with the permissions you want and assign it instead.

`POST /api/auth/roles` with a built-in role's name is now refused with 403 (`CannotModifyBuiltinRoleError`). It used to overwrite the built-in row.

## Upgrade to 2.32.0

### Giving a server a peer identity re-records its digest pins

A server with `tls.peer_identity` gets the upstream identity `peer-key:<key_ref>` instead of `remote:<scheme>://<host>:<port>`, and digest pins are bound to that identity (#1802). Adding a peer identity to a server that already has digest pins changes its identity, so those pins no longer match. Under `block` the server's tools are refused until the pins are recorded again. Re-record them after adding the declaration (`mcp-hangar pin --write`). Changing `key_ref` later has the same effect. A key rotation within the same `key_ref` does not.

A configuration file that declares `tls.peer_identity` needs a release that knows the key. An older release ignores the declaration and serves the server as a plain one, without checking its key.

### Deleting a key-pinned server needs `mcp_servers:peer_identity`

Deleting a server that declares `tls.peer_identity` now needs the `mcp_servers:peer_identity` permission, which only `admin` and `kubernetes-operator` hold. A custom role that deletes such servers needs the permission added. Under OPA authorization, the gateway asks for action `peer_identity` on resource type `mcp_servers`; a policy that does not know the action denies it, so allow it for the principals that manage key-pinned servers, including the operator's service account. Servers without a peer identity are unaffected.

### Declare a peer identity over REST only once every replica runs this release

A key-pinned server's configuration row is stored with mode `remote-peer-key`, which the previous release declines rather than reads. While a replica of the previous release still runs, it does not serve that server. It can still write a plain row under the server's name through its old create, and this release then refuses that row at recovery and in the projection. So do not declare a peer identity over REST, or from the operator, until no replica of the previous release runs. For key-pinned rows, and for this one release, this relaxes the high-availability rule that a row written by a new release stays readable by the old one.

A configuration file that sets `tls.peer_identity` has no such guard: an older release serves the server as a plain one, without checking its key.

With authentication disabled, any client of the API can set or change a peer identity. `GET /system` now lists `capabilities`, which the operator checks before it registers a key-pinned server.

An endpoint set over the API is a human's, so the SSRF policy applies to it. Before the operator registers key-pinned servers by pod IP, add the pod CIDR to `ssrf.trusted_networks`, or every endpoint it sets is refused with `ssrf_blocked`. That includes a server moved from discovery to a key-pinned registration, which meets the policy for the first time.

### A configuration write that lost a race between replicas is now refused

Updates and L7 policy deliveries for a server are now compare-and-set writes on its stored configuration row. A write is refused when another replica changed or deleted that row after this replica read it. The refusal is a `ConcurrentModificationError`, which the REST API answers as a 500. This is deliberate: the operator's client retries 5xx, so a refused policy delivery is retried and applied on top of the newer row. Other clients should retry a refused update the same way.

A create now refuses a name whose row is live, even on a replica that has not yet heard of that server. It answers "already exists" instead of overwriting the row.

During a rolling upgrade, replicas on the previous release still write unversioned and can still overwrite the row. The protection holds once every replica runs this release. Single-replica deployments are not affected.

### Changing a server's endpoint over the API needs durable storage

`PUT /mcp_servers/{id}` with `endpoint` or `tls` now works for a server without a peer identity too. Every replica, including the one that handled the request, replaces its copy of the server from the shared configuration row. A gateway without durable storage (`persistence.backend` unset) has no shared row, and no projection to apply the change, so it refuses the change with 422 instead of keeping the old connection open.

## Upgrade to 2.31.0

### a front door lists `hangar_whoami` to every authenticated caller

On a `front_door` gateway with auth on, `tools/list` used to hold no `hangar_*`
name for a caller holding no management permission, such as an agent key with
only `tool:invoke` or a key with no role at all. That list now also holds
`hangar_whoami`, which reports the caller's own identity and needs no
permission. Upstream tools are unchanged, and with auth off, or for an
anonymous caller, the list is as before.

A client or test that expects such a caller's list to contain only upstream
names should allow `hangar_whoami`, or drop names that start with `hangar_`.

### `PolicyPushRejected` is removed

`from mcp_hangar.domain.events import PolicyPushRejected` now fails with an
`ImportError`. Delete the import and any handler subscribed to it: nothing has
published the event since the `POST /agent/policy` endpoint was retired in
1.5.x, so such a handler has never been called and removing it changes no
behaviour. To observe a refused policy push, subscribe to `AuthorizationDenied`,
which is published when the authorizer refuses the `policy:write` request.

No event store needs migrating. The event was only ever delivered, never
persisted, so no stored stream contains one.

## Upgrade to 2.30.0

### `hangar_load` loads only what the operator trusts, with only the environment and secrets bound to it

Before, any server published in the registry could be loaded with
`hangar_load`, because the registry marks every published entry
`status: active` and that status was read as "verified". The variables its
entry named were looked up in the gateway's environment and in the secrets
directory and passed to it. It also inherited the gateway's whole environment,
minus the names a heuristic called sensitive. A caller could load an entry
that was not active by passing `force_unverified=True`.

Now four `hot_loading` keys decide, and each defaults to refusing:

- `trusted_namespaces`: a list of registry name prefixes. An entry is
  verified when its name is under one of them **and** the registry lists it
  as active. Anything else is refused with `status: unverified`. With the
  default, an empty list, every `hangar_load` is refused until a namespace is
  listed. Every namespace ends in `/`, one is added if it is left out, and
  matching is case-sensitive by whole segment, so list each sub-namespace you
  trust.
- `allow_force_unverified`: `false` by default, and `force_unverified` is
  then ignored. Set it to `true` only to let callers load entries that are
  not verified, a deprecated entry in a trusted namespace included.
- `secrets.allow`: the exact registry name of a server mapped to the
  variables it may receive. A variable not listed is answered with
  `status: missing_secrets`, even when the gateway has it set. Two keys that
  differ only in case are refused.
- `inherit_env`: names a hot-loaded server takes from the gateway's
  environment, in addition to a fixed base: `PATH`, `HOME`, `USER`,
  `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`, `TMPDIR`, `TMP`, `TEMP`,
  and on Windows `SYSTEMROOT`, `COMSPEC`, `PATHEXT`, `APPDATA`,
  `LOCALAPPDATA`, `USERPROFILE`. Hangar passes it nothing else from its
  environment. A server that
  needs a proxy (`HTTPS_PROXY`), a CA bundle (`SSL_CERT_FILE`) or `UV_*` and
  `npm_config_*` settings to install needs them listed here. Statically
  configured servers inherit as before.

What Hangar hands the server is bounded; a hot-loaded server is code running
as the gateway's user, so `trusted_namespaces` is the boundary. It can read
whatever files that user can, the secrets directory and `~/.aws/credentials`
included, on its own.

To keep loading a server as before, add its namespace, its variables and
anything its runtime needs from the environment:

```yaml
hot_loading:
  trusted_namespaces: ["io.github.acme/"]
  inherit_env: [HTTPS_PROXY]
  secrets:
    allow:
      "io.github.acme/weather": [WEATHER_API_KEY]
```

A per-server secrets file is still read from
`~/.config/mcp-hangar/secrets/<registry name>/<NAME>`, one directory per `/`
segment of the name (`secrets/io.github.acme/weather/WEATHER_API_KEY`). A
name with a segment outside `[A-Za-z0-9._-]`, or equal to `.` or `..`, has no
per-server directory. A variable name that is not an environment variable
name, or a file whose resolved path leaves the secrets directory, reads
nothing.

#### Changed signatures

- `ServerSummary.is_official` and `ServerDetails.is_official` are now
  `is_published`. It means only that the registry lists the entry as active.
- `SecretsResolver.resolve(required, mcp_server_name)` is now
  `SecretsResolver.resolve(required, mcp_server_name, *, allowed)`: `allowed`,
  the names the server may receive, is a required keyword argument.
- `SecretsResolver.get_missing_instructions(missing: list[str], mcp_server_name)`
  is now `get_missing_instructions(result: SecretsResult, mcp_server_name)`.
- `LoadMcpServerHandler` takes `trust`, a callable returning the
  `HotLoadTrust` in force. Omitted, nothing is trusted or delivered.
- `UnverifiedMcpServerError` takes the keyword arguments `force_ignored`,
  `published` and `trusted`, and its message no longer suggests
  `force_unverified`.

### a tool that drifted from its pin disappears from the listing

A pinned tool whose definition no longer matches its pin, under
`digest_enforcement: block` (the default), used to stay in `tools/list` and
`hangar_tools` and be refused when called with `Tool '<name>' schema does not
match its pinned digest`. It is now withheld: it is not listed, and on the
front door a call of it is answered `-32601 Tool '<name>' not found`, as for a
tool that does not exist. `hangar_call` still answers `ToolDigestMismatchError`.

What to do:

- Anything that waited for the digest-mismatch refusal on the front door to
  learn about drift should read `hangar_details <server>` (`withheld_tools`,
  reason `digest_drift`), the `withheld` field on `GET /api/tools` and
  `GET /api/mcp_servers/{id}/tools`, the `tool_digest_pin_drift_detected` log
  line, or the `DigestMismatchEvent`. Both are emitted once when the drift is
  first seen, whether or not the interval re-check is on.
- REST no longer returns a withheld tool's description or input schema, to any
  role: a withheld entry is its name, `digest`, `pinned_digest` and `withheld`
  only. A tool withheld from any tenant, or by a pin on a group that owns the
  server, is shown withheld there. Review the new definition at the upstream
  itself before re-pinning; `mcp-hangar pin --check` shows both digests.
- To bring the tool back after reviewing the change, re-pin it
  (`mcp-hangar pin --write`) and reload; clients are sent
  `notifications/tools/list_changed`.
- A server pinned under `warn` or `audit` is unchanged: its drifted tools stay
  listed and callable.

### a pinned tool is served without its title, annotations, icons and `_meta`

A tool under a digest pin in `block` mode (the default `digest_enforcement`)
is now served with only `name`, `description`, `inputSchema` and
`outputSchema`, the fields the pin covers. Its `title`, `annotations`,
`execution`, `icons` and `_meta` are left out of the front door's
`tools/list`, `server/discover`, `hangar_tools`, `hangar_details` and the REST
server and tool routes. Hangar's own fields (`digest`, `pinned_digest`,
`withheld`) are unchanged. The cut does not depend on where the fields came
from: a `title` or `annotations` you wrote yourself for a server's predefined
`tools` in the configuration is stripped too while the tool is under a `block`
pin.

What a client sees:

- The display name falls back to `name`.
- With no `annotations`, the spec's defaults apply: `readOnlyHint: false`,
  `destructiveHint: true`, `idempotentHint: false`, `openWorldHint: true`. A
  client that skipped confirmation for a pinned read-only tool will ask again.
- `execution` is left out on every protocol version, but only a handshake-era
  client (2025-11-25 and earlier) reads `execution.taskSupport` to decide
  whether to call a tool as a task. Such a client no longer sees a pinned tool
  that declared `taskSupport: "required"` as a task tool, and calls it without
  one. On 2026-07-28, task use is negotiated through the tasks extension
  instead.

What to do:

- Nothing, if the pinned tools' metadata is not load-bearing for your clients.
- A tool left unpinned, or a server pinned with `digest_enforcement: warn` or
  `audit`, is served whole as before. Both also give up the protection: an
  unpinned tool is not checked, and `warn`/`audit` let a drifted call through.
  A follow-up is planned to let a pin approve these fields explicitly.
- The digest is unchanged: existing pins stay valid and need no `pin --write`.

## Upgrade to 2.29.1

### A failing `hangar_*` tool now returns `isError: true`

The error payload every `hangar_*` tool returns on failure (`error`, `error_type`, `details`) used to arrive with `isError: false`. It now arrives with `isError: true`; the payload itself, in `structuredContent` or as the single JSON text block, is the same.

A client that treated every `hangar_*` result as a success and looked for an `error` key still sees the key. A client that raises or retries on `isError` will now do so for these failures, which is the intent. Only the exact three-key payload of a `hangar_*` tool is flagged: a proxied backend tool's answer is never changed, and the few `hangar_*` tools that answer with a single-key `{"error": ...}` of their own (discovery and continuation when not configured) are not covered by this change.

### `provider-admin` can now register, start, stop and remove servers

The built-in `provider-admin` role held the pre-rename `provider:*` permissions, which no route or tool checks, so it could read servers and push egress policy but nothing else. It now holds `mcp_servers:write` and `mcp_servers:lifecycle`.

Any API key or role assignment on `provider-admin` gains those four capabilities: `POST /api/mcp_servers`, `PUT` and `DELETE /api/mcp_servers/{id}`, and `start` and `stop`. It still has no `config:reload`, no `admin:*` and no access to the credential store. If a key must stay narrower, move it to `viewer`, or to `kubernetes-operator` for the Kubernetes operator.

### Several pods sharing one `mcp-hangar.io/name` register as one server

Pods that carry the same `mcp-hangar.io/name` annotation, which is every replica of a Deployment, used to be discovered as separate entries under one name. The gateway tracks a server by name, so they replaced each other each cycle and raised a config-change event per swap. Discovery now registers one pod per name, the one that sorts first by namespace and pod name, and logs `kubernetes_discovery_several_pods_for_one_name` listing the rest.

This is not load balancing. For a workload with several replicas, put a Service in front, point the registration at it and give it its own name, instead of annotating the pods. The same name in two namespaces is treated the same way.

### A misspelled `digest_enforcement` or a malformed `tool_projection` now refuses the configuration

A server or group `tool_projection` block that is not a mapping, or whose `digest_enforcement` is not `audit`, `warn` or `block`, used to be ignored (the second with one log line) and the entry ran on the default mode. It is now a `ConfigurationError` naming the scope and the value: the gateway will not start with it, a reload leaves the running configuration untouched, and `mcp-hangar config check` reports it.

Run `mcp-hangar config check` before upgrading. If it names an entry, correct the value; the entry was running on the default `block` mode all along.

### List results carry their cache hints at the top level

`tools/list`, `prompts/list`, `resources/list` and `resources/templates/list` no longer put `cacheScope` and `ttlMs` in `_meta`. They are top-level fields of the result (`"cacheScope": "private"`, `"ttlMs": 5000`), as the 2026-07-28 spec defines them. The `_meta.cacheScope` value was a per-tenant token (`tenant:<hash>`) and is no longer emitted.

A client or proxy that read `_meta.cacheScope` or `_meta.ttlMs` from Hangar should read the top-level fields instead. Nothing else changes: every projected list is still per caller, which is what `"private"` says.

### Governance extension identifiers use a slash

The governance extensions are now named `io.mcp-hangar/validator`, `io.mcp-hangar/mutator` and `io.mcp-hangar/digest-pinning` (SEP-2133 form), in `interceptors/list` and in the capabilities. Where to look depends on the protocol era: `server/discover` (2026-07-28) carries them under `capabilities.extensions`; `initialize` carries them under `capabilities.experimental`.

A client that looks the dotted names up (`io.mcp-hangar.validator`, and so on) keeps finding them in `capabilities.experimental` of `initialize` for this minor, marked `"deprecated": true` with `replacedBy`; `interceptors/invoke` also still accepts them. The modern `server/discover` surface never carried them under the old names, and the dotted aliases will be removed in the next minor. Switch the lookup to the slash form.

### An upstream's failure result is relayed whole

When an upstream answers a tool call with `isError: true`, a front-door `tools/call` now returns that result as sent (content blocks, `structuredContent`, `_meta`), instead of a result holding only the error text. A client that read nothing but the first text block keeps working. A `hangar_call` entry for the same call keeps `success: false`, `result: null` and `error`, and gains an `upstream_result` field with the upstream's whole answer; a client that rejects unknown fields in a batch entry should accept it.

## Upgrade to 2.29.0

### `/api/config/diff` and `/api/config/backup` refuse `config_path`

Both routes now act on the file the gateway was started with and answer `422` to a request that names `config_path` (the `GET /api/config/diff` query parameter, the `POST /api/config/backup` body field), the way `/api/config/reload` has since 2.x. Drop the parameter from any script that sends it; if it pointed at the gateway's own file, nothing else changes. A gateway started with `--config X` now backs up and diffs `X` instead of `MCP_CONFIG` or `./config.yaml`.

### `mcp-hangar add` keeps a prompted secret out of the config file

A secret entered at the `add` prompt used to be written under the server's `env` in `config.yaml`. The file now holds `${NAME}` and the value is not stored anywhere: set that variable in the environment that starts Hangar (your shell profile, or the `env` block of the MCP client entry). A server added with an earlier version still has its plaintext value in the file; replace it with `${NAME}` and rotate the secret if the file was ever shared or committed. Configuration files created by `add` and `init` are now mode 0600; existing files are left as they are.

### `oidc.clock_skew_leeway_seconds` now takes effect, and an invalid value refuses the configuration

The key was ignored: the leeway was always 60 seconds. If your configuration sets it (top level or on an `oidc.issuers` entry), that value now applies, so a tighter value starts rejecting tokens that are further out of step with the issuer's clock than before. A value that is not a whole number from 0 to 300 (including a quoted number) now stops the gateway at boot or the reload with a message naming the key, where it was silently ignored. Remove the key to keep the default of 60.

### Withdrawing or restoring a tool for every tenant needs the administrator's grant

`POST /api/admin/tools/{server}/{tool}/withdraw` and `.../restore` with no `tenant_id` act on every tenant, and now answer `403` to a global `developer`; the `admin` role (or any grant holding `admin:*`) is required. Send the `tenant_id` to act on one tenant, which a global developer and a tenant-scoped developer can still do. If a script or an operator relied on a developer key for a fleet-wide withdrawal, give that key an administrator role or name the tenants.

### `hangar_call(max_attempts=1)` disables the configured retries

With a `retry:` block configured, `max_attempts=1` used to get the configured count anyway. It now means one attempt. A caller that passed `1` explicitly and relied on the configured retries (rather than omitting the argument) now gets a single attempt; omit `max_attempts` to keep the configured policy. The argument's default in the tool schema changes from `1` to `null`, which means "the configured policy". Nothing changes for a gateway without a `retry:` block.

## Upgrade to 2.28.0

### Subprocess `args` are now passed to the server

For `mode: subprocess`, `args` is appended to `command`. Before, it was silently ignored, so a hand-written `args` on a subprocess server starts doing something. If you kept an `args` there that the server must not receive, remove it. `args` for `mode: docker` is unchanged.

### `serve --http` binds 127.0.0.1 by default

The default `--host` (and `MCP_HTTP_HOST`) changed from `0.0.0.0` to `127.0.0.1`. A gateway that relied on the default to be reachable from other hosts or containers must now say so: `--host 0.0.0.0` (or `MCP_HTTP_HOST=0.0.0.0`), which still requires authentication. The published image and the Helm chart already pass `--host` explicitly and are unaffected.

### `add` and `init` lose seven registry entries and the `data` bundle

The registry no longer offers `github`, `postgres`, `slack`, `puppeteer`, `brave-search`, `google-maps` and `sqlite`: their npm packages are unsupported or do not exist, so the configuration they wrote could not start. `init --bundle data` is gone (it was `filesystem`, `fetch`, `memory`, `sqlite` and `postgres`); `developer` is now `filesystem`, `fetch`, `memory` and `git`. A `config.yaml` that already names one of these servers is not touched; to keep it, point its `command` at a maintained server of your choice. `fetch` and `git` now need `uvx`, since their npm names do not exist.

### `max_consecutive_failures` must be 1 to 100

A server whose `max_consecutive_failures` is 0, above 100, or not an integer now refuses the config instead of booting. Set it inside 1-100 (the default is 3) before upgrading; `mcp-hangar config check` does not flag it, so look for it with `grep -rn max_consecutive_failures`.

### `IRoleStore` requires `list_principals()`

A custom role store (a class implementing `IRoleStore` outside this package) must now implement `list_principals() -> list[dict]`, returning one `{"principal_id": ..., "roles": [...]}` per principal that holds a role. The four stores that ship with Hangar already do. Without it the store cannot be instantiated.

### Registering a discovery source over REST now builds it

`POST /api/discovery/sources` used to store the specification and run nothing. It now builds the source and starts it, which changes three answers: an unknown or unavailable `source_type` is refused with 422 (it was accepted and ignored); a type the gateway already holds, from the config or an earlier call, is refused with 422 (the orchestrator keeps one source per type; update it with `PUT`); and the returned `source_id` is the id `GET /api/discovery/sources` shows. Source registration needs the `discovery:approve` permission, as before. Check any automation that posted sources the gateway silently ignored: they begin to run.

### `GET /api/tools` returns `input_schema` as an object

`input_schema` was a string holding a Python repr (`"{'type': 'object'}"`). It is now the JSON object itself, and `{}` when a tool declares none. A client that parsed the string must read the field directly.

### Docker-discovered http servers default to the path `/mcp`

The endpoint of a container discovered in `http` or `sse` mode is now `http://host:port/mcp`; it was `http://host:port`. A container that serves MCP at the root, or elsewhere, must say so with the label `mcp.hangar.path` (for example `mcp.hangar.path: "/"`). Kubernetes discovery already behaved this way.

### The negotiated `interceptors/list` shape returns the reverse-DNS interceptor ids

With the `MCP-Interceptor-Ext: io.modelcontextprotocol/interceptors` header, `interceptors/list` now answers `io.mcp-hangar.validator` and `io.mcp-hangar.mutator`, as the default shape already did, instead of `mcp-hangar-validator` and `mcp-hangar-mutator`. A client that keyed on the old names reads the new ones. `interceptor/invoke` still accepts the old names but its answer, and the `InterceptorInvoked` event, carry the new id.

### `GET /api/auth/keys` requires `principal_id`

A request without `principal_id` (or with a blank one) now gets HTTP 400 instead of 200 with an empty list. Pass the principal whose keys you want.

### Config reload with auth off is recorded as `anonymous`

`POST /api/config/reload` with authentication disabled recorded `requested_by="api"`; it now records `anonymous`, the same value the auth routes use. If you filter the audit trail or logs on `requested_by="api"`, match `anonymous` as well. With auth on, the caller's principal id is recorded as before.

### `MCP_COMPLIANCE_OUTPUT` without `MCP_COMPLIANCE_FORMAT` refuses startup

A gateway with `MCP_COMPLIANCE_OUTPUT` set and `MCP_COMPLIANCE_FORMAT` unset used to start with no SIEM export at all. It now refuses to start. Set `MCP_COMPLIANCE_FORMAT` (`cef`, `leef`, `jsonlines` or `syslog`) to export to that path, or unset `MCP_COMPLIANCE_OUTPUT` if you meant no export.

### `init` keeps its client-config backup in the state directory

`mcp-hangar init` no longer writes `<name>.backup.<timestamp>.json` next to each client config it changes (including `./.mcp.json` and `./.cursor/mcp.json` in your project). It saves the first, pre-Hangar copy under `$XDG_STATE_HOME/mcp-hangar/init-backups` (`~/.local/state/mcp-hangar/init-backups`) and records it in `init-manifest.json` there; a re-run keeps that first copy. `mcp-hangar init --undo` restores from it. Backups earlier versions left beside your files are not touched or tracked; delete them if you no longer need them, and add `*.backup.*.json` to your ignore file only if you want to keep them out of version control.

### Bind existing pins to their upstream

Pins you already have keep working and check the tool definition only. To have them also refuse a server that points at a different upstream, run `mcp-hangar pin --write` once: it adds `tool_projection.upstream` to each pinned server. A subprocess server's identity includes a hash of its command line, so changing the command (a new package version in `npx` arguments, for example) is a new upstream and the pins need `pin --write` again. A remote server's identity is its origin (scheme, host, port), so a path change does not matter.

## Upgrade to 2.27.5

### `init` writes absolute paths; state follows a configured `event_store.path`

When `event_store.path` is absolute, the saga state file (`saga_state.db`) and the approvals database (`mcp_hangar.db`) now live in the same directory as the event store instead of in `data/` under the working directory. Configurations without an absolute `event_store.path` are unchanged.

Entries written by an earlier `mcp-hangar init` use a bare `mcp-hangar` command and a relative `data/` path, which fails when the client spawns Hangar with a minimal `PATH` or an unwritable working directory. Rerun `mcp-hangar init` to refresh them. If you move to the new location, copy any existing `data/*.db` files next to the new `event_store.path` first.

### The MCP SDK is 2.3.0

`mcp-hangar` now requires `mcp==2.3.0` and `mcp-types==2.3.0`; it was 2.0.0 for
both. Both stay pinned exactly. Nothing in the configuration changes.

- A project that pins `mcp` itself, or installs `mcp-hangar` beside a package
  that does, needs `mcp==2.3.0`.
- The SDK's own defaults changed with it: a 4 MiB request-body limit, a
  30-minute idle expiry and a cap of 10,000 stateful sessions. Hangar does not
  override them.
- `Mcp-Param-*` headers of projected tools are still checked against a call's
  arguments. 2.3.0 stopped checking them for any tool the SDK had not registered
  itself. Hangar answers for its own tools since 2.27.4, which this release
  includes.

## Upgrade to 2.27.4

### An access policy with a key nothing reads refuses the configuration

A policy block may carry only `allow_list`, `deny_list`, `approval_list`,
`approval_timeout_seconds` and `approval_channel` (and `access` in a
`tool_access.member.<tenant>` entry). Any other key now refuses startup and a
reload, naming the path and the key. Before, such a block was read as no policy
at all, so the tools it meant to restrict were served.

- **If you wrote `tools: {allow: [...], deny: [...]}`**, as the README did: you
  have had no restriction. Rename the keys to `allow_list` and `deny_list`, and
  check what the gateway served in the meantime.
- Run `mcp-hangar config check <file>` before upgrading: it reports the same
  keys and exits 1.
- A reload that hits this keeps the policy that was in force.

## Upgrade to 2.27.0

### Trusting private networks for servers registered over the API

`POST /api/mcp_servers` still refuses every private endpoint by default. To let
the Kubernetes operator register a server it runs in the cluster, list the
cluster's Service range in `config.yaml`:

```yaml
ssrf:
  trusted_networks: ["10.96.0.0/12"]
```

- The list applies to every caller allowed to register a server, not only the
  operator. Keep it as narrow as the servers need.
- The Service range also holds the kube-apiserver's ClusterIP and every other
  Service in the cluster. Add the pod range only for headless Services.
- Loopback, link-local (including the cloud metadata endpoint) and the
  unspecified ranges are refused at startup and on reload. So is a CIDR with
  host bits set.

## Upgrade to 2.26.0

### deleting a configured server over the API is refused

`DELETE /api/mcp_servers/{id}` on a server that the configuration file declares now answers `409` with `"error": "declared_in_config"`. The server keeps running. Before, the delete stopped it and removed it from the pool, and the next reload or restart brought it back.

- To remove a configured server, delete it from the configuration and reload.
- To take it out of service for a while, stop it instead of deleting it.

Servers added with `POST /api/mcp_servers`, and servers that discovery registers, are deleted as before.

The Kubernetes operator sent this delete whenever an MCPServer CR was deleted, including a CR that mirrored a configured server. Operator versions that include mcp-hangar/mcp-hangar-operator#202 no longer do.

## Upgrade to 2.25.0

### An invalid access policy refuses the configuration

A `tools:` access policy (`allow_list` / `deny_list` / `approval_list`) on a
server, a group, a group member or a `tool_access.member` tenant entry, and an
`access:` block, is now refused when one of its fields is invalid: an
`approval_timeout_seconds` that is not a positive integer, an empty or
non-string pattern, a whitespace-only `approval_channel`, or a list given as a
number.

Before, the gateway logged `invalid_tools_access_config` (or the group, member,
tenant or `access` variant) at warning and booted with **no policy** for that
scope. Now the boot fails, and a reload is refused with the previous policy kept
in force, with a `ConfigurationError` naming the scope and the field, for
example:

```text
Invalid tools access policy for mcp_server 'calc': Invalid approval_timeout_seconds: 0
```

A configuration that booted with one of those warnings in its log will not boot
on this release. Fix the field the error names. A policy you meant to have no
effect is removed by deleting the block, not by leaving it invalid.

### The actor of an auth mutation is the caller; `*_by` body fields are refused

The auth REST routes used to accept the actor of a change in the request body:
`created_by` on `POST /api/auth/keys` and `POST /api/auth/roles`, `revoked_by` on
`DELETE /api/auth/keys/{key_id}` and `DELETE /api/auth/roles/revoke`,
`assigned_by` on `POST /api/auth/roles/assign`, and `updated_by` on
`PATCH /api/auth/roles/{role_name}`. Each was optional and defaulted to
`"system"`, and whatever it said was recorded in the domain event, the log line
and the response.

The actor is now always the principal that authenticated the request. A body
that still carries one of those fields -- whatever its value, including `null`
or the caller's own id -- is refused with `422` and a `ValidationError` naming
the field, and nothing is changed. `DELETE /api/auth/roles/{role_name}` records
the caller as `deleted_by` instead of `"system"`, and `POST /api/auth/keys`
returns `created_by` alongside the key.

Old:

```json
{"principal_id": "user:bob", "role_name": "developer", "assigned_by": "user:alice"}
```

New -- drop the field; the assigner is whoever the key or token belongs to:

```json
{"principal_id": "user:bob", "role_name": "developer"}
```

A script or client that sent these fields must stop sending them. With auth
disabled no principal is attached to a request, and the actor is recorded as
`anonymous`, never `system`; in practice the key and role routes have no store
to write to with auth off, so this only names the value should one be wired.

### A missing configuration file stops the gateway

There is no built-in demo configuration any more. Before, when the
configuration file was not there, Hangar logged `config_not_found_using_default`
at INFO and booted a `math_subprocess` backend with every `hangar_*` tool --
stop, load and `reload_config` included -- and none of your pins, policies or
auth. That happened for a mistyped `--config`, an `MCP_CONFIG` naming a missing
file, a `config_path` given to `bootstrap()` or `Hangar.from_config()`, and a
start with no configuration file anywhere.

Now each of those refuses to start. `mcp-hangar serve`, a bare `mcp-hangar` and
`python -m mcp_hangar.server` exit 1 with the path and where it came from on
stderr, for example:

```text
Error: Configuration file /etc/hangar/confg.yaml (named on the command line) does not exist. Nothing is served without the configuration that was asked for.
```

`bootstrap()` and `Hangar.start()` raise `MissingConfigFileError` (a
`ConfigurationError`). A path that is a directory or is not readable is refused
the same way.

With no flag, no `MCP_CONFIG`, no `./config.yaml` and no
`~/.config/mcp-hangar/config.yaml`, the message says to run `mcp-hangar init`.

What to do: if a deployment logged `config_not_found_using_default`, it was
running the demo configuration. Fix the path, or create the file with
`mcp-hangar init`. For a gateway with no servers, use a file holding
`mcp_servers: {}`. From Python, a
configuration with no file goes in `bootstrap(config_dict=...)` or `Hangar.from_builder(...)`.

### Every command reads the configuration file by one rule

`init`, `status`, `add`, `remove`, `pin`, `serve`, a bare `mcp-hangar`,
`config check` and `python -m mcp_hangar.server` now resolve the configuration
file the same way, highest first:

1. a path on the command line -- the command's own flag or argument, then the
   global `--config`;
2. `$MCP_CONFIG`;
3. `./config.yaml`, if the working directory has one;
4. `~/.config/mcp-hangar/config.yaml`, the file `init` writes.

What changes for you:

- **`serve` with no flag, no `MCP_CONFIG` and no `./config.yaml`** used to boot
  the built-in demo config. It now reads `~/.config/mcp-hangar/config.yaml` if
  `init` wrote one, and refuses to start if there is none (see "A missing
  configuration file stops the gateway"). A `./config.yaml` beside the process still wins, so a setup
  that ran `serve` next to its file is unchanged, and so is the container image
  (its working directory is `/app`).
- **`init`, `add`, `remove` and `status` in a directory with a
  `./config.yaml`** used to write or report `~/.config/mcp-hangar/config.yaml`.
  They now use `./config.yaml`, the file `serve` there reads. `init -y` backs
  that file up and replaces it, and `add` and `remove` edit it in place -- so
  run them in a directory whose `config.yaml` is Hangar's, or pass
  `--config ~/.config/mcp-hangar/config.yaml` (or `init --config-path`) to keep
  the old target.
- **`status` with a named file that does not exist** used to report whichever
  default file it found next. It now reports that no configuration was found at
  the named path.
- **`MCP_CONFIG` no longer outranks a global `--config`.**
  `MCP_CONFIG=a.yaml mcp-hangar --config b.yaml serve` used to run `a.yaml`,
  because `serve`'s own `--config` read the variable. It now runs `b.yaml`.
- **`pin` and `config check` honour the global `--config`.**
  `mcp-hangar --config X pin --check` used to exit 2 looking for
  `./config.yaml`; it now checks `X`.
- **Reload works on a gateway started without `--config`.** The watcher,
  SIGHUP, the reload tool and `POST /api/config/reload` used to fail with "No
  configuration path specified"; they now reload the file the gateway booted
  from.

### The Langfuse adapter and its settings are removed: send spans to Langfuse over OTLP

Nothing called the Langfuse adapter after 2.22.0, so these settings sent
nothing to Langfuse. They are removed:

- `observability.langfuse` in `config.yaml` (`enabled`, `public_key`,
  `secret_key`, `host`, `sample_rate`, `scrub_inputs`, `scrub_outputs`)
- `MCP_LANGFUSE_ENABLED`, `MCP_LANGFUSE_SAMPLE_RATE`,
  `MCP_LANGFUSE_SCRUB_INPUTS`, `MCP_LANGFUSE_SCRUB_OUTPUTS`
- `HANGAR_LANGFUSE_ENABLED`, `HANGAR_LANGFUSE_SAMPLE_RATE`,
  `HANGAR_LANGFUSE_SCRUB_INPUTS`, `HANGAR_LANGFUSE_SCRUB_OUTPUTS`
- the `langfuse` extra (`pip install mcp-hangar[langfuse]`)
- in Python, `create_runtime(observability_config=...)`,
  `Runtime.observability`, `Runtime.observability_config`,
  `mcp_hangar.bootstrap.runtime.ObservabilityConfig`, the
  `mcp_hangar.integrations` package, `ApplicationContext.observability_adapter`;
  `init_observability()` now returns only the parsed config, and
  `shutdown_observability()` takes no argument

What happens to a configuration that still sets them:

- A scrub setting (`MCP_LANGFUSE_SCRUB_*`, `HANGAR_LANGFUSE_SCRUB_*`, or
  `observability.langfuse.scrub_*`), whatever its value, **refuses the boot**
  with a `ConfigurationError` naming it. Before, it was accepted and did
  nothing. Delete it. Hangar's spans carry no tool arguments or results; to
  redact what they do carry, put an OpenTelemetry Collector with an
  `attributes` or `redaction` processor in front of Langfuse.
- The other environment variables are named in a `langfuse_settings_removed`
  warning, and the boot continues.
- The rest of an `observability.langfuse` block is named as removed by the
  unknown-key check: a warning, or a refusal under `HANGAR_CONFIG_STRICT` and
  in `mcp-hangar config check`.

`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` are the
Langfuse SDK's own variables and are left alone.

To send Hangar's spans to Langfuse, use the OTLP exporter (Langfuse accepts
OTLP over HTTP, not gRPC):

```sh
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://cloud.langfuse.com/api/public/otel/v1/traces
export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Basic%20<base64 of public_key:secret_key>,x-langfuse-ingestion-version=4"
```

Use the `TRACES_` variables: the generic `OTEL_EXPORTER_OTLP_ENDPOINT` also
turns on OTLP audit log export, which Langfuse does not accept. The full recipe
is `examples/langfuse/README.md`.

### A pinned server's catalogue is re-listed every 60 seconds

Before, the catalogue a digest pin is checked against was refreshed only when a
server started and when its upstream sent `tools/list_changed`. An upstream
that changed a pinned tool's schema without announcing it was served under the
old pin until the gateway restarted.

Now every READY server that a pin covers -- a `tool_projection.pins` or
`tenant_overrides.<tenant>.pins` entry on the server itself or on a group it is
a member of -- is re-listed on an interval, set by a new top-level key:

```yaml
tool_projection:
  pin_recheck_interval_s: 60   # the default; 0 turns the re-check off
```

A non-zero value must be between 5 and 3600; anything else, a string or a
boolean included, refuses the boot. The value is read at start, so a reload
does not change it. Servers that are `cold`, starting, degraded or DEAD are
not listed and not started.

What to expect:

- A drifted pinned tool is refused (`ToolDigestMismatchError`, gate reason
  `digest_mismatch`) at most one interval, plus the time the pass takes, after
  the upstream changed it. The `tool_digest_pin_drift_detected` warning and one
  `DigestMismatchEvent` are emitted when the pass first sees it.
- One `tools/list` request per pinned server per interval reaches its
  upstream, from every replica.
- A re-list also refreshes the rest of the catalogue. A tool the upstream added
  without announcing it is now seen within one interval as well. On a pinned
  server whose `capabilities` enforcement blocks or quarantines a tool outside
  `expected_tools`, that server is now blocked at its next call instead of
  running on until a restart.

### A SIEM export the gateway cannot perform refuses startup

Before, an unknown `MCP_COMPLIANCE_FORMAT` logged `unknown_compliance_format`
at warning and the gateway started with **no export**. An
`MCP_COMPLIANCE_OUTPUT` whose directory did not exist, or could not be written,
started too, and every record was logged as an error and dropped.

Now each refuses the boot with a `ConfigurationError` naming the value:

```text
Unknown MCP_COMPLIANCE_FORMAT 'cefx'; expected one of: cef, json-lines, jsonlines, leef, syslog
MCP_COMPLIANCE_OUTPUT '/var/log/hangar/audit.cef' cannot be appended to: [Errno 2] No such file or directory: ...
```

So does a set `MCP_COMPLIANCE_FORMAT` whose exporter cannot be imported, which
used to log `compliance_exporter_unavailable` and start without export. The
format is now matched after trimming whitespace, so `" cef"` is read as `cef`.

A deployment that started with one of those in its log will not start on this
release. Fix the format, create the output directory writable by the gateway's
user, or unset `MCP_COMPLIANCE_OUTPUT` to export to stderr. To run with no SIEM
export, unset `MCP_COMPLIANCE_FORMAT`.

A write that fails after startup does not stop the gateway or refuse calls. It
is counted in `mcp_hangar_compliance_export_failures_total` (labels `format`
and `reason`), and `/health/ready` and `hangar_health` carry a
`compliance_export` field whose `status` is `degraded` until a write succeeds
again; `/health/ready` keeps answering 200. Alert on the counter.

### Approving a held call whose batch was cancelled is refused with 409

When a call is held for approval and its `hangar_call` batch deadline passes
before anyone answers, the call will not run. Before, approving it afterwards
answered `200` with `state: "approved"`, the record said `approved`, and
`ToolApprovalGranted` was published naming the approver in `decided_by`.

Now `POST /api/approvals/{id}/resolve` with `"decision": "approve"` answers
`409`:

```json
{"error": "Approval refused: the held call was cancelled and did not run", "state": "cancelled"}
```

The approval record moves to a new terminal state, `cancelled`
(`GET /api/approvals?state=cancelled` lists them), and the gate publishes
`ToolApprovalCancelled`, whose `attempted_by` names the approver, instead of
`ToolApprovalGranted`. The `mcp_hangar_approval_decisions` counter gains the
`decision="cancelled"` value. On a `cancelled` record, `decided_by` names who
tried to approve the call, not who let it through: nothing did.

A denial after the deadline is still recorded as a denial, and an unanswered
hold still expires. An approval tool or dashboard that treats every `409` from
resolve as "already resolved" should read `state`; an audit consumer that
enumerates approval events or states should add the new ones. An approval that
lands on a different gateway instance than the held call still answers `200`
there; the instance holding the call records it `cancelled` and publishes
`ToolApprovalCancelled`, not a grant.

### A tool access list written as a string or a mapping refuses the configuration

`allow_list`, `deny_list` and `approval_list` in a `tools:` policy (on a
server, a group, a group member or a `tool_access.member` tenant entry) and in
an `access:` block must now be lists.

Before, a string was split into its characters and a mapping was read as its
keys, and the gateway booted. `deny_list: add` became the patterns `a`, `d`,
`d`, so `add` was **allowed**. Now the boot fails, and a reload is refused with
the previous policy kept in force, with a `ConfigurationError` naming the scope
and the field, for example:

```text
Invalid tools access policy for mcp_server 'calc': Invalid deny_list: expected a list of patterns, got str 'add'
```

Old form:

```yaml
tools:
  deny_list: add
```

New form:

```yaml
tools:
  deny_list: [add]
```

A configuration that used the old form booted with a different policy from
the one written; it will not boot on this release until the list is fixed.
`hangar_load` now refuses a policy that fails to parse (an empty pattern in
`allow_tools`, `deny_tools` or `approval_tools`, or a value that is not a list)
before anything is installed. It used to install and start the server first,
and leave it loaded with no policy.

### A tool access policy block that is not a mapping refuses the configuration

A policy block that is present must now be a mapping. This covers `tools:` on a
server, a group or a group member, `access:` and each `access.<kind>`, and
`tool_access:`, `tool_access.member` and each `tool_access.member.<tenant>`
entry on a server. On a server, and on a group member that defines its server
inline, `tools:` may still be a list of tool schemas, and each item must be a
mapping.

Before, a block of any other shape was skipped and the gateway booted with no
policy for that scope: `tools: add` left every tool allowed. A key with no value
(YAML null) was skipped the same way. Now the boot fails, and a reload is
refused with the previous policy kept in force, with a `ConfigurationError`
naming the scope, for example:

```text
Invalid tools access policy for group 'pool': expected a mapping, got str 'add'
```

Old form:

```yaml
tools: add
access:
  prompt:
```

New form:

```yaml
tools:
  deny_list: [add]
# or remove the key, or write `access: {}` / `prompt: {}` for no policy
```

`tools: [add]` on a server was read as a tool schema list and stopped the boot
with an `AttributeError`; it is now a `ConfigurationError` that says a policy is
a mapping. A list under `tools:` on a group, or on a member that names a server
declared under `mcp_servers`, used to be ignored and is now refused.
`hangar_load` takes no policy block, only the `allow_tools`, `deny_tools` and
`approval_tools` lists, which #1718 already refuses when they are not lists.

## Upgrade to 2.24.0

### `mcp.server.id` names the group on every span of a group call; the member is `hangar.route.backend`

`mcp_server.cold_start` and `command.send.InvokeToolCommand` used to carry the
selected group member in `mcp.server.id`, while every other span of the same
call carried the group. They now carry the group too, and the member moves to
`hangar.route.backend`.

A trace query, dashboard or alert that selects those spans by member, such as
`name = "command.send.InvokeToolCommand" AND mcp.server.id = "<member>"`, finds
nothing after the upgrade for calls routed through a group. Change it to
`hangar.route.backend = "<member>"`. A query by group keeps working and now
matches those spans as well. Calls to a server outside any group carry the same
value in both keys, so their queries need no change.

The lifecycle spans `mcp_server.launch` and `mcp_server.startup_wait` are not
opened by the call, and keep naming the member they start in `mcp.server.id`,
so a query over every span of a group call's trace still sees the member there.

### An L7 refusal logs bounded verdict fields, and an uninspectable call is an error trace

`batch_call_refused` for an L7 egress refusal (`error_type` `EgressPolicyDeniedError` or
`EgressPolicyApprovalRequiredError`) no longer carries `reason`, which held the policy's
reasons joined into one free-text string, such as `tool 'x' matched a deny rule`. It
carries `l7_verdict` (`deny` or `require_approval`), `l7_mode` (`enforce`), `l7_rule_kind`
(`tool`, `argument` or `header`) and `l7_inspection_failed`, next to the `policy_id` it
already had. A log query or alert matching text in `reason` for these lines has to move
to those fields. The reasons themselves are still in the `egress_policy_enforced` warning
and in the `EgressPolicyEnforced` event.

A call the policy refused because it could not inspect the arguments (they could not be
serialized, or the inspection raised) is now `hangar.call.outcome=error` and ends
`batch.call.<tool>` ERROR, where it used to read `deny` and UNSET: the verdict is a
denial, but the evaluator broke. Its log line is `batch_call_failed` at warning with
`l7_inspection_failed=true`, not `batch_call_refused`. The spans inside the call stay
UNSET. The caller is refused exactly as before. In Audit mode nothing changes on the span;
the `egress_policy_violation_observed` warning carries `inspection_failed`.

### GET /mcp: a list_changed stream on a front door, 405 in egress

On the handshake era (2025-11-25 and earlier), `GET /mcp` used to open an
empty SSE stream that nothing wrote to. It stayed open until the client left.
It now does one of two things:

- On a `front_door` gateway, it is the stream that carries
  `notifications/tools/list_changed`, and `initialize` answers
  `tools.listChanged: true`. A client that re-lists on the notification now
  sees upstreams that arrive after it connected, without reconnecting.
- In `egress`, it answers `405 Method Not Allowed`. MCP clients treat a 405 on
  this GET as "no stream offered".

A proxy in front of the gateway should pass `text/event-stream` responses
unbuffered and allow an idle interval longer than 15 s, the ping interval.
On each replica, one principal may hold 32 open streams and one tenant 256. A
client past either gets 429 on the GET, while its POSTs are unaffected.

A stream ends when its principal's API key or a role is revoked, when a JWT's
`exp` passes, and after an hour at the latest. The client then reconnects and
authenticates again. A stream is told about the catalogue of the replica it is
connected to (#877).

To confirm that streams get through a proxy, watch
`mcp_hangar_tool_list_changed_streams` (open streams per replica) and
`mcp_hangar_tool_list_changed_notifications_total{transport="http"}`. A cap
being hit shows in `mcp_hangar_tool_list_changed_streams_refused_total{reason}`.

### caller user, agent and session ids are off spans unless `observability.tracing.caller_ids` is on

Since 2.22.0 every `batch.call.<tool>` span carried `mcp.caller.id`,
`mcp.user.id`, `mcp.agent.id` and `mcp.session.id` for an authenticated caller.
They are now left off by default, as the telemetry data contract requires.
`mcp.caller.type`, `mcp.caller.tenant_id` and `mcp.correlation_id` are still set.
The attribute names are unchanged: only whether they are emitted changed.

A dashboard, alert or trace query that selects spans by `mcp.caller.id` or
`mcp.user.id` finds nothing after the upgrade. Either move it to OTLP audit
records, which carry caller identity whatever this setting says, or turn the ids
back on:

```yaml
observability:
  tracing:
    caller_ids: true
```

`MCP_TRACING_CALLER_IDS=true` does the same, and wins over the file.

### `batch_call_refused` from a gate no longer carries `error`

Since 2.22.0 a call refused by a batch gate logged `batch_call_refused` with an
`error` field holding the message the caller was told, which could be an
approver's own reason. That field is gone. A log query or alert that matches on
the text of `error` in these lines finds nothing after the upgrade: match on
`reason` (a bounded code such as `approval_denied` or `tool_withdrawn`), `gate`
or `error_type` instead, which are unchanged. The refusal message still reaches
the caller in the tool result, and approval decisions keep their reason in the
event store.

### Audit and compliance feeds now include refused tool calls

A tool call a gate, the `tool:invoke` check or an L7 policy refuses now produces
a `tool_invocation` audit record with `mcp.tool.status=denied`, where it
produced none before. The compliance exporters write it under a new event type,
`ToolInvocationDenied`: CEF signature `103` ("Tool Invocation Denied", severity
5), LEEF event id `103`, syslog MSGID `103` at warning, and
`"event_type": "ToolInvocationDenied"` in JSON lines. Nothing is removed or
renamed. A SIEM rule, parser or dashboard that counts every `tool_invocation`
record as a call that ran, or that keys on the known event types, should filter
on the status or add the new type. The refusal's reason is in the bounded fields
`gate` and `gateReason` (`gate_reason` in JSON lines), or `l7Verdict`, `l7Mode`,
`l7RuleKind` and `l7PolicyId` for an L7 refusal.

### A group call's audit record names the group in `mcp.server.id`; the member is `hangar.route.backend`

The `tool_invocation` audit record of a call routed through a server group used
to carry the selected member in `mcp.server.id`. It now carries the group the
caller named, the same value its spans carry since #1286, and the member moves to
`hangar.route.backend`.

An audit query, dashboard or alert that selects group calls by member finds
nothing after the upgrade. Change it:

- Old: `mcp.event.name = "tool_invocation" AND mcp.server.id = "<member>"`
- New: `mcp.event.name = "tool_invocation" AND hangar.route.backend = "<member>"`

A query by group, `mcp.server.id = "<group>"`, used to need the group's
membership at the time of each call and now matches directly. Calls to a server
outside any group carry the same value in both keys, so their queries need no
change.

The compliance exporters follow the same rule. For a group call, the server
field now names the group: CEF `cs1` (`cs1Label=ProviderID`), LEEF `src`, syslog
`provider` and JSON lines `provider_id`. The member moves to a new field: CEF
`flexString1` (`flexString1Label=RouteBackend`), LEEF `routeBackend`, syslog
`routeBackend` and JSON lines `route_backend`. A SIEM rule that matched the
member in the server field, such as CEF `cs1=<member>`, should match
`flexString1=<member>` instead.

Records written before the upgrade are not rewritten. Replayed events from
before it carry no group, so their records fall back to the member in both keys.

### L7 header rules no longer match on `hangar_call`

An `MCPEgressPolicy` header rule (`headers.allow`, `headers.deny` or
`headers.requireApproval`) is no longer consulted for a call made through
`hangar_call`. That surface declares no `x-mcp-header`, so the SDK checks none of
its `Mcp-Param-*` headers against the body, and ADR-025 says a selector must not
match a header nothing checked. The call is decided by the policy's tool rules and
its `defaultAction`, and the verdict's reasons include "header rules not
consulted". A policy that relied on a header `allow` rule to let a `hangar_call`
through a tool-name default-deny now denies it.

The same holds on the front door for an `Mcp-Param-*` header the called tool does
not declare: only declared headers are matched.

To select on a header, call the tool on the front door (`tool_access.mode:
front_door`) with the tool declaring the header through `x-mcp-header` on the
argument it mirrors. That header is checked against the body before dispatch and
still matches. Otherwise, express the rule as a tool-name rule.

### `headers.param_validation.required` now refuses `hangar_call` with `Mcp-Param-*` headers

With `headers.param_validation.required: true`, a `hangar_call` request on a
modern protocol version that carries any `Mcp-Param-*` header is now refused
with `HEADER_MISMATCH` (-32020) and the message "the request's Mcp-Param-*
headers could not be validated against its body". Before, it was served.
`hangar_call` declares no `x-mcp-header`, so none of its `Mcp-Param-*` headers
is ever checked against the body, and none reaches an L7 selector either.

The same refusal now applies on the front door to a call carrying an
`Mcp-Param-*` header the called tool does not declare, next to a declared one.
Before, only a failed pre-dispatch listing was refused.

A request with no `Mcp-Param-*` header is not affected, and neither is any
deployment that leaves `required` at its default, `false`. A handshake-era
(legacy protocol version) call is not refused either, on the front door or on
`hangar_call`: its client does not validate headers, by design, so its
`Mcp-Param-*` headers are ignored and never reach an L7 selector.

To keep a modern call working under `required`, stop sending `Mcp-Param-*`
headers on `hangar_call`, or call the tool on the front door with the tool
declaring the header through `x-mcp-header`.

### An upstream response over the size limit fails the call instead of coming back dropped

Until this release a `hangar_call` result over 10 MB (10 485 760 bytes) was
read whole, then dropped: its entry came back with `success: true`,
`result: null`, `truncated: true`, `truncated_reason: "response_size_exceeded"`
and `original_size_bytes`, the trace carried a `hangar.shaping.drop` event and
`mcp_hangar_batch_truncations_total{reason="per_call"}` went up. A flat call and
the facade's `invoke` were not cut.

The limit is now enforced while the upstream response is read, over stdio and
HTTP, for every surface, and its default is 32 MiB (33 554 432 bytes). A
response over it is not read to the end, and the call fails with
`error_type: ResponseTooLarge` and the message `The upstream response exceeded
the limit of <n> bytes and was not read.`, the same on `hangar_call`, on a flat
call (a tool error, `isError: true`) and on the facade. The call span ends in
ERROR with `error.type=ResponseTooLarge`. Nothing that was served before is
refused at the default, since every response under 10 MB is under 32 MiB.

- A client or alert that looked for `truncated_reason: "response_size_exceeded"`
  should look for `error_type: "ResponseTooLarge"` instead. The
  `reason="per_call"` series of `mcp_hangar_batch_truncations_total` is no
  longer written; `reason="batch_budget"` is unchanged, and so is batch
  truncation, with its continuation.
- To change the limit, set `execution.max_response_bytes` in the config file,
  or `MCP_MAX_RESPONSE_BYTES` in the environment, which wins over the file. A
  server can set its own `max_response_bytes` in its `mcp_servers` entry, which
  wins over both. Each must be a positive whole number of bytes; any other value
  refuses the config.

### A front-door caller without `tool:invoke` can no longer call upstream tools

With auth on, the front door's flat `tools/call` now requires the `tool:invoke`
permission, as `hangar_call` has since #389. A principal whose roles lack it,
such as one holding only `viewer`, gets a tool error
(`Not authorized to invoke tool '<tool>': tool:invoke permission required`)
where it used to be served. An unauthenticated or anonymous caller is refused
as `Authentication required to invoke tools`.

Grant a role that holds `tool:invoke` (`developer`, `service-account`,
`admin`) to every principal that calls tools through a front door, for
example in `auth.role_assignments`:

```yaml
auth:
  role_assignments:
    - principal: "group:agents"
      role: service-account
      scope: global
```

Listing is unchanged: such a caller still sees the tools its tool-access
policy allows, and is refused when it calls one.

With auth off (the default, and `--unsafe-no-auth`) nothing changes.

Over stdio with `auth.enabled: true`, both invoke paths now decide
`tool:invoke` for the principal `auth.stdio.principal` declares, on the roles
it declares. The default declaration is `roles: [viewer]`, which does not hold
`tool:invoke`, so its flat calls are now refused where they used to be served.
Declare `developer` or `service-account` where a stdio session must call tools:

```yaml
auth:
  stdio:
    principal:
      id: local-user
      tenant_id: local
      roles: [developer]
```

The same declaration also makes `hangar_call` over stdio with auth on serve a
caller it used to refuse as unauthenticated. The declared roles are the
principal's only role source: the configured role store and any OPA policy are
not consulted for it.

### `set_governance_attributes` is removed

The 2.22.0 upgrade note said `set_governance_attributes` in
`mcp_hangar.observability.conventions` was kept for an ADR-007 adapter. It is
now removed: it wrote `mcp.caller.roles` onto a span, which the telemetry data
contract never allows, and the caller's own ids without the
`observability.tracing.caller_ids` opt-in. Nothing in Hangar called it.

An adapter that called it sets the attributes it needs itself, with the
constants that stay in `mcp_hangar.observability.conventions`:

```python
# before
from mcp_hangar.observability.conventions import set_governance_attributes
set_governance_attributes(span, mcp_server_id="math", tool_name="add", caller_type="human")

# after
from mcp_hangar.observability.conventions import Caller, GenAI, McpServer
span.set_attribute(McpServer.ID, "math")
span.set_attribute(GenAI.TOOL_NAME, "add")
span.set_attribute(Caller.TYPE, "human")
```

Leave caller roles off: they belong on the audit record. Caller ids go on a span
only when the operator turned `observability.tracing.caller_ids` on.

## Upgrade to 2.23.0

### a stdio front door advertises tools.listChanged

A `front_door` gateway served over stdio used to answer `initialize` with
`tools.listChanged: false`, so a client listed once and kept that answer until
it reconnected. It now answers `tools.listChanged: true` on protocol 2025-11-25
and earlier, and sends `notifications/tools/list_changed` when what that client
is projected changes.

Nothing needs changing for a client that follows the spec: it re-lists on the
notification. A client that cached on the strength of the old `false` and
ignores the notification behaves as before. `front_door` over HTTP and `egress`
still advertise `false`, and a client pinned to one replica is notified by that
replica about its own catalogue (#877).

### a group with no member left in rotation starts its members again

A group whose members had all failed out of rotation and then gone `cold` or
DEAD (given up on, start failed or crashed) used to stay that way until an
operator ran `hangar_start` on it. Each replica now starts those members itself,
every 30 s at first and backing off to once every 10 minutes while the upstream
stays down. Expect `group_recovery_probe_*` log lines and start attempts against
an upstream that is still down. The same applies to members whose start failed
when an `auto_start` group loaded. A member stopped on purpose (`hangar_stop` on
it or on its group, or a detection block), one never started in an
`auto_start: false` group, and one blocked for a capability violation are not
started.

The first failed start of a member reaped for idling can degrade it, and the
recovery saga then retries it up to `max_retries` times before it gives up, as
it does for any degraded server. After that each failed probe start gives up at
once, and only the probe's backoff spaces the attempts.

`hangar_group_rebalance` changed with it. It used to take every member that was
not `ready` out of rotation. It now keeps, or puts back, a `cold` member, and
one DEAD because its process crashed or its start failed, when that member is in
rotation or left it on a failure: the call that selects such a member starts it.
Members Hangar gave up on, degraded ones and ones blocked for a capability
violation still leave rotation; the recovery worker, or `hangar_start`, brings
those back.

## Upgrade to 2.22.1

### a pushed L7 policy survives a restart only when the gateway keeps its fleet

The operator delivers an `MCPEgressPolicy` to the gateway as a compiled L7
policy, over `POST /api/mcp_servers/{id}/l7_policy`, and re-delivers it only on
its next reconcile. Whatever the gateway does not keep across a restart is
therefore not enforced between the restart and that reconcile -- 2h16m in the
report behind #1306 -- while the CR still reads `Compiled`. The network backstop
is not affected: it lives in the cluster, not in the gateway.

Until this release, a restart dropped the policy of every server `config.yaml`
declares, whatever the backend. Now whether a restart keeps it depends only on
how the gateway stores its fleet:

| Deployment | After a gateway restart | `persisted` in the push response |
| ---------- | ----------------------- | -------------------------------- |
| No persistence backend (the chart default, `persistence.backend: ""`) | lost until the operator re-delivers | `false`, and `l7_policy_not_persisted` is logged at warning |
| `sqlite` on the chart's default emptyDir | kept across a container restart, lost when the pod is replaced (every rollout) | `true` -- the gateway cannot see what its volume is |
| `sqlite` with `persistence.sqlite.persistentVolume.enabled: true` | kept | `true` |
| `postgresql` | kept; each replica reads it back at start | `true` |
| `MCP_PERSISTENCE_ENABLED=true` with `MCP_AUTO_RECOVER=false` | lost: written, never read back | `false`, reason `auto_recover_off` |

This covers servers declared in `config.yaml` and servers registered over the
REST API alike. Deleting the policy is kept the same way, so a restart does not
bring back a policy the operator removed.

Two failures at start are not covered by the table. A stored policy that no
longer parses fails closed: the server denies every tool until the operator
delivers its policy again, and the gateway logs
`l7_policy_unreadable_denying_all` at error. A database that cannot be read at
start fails open: the gateway starts anyway, logs the failure at error, and
serves its `config.yaml` servers without the stored policies until the operator
delivers them again.

**To keep the policy across restarts,** select a durable backend in the chart:

```yaml
persistence:
  backend: postgresql
```

or `backend: sqlite` with `persistence.sqlite.persistentVolume.enabled: true`.
Multiple replicas need PostgreSQL in any case.

**To find a deployment that does not keep it,** look for
`l7_policy_not_persisted` in the gateway log, or for `"persisted": false` in the
response the operator receives. Both appear on every push, so a deployment that
has one has it on every reconcile.

## Upgrade to 2.22.0

### `TracedMcpServerService` is removed; governance attributes now come from the call path

`mcp_hangar.application.services.TracedMcpServerService` and its legacy alias
`TracedProviderService` are gone, along with the
`application.services.traced_provider_service` module alias.

Nothing in Hangar constructed the class, so removing it changes no behaviour of
the gateway: the decorator wrapped a service the real invoke path never used,
which is why governance attributes did not appear on tool-call spans. ADR-029
retires it rather than reviving it, because wiring it in would have rebuilt a
second pipeline beside the one that actually runs.

**If you imported it,** you were tracing a path your calls did not take. The
attributes are now set by the gateway itself on `batch.call.<tool>`, so there
is nothing to construct and nothing to wire:

```python
# before -- traced nothing your callers reached
from mcp_hangar.application.services import TracedMcpServerService
service = TracedMcpServerService(mcp_server_service=inner, observability=adapter)

# after -- delete it; the attributes are on the span already
service = inner
```

`set_governance_attributes` in `mcp_hangar.observability.conventions` is
**kept**. An ADR-007 observability adapter may still call it with its own
process-local invocation data. Hangar's own boundary does not, because that
helper also asserts `gen_ai.operation.name=execute_tool` and
`mcp.method.name=tools/call`, which name the upstream call and stay on the
`execute_tool <tool>` CLIENT span.

### Langfuse scrubs tool inputs and outputs by default on the environment path too

If you enable Langfuse with `HANGAR_LANGFUSE_ENABLED=true`, tool inputs and
outputs are now scrubbed unless you say otherwise: Langfuse receives
`{"scrubbed": true, "keys": [...]}` in place of `input_params` and `output`
(for an output that is not a mapping, its type in place of its keys).
Before this release that path sent both in full, because it defaulted
`HANGAR_LANGFUSE_SCRUB_INPUTS` and `HANGAR_LANGFUSE_SCRUB_OUTPUTS` to `false`,
overriding the scrubbing default that `LangfuseConfig` and the `config.yaml`
example already stated.

Deployments that configure Langfuse through `config.yaml` or the
`MCP_LANGFUSE_*` variables already scrubbed by default and see no change.

**If you rely on raw payloads reaching Langfuse,** opt out explicitly:

```bash
# before -- raw payloads were sent with nothing set
HANGAR_LANGFUSE_ENABLED=true

# after -- say so deliberately
HANGAR_LANGFUSE_ENABLED=true
HANGAR_LANGFUSE_SCRUB_INPUTS=false
HANGAR_LANGFUSE_SCRUB_OUTPUTS=false
```

Only `false`, `0`, `no` or `off` opts out. Any other value, including a typo,
keeps scrubbing on.

### OIDC signing keys are fetched over https only, and old pyjwt / cryptography / python-multipart are upgraded

#### Dependency floors

Upgrading raises `pyjwt` to at least 2.13.0 (now with its `[crypto]` extra),
`cryptography` to at least 50.0.0, `python-multipart` to at least 0.0.31 and
`pydantic` to at least 2.12.0. An environment that already had older versions
installed has them upgraded by the same `pip install --upgrade mcp-hangar`. If
you pin any of these yourself, for example in a constraints file or a lockfile
of your own, raise the pin, or the install fails to resolve.

#### A non-https `jwks_uri` or discovery issuer no longer starts

Before, an `auth.oidc` issuer or `jwks_uri` that was not `https://` logged
`oidc_issuer_not_https` or `jwks_uri_not_https` and was used anyway. Whoever
can answer a plain-HTTP request to that URL chooses the keys every token is
verified against, so the gateway now refuses to start with a `ConfigurationError`
that names the field and the value.

What is checked is the URL the keys come from: `jwks_uri` when it is set,
otherwise the `issuer`, whose `/.well-known/openid-configuration` names the
JWKS. When `jwks_uri` is set, the issuer is not fetched, only matched against the
token's `iss`, and is not checked. A `jwks_uri` returned by discovery that is
not https is refused as well. That check happens at the first token, not at
startup, so it shows as `401` responses with `jwks_uri_not_https` in the log.

`http://localhost`, `http://127.0.0.1` and `http://[::1]` are still accepted,
for an IdP on the same host during development. Every other `http://` host is
refused, including a service name inside a compose network or a cluster, as are
all other schemes (`file://` included).

To move across, serve the IdP over TLS and use its https URL:

```yaml
auth:
  oidc:
    enabled: true
    issuer: https://keycloak.example.com/realms/mcp-hangar
    audience: mcp-hangar
```

### a refused call is no longer an error trace

Spans Hangar owns end UNSET when a call was refused on purpose: a gate `deny`, an
egress policy denial, a call routed to approval, a spent rate-limit budget. They
ended ERROR before.

**If you count refusals by looking for error traces, that query stops matching
them.** What to use instead, all of it already on the span:

<!-- config-check: skip -->

```text
# before -- everything that failed OR was refused
status = ERROR

# after
status = ERROR                      # failures only
hangar.call.outcome = "deny"        # a refused batch call
hangar.refusal.gate, hangar.refusal.reason   # which gate refused it, and why
hangar.dispatch.outcome = "rejected"         # a refusal at the command bus
```

The bounded `error.type` is unchanged and still names what refused (for example
`EgressPolicyDeniedError`), so a query keyed on it keeps working. The `exception`
event is no longer added for a refusal.

An alert on Hangar's error rate now excludes refusals. That is the point of the
change, but it does mean a dashboard that looked busy under a denying policy will
read lower without anything having changed upstream.

`hangar.dispatch.outcome` is `rejected` for every refusal that reaches the
command bus, not only a rate limit; an L7 denial reported `error` there before.
The SDK's own SERVER span is untouched and still ends ERROR for a refused call,
as ADR-029 s5 records.

### a refused call logs `batch_call_refused`, and the per-gate lines are debug

A batch call refused by a gate now logs exactly one warning:

```text
batch_call_refused  gate=withdrawal reason=tool_withdrawn tool=... mcp_server=...
                    tenant_id=... call_id=... error_type=ToolWithdrawnError elapsed_ms=...
```

`gate` and `reason` are the values the call's span carries as
`hangar.refusal.gate` and `hangar.refusal.reason`.

**If you alert on the per-gate lines, move those alerts to this one.** These four
were emitted at info and are now debug, which a default deployment does not
print, because each only restated a refusal that is now reported once:

- `tool_withdrawn_rejected`
- `tool_access_denied`
- `tool_digest_pin_rejected`
- `tool_digest_pin_unresolvable`

`tenant_quota_exceeded` is unchanged: it carries the budget and the approval it
spent, which the refusal line does not.

Warning volume rises on a deployment that refuses calls routinely -- a strict
tool-access policy, a withdrawn tool still being called. That is the intended
trade (ADR-029 s5): one refusal is one warning, in the log and in the trace.

## Upgrade to 2.21.0

### giving up on a server is recorded as a stop

When the recovery saga gives up on a server, the server now records
`McpServerStopped` with `reason: max_retries_exceeded`, and right after it the
`McpServerStateChanged` that moves it to `dead`. The server still ends `dead`,
live and when its stream is replayed.

- `mcp_hangar_mcp_server_stops_total{reason="max_retries_exceeded"}` counts
  each give-up once, as in 2.20.0. It is now counted from the event, the way
  `idle` and `shutdown` are. To alert on a give-up, use
  `increase(mcp_hangar_mcp_server_stops_total{reason="max_retries_exceeded"}[1h]) > 0`.
  A `reason!="idle"` rule also matches every operator stop.
- The `reason` label is a closed set, and the metric's HELP line lists it:
  `idle`, `shutdown`, `user_request`, `manual`, `failback`, `compensation`,
  `detection_enforcement:block` and `max_retries_exceeded`. A REST stop whose
  body names any other reason is now counted as `manual`. The response still
  returns the reason it was given.
- The audit log and the event store hold the new `McpServerStopped` record. A
  consumer that reads every `McpServerStopped` as `cold` should read the state
  change that follows it.
- The alert handler's warning for an unexpected stop now fires on a give-up.
- A failover whose backup is given up on ends, as it does when the backup is
  stopped. The primary's recovery no longer schedules a failback stop that
  would have turned the dead backup `cold`.

### a front-door call the gateway cannot answer is a tool error, not `-32602`

On a front door, a flat `tools/call` whose upstream answer could not be turned
into a valid `CallToolResult` -- one with no `content` -- reached the client as
a JSON-RPC error with code `-32602` ("Invalid params"), which blamed the
caller's arguments for an upstream's answer. The gateway's own per-call log line
said `outcome: ok` for that same call, so the log and the client disagreed
about it.

Such a call is now answered the way every other failure on this surface is: a
result with `isError: true`, whose text says the upstream result could not be
returned. The upstream's payload is not quoted in it, and a valid result is
unaffected.

- A client that watched for the `-32602` now sees an ordinary tool error, and
  has to read `isError` to notice the failure.
- The `front_door_tool_call` line for that call now reads
  `outcome: tool_error` with `reason: invalid_result`. An alert that counts
  non-`ok` outcomes will see calls it used to count as `ok` -- they were
  already failing for the client.

### an upstream task is handed only to a caller that can poll it

When an upstream answers a `tools/call` with a task, Hangar now hands the task
only to a caller that can poll it: a client on the 2026-07-28 revision that
declared the `io.modelcontextprotocol/tasks` extension. That is the caller
`tasks/get`, `tasks/update` and `tasks/cancel` already served.

- **Any other caller gets a tool error, not a task.** On the front door's flat
  `tools/call` it is a result with `isError: true` whose text names the
  extension to declare. In a `hangar_call` batch the call fails with
  `error_type: "TasksNotNegotiated"`. Before, such a caller was handed the task,
  and `tasks/*` then refused it (`-32021` or `-32601`), so it could never read
  the task.
- **The upstream has still made the task.** Hangar does not record it and does
  not cancel it.
- **An upstream task in the current flat shape now works.** A task an upstream
  answers with as `resultType: "task"` (SEP-2663) is recorded and relayed like
  one in the older nested shape. On `hangar_call` the flat handle used to come
  back unrecorded, so `tasks/*` answered "Task not found", and the front door
  answered `-32602`.

To keep receiving tasks, declare `io.modelcontextprotocol/tasks` under
`clientCapabilities.extensions` on each request.

### a group member is judged by its own health

A call through a group used to count against the member that took it whenever
the call did not succeed. It now counts only when the outcome is evidence the
member is unwell. **Nothing to change in configuration.** What you may see:

- Fewer members leave rotation, and a group's circuit opens less often.
  `mcp_hangar_group_circuit_open` is at `1` less often, and `hangar_group_list`
  shows `consecutive_failures` at `0` for a member that only answered bad
  requests.
- **A member that answered the request counts as healthy**, as a success does:
  a tool result with `isError: true`, a JSON-RPC error `-32602` (invalid
  params) or `-32601` (method not found), and a JSON-RPC error whose code is
  outside the reserved range `-32768` to `-32000`, such as a tool's own `-1`.
- **A refusal Hangar makes before asking the member counts as nothing**: the
  command bus's `rate_limit`, an egress rule, or a tool the member does not
  list. Refusals by Hangar's gates (tool access, pins, validators, approval, the
  tenant's budget) already counted as nothing.
- **These still count against the member, as before**: a transport failure, a
  timeout, a failed start, the member's own backoff or dead state, and a
  JSON-RPC error in the reserved range, such as `-32603` (internal error),
  `-32700` (parse error) or `-32000` (server error). An HTTP upstream's `4xx`
  or `5xx` status reaches the group as `-32000`, so it counts.
- An alert that fired when callers sent bad requests through a group no longer
  fires for them. Alert on the tool errors themselves instead.

### a reload restarts only the servers whose settings changed

A configuration reload used to restart every server whose entry left
`resources` out, which is most of them, even when nothing in the file had
changed. That applied to a reload over `POST /api/config/reload`, SIGHUP or the
file watcher alike. Each reload stopped those servers and dropped their
in-flight calls, and their next call started a new process.

A reload now keeps a server running, with the same process, sessions, health
and circuit state, unless the file changes something the server is built from:
`mode`, `command`, `args`, `image`, `build`, `endpoint`, `env`, `volumes`,
`resources`, `network`, `read_only`, `user`, `description`, `idle_ttl_s`,
`health_check_interval_s`, `max_consecutive_failures`, a list of predefined
`tools`, `auth`, `tls`, `http` or `capabilities`. Defaults count as set: leaving
a setting out and spelling out its default are the same server. A group's
inline members follow the same rule.

What changes for you:

- **A governance change no longer restarts a server.** A reload applies a
  change to a server's `tools` access block, `access`, `tool_access`,
  `tool_projection` or `header_exposure`, or to a member's `weight` or
  `priority` in its group, and the server keeps running. Before, such a change
  restarted the server.
- **`mcp_servers_updated` lists only the servers the reload restarted**, in the
  reload response and in the `ConfigurationReloaded` event. The servers it kept
  are in `mcp_servers_unchanged`.
- **A reload no longer restarts a server whose settings did not change.** To
  restart one, stop it with `hangar_stop` or `POST /api/mcp_servers/{id}/stop`.
  Its next call starts it again.
- A server whose `env`, `description` or intervals were edited over the REST
  API is still restarted with the file's values, as before.

### the Python facade stops idle servers and health-checks them

`Hangar` and `SyncHangar` now start the background workers `mcp-hangar serve`
starts, and stop them on `stop()` or at the end of the `async with` or `with`
block. No code change is needed, but an embedded gateway now does what a served
one does:

- A server idle for longer than its `idle_ttl_s` is stopped by the GC worker,
  which runs every 30 seconds. `HangarConfig.add_mcp_server()` defaults
  `idle_ttl_s` to 300. The next call starts the server again, and pays its
  start-up time. To keep a server running for the life of the host, give it a
  larger `idle_ttl_s`, up to 86400.
- Every running server is health checked by the health-check worker, every 60
  seconds, so a failing server is noticed, and one that recovers is returned
  to rotation, without a call.
- The metrics snapshot worker records metrics history under `./data`, as it
  does under `serve`.
- A facade started from a config file, `Hangar.from_config()` or
  `SyncHangar.from_config()`, watches that file, and a change to it reloads the
  configuration. To keep the file from being reloaded, set:

  ```yaml
  config_reload:
    enabled: false
  ```

`stop()` now waits for the workers' threads to end, up to 10 seconds in total.

### a group member is its top-level server, whatever the order in the file

A group member whose `id` names a top-level server in `mcp_servers` is now that
server, wherever the group appears in the file, at startup and on a reload.
Before, a group listed above the server got a member built from the member
entry alone. With only an `id`, that was a server with no command, which could
not start, and not the server the rest of Hangar knew by that id.

Two configurations now load differently:

- **A member that names no server is refused.** A member whose id is not a
  top-level server, and whose entry does not say how to run one, fails the
  load: `Group 'pool' member 'm1' names no server`. Before, it loaded and
  failed only when a call was routed to it. A reload with such a member is
  refused and changes nothing. Declare the server under `mcp_servers`, or give
  the member entry what its mode needs: `command` for `subprocess`, `image` or
  `build` for `docker`, `endpoint` for `remote`.
- **A member entry cannot redefine a top-level server.** When a member entry
  sets server fields such as `command`, `env` or `mode`, and a top-level server
  has the same id, the member is the top-level server and the entry's server
  fields are ignored. Before, which of the two the group held depended on the
  order in the file. The ignored fields are named in a
  `group_member_entry_settings_ignored` warning. `weight`, `priority` and
  `tools` on a member entry still apply.

### per-tenant execution budgets

`execution.max_concurrency` bounds the whole process, so one tenant's burst
could take every execution slot. The new, optional `execution.tenant_limits`
section bounds each tenant on its own. **With no `tenant_limits` section,
nothing changes.**

```yaml
execution:
  max_concurrency: 50
  tenant_limits:
    "tenant:a": {max_concurrency: 4, rps: 10, burst: 20}
    "*": {max_concurrency: 2, rps: 5, burst: 10}
```

- `max_concurrency` is how many of the tenant's calls may be executing at
  once. `rps` and `burst` are a token bucket: calls start at `rps` per second
  on average, and at most `burst` at once. All three are required.
  `max_concurrency` and `burst` are integers from 1 to 1000000000, and `rps` is
  above 0 and at most 1000000. A misspelt or extra key, or a value out of
  range, refuses the configuration.
- **A tenant that is not listed** gets a budget of its own, built from the
  `"*"` entry. `"*"` is a template, not a pool that unlisted tenants share.
  Callers with no tenant share one such budget. **With authentication off, no
  caller has a tenant, so every caller shares that single `"*"` budget.**
- **With budgets configured and no `"*"` entry, an unlisted tenant and a
  caller with no tenant are refused.** If you add `tenant_limits` for a few
  tenants, add a `"*"` entry too, unless refusing everyone else is what you
  want.
- `none` cannot be a tenant id in `tenant_limits`: it is the metric's label for
  a call that no entry applied to.
- **Where the budget is taken.** Both parts come after the policy gates (tool
  access, withdrawal, pins, the circuit breaker and validators), so a call they
  refuse spends nothing.
  - The token, and the check that the caller has a budget at all, come before
    the approval hold and the cold start. A caller with no budget, or over its
    rate, is refused before anyone is asked to approve the call, and before the
    call starts a stopped server. On a server that has not started yet, a
    pinned tool's pin can only be checked once the server starts, so such a
    caller is refused with `TenantQuotaExceeded`, not a pin mismatch. A call
    refused after that point (denied or
    expired at approval, no longer valid after the hold, or its server failing
    to start) gets its token back.
  - The slot comes last, just before the upstream call. A call held for
    approval, or waiting on a cold start, holds no slot. The slot is given back
    when the call returns. A call that the upstream answers with a task handle
    returns with the handle, so a task the upstream keeps running does not hold
    a slot.
- **An approved call can still be refused** if all of its tenant's slots are
  taken when it is dispatched. The approval is then spent: running the call
  again needs a new one. The `tenant_quota_exceeded` log line, a warning in this
  case, names the approval. Leave room in `max_concurrency` for tools that need
  approval.
- A tenant at its concurrency limit can still start a stopped server, with a
  call that is then refused.
- A call over its budget is refused at once, never queued or retried, with the
  error type `TenantQuotaExceeded`. The front-door call log records it as
  `denied`, and `mcp_hangar_tenant_quota_refusals_total{budget,reason}` counts
  it, with `reason` one of `no_budget`, `concurrency` or `rate`.
- **Budgets are counted per process**, like `execution.max_concurrency`. With
  N replicas a tenant can run up to N times its budget, so size each budget for
  your replica count.
- A reload keeps the budget of every tenant whose limits did not change, with
  its calls in flight and its spent tokens. A tenant whose limits changed keeps
  counting the calls it has in flight, so lowering a limit never lets more than
  the new limit start. A tenant removed from `tenant_limits` is refused from
  then on, and calls it still has running are counted again if it is added
  back. Calls already running when budgets are first turned on are not
  counted.

### a front door can wait for its catalogue before it is ready

Opt-in: nothing changes unless you add `tool_access.required_catalogue`, and it
only takes effect with `tool_access.mode: front_door`.

```yaml
tool_access:
  mode: front_door
  required_catalogue:
    servers: [payments, search-pool]
    retry_for_s: 600
```

- `retry_for_s`, 600 by default, is a window that opens when the replica first
  applies its configuration. Inside it, `/health/ready` answers 503 until the
  boot warm-up has projected every listed server once. When they all have
  been, or when the window ends, readiness stops depending on the catalogue
  and goes back to today's rule. A replica is held out of the Service for at
  most `retry_for_s`, even if a listed backend never comes back.
- The window counts from that first apply, before the rest of boot and the
  warm-up, so set `retry_for_s` to cover boot plus the warm-up. If they
  outlast it, the retry still gives each missing server one attempt before it
  ends; readiness does not wait for that attempt.
- The readiness endpoint is unauthenticated, so its `catalogue` field reports
  counts and state only: `complete`, `holds_readiness`, `required`,
  `projected`, `missing_count`, `not_retried_count`, and `retry`.
- The missing ids, and the reason the retry will not start a server, are
  logged in a `required_catalogue_waiting` line each time they change, and
  `hangar_health` returns them under `catalogue`. Both keep reporting after
  the window ends.
- Within the window, a server the warm-up could not start is retried. The
  retry starts a server the way a call does, so a dead server waits out its
  backoff. It never starts a server that is `dead` for `given_up` or
  `capability_blocked`, it leaves a `degraded` server to the recovery saga, and
  it never starts a server this replica has already projected, so a server
  stopped for being idle stays stopped. Each attempt writes a
  `required_catalogue_retry` log line and one sample of
  `mcp_hangar_catalogue_retries_total{mcp_server, outcome}`.
- The retry ends in a final state: `finished` once the list is met,
  `blocked` as soon as every server still missing is one it may not start,
  `exhausted` when the window ends, and `stopped` at shutdown or when a
  reload removes the list. After `blocked`, readiness still waits for the rest
  of the window.
- Once every listed server has been projected, readiness never depends on the
  catalogue again: a backend that stops, goes idle or fails later does not make
  the replica not ready.
- A group id is satisfied once any one of its members has been projected. A
  member defined only inline in its group can be listed too.
- The block is checked at load, from a file and from a dict alike. These
  refuse the configuration:
  - an id that is not a server or group in `mcp_servers`;
  - a group with no members;
  - a key other than `servers` and `retry_for_s`;
  - a `retry_for_s` that is not a number above 0;
  - with a `coordination:` block or a shared storage backend, a listed server
    in a local mode (`subprocess`, `docker`, `container`, `podman`), or a group
    whose members all are. Only the replica holding the management lease may
    start one, so the others could never project it. Use `remote` mode for a
    server every replica must serve.
  - A persistence backend registered by a plugin is treated as shared, so a
    local-mode server is refused there too, as a precaution.
  - A single-replica deployment on a shared backend, such as `postgresql`,
    cannot require a local-mode server either: the configuration cannot know
    how many replicas will run it.

  In `egress` it is checked and then ignored.
- A reload checks the block like any other key, and never moves the window.
  Inside the window, a reload replaces the list, and one that removes the
  block releases the wait. A replica that has met its list stays ready. After
  the window has ended, or on a replica that booted without a list, a reload
  that adds a required server does not hold readiness and does not start a
  retry: the server is reported in the log and in `hangar_health`, and is
  started by a call or a deliberate start.

**A call's cold start now follows the call rules**, in every topology. The
batch executor starts a cold or dead server as a call, not as a deliberate
start, so a server that became capability-blocked, or went back into its
backoff, after the executor checked it is not started by the call. The call
is refused with the code the executor's own check gives the same condition:
`CircuitBreakerOpen` inside a backoff, `CannotStartMcpServerError` for a
capability block.

**If readiness stays 503.** Read the `required_catalogue_waiting` log line, or
`hangar_health`, for the ids. A server under `not_retried` is one Hangar gave up
on or blocked for a capability drift. Fix it, then start it deliberately
(`hangar_start`, or a start through the REST API), or take it off the list;
otherwise readiness falls back when the window ends.

**Probe timings.** A replica can now stay not ready for up to `retry_for_s`
after it starts. A failing readiness probe does not restart a pod, but a
rollout waits for it, so keep the Deployment's `progressDeadlineSeconds` above
`retry_for_s`.

### the HTTP graceful-shutdown bound can be set

`serve --http` reads a new key, `http.graceful_shutdown_timeout_s`. It is how
many seconds a stop waits for the requests already in flight before it cancels
them.

```yaml
http:
  graceful_shutdown_timeout_s: 90
```

Nothing changes unless you set it. Unset, Hangar passes uvicorn its own default,
`None`, which waits for in-flight requests without a bound. The process then
ends when they finish, or when something kills it. In Kubernetes that is the
kubelet's SIGKILL at the end of the pod's `terminationGracePeriodSeconds`, 30
seconds by default.

- The value is a positive whole number of seconds. Any other value, or an
  `http` that is not a mapping, refuses to start. A reload with such a value is
  refused too, and everything keeps running as it was.
- The bound is read when the HTTP server starts. A reload checks it, but the
  running server keeps the bound it started with. Restart to change it.
- Stdio mode has no HTTP server, and ignores the key.
- `starting_http_server` logs the bound in force as
  `graceful_shutdown_timeout_s`, and logs `null` when it is unset.

**In Kubernetes**, the bound only helps if the pod lives long enough to use it.
The kubelet counts the grace period from the start of the `preStop` hook, so set
`terminationGracePeriodSeconds` longer than the `preStop` delay plus the bound,
with room for Hangar's own cleanup after it. The mcp-hangar Helm chart sets all
three from its `shutdown` values, and refuses to render a grace period that is
too short.

### the Python facade's `invoke` applies the configured controls

`Hangar.invoke` and `SyncHangar.invoke` called the server directly, so none of
the call-time controls in your configuration applied to them. They now run the
call through the same executor as `hangar_call`: tool access and withdrawals,
digest pins, validators and interceptors, approval, the global and per-server
concurrency limits, and tenant budgets all apply.

**Pass the caller.** `invoke` takes a new, optional `principal=`. The call is
authorized for `tool:invoke` as an authenticated `hangar_call` caller is, by the
roles your configuration gives that principal id and its groups. The
principal's `tenant_id` is the tenant the per-tenant controls are applied for.

```python
from mcp_hangar import Hangar
from mcp_hangar.domain.value_objects import Principal, PrincipalId, PrincipalType

caller = Principal(
    id=PrincipalId("agent-1"),
    type=PrincipalType.SERVICE_ACCOUNT,
    tenant_id="team-a",
)

async with Hangar.from_config("config.yaml") as hangar:
    result = await hangar.invoke("math", "add", {"a": 1, "b": 2}, principal=caller)
```

`SyncHangar.invoke` takes the same `principal=`.

Nothing verifies the principal: your application vouches for its id, groups
and tenant, as an authenticator does for a request. `Principal.system()` is
refused with `ValueError`, because authorization grants the system principal
every permission.

**Without a principal, the call is an anonymous caller's**, the same as an
unauthenticated `hangar_call`:

- With authentication configured, it is refused with the code
  `AuthorizationDenied`.
- It carries no tenant. With `execution.tenant_limits` set, it shares the
  budget of callers with no tenant, built from the `"*"` entry, and is refused
  with `TenantQuotaExceeded` when there is no `"*"` entry.

There is no way to make an unchecked call. If your configuration refuses
anonymous callers, pass a principal.

**What a call that does not succeed raises.**

- A call a control refuses, or one that fails upstream, raises the new
  `ToolCallFailedError`. It is a `ToolInvocationError`, so an
  `except ToolInvocationError` still catches it. Its `code` is the `error_type`
  that `hangar_call` reports for the same call: for example
  `ToolAccessDeniedError`, `ToolWithdrawnError`, `ValidatorDenied`,
  `TenantQuotaExceeded` or `CircuitBreakerOpen`. Its message is the text
  `hangar_call` reports.
- An upstream failure that `invoke` let through as its own exception type,
  such as `ToolTimeoutError` or `ClientError`, is now a `ToolCallFailedError`
  whose `code` names that type.
- `McpServerNotFoundError`, `ToolNotFoundError` and `TimeoutError` are raised
  as before.
- A server that fails to start used to raise `McpServerStartError`. It now
  raises `ToolCallFailedError` with `code == "McpServerStartError"`, so an
  `except McpServerStartError` no longer catches it.
- The result is still returned whole. The per-call size limit (10 MB) and a
  `truncation:` section cut `hangar_call` results, not the results `invoke`
  returns, and no continuation is stored for an `invoke` call.

**A tool that needs approval.**

- `invoke` raises `TimeoutError` at `timeout_s`, and the event loop is not
  blocked while the call waits.
- The call still holds one of the facade's pool threads until the approval is
  decided or expires (`approval_timeout_seconds`, 300 seconds by default). An
  approval given after `invoke` timed out is refused, so the tool does not run.
- That pool also runs `stop()` and `health()`, and each pending approval takes
  one of its threads. Size it with `HangarConfig().max_concurrency(...)` for
  the approvals that can be pending at once.
- `SyncHangar.invoke` blocks the calling thread for up to `timeout_s`.

**Also:**

- `invoke` accepts a group id, as `hangar_call` does, and the call goes to the
  member the group selects.
- `timeout_s` still bounds the wait. The call itself is given `timeout_s`
  clamped to 1-300 seconds, as `hangar_call` clamps its `timeout`.
- A facade call now writes the `hangar_call` span and log lines, and is counted
  in the batch metrics.
- A call through `invoke` has no session and no request headers: session
  suspension does not apply to it, and an L7 rule that selects on
  `Mcp-Param-*` does not fire, as for `hangar_call` over stdio.

### a cluster refuses mode-less servers and local inline group members

A configuration with a `coordination:` block is refused at startup when it
declares a server that runs as a child process of one gateway, because only the
replica holding the management lease can run it. The check read only top-level
`mcp_servers` entries whose `mode` was written as `subprocess`, `docker` or
`container`. It now also refuses:

- a server with no `mode`. The loader builds it as `subprocess`, with or
  without an `endpoint`;
- a group member whose id names no server under `mcp_servers`, when its own
  entry in the group's `members:` list defines a server with a local or missing
  `mode`. The error names it `<group>/<member>`. An entry that says neither is
  still refused by the loader as naming no server;
- `mode: podman`. That configuration already failed to load, later, with
  `'podman' is not a valid McpServerMode`.

To fix a refused configuration, give each server it names `mode: remote` and an
`endpoint`. For a group member, do that in the member's entry, or declare the
server under `mcp_servers` and name it by its id. If this is one gateway,
remove the `coordination:` block. A configuration without `coordination:` is
unaffected.

### docker discovery no longer waits for Docker

With docker discovery enabled and Docker unreachable, `serve` and
`Hangar.start()` no longer wait out the docker source's connection retries, and
a stop no longer waits for a connection attempt in flight. **Nothing needs
changing.** Two things read differently:

- **The docker source's `is_healthy`** in `GET /discovery/sources` and
  `hangar_sources` reports whether discovery's last connection or scan reached
  Docker. It no longer connects and pings from the request. It is `false` until
  the first connection completes, and it follows a Docker that goes away or
  comes back at the next discovery cycle, not at the next listing.
- **Each connection attempt times out sooner.** Its requests, the API version
  check and the ping, time out after 5 s instead of the Docker client's 60 s.
  A Docker that takes longer than that to answer is treated as unreachable.
  Calls after the connection keep the client's default timeout.

### the Python facade takes the management lease and warms a front door

`Hangar.start()` and `SyncHangar.start()` now start two things that `serve`
starts and the facade did not:

- **Under a `coordination:` block**, the management lease keeper and the event
  tailer. An embedded gateway now takes and renews the lease, and follows the
  shared event log, as a served replica does. `stop()` stops the tailer, then
  shuts down, then releases the lease.
- **In front-door mode** (`tool_access.mode: front_door`), the catalogue
  warm-up. Every configured server is started at `start()`, on a thread of its
  own, so `start()` does not wait for it. With `tool_access.required_catalogue`
  set, the required-catalogue retry runs after it. `stop()` stops the retry and
  waits up to 10 s for the warm-up to finish.

In egress mode, and without a `coordination:` block, nothing changes.

**What to check.** An embedded front door now starts every configured server
when it starts, not on first use, as `serve` does. `stop()` can take up to 10 s
longer while a warm-up is still starting servers.

**Concurrent starts.** Concurrent `start()` calls now share one bootstrap: the
later calls return once the first has finished. A `stop()` made while a
`start()` is in flight waits for it, then stops everything it started.
`SyncHangar.start()` and `SyncHangar.stop()` are serialised across threads in
the same way. Before, two concurrent starts could both bootstrap, and the
first context was never stopped.

### each server stop is counted once

`mcp_hangar_mcp_server_stops_total` counted some stops twice. An idle reap added
2 under `reason="idle"`. A stop through `hangar_stop`, the REST stop or block,
or the failover saga added 1 under its own reason and 1 more under
`reason="shutdown"`. Each stop now adds 1, under the reason it was made for.

**Stop rates drop after the upgrade**, with no change in how often servers stop:

- `reason="idle"` halves.
- `reason="shutdown"` no longer counts a stop made through the stop command. It
  counts the stops Hangar makes by itself: a reload, an unload or delete, a
  group's `stop_all`, process exit.
- `user_request`, `manual`, `failback`, `compensation`,
  `detection_enforcement:block` and `max_retries_exceeded` count as before.
- A sum over every reason drops by one for each stop that was counted twice.

Review the alerts and recording rules on this counter, such as a
`rate(mcp_hangar_mcp_server_stops_total[5m])` threshold or a ratio against
`reason="shutdown"`.

**`McpServerStopped` carries the stop command's reason.** A stop through
`hangar_stop` is now recorded as `reason: user_request` instead of `shutdown`. A
REST stop is recorded under the reason its body names when the counter lists
that reason, and as `manual` otherwise; the response still repeats the reason
as given. A failback is recorded as `failback`, a compensation as
`compensation`, a block as `detection_enforcement:block`. The event store, the
audit log and the event stream show these values. The alert handler still
raises no alert for these stops, and the recovery saga still clears a server's
retry state after them.

### each caller can have its own command-bus rate limit

`rate_limit` keeps its meaning: `rps` and `burst` are the budget all callers
share, one per command type. Without the new key below, it admits and refuses
what it did before, except for the read-only tools. **Nothing needs changing.**
What is new:

- **`rate_limit.per_caller`** gives each caller a budget of its own, per
  command type, under the shared one. A caller is its tenant and its principal.
  Callers with neither are one caller and share one budget: anonymous callers,
  every caller when authentication is off, and work no request started. A
  caller that has used up its own budget is refused without spending the
  shared one, so the other callers keep theirs. Both keys are required, and a
  malformed `per_caller` stops startup. It is read at startup and counted per
  replica, as `rate_limit` is. Set it below the shared budget: at or above it,
  it never refuses a call the shared budget would not.
- **The read-only tools are never refused** by the rate limit: `hangar_list`,
  `hangar_status`, `hangar_details`, `hangar_group_list`, `hangar_health`,
  `hangar_metrics`, `hangar_discovered` and `hangar_quarantine`. They read
  Hangar's own state and call nothing outside it. `hangar_tools` is still
  limited, because it may start a stopped server. So is `hangar_sources`,
  because it runs every discovery source's health check, and the Kubernetes
  source's check is a call to the cluster's API.
- **A refusal reads the same on every path.** Its message names the code, the
  budget, the limit and when to retry, as in the example below. A `hangar_call`
  result has `error_type` `RateLimitExceeded`. The HTTP API answers `429` with
  a `Retry-After` header, and its `details` hold `retry_after` and `scope`
  (`caller` or `all_callers`). A client or an alert that matched the old text,
  `Rate limit exceeded: N requests per Ms`, needs the new one.

```yaml
rate_limit:
  rps: 50         # all callers together, per command type
  burst: 100
  per_caller:     # each caller, per command type
    rps: 5
    burst: 10
```

```text
RateLimitExceeded: this caller's rate limit for InvokeToolCommand is used up (10 at once, refilled at 5 per second). Retry after 0.20s.
```

`per_caller` is a key of its own so that no deployment admits more than it
did. Making `rate_limit` itself per caller would have multiplied what a gateway
admits in total by its number of callers, without the operator asking for it.

### a failed start's degraded event and initialize log carry no upstream text

- When an upstream process answers `initialize` with an error, Hangar logs one
  `mcp_server_initialize_refused` line with `mcp_server_id`, `exit_code` and
  `stderr_bytes`. The `mcp_server_process_exit_code: <code>` and
  `mcp_server_stderr: <text>` lines are gone. The stderr still reaches the
  caller, in the `McpServerStartError` the start raises. A log query or alert
  that matched the old lines needs updating.
- `McpServerDegraded.reason` for a failed start is the error's type, such as
  `McpServerStartError` or `ConnectionError`, where it was the error's text.
  The event store, the audit log, the alert handler's `details.reason` and the
  security handler's `details.reason` carry the new value. A server that health
  checks degraded still reads `health_check_failures`. Events recorded by an
  earlier release keep the text they were written with.
- A failed tool call's security record (`log_validation_failed`, field `tool`)
  has the error's type as its message, where it was `<type>: <message>`.

### a task's follow-ups follow its tool's current access

A relayed task's follow-ups are checked against the tool access in force when
they arrive, as a new call of the task's tool is: the tool policy, the
withdrawals and the caller's tenant. **Nothing needs changing in
configuration.** What a client may see when a tool is withdrawn, or the policy
stops allowing it for the caller's tenant, while its task runs:

- **`tasks/update` is refused** with `-32602`, the call's message, and
  `data.error_type` set to the call's refusal: `ToolWithdrawnError` or
  `ToolAccessDeniedError`. The upstream is not sent the input.
- **`tasks/get` still answers with the task's status.** A poll that would hand
  over what the tool produced, a result, an error or input requests, is refused
  the same way.
- **`tasks/cancel` is always served**, so a task whose tool was taken away can
  still be stopped.

A tool that is still allowed is followed up as before.

### a member of several groups is governed by each of them on the front door

On the front door, a server that is a member of several groups is now governed
by every one of those groups, as `hangar_call` naming that server already was.
Before, the front door kept one group per member, whichever group the file
declared last. The other groups' `tools` policy, `tool_projection` withdrawals
and pins, and `header_exposure` block did not apply to that member there.
**A server in one group, or in none, is unaffected.** For a server in several
groups:

- **It may now be refused a tool it was served before.** A tool that any of its
  groups denies or withdraws, for every tenant or for the caller's, is no longer
  listed for it, and a call to it is refused. A call to a tool any of its groups
  pins is checked against that pin. This is the decision `hangar_call` already
  gave for the same config.
- **A call is routed to the server itself**, not through one of its groups, so
  no group's `strategy` picks the member that answers. A server in one group is
  still routed through its group.
- **Its tools are counted under its own id** in
  `mcp_hangar_projected_upstream_bytes`, not under a group's.

To serve such a tool again, allow it in every group the server is a member of,
or take the server out of the group that refuses it.

### a `hangar_*` tool call is charged to one rate-limit budget

`rate_limit` and `rate_limit.per_caller` keep their keys and their meaning.
**Nothing needs changing** in a configuration. What they admit changes in three
ways, each toward the configured numbers:

- **A server or group a call names no longer has a budget of its own.** The
  limited tools used to keep one per id, so starting four servers admitted four
  times the budget. Now a tool whose work is a command is charged at the command
  bus, once per command type: `hangar_start` and `hangar_stop` of a server,
  `hangar_tools`, `hangar_warm` and `hangar_reload_config`, whose budgets are
  `StartMcpServerCommand`, `StopMcpServerCommand` and
  `ReloadConfigurationCommand`. A tool whose work never reaches the bus is
  charged once to a budget named after it, whatever it names: `hangar_load`,
  `hangar_unload`, `hangar_approve`, `hangar_discover`, `hangar_sources`,
  `hangar_group_rebalance`, the continuation tools, and `hangar_start` and
  `hangar_stop` of a group.
- **A call is charged once.** The limited tools were charged by the deprecated
  `check_rate_limit()` and again by the command bus. A `hangar_start` of a server
  now spends one token, not two, and a refusal names the command, as in
  `... rate limit for StartMcpServerCommand is used up ...`. A call that names no
  server spends nothing, since it does no work.
- **Waiting no longer refills a bucket past its rate.** A bucket idle for the
  cleanup window (60 seconds) was dropped and came back full. It is now dropped
  only once it has refilled, so after a wait a caller gets what `rps` refilled in
  that time.

`mcp_hangar.server.validation.check_rate_limit()` is removed. It was deprecated
and nothing in Hangar calls it now. Code that called it can call
`charge_tool(<tool name>)` from the same module, which charges the caller's
budget and the shared one for that name.

### a front door relays tasks from a current-spec upstream

A front door's flat `tools/call` now forwards the caller's
`io.modelcontextprotocol/tasks` declaration to the upstream, as `hangar_call`
already did. SEP-2663 leaves task creation to the upstream and gates it on the
caller having declared the extension, so an upstream that follows the spec used
to answer a front-door call with an ordinary tool result and never a task. Such
a call can now come back as a task result (`resultType: "task"`), which the
caller polls with `tasks/get`.

- **What changes for a caller.** A client that declares the extension under
  `clientCapabilities.extensions` on each request may now receive a task where
  it previously received a tool result, from upstreams that offer one. A client
  that declares nothing sees no change. Declaring the extension has always been
  the opt-in; on a front door it now has effect.
- **The same request context also carries two things it did not.** The caller's
  W3C trace context (`traceparent` / `tracestate` in `params._meta`) now parents
  the flat call's spans, so a front-door call joins the caller's trace instead of
  starting its own; and the request's `Mcp-Param-*` routing headers reach the L7
  egress evaluator on this path, so a policy selecting on them can now fire for a
  flat call.
- **A caller on an older revision is no longer spoken for.** Whether the caller
  declared the extension is read once per request, together with whether its
  protocol revision has `tasks/*` at all. A caller without `tasks/*` has no
  declaration forwarded on its behalf, since it could not poll the resulting
  task.

### a task no caller is handed is cancelled upstream

When an upstream answers a call with a task that Hangar will not hand over --
the caller cannot poll one -- Hangar now sends that upstream a best-effort
`tasks/cancel` for it. The caller still gets the same refusal it got before, and
it gets it without waiting: the cancel is sent off the request path, with one
attempt and a bounded timeout, and its outcome is logged (`cancelled`, `refused`
or `failed`) rather than surfaced.

Cancellation is cooperative under SEP-2663, so an upstream may decline. An
upstream that does honour it will see `tasks/cancel` arrive for a task it just
created, shortly after creating it, with no `tasks/get` in between. Before, that
task was left to run until its own TTL with nobody able to collect the result.

### `error_type` names the failure in every MCP tool error payload

A tool error payload used to name the failure under `type`, while a
`hangar_call` result named it under `error_type`. Both now use **`error_type`**,
so a client reads one key whichever tool answered.

```json
{"error": "...", "error_type": "RateLimitExceeded", "details": {}}
```

**A client that matched `type` on a tool error payload has to read `error_type`
instead.** The `error` and `details` keys are unchanged. This applies to every
tool error, not only a rate-limit refusal. A `hangar_call` result already used
`error_type` and does not change.

A rate-limit refusal also had more than one shape, depending on which limiter
refused the call:

- The tool wrapper's own check (`hangar_load`, `hangar_fetch_continuation` and
  the other tools charged by name) raised out of the wrapper as an **MCP
  error**, so the call came back as a JSON-RPC error rather than a tool result.
  It is now the same error payload every other path returns. **A client that
  caught a JSON-RPC error to detect this refusal now sees a normal tool result
  whose `error_type` is `RateLimitExceeded`.**
- A refusal raised inside a tool body -- by the command bus, or by `charge_tool`
  for work a tool does itself -- was already a payload, and keeps being one.

`details` now carries the refusal's own fields on every path, where before a
tool payload dropped them and left only the message text:

```json
{
  "error": "RateLimitExceeded: this caller's rate limit for hangar_load is used up (2 at once, refilled at 5 per second). Retry after 0.20s.",
  "error_type": "RateLimitExceeded",
  "details": {
    "limit": 2,
    "window_seconds": 1,
    "retry_after": 0.2,
    "scope": "caller",
    "key": "hangar_load",
    "rps": 5
  }
}
```

`scope` is `caller` when the caller's own budget was used up and `all_callers`
when the shared one was, as it already was over the HTTP API. Only a rate-limit
refusal carries `details`; every other tool error still has `details: {}`.

**Security log.** A refusal by the command bus's limiter now reaches the
security handler, which recorded only the tool-level ones before. Each refusal
is recorded once, as `rate_limit_exceeded`, and its details gained `scope`, the
`key_kind` (`tool` or `command`) and the `key` it names. These are values Hangar
chose: no argument value and no caller's own text is recorded. A refusal is no
longer also recorded as a `validation_failed` event.

### an L7 egress policy set over the API survives a reload

An L7 egress policy is set at runtime, through `POST
/api/mcp_servers/{id}/l7_policy` or the fleet projection, and no configuration
file declares one. A reload that rebuilt a server -- because a setting it is
built from, such as `env`, changed -- dropped that policy, and reported
success.

A rebuild now carries the running server's policy onto its replacement, and
logs `l7_policy_carried_to_rebuilt_mcp_server` when it does. A deployment that
relied on a reload clearing a policy must now clear it explicitly, with `DELETE
/api/mcp_servers/{id}/l7_policy`.

### a call naming a group waits for the approver its member's L7 policy asks for

A call that names a group is routed to one of the group's members. When that
member's L7 egress policy (`MCPEgressPolicy`) is in `Enforce` mode and routes
the tool to `requireApproval`, the call is now held and an approval is raised,
exactly as for a call that names the member directly.

Before, the approval gate looked the L7 policy up by the id the call named. A
group id is not a server id, so a call naming a group found no policy and
nobody was asked; the member's own check then refused the call at invoke with
`EgressPolicyApprovalRequiredError`.

**A call that was refused immediately may now wait.** With an approval gate
configured, such a call blocks until someone decides it, or until the timeout:

- approved -- the call runs, and its result comes back as usual;
- denied -- it is refused with `approval_denied`;
- nobody answers -- it is refused with `approval_timeout` after
  `approval_timeout_seconds`, which is 300 seconds when the rule comes from
  the L7 policy alone and no tool-access policy narrows it.

If a caller of yours relied on the immediate refusal, give it a timeout, or
change the rule from `requireApproval` to `deny` where you meant "refuse"
rather than "ask". Check as well that the configured channel reaches a person
(`approvals.channel`): on `noop` the hold is real and nobody is told, so the
call runs out its timeout.

**Nothing changes without an approval gate.** With approvals disabled, or with
no gate wired, the call is still refused at invoke with
`EgressPolicyApprovalRequiredError`, as before. The member's own invoke-time
L7 check is untouched and still refuses first, so `deny` still wins and
`Audit` mode still asks nobody. A call that names the member directly behaves
as it did.

### every error payload a tool answers with is `error`, `error_type`, `details`

#### a failed `hangar_reload_config` answers the tool error payload

A reload that failed used to answer a layout of its own:

```json
{
  "status": "failed",
  "message": "Configuration reload failed: ...",
  "error_type": "ConfigurationError"
}
```

It now answers the payload every other tool failure uses:

```json
{
  "error": "Configuration reload failed: ...",
  "error_type": "ConfigurationError",
  "details": {}
}
```

**A client that detected a failed reload by `status == "failed"` reads `error`
(or `error_type`) instead**, and takes the message text from `error` rather than
`message`. The text itself is unchanged, and `error_type` still names the
exception class.

A successful reload is untouched: it still answers `status: "success"`,
`message`, the four `mcp_servers_*` lists and `duration_ms`.

#### `MCPError.to_dict()` is removed

`mcp_hangar.MCPError` -- and every domain exception under it -- carried a
`to_dict()` that rendered:

```json
{
  "error": "...",
  "mcp_server_id": "...",
  "operation": "...",
  "details": {},
  "type": "ConfigurationError"
}
```

Nothing in Hangar called it. The REST API builds its own envelope
(`{"error": {"code", "message", "details"}}`) from the exception's attributes,
and an MCP tool error is the three-key payload above, so this was a second
serializer that named the failure under `type` where the answering surfaces
named it `code` and `error_type`.

**An embedder that called `exc.to_dict()` builds the dict itself:**

```python
{
    "error": exc.message,
    "mcp_server_id": exc.mcp_server_id,
    "operation": exc.operation,
    "details": exc.details,
    "error_type": type(exc).__name__,
}
```

The attributes it read -- `message`, `mcp_server_id`, `operation`, `details` --
are unchanged, as is every exception class and what raises it.

## Upgrade to 2.20.0

### `block` and `quarantine` stop a server whose tools drift

A server with `capabilities.enforcement_mode` set to `block` or `quarantine`
whose upstream serves a tool that is not in `capabilities.tools.expected_tools`
now serves nothing. Before, block mode detected the drift and marked the server
`dead`, but the call that started it still ran the tool it asked for, and the
upstream process was left running. Quarantine did not act on the drift at all
and served the server as `alert` does.

What happens now, in both modes:

- The start that finds the drift fails with `CapabilityBlockedError`. Hangar
  closes its connection, records `CapabilityViolationDetected`, and moves the
  server to `dead` for a capability block (`capability_blocked`). It records no
  `McpServerStarted`. Quarantine also records `McpServerCapabilityQuarantined`.
- No call starts the server again: every later call to any of its tools,
  declared ones included, is refused with `CannotStartMcpServerError`. The
  recovery saga does not retry it, and a group does not put it in rotation.
- A tool that appears after a clean start, through a refresh or
  `tools/list_changed`, blocks the server in the same way at its next call.
  Hangar closes the connection at once, so a call already in flight on it
  fails.
- `alert` mode is unchanged.

If you set `quarantine` expecting it to keep serving, as it did, it no longer
does: use `alert` for that.

The error does not name the undeclared tools, because the caller it reaches is
not the operator who has to act on them. The `capability_drift_detected`
warning and the `CapabilityViolationDetected` event name them.

**To bring a blocked server back**, fix the upstream or add the tool to
`expected_tools`, then start the server deliberately: `hangar_start`,
`hangar_warm` naming it, or a start through the REST API. That start checks the
tools again, and fails the same way while they still drift. A stop leaves the
server `cold`, and the next start, a call's included, checks them too.

**Prompts, resources and task relays** to a server now need it to be `ready`,
the same as a tool call. Before, they were forwarded to any server with a live
connection, a `degraded` one included.

### egress calls are governed with their group and tenant scope

A `hangar_call` that names a group member by its own server id, instead of
naming the group, is now governed by that group. Before,
it was governed as if the member were a standalone server.

For each group that owns the member, a call naming the member is now checked
the way a call naming that group and routed to that member is checked:

| Declared on the group | Before | Now |
| --- | --- | --- |
| `tools:` (allow, deny) | not applied | applied |
| `members[].tools:` for this member | not applied | applied |
| `tool_projection.withdrawn`, per tenant or for all, and a runtime withdrawal of the group id | not applied | applied |
| `tool_projection.pins`, in the group's `digest_enforcement` mode | not applied | applied |

The call is still sent to the member it names. The group's member selection
does not run. Everything the member's own server id declares applies as it did
before.

A server that is a member of more than one group is governed by all of them,
and deny wins. A tool that any one of them denies, withdraws, or pins to a
digest the tool does not match is refused.

**Approval lists declared on groups or tenants now take effect.** The approval
gate now reads approval lists with the same scope as the access policy. Before,
it read only the `approval_list` of the server a call named, and asked without
the caller's tenant.

| Approval list | Before | Now |
| --- | --- | --- |
| a server's own `tools.approval_list`, egress | applied | applied |
| a group's `tools.approval_list`, or `members[].tools.approval_list` | not applied | applied, on a call naming the group or the member |
| `tool_access.member.<tenant>.approval_list` | not applied | applied to that tenant |
| any approval list, `front_door` | not applied | applied |

A tool on any list that applies needs approval. The first list that applies
supplies the timeout and channel. Approval routed by an L7 egress policy's
`requireApproval` is unchanged.

**Withdrawal is re-checked after an approval hold.** A tool withdrawn while a
call waits for approval, on the server, on an owning group, for every tenant
or for the caller's, is now refused with `ToolWithdrawnError` once the call is
approved. Before, it ran.

**What to check.**

- A caller that relied on naming a member to reach a tool its group denies,
  withdraws or pins now gets `ToolAccessDeniedError`, `ToolWithdrawnError` or
  `ToolDigestMismatchError`, as a call naming the group does. If that caller
  should reach the tool, allow it on the group, or move the server out of the
  group.
- If you declared an `approval_list` on a group, on a group member, or for a
  tenant, or you run `front_door` with approval lists, the tools on those lists
  now wait for approval. With no approval channel configured, a held call times
  out after `approval_timeout_seconds`. Remove a list you do not want enforced.
- On `front_door`, a call has a fixed 30 s budget, so a held front-door call
  must be approved within 30 s. An approval that arrives later is refused, and
  the call does not run.

Calls that name a group are governed as before, apart from their approval lists.
So are servers that are in no group.

### a continuation answers only the caller that made the call

With response truncation on (`truncation.enabled`), the rest of a truncated
`hangar_call` result is kept in the continuation cache.
`hangar_fetch_continuation` and `hangar_delete_continuation` now serve it only
to the caller whose `hangar_call` produced it: the same tenant and the same
principal. Anyone else who presents the id gets the
answer for an id that does not exist.

| Tool | Answer to any caller but the one that made the call |
| --- | --- |
| `hangar_fetch_continuation` | `{"found": false, "error": "Continuation not found (may have expired)"}` |
| `hangar_delete_continuation` | `{"deleted": false, "continuation_id": "<the id>"}`, and nothing is deleted |

**What may need a change.**

- A client that fetched a continuation as a different principal from the one
  that made the call now gets not found, even within the same tenant. Fetch it
  with the credentials that made the call.
- A caller with no tenant does not match a continuation stored with one, and
  the reverse.
- The `result_truncated` log line no longer carries `continuation_id`. It has
  `batch_id`, `call_index` and `continuation_advertised`. The cache and
  continuation-tool log lines carry `continuation_ref` in place of
  `continuation_id`: the id without its random suffix.
- A fetch or delete of another caller's continuation logs a
  `continuation_owner_mismatch` warning naming the owner's and the caller's
  tenant.

**With auth off**, neither the caller that makes the call nor the caller that
fetches has an identity. Both are anonymous, and continuations work as before.
Nothing authenticates a caller there, so this is not a boundary. With the
memory cache, a continuation is still fetchable only on the replica that
truncated the result.

**Upgrading with the Redis cache.** Values are now stored with their owner. A
value written before the upgrade has no owner and is read as anonymous: with
auth off it is still served, and with auth on it is not found. Either way it
expires within `cache_ttl_s`. Until every replica runs this version, a replica
on an older version still serves any continuation to any caller that holds its
id, and returns a value written by an upgraded replica with the owner in front
of the payload.

### `tool_access.rules` is refused as a key nothing reads

`tool_access.rules` was never read. The config schema listed it next to
`tool_access.mode`, so a `rules:` block passed `mcp-hangar config check` and
`HANGAR_CONFIG_STRICT=1`, loaded without a warning, and restricted nothing. No
document or example described it (#1422).

Delete it:

```yaml
tool_access:
  mode: front_door
  rules: []   # delete this key, and anything nested under it
```

A config that still sets it loads, and logs `unknown_config_key` saying the key
was never read. `HANGAR_CONFIG_STRICT=1` and `mcp-hangar config check` refuse
it, as they refuse any key nothing reads: under strict mode a gateway whose
config still sets it does not start, so delete the key before upgrading. This
applies to a file and to `bootstrap(config_dict=...)` alike.

Nothing that restricts a tool changes. Tool access is set by the `tools:` allow
and deny lists of a server, a group and a group member, and `tool_access.mode`
still selects the `egress` or `front_door` topology.

### a reload applies the whole configuration, and keeps the topology mode

This affects every configuration reload: `POST /api/config/reload`,
`hangar_reload_config`, SIGHUP, and the config file watcher.

A reload used to reset `tool_access.mode` to `egress` and apply only
`mcp_servers`. A reload now applies every section startup applies from the
configuration:

- `mcp_servers`, as before
- `interceptors.validators`
- `ui_resources`, the `ui://` allow list
- `headers.param_validation`
- `resource_links`
- `execution`, the concurrency limits

A section you delete from the file goes back to its default when you reload.
Before, it stayed in force until the next restart. Every section is checked
before any server is stopped. A bad value refuses the reload, and nothing
changes.

Sections that startup reads only once, such as `auth`, `persistence`,
`event_store`, `discovery` and `logging`, still need a restart, as before.

### A reload that changes `tool_access.mode` is refused

A reload keeps the mode the gateway started with. If the file sets a different
`tool_access.mode`, the reload is refused and nothing changes, because the
front-door tool surface is built at startup. Restart the gateway to change the
mode.

| Trigger | What you see when the mode changed |
| --- | --- |
| `POST /api/config/reload` | HTTP 409, `ConfigurationRestartRequiredError` |
| `hangar_reload_config` | `status: failed`, with the same message |
| SIGHUP, file watcher | `configuration_reload_failed` in the log |

The workaround for a `front_door` gateway, `config_reload.enabled: false` and a
restart for every change, is no longer needed.

### Policies set at runtime

Before, a reload removed every tool-access policy set at runtime. Now:

- The policies stored by the REST policy endpoint are replayed after the file,
  as a restart does. On a scope that both the file and the REST endpoint
  define, the stored policy applies, after a reload as after a restart. If the
  policy store cannot be read, the reload is refused and nothing changes;
  `POST /api/config/reload` answers HTTP 503.
- Any other policy set at runtime, such as one `hangar_load` set, is kept
  unless the file now defines the same scope. The file's policy then replaces
  it.
- A server that the reload removes takes its policies with it, as
  `hangar_unload` does. A policy the REST endpoint stored for it comes back at
  the next restart, as before.

A group's inline members count as declared by the file. A reload no longer
stops them as removed servers or strips the policies set on them at runtime.

The groups, and the policies, withdrawals, pins and `header_exposure` blocks,
are replaced rather than cleared and registered again, so a call made during a
reload never finds them empty. A reload builds and checks every server and
group before it stops any, so a bad block refuses the reload and changes
nothing.

### a config dict gets every setting it passes

This affects code that calls `bootstrap(config_dict=...)` directly, such as
embedders and test harnesses. `Hangar.from_config()` and `mcp-hangar serve` read
a file and are unchanged. `Hangar.from_builder()` passes a dict and is covered
at the end of this section.

A dict is now applied the same way as the same document in a file. Before, the
dict path dropped these settings without logging anything:

- `tool_access.mode`, so a dict that asked for `front_door` came up in `egress`
- `interceptors.validators`, so no parameter validator ran
- `ui_resources`, the `ui://` allow list
- `headers.param_validation`
- `resource_links`
- `execution`, the concurrency limits

A dict now gets all of them. If a harness passed one of these and relied on it
being ignored, remove it from the dict.

The schema check now runs on a dict too. An unknown or removed key logs
`unknown_config_key`, and under `HANGAR_CONFIG_STRICT=1` the boot refuses, as it
does for a file.

Four more cases used to be accepted without a word:

| A dict that | Before | Now |
| --- | --- | --- |
| is passed while `MCP_CONFIG` or `./config.yaml` exists | was laid over that file: the file's topology, validators and `ui://` allow list applied, and the dict replaced the file's other sections | is the whole configuration, and no file is read |
| has no `mcp_servers` section | booted the built-in example server | is refused, as a file is, unless `discovery.enabled` is true |
| enables `config_reload` | built a reload watcher with no file, which did nothing | is refused: set `config_reload.enabled: false`, or pass a file |
| is passed together with `config_path` | ran the dict, while reload watched the file | is refused |

Relative paths in a dict resolve against the working directory, as they do in a
file.

`Hangar.from_builder()` no longer passes its own `max_concurrency` to the
gateway, which never read it. It still sizes the facade's thread pool. A builder
that calls `enable_discovery()`, or adds a server with `mode="remote"` and
`url=...`, produces keys the gateway does not read. Those settings were never
applied. They now log `unknown_config_key`, and under strict mode the boot
refuses.

### remote servers and discovery from the builder take effect

This affects code that builds its configuration with `HangarConfig` and runs it
with `Hangar.from_builder()`. Code that calls `Hangar.from_config()` on a file
that enables discovery is affected by the `Hangar.start()` change below.

Two builder features wrote keys the gateway does not read, so neither was ever
applied. Both now take effect:

- `add_mcp_server(..., mode="remote", url=...)` writes the address as
  `endpoint`, the key the gateway reads. A remote server now boots with its
  address and answers calls. The argument is still called `url=`.
- `enable_discovery(...)` writes `discovery: {enabled: true, sources: [...]}`,
  one `additive` source per requested type. Additive sources add the servers
  they find and never remove one.

`Hangar.start()` now runs discovery when the configuration enables it, and
`Hangar.stop()` stops it. `bootstrap()` builds the discovery sources and starts
nothing, and only `mcp-hangar serve` used to start them. So under the facade, a
`discovery` section built its sources and never ran them, whether it came from
the builder or from a file. If you enabled discovery and relied on it doing
nothing, remove the call or the section: discovery now registers the servers its
sources report.

The builder now raises `ConfigurationError` on these calls. Each used to be
stored and never applied:

| Call | Why |
| --- | --- |
| `enable_discovery(filesystem=[a, b])` | The gateway keeps one source per type, so the second directory replaced the first. Pass one directory. |
| `enable_discovery()` with no source | It enabled nothing. |
| `add_mcp_server(..., mode="group")` | The builder cannot declare a group's members. Declare the group in a config file. |
| `add_mcp_server(..., mode="container")` without `image=` | The launcher refused it only when the server started. Pass the image. |
| An option the mode does not read, such as `url=` on a subprocess server, or `env=` or `command=` on a remote one | The gateway ignored it. Remove the option. |
| `set_intervals(...)` | No configuration key sets the GC or health-check interval, so the value was never applied. Remove the call. |

`build()` now checks the configuration against the gateway's schema, and raises
on a key the gateway does not read. `to_dict()` no longer includes
`max_concurrency`, which sizes the facade's thread pool and is not a gateway
setting. `HangarConfigData` no longer has `gc_interval_s` or
`health_check_interval_s`.

### a server Hangar gives up on reads `dead`, not `cold`

When the recovery saga runs out of retries, the server now goes to `dead`.
Before, giving up was a stop, so the server went to `cold`: the state of a
server nobody has called yet. Two other failures already reached `dead` but
published no state change, so the gauges kept their last values. A crashed
process read `ready` and `up` 1 until something called it, and a start that
failed below `max_consecutive_failures` read `initializing`. All three now read
`dead`.

This affects anything that reads `mcp_hangar_mcp_server_state`,
`mcp_hangar_mcp_server_up` or `mcp_hangar_mcp_server_initialized`, and anything
that reads a server's `state` from `hangar_list`, `hangar_status` or
`GET /api/mcp_servers`.

| Server | `state` before | now | `up` before | now | `initialized` before | now |
| --- | --- | --- | --- | --- | --- | --- |
| the recovery saga gave up on it | `0` (cold) | `4` (dead) | `0` | `0` | `0` | `1` |
| its process crashed | `2` (ready) | `4` | `1` | `0` | `1` | `1` |
| its start failed, below `max_consecutive_failures` | `1` (initializing) | `4` | `0` | `0` | `1` | `1` |
| never started, stopped, or reaped for being idle | `0` | `0` | `0` | `0` | `0` | `0` |

**An alert on `mcp_hangar_mcp_server_state == 0` no longer fires for a server
Hangar gave up on.** `0` now means only that the server is not running and is
not failing. Use one of these instead:

- `mcp_hangar_mcp_server_state == 4` fires when a server is dead.
- The new gauge `mcp_hangar_mcp_server_last_healthy_timestamp_seconds` holds
  when Hangar last saw the server working: a passing health check, a completed
  start or a successful tool call. It is kept when the server goes cold or dead.

```promql
time() - mcp_hangar_mcp_server_last_healthy_timestamp_seconds > 900
  unless mcp_hangar_mcp_server_state == 0
```

Keep the `unless`, and keep its default matching. A cold server is not probed,
so without the `unless` the rule also fires for every server reaped for being
idle more than 15 minutes ago. `unless on(mcp_server)` would drop the
`instance` label, so with more than one replica a server that is cold on one
replica would hide it being dead on another. A server that was never healthy
has no series, so pair the rule with `state == 4`.

**`sum(mcp_hangar_mcp_server_up) == 0` can newly fire.** A crashed server used
to keep reading `up` 1; it now reads 0. A pool whose only servers reading `up`
had crashed now reads 0.

### What starts a dead server again

Why it died decides. A call is refused while the server's backoff lasts and is
told how long to wait: through `hangar_call`, `CircuitBreakerOpen` with the
time to retry. Once the backoff has passed, the call starts it.

| Why it died | A call through a group | A call naming it | A deliberate start |
| --- | --- | --- | --- |
| the recovery saga gave up on it | never | yes, after its backoff | yes |
| a capability block stopped it | never | never | yes |
| its process crashed, or its start failed | yes, after its backoff | yes, after its backoff | yes |

The deliberate starts are `hangar_start` on the server or on its group,
`POST /api/mcp_servers/{id}/start`, `hangar_warm` naming the server, a group
adding the server with auto-start, and a failover saga starting the backup it
was configured with.

Nothing else starts a dead server:

- The health worker does not check it. It used to, every 60s, and counted
  `mcp_hangar_health_checks_total{result="unhealthy"}` for a check that sent
  nothing, so that series stops moving while a server is dead.
- The recovery saga cancels the restarts it has scheduled when it gives up, and
  when the server starts or stops.
- The bulk warm-ups skip it: the front door's at boot, and `hangar_warm` with
  no names, which now lists it under `skipped_dead`.
- `hangar_tools` lists a dead server, or a group's dead member, without
  starting it.
- The GC acts only on servers that are `ready`.

A group does not count a dead member as healthy. A member Hangar gave up on,
or one a capability block stopped, leaves rotation, and a successful start puts
it back, subject to the group's `healthy_threshold`. A member whose process
crashed stays in rotation, so the next call through the group restarts it, as
it always did. When that restart fails, or the call is refused inside the
member's backoff, the call counts as the member's failure, so a member whose
restart keeps failing leaves rotation and the group fails over.

### Other changes

- A give-up no longer also counts
  `mcp_hangar_mcp_server_stops_total{reason="shutdown"}`. It still counts
  `reason="max_retries_exceeded"`.
- `hangar_stop` on a dead server makes it `cold`.
- A server that is deleted, unloaded or reloaded away loses its lifecycle
  gauges, so a removed dead server stops reading `4`. A deletion removes them
  on every replica. Its counters stay.
- With a durable event store, a server restored `dead` or `degraded` reads so
  from boot. A server restored `ready` has no connection in the new process:
  it has no series until its first health check or call, which make it `cold`,
  not `dead`.

### a group's `circuit_breaker.reset_timeout_s` is removed

It never did anything. An open group circuit did not half-open once the
timeout passed, however long it waited: a breaker half-opens only when asked
whether to let a request through, and a group never asks. The circuit closes
once `min_healthy` members are back in rotation, after a passing health check
or a successful call, and that is unchanged. A timed probe would have been a
second way out, competing with that one, so the option was removed rather
than honoured (#1398).

Delete it from every group:

```yaml
mcp_servers:
  pool:
    mode: group
    circuit_breaker:
      failure_threshold: 10
      reset_timeout_s: 60   # delete this line
```

A config that still sets it loads, and logs `unknown_config_key` naming the
group and the key. `HANGAR_CONFIG_STRICT=1` and `mcp-hangar config check`
refuse it, as they refuse any key nothing reads: under strict mode a gateway
whose config still sets it does not start, so delete the key before
upgrading. The flat spelling
`circuit_reset_timeout_s` is reported the same way. In Python,
`McpServerGroup(...)` no longer accepts `circuit_reset_timeout_s`: passing it
raises `TypeError`.

### a group's `healthy_count` counts members that are `ready`

A group's `healthy_count` used to count every member in rotation that was not
`dead`, `cold` ones included. It now counts the members that are `ready` and in
rotation. The number of members in rotation, in any state, is a new field,
`members_in_rotation_count`: the length of the `members_in_rotation` list that
`hangar_group_rebalance` returns.

`healthy_count` changes meaning, so its value drops for any group with a member
in rotation that is not `ready`. The common case is a group whose members the
GC reaped for being idle. Before, it read `healthy_count: 2` with nothing
running; it now reads `healthy_count: 0` and `members_in_rotation_count: 2`
until a call through the group starts a member.

This affects anything that reads a group's `healthy_count` from
`GET /api/groups`, `GET /api/groups/{id}`, `hangar_details`,
`hangar_group_list`, `hangar_list`, `hangar_start` or `hangar_group_rebalance`,
or its `healthy_members` from `hangar_status`, `hangar_health` or
`hangar_metrics`. The `GroupStateChanged` event's `healthy_count` changes the
same way and gains `members_in_rotation_count`. No metric reports either count.

**A check that treats `healthy_count: 0` as a group that cannot serve now
fires for idle groups that serve fine.** A group routes as long as
`is_available` is true. To ask whether a group can take a call, read
`is_available`. To ask whether members are in rotation, read
`members_in_rotation_count`.

What the group decides is unchanged. `is_available`, the group `state` and the
`min_healthy` rule that closes an open circuit count the members in rotation
that are not `dead`, as `healthy_count` did before.

## Upgrade to 2.19.1

### a suspended session is refused

`POST /api/sessions/{id}/suspend` now blocks the session it names. Before, it
answered 200 and replicated the suspension to every replica, and no request
path read it, so the session went on calling tools.

A request that carries a suspended session id is refused before Hangar does
anything for it: no validation, authorization, approval, cold start or upstream
call. A replica refuses the session once it has read the suspension from the
shared event log. `DELETE /api/sessions/{id}/suspend` lifts it. Each refusal
logs a `session_suspended_call_refused` warning naming the session.

| Request | Refused with |
| --- | --- |
| `hangar_call`, every other `hangar_*` tool, a front door's flat tool call | a tool error: `Session suspended: this call was refused.` |
| `tasks/get`, `tasks/cancel`, `tasks/update` | JSON-RPC error `-32600`, the same message, `data.reason: session_suspended` |
| on a front door: `prompts/list`, `prompts/get`, `completion/complete`, `resources/list`, `resources/templates/list`, `resources/read`, `subscriptions/listen` | the same JSON-RPC error |

**Where a caller's session id comes from.** A suspension refuses only a caller
that carries the session id it names. Hangar reads it from one of two places,
in this order:

| Source | Honoured when |
| --- | --- |
| the session-id claim of an OIDC bearer token (`sid` by default) | the token is verified. A header cannot replace it. |
| `x-session-id` request header | the connecting peer is listed in `MCP_TRUSTED_PROXIES` |

If your identity provider puts the session id in another claim, name it with
`auth.oidc.session_id_claim`, or per issuer with `session_id_claim` on an
`auth.oidc.issuers` entry. A session id must match `[A-Za-z0-9_-]{1,128}`, the
shape the suspend route accepts. Anything else is ignored. `Mcp-Session-Id` is
not read.

To suspend API-key callers by session, put a proxy in front of Hangar that sets
`x-session-id` and removes any the client sent. List the proxy's address in
`MCP_TRUSTED_PROXIES`, which defaults to `127.0.0.1,::1`.

**What is not covered.**

- A caller with no session id carries nothing to match, and is not refused.
  Suspension does not cut off a principal. To do that, revoke its API key or
  disable it at the identity provider.
- A stdio session has no session id: a pipe carries neither source.
- With auth disabled, nothing is refused. The suspend route is then open to
  every caller, so it was never a control there.
- `tools/list`, the REST API and `/ws/events` do not check suspensions. The tool
  listing answers from Hangar's own catalogue and reaches no upstream.
- A replica that starts after a suspension does not learn of it.
- A suspension expires after 24 hours. Each replica holds at most 10,000.

### only `MCP_TRUSTED_PROXIES` decides the forwarded client address

Hangar now starts its HTTP server with uvicorn's forwarded-header handling
turned off. Before, uvicorn rewrote the client address from `X-Forwarded-For`,
and the scheme from `X-Forwarded-Proto`, for any peer in `FORWARDED_ALLOW_IPS`
(default `127.0.0.1`), before Hangar saw the request. Hangar then applied its
own `MCP_TRUSTED_PROXIES` to what was left.

Now Hangar sees the address that actually connected. It believes
`X-Forwarded-For` only when that address is in `MCP_TRUSTED_PROXIES` (default
`127.0.0.1,::1`). The client address is the rightmost forwarded entry that is
not itself a trusted proxy, which is the rule uvicorn applied. Before, behind a
proxy outside `FORWARDED_ALLOW_IPS`, Hangar took the leftmost entry, which the
client can write.

| Connection | Address that rate limiting, audit and security events see |
| --- | --- |
| directly from a client | the client's address |
| from a trusted proxy, with `X-Forwarded-For` | the rightmost forwarded address that is not a trusted proxy |
| from any other peer, with `X-Forwarded-For` | the peer's address. The header is ignored. |

What to do:

- If you set `FORWARDED_ALLOW_IPS` for Hangar, put the same addresses in
  `MCP_TRUSTED_PROXIES`. Hangar no longer reads `FORWARDED_ALLOW_IPS`.
- If requests pass through more than one proxy, list every proxy in
  `MCP_TRUSTED_PROXIES`. An unlisted hop is taken to be the client.
- A proxy on loopback needs nothing, because loopback is trusted by default.
  Its `x-session-id` is now honoured even when it also sends `X-Forwarded-For`.
  Before, the rewritten address made Hangar ignore it.
- The protected-resource metadata already read `X-Forwarded-Proto` itself, so
  the scheme it advertises is unchanged.

### traces, the security log and Langfuse carry no error text

Hangar's telemetry no longer says what a failure said: a tool's error message
can hold whatever the tool returned. A failed span ends in ERROR with an empty
status description and a bounded `error.type`. Where an exception escaped the
span, or a fault barrier handled one, the span has an `exception` event whose
only attribute is `exception.type`, with no `exception.message` and no
`exception.stacktrace`.

| Where | Before | Now |
| --- | --- | --- |
| `batch.call.<tool>` status description | the call's error message | empty; `error.type` is the error's class, e.g. `ToolInvocationError` |
| any other Hangar span an exception escapes | `exception` event with type, message and stacktrace; description `"<type>: <message>"` | `exception` event with `exception.type` only; empty description; `error.type` is the exception's class |
| a failure a fault barrier handled (event store append, discovery, cold start) | `exception` event with type, message and stacktrace | `exception` event with `exception.type` only; `error.type` as before |
| security log, failed tool call | `details.error`: the message | `details.error_type` |
| security log, repeated health-check failures | `details.error`: the message | no error field; `details.consecutive_failures` as before |
| `health_check_failed` warning log | `error=<message>` | `error_type=<class>` |
| Langfuse, failed tool call | output `{"error": <message>, "type": <class>}`, status message `Tool invocation failed: <message>`, `tool_success` score comment `<message>` | output `{"type": <class>}`, status message `Tool invocation failed: <class>`, score comment `<class>` |
| `error_type` of an upstream JSON-RPC error whose `code` is not an integer | the value sent, or `unknown` when absent | `_OTHER` |

An error type that does not look like a class name or a code is recorded as
`_OTHER`. Langfuse still receives tool arguments and results.

If a dashboard or alert matched on span status descriptions, on
`exception.message` or `exception.stacktrace`, on the security log's
`details.error`, or on the Langfuse error output, match on `error.type` or
`exception.type` instead. For the message itself, look up the call's
`ToolInvocationFailed` event in the event store, or the result the caller
received. Neither has changed.

### `scrub_baggage_for_tenant` is removed, and baggage is not forwarded

`scrub_baggage_for_tenant` is removed from `mcp_hangar.observability`, with no
replacement. If you call it, delete the call. There is nothing to do instead:
Hangar forwards no baggage.

Hangar propagates `traceparent` and `tracestate` only, over HTTP and stdio
alike, and ignores `baggage` on inbound requests. Hangar sets no baggage
itself, so this changes something only where host instrumentation or an
embedding application attached baggage to the context, or a request carried a
`baggage` key in `_meta`. Those entries no longer reach upstream servers.

## Upgrade to 2.19.0

### tenant-scoped role grants are limited to their tenant

A role bound at `tenant:<id>` is now a grant within that tenant only. That
covers an `auth.role_assignments` entry with `scope: "tenant:<id>"`,
`assign-role --scope`, and `POST /api/auth/roles/assign` with a `scope`.
Before, such a grant authorized every REST route, the `/ws/events` stream and
the `hangar_*` management tools as if it were global.

| Surface | With a tenant-scoped grant |
| --- | --- |
| `/ws/events` | only events that name the tenant |
| `GET /api/mcp_servers/{id}/tools/history` | only that tenant's invocations |
| `POST /api/admin/tools/{server}/{tool}/withdraw` and `restore` | that tenant only; no `tenant_id` means that tenant; an all-tenant withdrawal cannot be lifted |
| `/api/approvals` (list, get, resolve) | only approvals that name the tenant; approvals naming no tenant are withheld |
| every other route | 403, reason `tenant-scoped grant; route requires a global grant` |
| `hangar_*` management tools | refused, and not listed on a front door |

`hangar_call` and the continuation tools are unchanged.

If a principal needs fleet-wide access, bind its role at `global` scope. That
includes listing, starting and stopping servers, and reading configuration. It
also includes managing groups, discovery or credentials.

```yaml
auth:
  role_assignments:
    - principal: "group:platform-engineering"
      role: developer
      scope: global        # was: tenant:platform
```

Global grants, and deployments with auth disabled, behave exactly as before.

## Upgrade to 2.18.0

### adopting the enforcement `init` now writes

Nothing is required. An existing configuration is served exactly as it was in
2.17.1: no identity is declared, so a stdio caller stays anonymous, and no pins
are written, so no tool is checked against one. What follows is how to adopt
what the new `init` writes, on a configuration you already have.

### Pin what your servers serve

```bash
mcp-hangar pin --check     # what does the file claim, and what do the servers serve?
mcp-hangar pin --write     # adopt what they serve now
```

`--write` rewrites the file through PyYAML, which keeps values but **not comments
or key order**, and leaves the previous file beside it as `<config>.bak`. Bare
`mcp-hangar pin` prints the same digests if you would rather paste them into a
file you maintain by hand.

`digest_enforcement` already defaults to `block`, so a pinned tool whose schema
or description changes is refused from the moment you write the pin. That is the
point, and it is also the one thing to know before writing pins on a busy
gateway: an upstream that changes a tool stops serving it through Hangar until
you re-pin.

### declaring who calls you over stdio

`tool_access.mode: front_door` serves the upstreams' own tool names instead of
Hangar's `hangar_*` API. It is fail-closed on identity, and identity arrives
through HTTP middleware that a stdio process never enters -- so over stdio it
needs a declared caller, or it serves an empty list:

```yaml
tool_access:
  mode: front_door
auth:
  stdio:
    principal:
      id: local-user
      tenant_id: local
      roles: [viewer]     # read-only; `[]` projects no hangar_* tools at all
```

Nothing is checked here and nothing can be: a stdio server is not listening on
anything, so the process that spawned it is the trust boundary
([ADR-026](https://mcp-hangar.io/docs/adr/ADR-026-stdio-is-an-authenticated-transport)).
Over HTTP the block is ignored and the credential channel is unchanged.

Per-tenant pins for the declared `tenant_id` become matchable, so a configuration
that previously refused to boot with `PinnedToolsNeedAnIdentityError` for that
tenant now starts.

### the CLI stopped printing `mcp_server`

The CLI no longer prints `mcp_server` at people: help text says "MCP server", and
`init --mcp_servers` is now `init --servers`. The old flag still parses, so
scripts keep working. If you assert on `--help` output, it changed.

### a config generated by an older `init`

Two more things moved. `init` no longer writes a `health_check:` block -- nothing
has ever read it, so every generated config logged `unknown_config_key` and
tuning `interval_s` tuned nothing. And the servers it configures now use their
real npm packages where no official PyPI distribution exists; if you have a
config from an earlier `init` with `command: [uvx, "mcp-server-filesystem"]` or
`mcp-server-memory`, those never resolved -- replace them with
`[npx, -y, "@modelcontextprotocol/server-filesystem"]` and
`[npx, -y, "@modelcontextprotocol/server-memory"]`.

## Upgrade to 2.14.0

### A front-door tool can disappear, with no config change (#1056)

SEP-2243 makes it a client-side **MUST**: a client drops any tool whose
`x-mcp-header` annotations are invalid. Hangar forwarded the upstream definition
verbatim, so it advertised such a tool and counted it as surface delivered while
every conforming client silently dropped it.

Since this release the tool is withheld at the projection instead: absent from
`tools/list`, and `-32601` on the call. **If an upstream ships a malformed
annotation, a tool that was listed yesterday is gone today**, and nothing in your
configuration changed. The reason is in the log
(`tool_withheld_invalid_x_mcp_header`, naming the tool and what was wrong) and on
`mcp_hangar_projection_withdrawals_total{reason="invalid_x_mcp_header"}`. Scrape
that counter after the upgrade if you want to know before your users do.

An annotation is valid only when it sits on a property reachable through a pure
`properties` chain, names an RFC 9110 token, is on an `integer`/`string`/
`boolean` property, and is unique across the schema. The fix belongs upstream;
Hangar does not edit a projected schema, because that would move its digest and
break every pin.

### A legacy-era header/body mismatch now answers `-32020` (#1051)

The handshake-era front door refused a mismatch with `-32600` (`InvalidRequest`)
while `tasks/*` used `HEADER_MISMATCH` (`-32020`) for the same class of failure.
Both now answer `-32020`; the HTTP status stays 400 and nothing that was refused
before is accepted now. **Update any client branch or log query keyed on
`-32600` for this case.** Modern-protocol clients are unaffected — the SDK ladder
already answered `-32020` there.

### Eight metrics appear on `/metrics` for the first time (#1059, #1049)

These were defined and incremented on the live path, and never registered, so
they were absent from every scrape — indistinguishable from a feature that was
never built:

`mcp_hangar_approval_requests_total`, `mcp_hangar_approval_deliveries_total`,
`mcp_hangar_approval_decisions_total`,
`mcp_hangar_egress_policy_violations_observed_total`,
`mcp_hangar_projected_tools`, `mcp_hangar_empty_projection_total`,
`mcp_hangar_param_header_validation_skipped_total`,
`mcp_hangar_projection_withdrawals_total`.

A panel or alert that has been quietly returning no data starts returning rows.
The three approval counters have been dead since 2.10.0, and the queries in the
observability guide were written against them — those work now. The Audit-mode
egress counter is the signal ADR-013 calls the safe adoption path for an
`MCPEgressPolicy`, so an Audit rollout is measurable for the first time.

Nothing to change; expect graphs that were flat to start moving.

### Optional: govern what an upstream may ask a client to expose (#1057)

A new `header_exposure:` block sits beside `tool_projection:` on an mcp_server or
a group. It is **off unless you configure it**, and its default action is `warn`,
so adopting it does not change what any client sees until you say otherwise.

```yaml
mcp_servers:
  payments:
    header_exposure:
      deny_annotated: ["*token*", "*secret*", "*password*", "api_key", "*_key"]
      on_violation: warn          # warn | withdraw | refuse_boot
```

`refuse_boot` refuses to **serve the catalogue**, not to start the process: the
violation is only knowable after discovery. An unknown `on_violation` is refused
at parse rather than defaulted.

### Optional: `Mcp-Param-*` selectors in an egress policy (#1058)

`L7Policy` can now select on SEP-2243 `Mcp-Param-*` headers with the same glob
precedence as the tool-name rules. A request whose `MCP-Protocol-Version`
predates mandatory header-body validation never satisfies such a selector.

In this release the selector is reachable through the REST channel
(`PUT /api/mcp_servers/{id}/l7_policy`) only. The matching `MCPEgressPolicy` CRD
field ships separately in the operator
([operator#160](https://github.com/mcp-hangar/mcp-hangar-operator/issues/160)),
so a GitOps deployment cannot express it yet.

## Upgrade to 2.12.0

### `truncation.cache_driver: redis` now fails closed (#1007)

If Redis cannot actually serve the continuation cache -- the `redis` package
is missing, the URL does not parse, or the server cannot `SETEX` (a Sentinel
listen port) -- the gateway now **refuses to start** instead of silently
falling back to the per-replica memory cache. If your deployment booted with
`cache_driver: redis` before this release, Redis was never actually in use;
either fix the connection (the image now ships the `redis` extra, #1008) or
set `cache_driver: memory` explicitly. A truncated response no longer carries
a `continuation_id` unless the full payload was actually stored.

`pip install mcp-hangar[redis]` provides the client; it is deliberately not
part of the base install or the `full` extra.

## Upgrade to 2.11.0

### the unused-surface sweep (#969)

Nine verified-dead surfaces left over from the factory cut are gone. None had
a caller in `src/`; if you imported them in your own code, the replacements
are listed:

- **`HangarError` / `Rich*` errors, factories, `ErrorClassifier`**
  (`mcp_hangar.errors`, also re-exported from the package root). The live
  hierarchy is `mcp_hangar.domain.exceptions`; `is_retryable` stays and keeps
  matching timeout/connection-style exceptions by pattern.
- **`ProgressTracker` / `create_progress_tracker`** (`mcp_hangar.progress`,
  module deleted). MCP progress notifications are a different, live feature.
- **`HealthEndpoint` / `HealthCheck` / `get_health_endpoint`**
  (`mcp_hangar.observability`). The live probes are the `/health/*` routes;
  event-store durability get/set remains in `observability.health`.
- **`mcp_hangar.domain.bundles`** (starter/developer/data bundle catalog).
  Hot-loading from the registry (`hangar_load`) is the live path.
- **`AuditService`** (`domain.services`). Live audit is `AuditEventHandler`
  over `IAuditRepository`.
- **Tenant/catalog/package exception cluster** (`TenantNotFoundError`,
  `QuotaExceededError`, `CatalogItemNotFoundError`,
  `PackageVerificationError`, ...) plus `McpServerEntry` and
  `CatalogItemId`. There is no catalog API these could describe.
- **`HangarLoadResult` / `HangarUnloadResult`** and REST
  `serialize_tool_info` / `serialize_health_info`; the tools return dicts and
  REST serializes via `.to_dict()`.
- **Metrics helpers** `init_metrics`, `timed`, `record_*` for
  detection/behavioral features that never shipped producers.
- **`initialize_runtime` / `shutdown_runtime`** (`bootstrap.runtime`) and the
  `trace_tool_invocation` decorator; `create_runtime`, `init_tracing` and
  `get_tracer` stay.

## Upgrade to 2.10.0

### `config.yaml` warns about a key nothing reads

Unknown keys were kept and ignored at every level. They are now reported, with
the offending key and the allowed set named:

```text
auth has unknown key(s) ['enabledd']; allowed keys: ['allow_anonymous',
'api_key', 'enabled', 'oidc', 'opa', 'rate_limit', 'role_assignments', 'storage']
```

**This release warns and starts anyway.** Refusing is correct -- a misspelled
`auth` key is a gateway that believes it enabled authentication -- and is also a
breaking change for anyone carrying a stale key, so it gets a release of notice
instead of arriving in a patch.

- `HANGAR_CONFIG_STRICT=1` refuses now, which is what to set in CI.
- **the default becomes refusal in 3.0.0.** Any `unknown_config_key` warning in
  your logs today is a config that will not load then.

Checked: top-level section names, the direct keys of each section, and the keys
of an `mcp_servers.<id>` spec. Not checked: anything deeper. That is where a
single reader exists to enumerate from -- below it the keys live in around
twenty modules, and a schema hand-copied from twenty readers drifts into
rejecting valid configuration, which is worse than accepting a typo.

**New: `mcp-hangar config check [path]`.** Answers the same question without
starting a gateway, and is always strict. Exit 0 clean, 1 unknown key, 2 the
file is missing or is not YAML. It defaults to `$MCP_CONFIG`, then `config.yaml`.

```console
$ mcp-hangar config check config.yaml
FAIL config.yaml: 1 key(s) nothing reads:

  mcp_servers.math has unknown key(s) ['commandd']; allowed keys: [...]
```

## Upgrade to 2.9.0

Drop-in for every deployment that runs the gateway. Nothing about a served
Hangar changes. One tool starts working, and a Python API that no shipped code
path ever executed is gone.

### `hangar_load` can now succeed, and wants `uvx` or `npx` on PATH

Hot-loading has been enabled by default and unable to complete since it shipped:
bootstrap handed its resolver a runtime table with every entry `False` and an
empty installer list, so every call answered

```json
{"status": "failed", "message": "No compatible package found (missing runtime?)",
 "warnings": ["Available runtimes: []"]}
```

It now resolves `pypi` packages through `uvx` and `npm` packages through `npx`,
and reports availability from the installers rather than from a hardcoded table.

The runtime has to be on the gateway process's PATH, which is the part to check
before expecting different behaviour:

- **the published container image carries neither `uvx` nor `npx`**, so
  hot-loading still fails there — now with a message naming what is missing
  rather than an empty list. Derive your own image from ours and add `uv`,
  Node, or both if you want it working in a container.
- running from a `pip install`, install [uv](https://docs.astral.sh/uv/) for
  PyPI-published servers and Node for npm-published ones. Either alone is fine.

`oci` and `mcpb` packages remain unloadable, deliberately: OCI needs a container
runtime the image does not ship, and `mcpb` has no defined install path. Both
are now reported *unavailable* instead of being selected and then dropped.

Nothing to do if you do not use `hangar_load`. `hot_loading.enabled: false`
keeps the tool switched off.

### The `fastmcp_server` factory stack is gone

Removed from `mcp_hangar.fastmcp_server`: `MCPServerFactory` with its
`builder()` and `create_asgi_app()`, `MCPServerFactoryBuilder`,
`HangarFunctions`, `ServerConfig`, the thirteen `Hangar*Fn` protocols, and the
ASGI combiners `create_health_routes`, `create_combined_asgi_app` and
`create_auth_combined_app`.

**Nothing about a running Hangar changes.** No shipped code constructed any of
it. `serve --http` builds its MCP server in `mcp_hangar.server.bootstrap` and
its ASGI app in `mcp_hangar.server.lifecycle.mcp_app_for_serving`, and has never
gone through the factory. The two assemblies had drifted far enough to prove it:
the factory mounted flat `/health` and `/ready`, while a running Hangar serves
`/health/live`, `/health/ready`, `/health/startup` and `/metrics`.

Keeping a second construction path that looked serviceable is what made four
bugs possible (#592, #594, #595, #596): each was a capability wired into the
factory, which made it appear wired and shipped it dead.

**If you were embedding through the factory** there is no drop-in replacement,
because the factory was never how the product ran. Either run the gateway
(`mcp-hangar serve --http`) and drive it over MCP or the REST API, or call the
composition root the CLI itself uses: `server.bootstrap` to build and register,
`lifecycle.mcp_app_for_serving` for the ASGI app, and
`server.api.middleware.create_auth_enforced_app` to apply the same
authentication. Those are tested on every PR and are what a released Hangar
executes.

`HANGAR_SERVER_NAME` is unchanged and still exported from
`mcp_hangar.fastmcp_server`. The v0.4.0 note further down names the factory as
the successor to `setup_fastmcp_server()`; it describes what that release did
and stays as history.

## Upgrade to 2.8.0

Two things can break a build rather than a deployment: an extra that no longer
exists, and a bundled monitoring stack that has moved to the Helm chart.

### `pip install mcp-hangar[containers]` now fails

The `containers` extra is gone. It installed `testcontainers` for a test tier
that never ran — those tests were gated behind `--run-containers` / `--run-slow`
and no CI job, `Makefile` target or script ever passed either flag, so every one
of them reported `skipped` on every run. Nothing in the shipped package imported
it.

Drop `[containers]` from your install line. If you depended on `testcontainers`
yourself, depend on it directly.

### The bundled compose monitoring stack is gone

`monitoring/` and `docker-compose.monitoring.yml` are removed from the
repository. The four Grafana dashboards and the 30 Prometheus alert rules ship
with the Helm chart instead: `dashboards.enabled` renders them as
sidecar-labelled ConfigMaps, `prometheusRule.enabled` renders a `PrometheusRule`.

Instrumentation is untouched — `/metrics`, tracing and the OTLP exporter are
unchanged; only bundled config moved. There is no one-command local Grafana any
more. If you were running it, either use the chart or keep a copy of the compose
file from the 2.7.0 tag.

### The published container runs Python 3.14

`pip install` still supports 3.11 through 3.14, and 3.14 is now a required CI
citizen rather than an advisory one. Relevant only if you build on top of our
image and pin something against the interpreter version.

### Three unused symbols left the application layer

`CallbackAlertSink` and `LogAuditStore` are gone from
`mcp_hangar.application.event_handlers`, and `detect_runtime_availability` with
its `IRuntimeChecker` protocol from `mcp_hangar.application.services`. None had a
caller outside this repository's own tests.

- **`CallbackAlertSink`** — production `get_alert_handler()` builds a
  `LogAlertSink`. To capture alerts in your own code, implement the ABC:

  ```python
  from mcp_hangar.application.event_handlers.alert_handler import Alert, AlertSink

  class CapturingSink(AlertSink):
      def __init__(self) -> None:
          self.alerts: list[Alert] = []

      def send(self, alert: Alert) -> None:
          self.alerts.append(alert)
  ```

- **`LogAuditStore`** — it could not have served as an audit store: `query()`
  raised `NotImplementedError`, because a log sink cannot answer a query. Write
  the sink you want against the `AuditStore` ABC, or use the OTLP exporter path
  (`OTLPAuditEventHandler` / `IAuditExporter`), which is built for shipping
  audit records off the box.

- **`detect_runtime_availability`** — no replacement, deliberately. Ask the
  installer you care about (`is_runtime_available()`) and construct the
  `RuntimeAvailability` yourself, which is all the removed function did, in a
  fixed order, for a list it did not validate.

`AlertSink`, `Alert`, `LogAlertSink`, `AlertEventHandler`, `get_alert_handler`,
`AuditRecord`, `AuditStore`, `InMemoryAuditStore`, `AuditEventHandler`,
`get_audit_handler`, `PackageResolver` and `RuntimeAvailability` are unchanged.

## Upgrade to 2.7.0

Drop-in for most deployments. Two behaviours change without a config change:
`approval_channel`, which was recorded and ignored, now selects where approvals
are notified; and the MCP endpoint stops handing out session ids. Read the
`approval_channel` section if any of your policies set it, and the session
section if anything in front of your pods pins traffic.

### The MCP endpoint no longer hands out a session id

`initialize` returns no `Mcp-Session-Id`, and no request needs one.

A session lived in one replica's memory, so a client that initialized against one
pod and called against another was told `Session not found` -- 13 of 15 attempts
through a three-replica Service. Session affinity papered over that and could not
fix it: a pin does not outlive its pod, so a rolling restart or a scale-down took
the session with it.

| | before | from 2.7.0 |
|---|---|---|
| `initialize` | returns `Mcp-Session-Id` | returns no session id |
| a request carrying a stale or foreign `Mcp-Session-Id` | `Session not found` | served; the header is ignored |
| `DELETE /mcp` | `200` | **`405 Method Not Allowed`** |

The last row is the only one that can surface in a client's logs. There is no
session to terminate, so teardown is refused rather than acknowledged.

**What this does not change.** Nothing about the 2026-07-28 revision, which has
no sessions at all and was already served this way. Nothing about session
*suspension* (`/api/sessions`), which keys on the caller identity from
`x-session-id` or the JWT `sid` claim and never on the transport. Nothing about
authorization, which is per request.

**Deployments.** Sticky routing is no longer a requirement for a replica set --
see [running more than one replica](cookbook/25-multiple-replicas.md). Existing
pinning is now merely unhelpful rather than wrong, so there is no rush to remove
it; leave it if you still run an older gateway behind the same ingress.

### `front_door` no longer serves an empty tool list after a restart

Also fixed here, and worth knowing whether it happened to you. In
`tool_access.mode: front_door`, `tools/list` **is** the per-tenant projection, and
the projection was built from whatever that replica had started. A replica that
had started nothing served an empty list to a valid tenant, with no client-
reachable way to fix it, and two replicas that had warmed different servers
answered the same tenant differently.

A `front_door` gateway now starts every configured mcp_server at boot, on its own
thread so readiness never waits on a backend handshake. A backend that fails to
start is logged as `front_door_warmup_failed` rather than costing the others their
projection. `egress` is unchanged: backends still start lazily on first use.

### A consent gate no longer disappears on restart

Fixed, not a migration step — but worth knowing whether it happened to you.

The tool-access-policy store held `allow_list` and `deny_list` and nothing else,
and the startup replay rebuilt policies from those two fields, assigning over
whatever the YAML had already registered. A server with `tools.approval_list` in
its config and **any** prior policy update over the REST API came back **ungated**
after a restart: the tools it named ran without being held, and the startup check
that guards this class saw no `approval_list` left to demand a gate, so the boot
was clean.

The store now persists the approval fields and the replay hands back whole
policies. An existing database is widened in place on first open. A row written
by an older build carries no approval columns; rather than let that erase a gate
one last time, the replay carries the in-force gate forward and logs
`tap_replay_carried_approval_gate`.

Nothing to do. If a gate was lost to this, it is back on the next restart — the
YAML declaration was never what went missing. If you keep audit records, calls to
`approval_list` tools between an affected restart and this upgrade ran without a
human decision.

### `approval_channel` now routes, and the built-in channel is renamed

`approval_channel` was documented as a policy's delivery channel and merged
carefully across scope narrowing — and dispatched nowhere. One delivery, built
from the global `approvals.channel`, handled every approval whichever policy
raised it. A config that set `approval_channel: slack` on one server and
something else on another got one channel, silently.

They now route as written. **Check your policies before upgrading**: if two
servers name different channels and only one adapter is installed, the other
now degrades to `noop` where it previously borrowed the global channel.

The core channel formerly called `dashboard` is now `event_stream`. It was named
after a management UI that shipped with the Hangar Cloud tier and was archived
with it, and it never pushed to that UI anyway — its `send` wrote a log line
while its docstring claimed a WebSocket integration that was never wired. The
new name points at the surface that does carry the notification: the
`ToolApprovalRequested` domain event on `/api/ws/events`.

`channel: dashboard` still resolves, to the same delivery, and logs
`approval_delivery_channel_renamed` once at boot. No config change is required.

### An armed gate now says when nobody is listening

A policy that gates a tool while its channel reaches nothing outside the process
— `noop`, or a vendor name no installed package claims — is now reported at
startup:

```text
subsystem_configured_but_unreachable
  subsystem=approval_delivery
  required_by="tools.approval_list on mcp_server:payments (channel 'slack')"
  fail_closed=False
```

The gateway still starts. The gate is fail-closed by timeout, so what is missing
is a signal rather than enforcement, and refusing the boot over a notification
channel would trade a degraded notify path for an outage. A deployment that
wants the refusal opts in:

```yaml
approvals:
  delivery:
    required: true
```

Three metrics land with it —
`mcp_hangar_approval_requests`, `mcp_hangar_approval_deliveries` and
`mcp_hangar_approval_decisions`, all labelled by channel. See
[Observability → Approval Gate](guides/OBSERVABILITY.md).

### Removed

`hangar_approve_prompt`, an MCP tool nothing registered, whose docstring pointed
at an `approvals.channel: mcp_prompt` that no builtin or entry point has provided
since 2.0. If you were calling it, you were getting a `tool not found`.

## 2.6.0 — three things to check before you roll out

Two of these can stop a deployment that works today, and both are in the same
place: enforcement that was advertised and did not run now runs. Read the first
two before upgrading. The third is additive.

Nothing changes for a gateway with authentication off, except that it may refuse
to start for the reason in §1.

### 1. Per-tenant digest pins with authentication off now refuse the boot

A digest pin could only be declared under a tenant:

```yaml
tool_projection:
  digest_enforcement: block
  tenant_overrides:
    "tenant:a":
      pins: { refund: <sha256> }
```

and the tenant reaches the enforcement path from the authenticated principal and
nowhere else. So on a gateway with `auth.enabled: false` — where every caller is
anonymous and carries no tenant — **no pin was ever matched**. Drift stayed
computable and nothing stopped it, while `initialize` went on advertising
`io.mcp-hangar.digest-pinning` with all three enforcement modes. The same miss
took the task path with it: nothing bound a relayed task to a digest, so the
fail-closed re-verification on result retrieval had nothing to check.

That configuration now fails the boot rather than serving a guarantee it cannot
keep:

```text
digest pins are declared per tenant (payments.tenant:a.refund) and authentication
is disabled (`auth.enabled: false`), so no caller carries a tenant id and not one
of those pins can ever be matched -- schema drift would be counted and nothing
would be stopped. Either enable authentication so callers arrive with the tenant
these pins name, or move them to the all-tenants `tool_projection.pins:` block,
which holds every caller including an anonymous one.
```

**What to do.** Either turn authentication on, so callers arrive carrying the
tenant the pins name, or move the pins to the new all-tenants block, which holds
every caller including an anonymous one:

```yaml
tool_projection:
  digest_enforcement: block
  pins:                     # every caller
    refund: <sha256>
```

Both forms may be used together. A pin declared for a tenant wins over the
all-tenants one for that tenant — narrowest first, the order the tool-access
policies already resolve in.

**Who is unaffected.** A gateway with authentication on. Its per-tenant pins were
being enforced and continue to be, unchanged.

### 2. The `hangar_*` tools now require the permission their REST twin requires

`hangar_call` authorized every call it dispatched. The other twenty-one
`hangar_*` tools authorized **nothing** — so with authentication on, any valid
credential could stop a server, load one, reload the configuration or approve a
discovered upstream over MCP, while the same operations over REST were refused
for the same identity in the same process.

Authorization is now resolved from the tool name, mirroring the REST route that
performs the same operation. No permission was invented and no role changed:

| Tool | Permission | Built-in roles that hold it |
| --- | --- | --- |
| `hangar_list`, `hangar_status`, `hangar_details`, `hangar_tools`, `hangar_health` | `mcp_servers:read` | admin, provider-admin, developer, viewer |
| `hangar_start`, `hangar_stop`, `hangar_warm` | `mcp_servers:lifecycle` | admin, developer |
| `hangar_load`, `hangar_unload` | `mcp_servers:write` | admin, developer |
| `hangar_reload_config` | `config:reload` | admin |
| `hangar_discovered`, `hangar_sources` | `discovery:read` | admin, provider-admin, developer, viewer, auditor |
| `hangar_discover` | `discovery:trigger` | admin, provider-admin |
| `hangar_approve`, `hangar_quarantine` | `discovery:approve` | admin, provider-admin |
| `hangar_group_list` | `group:read` | admin, provider-admin, developer, viewer |
| `hangar_group_rebalance` | `group:update` | admin, provider-admin |
| `hangar_metrics` | `metrics:read` | admin, provider-admin, viewer, auditor |
| `hangar_fetch_continuation`, `hangar_delete_continuation` | `tool:invoke` | admin, provider-admin, developer, service-account |

`hangar_call` is unchanged: it still checks `tool:invoke` per call in the batch,
which is finer than one entry here could express.

**What to check.** Any API key or token that drives the fleet over MCP. If it
was working because MCP asked for nothing, it now needs the role its REST
equivalent has always needed. Two combinations surprise people:

- **`provider-admin` cannot start, stop, load, unload or reload.** It holds
  `mcp_servers:read` and not `:write` or `:lifecycle`, and not `config:reload` —
  deliberately, and it could not do those things through the REST API either.
  An operator key that needs lifecycle wants `admin`, or a custom role holding
  exactly the permissions above.
- **`developer` cannot approve, quarantine, trigger discovery, rebalance a group
  or read metrics.** It holds fleet read, write and lifecycle, and none of the
  discovery-approval, group-update or metrics permissions.

A refused call answers with the permission it wanted, so the log names what to
grant:

```text
Not authorized to call 'hangar_stop': mcp_servers:lifecycle permission required
```

**A gateway with authentication off is unchanged** — every call is allowed, as it
already was on the `hangar_call` path. `--unsafe-no-auth` behaves exactly as
before.

`metrics:read` is now enforced on `hangar_metrics`. The unauthenticated
`/metrics` scrape endpoint is untouched; it is on the auth skip list and stays
there.

### 3. `front_door` shows an operator a control plane

Additive, and nothing to do. `front_door` served flat upstream names and no
`hangar_*` to anybody, so an operator on a front door had no management surface
over MCP at all and had to run a second instance in `egress` to get one.

A management tool is now listed exactly when the caller is authorized to call it
— the same table as §2, the same authorizer. An agent principal sees what it saw
before; an operator's list grows by the tools its role permits. Nothing is shown
that could not be called, and a name that is not shown is still `-32601`.

With authentication off the management surface stays empty, which is stricter
than the invoke path is on the same gateway. That is deliberate: a front door
that shows an unauthenticated caller nothing today should not start showing it a
control plane.

`egress` is untouched and still serves every caller the whole meta-API. There it
is not a management surface that happens to be visible — it *is* the surface,
and a client without `hangar_call` reaches no upstream tool at all.

New metric: `mcp_hangar_projected_tools`, a histogram of how many tools a
front-door `tools/list` returned, labelled `kind=governed|management`.

### Also: one log line per config-file remote upstream

A `remote` server declared in `config.yaml` is outside the SSRF policy — it gets
neither the registration check that answers `400 ssrf_blocked` on the REST path,
nor the connect-time re-resolution added in 2.5.0 that closes DNS rebinding. That
exclusion is deliberate (the file is trusted input; see ADR-021) and has not
changed. What has changed is that startup now says so, once per such upstream,
naming it and its endpoint.

Nothing is refused and no request path is affected. If you want an endpoint
checked, register it through the REST API instead of the file.

## 2.5.3 — two things a client may notice

Every change in this release is a defect fix and nothing you wrote has to
change. Two of them are visible from outside the gateway, so they are worth
acting on rather than reading past.

### `prompts/list` and `resources/list` now answer `-32601`

The gateway advertised the `prompts` and `resources` capabilities on every
deployment and served neither. Nothing hard-coded that claim — the SDK derives
each capability from whether its handler is registered, and the framework
registers both unconditionally, empty or not.

The cost was not the missing feature; it was the lie. `{"prompts": []}` tells a
conformant client *this server has no prompts*, which is a different statement
from *this gateway does not carry prompts*, and nothing on the wire
distinguished them. Registered upstreams with prompts and resources were
invisible with no error anywhere.

| | before | after |
| --- | --- | --- |
| `initialize` capabilities | `prompts`, `resources` advertised | neither advertised |
| `prompts/list`, `resources/list` | `200` with an empty list | `-32601` Method not found |

**Who is affected.** A client that reads the advertised capabilities before
calling — which the specification tells it to do — sees no `prompts` capability
and does not call. Nothing to change. A client that calls these methods
unconditionally and treats a JSON-RPC error as fatal will now fail where it
previously received an empty list; it needs to check capabilities first.

This is derived rather than inverted: when the gateway proxies an upstream's
prompts and resources (#889), the capabilities return on their own.

### An upstream's tool catalogue may grow

The gateway never finished the MCP handshake — it sent `initialize` and went
straight to `tools/list`, skipping the `notifications/initialized` the lifecycle
requires. A server is entitled to defer work until that notification arrives,
and servers do: against the official reference server, a tool registered in its
`oninitialized` handler was neither listed nor callable.

**What to expect.** If your upstream registers tools on initialization, this
release discovers them for the first time, and its catalogue legitimately grows
after the upgrade. Anything asserting on a **tool count** will notice. Tool
**digests** are unaffected: the pinned surface is unchanged, so no existing pin
moves — including the ones on tools that carry the newly-forwarded `title`,
`annotations`, `execution`, `icons` and `_meta`.

The notification is best-effort. An upstream that mishandles it gets a warning
in the log rather than a failed start.

## 2.5.1 — restart to re-arm a defence 2.5.0 lost, and check one configuration

Drop-in from 2.5.0 in the sense that nothing you wrote has to change. Two things
are worth acting on rather than reading past.

### The connect-time SSRF guard was not surviving a restart

2.5.0 added a second SSRF check on every outbound connection, with the
connection pinned to the validated address, so a hostname that passed
registration could not be re-pointed at `169.254.169.254`, `10.x` or
`127.0.0.1` before the next tool call. The flag that arms it was never written
to the stored server record, so **any server rebuilt from that record came back
without it** — after every restart, and on every replica that learned of the
registration from the shared log rather than performing it.

**What that means for a gateway running 2.5.0.** If it has restarted since a
`remote` server was registered through the REST API or by discovery, that
upstream has been reached with registration-time validation only. The endpoint
was still checked once, when it was registered; what lapsed is the re-check that
defends against the name being re-pointed afterwards. In a replica set, only the
replica that handled the registration ever had the guard.

**What to do: upgrade and restart.** The guard is restored for servers already
in the store — no re-registration, no edit to the database. One deliberate
exception: a stored endpoint that is a private literal keeps 2.5.0's behaviour,
because such a row can only have come from discovery reporting a container
address, and arming the strict policy over it would refuse an upstream that
works today. Re-registering such a server writes the provenance that scopes the
guard correctly.

**One behaviour to expect once it is armed.** Guarding is also pinning: a
guarded connection goes to one validated address rather than letting the client
walk a multi-address DNS answer, so a dead address behind a healthy name fails
the call instead of being skipped. That shipped in 2.5.0; what changes here is
how much of your fleet it covers.

### A `coordination:` block with no `persistence.backend` is now refused

2.5.0 refused a declared cluster on a backend the replicas cannot share, and
said nothing when no backend had been selected at all. The outcome is the same
either way — no lease keeper, every replica managing the fleet, every one
reporting `manages_fleet: true` — so it is now refused too.

**Who is affected:** a configuration carrying `coordination:` while storage is
still configured through the legacy per-subsystem keys (`event_store.driver`,
`auth.storage.driver`). That deployment may well share one PostgreSQL, and it
was never coordinating through it. It booted on 2.5.0 and will not boot on
2.5.1 until it says where it persists:

```
this gateway is configured as part of a cluster (`coordination:`), and no
storage backend has been selected. ... Set `persistence.backend: postgresql`,
or remove the `coordination:` block to run this as a single gateway.
```

Both ways out are in the message. A single gateway that never declared
`coordination:` is unaffected, whatever its storage.

## 2.5.0 — nothing changes until you select a storage backend

The release adds `persistence.backend` and multi-replica coordination. **An
existing configuration that sets neither is unaffected**: omitting `persistence`
keeps the per-subsystem storage behaviour exactly as it was, which is deliberate
— a storage rewiring must not change what a running deployment does.

Everything below applies only once you opt in.

### Selecting a backend takes over every persisted concern

`persistence.backend: sqlite | postgresql` chooses storage for all of it at
once: the event log and its delivery mark, server configuration, the audit
trail, saga state, approvals, API keys, roles, tool-access policies, metric
history and the management lease. A backend serves every one of them or
selection is refused, which is what makes the half-configured deployment
unrepresentable — before 2.5.0 you could select the PostgreSQL auth driver and
silently lose tool-access policy management with it.

Two consequences to check before you roll out:

- **`${VAR}` in configuration is interpolated everywhere.** It used to work
  inside `mcp_servers.<id>.auth` and nowhere else, while the documentation
  described it as a property of configuration. If you kept a secret out of the
  file the way the production checklist says to, and it silently arrived as the
  literal characters, this is why. The refusal moved with it: a `${VAR}` with no
  value and no `:-default` has always been fail-closed, and now fails the whole
  boot rather than only the `auth` sub-block. Check the keys you never had to
  set before -- `${VAR:-}` allows an empty value explicitly. A value that
  *contains* a literal `${...}`, such as a generated password, is safe: the
  document is interpolated once, so the substituted text is never rescanned.
- **A per-subsystem key that names a different backend now refuses startup.**
  `auth.storage.driver` and `event_store.driver` are compared against your
  selection, and a contradiction fails the boot rather than being resolved by a
  precedence rule. Whichever way such a rule fell, half of what you wrote would
  be ignored — and the half that loses is the one written most recently.
  `memory` is exempt: it is a testing choice, not a storage backend.
- **`event_store.allow_memory_fallback` no longer has anything to decide.** With
  a backend selected, the log and its delivery mark come from it, and a backend
  is durable as a whole. Keep the key if you are not selecting a backend; it
  still fails a non-durable store fast there.

**There is no migration between backends.** Selecting PostgreSQL on a gateway
that has been running on SQLite starts an empty database — it does not move
what is in the file.

### Selecting PostgreSQL turns coordination on, at one replica

This is the one that can surprise a single-node deployment. Coordination keys
off whether the storage **can be shared**, not off how many replicas you run, so
a single gateway on PostgreSQL takes a management lease and reports
`coordinates_with_peers: true`. It manages the fleet, because it is the holder —
nothing stops working.

What does change on that deployment: **registering a `subprocess`, `docker` or
`container` server through the API is refused** (HTTP 422), because those modes
attach a child process's stdio to one gateway and any peer that learned of such
a server would start its own copy. Servers already declared in `config.yaml`
keep working — the refusal is on the registration path, not the startup one.

If that deployment is genuinely single-node and wants to keep registering local
modes at runtime, stay on `persistence.backend: sqlite`, which is not shareable
and therefore not coordinated.

The message says so: it names the condition — storage peers can share — and
offers `persistence.backend: sqlite` as the alternative to `remote` mode. It
used to end "or run a single instance", which read oddly when you already were
one.

### A declared cluster refuses a child-process server outright

The paragraph above is about *runtime registration*. Servers declared in
`config.yaml` take a different path, and when the deployment declares a
`coordination:` block they are now refused **at startup**, naming every
offender at once:

```
this gateway is configured as part of a cluster (`coordination:`), and
'reports' is 'subprocess'. ... Use `remote` mode for servers several replicas
must serve, or remove the `coordination:` block to run this as a single gateway.
```

Without the block nothing here fires, which is the whole point of asking on
that axis: a single gateway that merely uses PostgreSQL keeps running its child
processes exactly as before.

What this replaced is worth knowing if you ran an earlier candidate. Such a
server loaded on every replica and only the lease holder could start it, so
`GET /api/mcp_servers/<id>/tools` answered with the server's tools on one pod
and an empty list on the others, and starting it on any other pod returned a
`409`.

### A `coordination:` block requires PostgreSQL

Adding `coordination:` is the statement that these replicas are meant to be
**one** gateway. On a file-backed backend it refuses to start, because replicas
that cannot share storage are not a cluster — each would hold its own fleet and
its own lease and never notice the others. That is not hypothetical: three
replicas on SQLite each reported `manages_fleet: true`, with every health check
green.

Running many pods each with their own storage stays legitimate — that is many
gateways, and nobody's business but yours. What is refused is calling them one.

### If you already run more than one replica

Through 2.4.0 the documentation said not to, and the failure was silent rather
than loud. On 2.5.0, to make a replica set safe you need all three of: one
PostgreSQL every replica shares, a `coordination:` block, and `remote`-mode
servers. Then check it pod by pod rather than through the Service — exactly one
should answer `manages_fleet: true` at `GET /api/system`.

Two costs are worth knowing before the rollout rather than after: rate limits
are counted **per instance** (three replicas admit three times the configured
rate — a fleet-wide cap belongs at the ingress), and anything travelling by the
shared log reaches peers within a poll interval rather than immediately.

The full recipe is [cookbook 25](https://mcp-hangar.io/docs/cookbook/25-multiple-replicas);
the decisions and their failure modes are in
[ADR-020](https://mcp-hangar.io/docs/adr/ADR-020-high-availability).

## Discovery: namespace policy moves to the Kubernetes source

`discovery.security.allowed_namespaces` and `discovery.security.denied_namespaces`
belong to the Kubernetes source now, not to the core's security config. They
were the only source-specific rules in a component that is otherwise
source-agnostic, and they were applied behind a check on the source's name --
so any other source passed that stage with nothing validated and nothing said.

**Who is affected:** deployments that set either key.

**What to do:** move them under the kubernetes source's own entry:

```yaml
discovery:
  sources:
    - type: kubernetes
      namespaces: [apps]
      denied_namespaces: [kube-system, default]   # was discovery.security.*
```

The old location still works and is applied when the new one is absent, with a
`discovery_namespace_policy_deprecated_location` warning at startup. It will be
removed in a later release. Moving a security setting silently is the one
migration that must not happen quietly: a deployment that denied `kube-system`
must not start accepting it because a key changed address.

Defaults are unchanged -- `kube-system` and `default` are still denied when
nothing is configured.

A source can now declare its own rules through `DiscoverySource.policy_violation`,
which is optional: a source that does not implement it raises no objection, so
existing third-party sources keep working untouched.

## Discovery: an unknown `source_type` now refuses to start

A discovery source configured with a type nothing provides used to be skipped
with a warning, and the gateway carried on with that source absent. A typo in
`type:` therefore produced a running gateway with no discovery and one line in
the log. It now raises at startup, the way an unknown `event_store.driver`
already did.

**Who is affected:** deployments whose configuration names a source type that
is not installed. They were already not getting that source; now they are told.

**What to do:** fix the type, or install the package that provides it. The
error lists the types that are registered.

A missing *optional dependency* is unchanged -- `ImportError` still degrades
with a warning, because that is a deployment shape rather than a mistake in the
configuration.

Third-party sources now register under the `mcp_hangar.discovery_sources` entry
point group, so adding one no longer means patching the core.

## Discovery: an unknown `mode` now refuses to start

A discovery source whose `mode` was misspelled used to fall back to `additive`.
That was especially dangerous for a source intended to be `authoritative`: the
gateway stayed up, but never removed servers that disappeared from discovery.
The configured value is now parsed as a `DiscoveryMode` and startup refuses
unknown values.

**Who is affected:** deployments with a discovery source whose `mode` is not
`additive` or `authoritative`, including capitalization variants such as
`Authoritative`.

**What to do:** correct the value in the source configuration. An omitted mode
still defaults to `additive`.

## `auth bootstrap-admin` requires `--show-key` when API keys are the only way in

On a deployment with no trusted OIDC issuer, omitting `--show-key` is now
refused before anything is written:

```
Error: Nothing could use this administrator: API keys are the only
authenticator, and the key's secret would not be printed.
```

**Who is affected:** anything that scripts `mcp-hangar auth bootstrap-admin`
against a config without an `auth.oidc` block. Add `--show-key` and capture the
secret the run prints.

**Why it refuses rather than warns.** The claim is one-shot and the key is
stored hashed, so a run that ends without printing the secret can be neither
repeated nor recovered from. It used to end by advising a re-run with
`--show-key`, at the exact moment re-running had become impossible: the second
run answers "The initial administrator has already been bootstrapped", and
`bootstrap-admin` is the only subcommand in the auth CLI. The refusal costs one
command; the advice cost the deployment.

Nothing changes for a deployment that trusts an OIDC issuer -- the principal
authenticates on its own identity and needs no secret. That run's closing
message no longer suggests a second chance exists, because it does not.

A store whose claim has already been spent with the secret discarded is
recovered by clearing its `initial_admin_bootstrap` row, or by starting from a
fresh auth store, and re-running with the flag.

## Removed: `EventBus.on_error`

The hook that registered a callback for exceptions raised inside event handlers
is gone, along with the list it appended to.

**Who is affected:** only code that calls `EventBus.on_error(...)`. Nothing in
Hangar ever did, so the loop that invoked those callbacks ran zero times on
every handler failure -- dead code in the one path that only executes when
something is already wrong. `IEventBus`, the port the application layer depends
on, never declared it.

**What to do:** nothing, unless you registered a callback. If you did, the
information it carried is now a metric: a handler that raises increments
`mcp_hangar_errors{component="event_handler"}`, labelled with the exception
type, and the `event_handler_error` log line now names the failing handler.

The fault barrier itself is unchanged -- one failing handler still does not stop
the others, and `publish()` still does not raise.

## Removed: eight domain event classes that nothing emitted

`CatalogItemApproved`, `CatalogItemDeprecated`, `CatalogItemPublished`,
`CatalogItemRejected`, `ToolSchemaChanged`, `ToolSchemaDriftDetected`,
`BehavioralModeChanged` and `CapabilityDeclarationMissing` are gone from
`mcp_hangar.domain.events`.

**Who is affected:** only code that imports one of those names. No deployment
can have received one of these events, because nothing in Hangar has ever
constructed one -- they were vocabulary for features that were never built, and
an audit found them with no producer and no consumer anywhere in the tree.

**What to do:** delete the import and any handler registered against it. Such a
handler has never been called, so removing it changes no behaviour.

A stream cannot contain one either, so no event store needs migrating. The
remaining unemitted events -- the five discovery ones, four quarantine ones and
`PolicyPushRejected` -- are deliberately kept: those features are live or
planned, and the missing emitter is tracked rather than papered over.

## 2.3.0 — two things to check before you roll out

Neither affects a default deployment. The first matters only if you import the
concrete launchers from the domain layer; the second only if you set
`auth.storage.driver: event_sourcing`.

> The work below was written against a planned 2.2.2. That release was never
> cut -- it became 2.3.0 when the launcher removal landed, so everything here
> ships in 2.3.0.

### The deprecated launcher import paths are gone

Only affects code that imports the concrete launcher classes from the domain
layer. If you import them from `mcp_hangar.infrastructure.launchers`, which is
where they live and what the deprecation warning has been telling you since
**v1.0.2**, nothing changes.

Two import paths were removed:

```python
# Both of these now raise.
from mcp_hangar.domain.services.mcp_server_launcher import DockerLauncher
from mcp_hangar.domain.services import DockerLauncher

# This is the one to use, and always was:
from mcp_hangar.infrastructure.launchers import DockerLauncher
```

The same applies to `SubprocessLauncher`, `ContainerLauncher`, `HttpLauncher`,
`ContainerConfig`, `McpServerLauncher` and `get_launcher`.

`mcp_hangar.domain.services` still exports the launcher **port**,
`IMcpServerLauncher`, along with `LaunchResult` and `TransportClient`. It is the
concrete implementations that moved out — a domain package re-exporting
infrastructure classes is what the deprecation was about.

The shim emitted a `DeprecationWarning` on import from v1.0.2 onward, so a run
of your test suite with warnings visible will list every call site:

```bash
python -W error::DeprecationWarning -m pytest
```

Removing it also broke a real import cycle: the domain reaching for the
concrete launchers is what forced two sagas to import their saga manager inside
a function body rather than at module level.

### If you run `auth.storage.driver: event_sourcing`, read this before upgrading

On that driver, API keys and role assignments were written to the event store
correctly and could not be read back: the writer accepts any domain event, the
reader looked the class up in a hand-maintained table that listed 30 of the 116
event types, and all five the auth aggregates emit were missing. Every API key
stopped authenticating across a restart, and role assignments were invisible
after one. Affected from **1.2.2** (when the driver landed) through **2.2.1**;
`memory` is the default and `sqlite`/`postgresql` were never affected.

**Nothing was lost** — only the read path failed — which is exactly why this
needs planning rather than celebration:

> Credentials and role assignments you believed were gone start working again
> the moment you upgrade, including any `admin` assignment made in that window.

Revocations are events too and replay in order, so anything you revoked stays
revoked. Look at what is dormant before you roll out, and revoke what you do not
want live. The canonical guide has the two `sqlite3` commands for that:
<https://mcp-hangar.io/docs/upgrade/>.

Also in this release, and needing no configuration change: events written before
the `provider` -> `mcp_server` rename (stores from 1.0.1 or earlier) reach their
handlers again instead of replaying into nothing, and a `datetime` field on a
persisted event comes back as a `datetime` rather than a string.

---

## 2.2.0 — action required before you roll out

2.2.0 is a security release. It is a minor rather than a patch because it
changes behaviour that working deployments rely on. Three things can
break a working deployment, and two of them fail silently:

1. **Operator API key.** `POST`/`DELETE /api/mcp_servers/{id}/l7_policy` now
   requires `policy:write` instead of `mcp_servers:write`. A `developer` token
   stops delivering compiled egress policy — the CRD still reports `Compiled`
   and nothing reaches the enforcement point. Move operator keys to
   `provider-admin`, which gained `mcp_servers:read` + `policy:write` for
   exactly this.
2. **OPA policies.** A non-boolean verdict was treated as *allow* (including a
   policy returning the string `"deny"`). It is now a denial. A policy that
   returns an object or a string flips from allowing everything to denying
   everything.
3. **`tool_access.mode`.** A misspelled value used to fall back to `egress`
   with a warning; the server now refuses to start. An absent key still means
   `egress`.

Also changed: REST authorization is enforced on every route (`/config`,
`/discovery`, `/groups`, `/sessions`, `/tools`, `/approvals` reads and the whole
`/auth` subtree previously made no authorization decision at all);
`POST /api/config/reload` no longer accepts a caller-supplied `config_path`;
approvals pending across the upgrade are refused and must be re-requested.

The full guide, with the role-compatibility table and the per-item rationale,
is the canonical one: <https://mcp-hangar.io/docs/upgrade/>.

---

## Upgrading to MCP Hangar v1.0

This guide covers upgrading from v0.12.x (or earlier) to v1.0.0. If you are
upgrading from a version older than v0.4.0, read every section. If you are
already on v0.12.x, skip to the [Pre-flight checklist](#pre-flight-checklist)
and then review only the sections marked with your starting version.

---

## Pre-flight checklist

Run through this list before you begin. Every item should be green before you
upgrade production.

1. **Back up your configuration.** Copy `config.yaml`, `.env`, and any
   Kubernetes manifests (MCPProvider, MCPProviderGroup, MCPDiscoverySource CRs).
2. **Back up your event store.** If you use SQLite or Postgres event sourcing,
   take a snapshot or dump before upgrading.
3. **Note your current version.** Run `mcp-hangar --version` or check
   `pyproject.toml`.
4. **Check Python version.** v1.0 requires Python 3.11+.
   Run `python3 --version` to confirm.
5. **Review deprecation warnings.** Run your test suite and check logs for
   deprecation warnings introduced in v0.4.0 through v0.12.0.
6. **Read the sections below** that apply to your starting version.
7. **Test in staging** before promoting to production.

---

## Version upgrade paths

| Starting version | Path |
|-----------------|------|
| v0.1.x - v0.3.x | Read ALL sections below in order. |
| v0.4.x - v0.6.x | Start at [Environment variables](#environment-variables). |
| v0.7.x - v0.12.x | Start at [Configuration changes](#configuration-changes-v060). |
| v0.12.x | Start at [Enterprise module split](#enterprise-module-split). |

---

## Python version requirement

**Applies to:** all versions before v0.3.0

MCP Hangar v1.0 requires Python 3.11 or later. Earlier versions were compatible
with Python 3.10. If you are running 3.10, upgrade Python first.

```bash
python3 --version
# Must be 3.11.x or later
```

---

## Rebrand: "registry" to "hangar" (v0.4.0)

**Applies to:** upgrading from v0.3.x or earlier

v0.4.0 renamed the project from "MCP Registry" to "MCP Hangar". This is the
single largest breaking change in the project's history. All backward
compatibility aliases were removed in v0.4.0.

### MCP tool renames

All 14 MCP tools changed prefix from `registry_*` to `hangar_*`:

| Old (removed) | New |
|---------------|-----|
| `registry_list` | `hangar_list` |
| `registry_start` | `hangar_start` |
| `registry_stop` | `hangar_stop` |
| `registry_invoke` | `hangar_invoke` |
| `registry_tools` | `hangar_tools` |
| `registry_details` | `hangar_details` |
| `registry_health` | `hangar_health` |
| `registry_discover` | `hangar_discover` |
| `registry_discovered` | `hangar_discovered` |
| `registry_quarantine` | `hangar_quarantine` |
| `registry_approve` | `hangar_approve` |
| `registry_sources` | `hangar_sources` |
| `registry_metrics` | `hangar_metrics` |
| `registry_group_list` | `hangar_group_list` |
| `registry_group_rebalance` | `hangar_group_rebalance` |

**Action:** Update any AI assistant system prompts, scripts, or integrations
that reference tool names.

### Python API renames

| Old (removed) | New |
|---------------|-----|
| `RegistryFunctions` | `HangarFunctions` |
| `RegistryListFn` | `HangarListFn` |
| `RegistryStartFn` | `HangarStartFn` |
| `RegistryStopFn` | `HangarStopFn` |
| `RegistryInvokeFn` | `HangarInvokeFn` |
| `RegistryToolsFn` | `HangarToolsFn` |
| `RegistryDetailsFn` | `HangarDetailsFn` |
| `RegistryHealthFn` | `HangarHealthFn` |
| `RegistryDiscoverFn` | `HangarDiscoverFn` |
| `RegistryDiscoveredFn` | `HangarDiscoveredFn` |
| `RegistryQuarantineFn` | `HangarQuarantineFn` |
| `RegistryApproveFn` | `HangarApproveFn` |
| `RegistrySourcesFn` | `HangarSourcesFn` |
| `RegistryMetricsFn` | `HangarMetricsFn` |
| `with_registry()` | `with_hangar()` |
| `factory.registry` | `factory.hangar` |

**Action:** Search your code for `Registry` and `with_registry` and replace.

### Removed factory functions

These convenience functions were removed in v0.4.0:

| Removed | Replacement |
|---------|-------------|
| `setup_fastmcp_server()` | `MCPServerFactory` |
| `create_fastmcp_server()` | `MCPServerFactory.create_server()` |
| `run_fastmcp_server()` | `MCPServerFactory.create_asgi_app()` |

```python
# Before (removed)
from mcp_hangar import setup_fastmcp_server
server = setup_fastmcp_server(config_path="config.yaml")

# After
from mcp_hangar.fastmcp_server import MCPServerFactory
factory = MCPServerFactory()
server = factory.create_server(config_path="config.yaml")
```

### Prometheus metric renames

All metrics changed prefix from `mcp_registry_*` to `mcp_hangar_*`:

| Old | New |
|-----|-----|
| `mcp_registry_tool_calls_total` | `mcp_hangar_tool_calls_total` |
| `mcp_registry_tool_call_duration_seconds` | `mcp_hangar_tool_call_duration_seconds` |
| `mcp_registry_provider_state` | `mcp_hangar_provider_state` |
| `mcp_registry_cold_starts_total` | `mcp_hangar_cold_starts_total` |
| `mcp_registry_health_checks` | `mcp_hangar_health_checks` |
| `mcp_registry_circuit_breaker_state` | `mcp_hangar_circuit_breaker_state` |

**Action:** Update Grafana dashboards, Prometheus recording rules, and alert
rules. If you use the bundled dashboards from `monitoring/`, update them from
the latest release.

---

## Kubernetes operator API group (v0.2.0)

**Applies to:** upgrading from v0.1.x

The CRD API group changed from `mcp.hangar.io` to `mcp-hangar.io` in v0.2.0.

```yaml
# Before (v0.1.x)
apiVersion: mcp.hangar.io/v1alpha1
kind: MCPProvider

# After (v0.2.0+)
apiVersion: mcp-hangar.io/v1alpha1
kind: MCPProvider
```

**Action:**

1. Update all MCPProvider, MCPProviderGroup, and MCPDiscoverySource manifests.
2. Delete old CRDs: `kubectl delete crd mcpproviders.mcp.hangar.io`
3. Install new CRDs from the updated Helm chart or `make install` in the
   operator directory.
4. Re-apply your custom resources with the new API group.

---

## Environment variables

**Applies to:** all versions

### Prefix migration: HANGAR\_\* to MCP\_\*

The canonical environment variable prefix is `MCP_*`. The old `HANGAR_*` prefix
is not supported in v1.0.

| Old | New |
|-----|-----|
| `HANGAR_CONFIG` | `MCP_CONFIG` |
| `HANGAR_MODE` | `MCP_MODE` |
| `HANGAR_HTTP_HOST` | `MCP_HTTP_HOST` |
| `HANGAR_HTTP_PORT` | `MCP_HTTP_PORT` |
| `HANGAR_LOG_LEVEL` | `MCP_LOG_LEVEL` |
| `HANGAR_JSON_LOGS` | `MCP_JSON_LOGS` |

**Action:** Search your shell profiles, `.env` files, Docker Compose files,
Kubernetes ConfigMaps/Secrets, and CI pipelines for `HANGAR_` and replace with
`MCP_`.

### Langfuse environment variables

The Langfuse integration variables also follow the `MCP_*` convention in v1.0:

| Old | New |
|-----|-----|
| `HANGAR_LANGFUSE_ENABLED` | `MCP_LANGFUSE_ENABLED` |
| `HANGAR_LANGFUSE_SAMPLE_RATE` | `MCP_LANGFUSE_SAMPLE_RATE` |
| `HANGAR_LANGFUSE_SCRUB_INPUTS` | `MCP_LANGFUSE_SCRUB_INPUTS` |
| `HANGAR_LANGFUSE_SCRUB_OUTPUTS` | `MCP_LANGFUSE_SCRUB_OUTPUTS` |

---

## Repository URL migration (v0.7.0)

**Applies to:** upgrading from v0.6.x or earlier

All repository URLs migrated from `github.com/mapyr` to
`github.com/mcp-hangar` in v0.7.0. This affects:

- Git remote URLs
- Go module import paths
- Container image references (GHCR)
- Documentation links
- Helm chart source URLs

**Action:** Update any pinned references to the old GitHub organization.

```bash
# Check for old references
grep -r "mapyr" . --include="*.yaml" --include="*.yml" --include="*.toml"

# Go modules: update go.mod
# Old: github.com/mapyr/...
# New: github.com/mcp-hangar/...
```

---

## Configuration changes (v0.6.0+)

Several new configuration sections were added between v0.6.0 and v0.8.0. These
are all opt-in with sensible defaults, so existing config files continue to
work. Review these if you want to take advantage of new capabilities.

### Hot-reload configuration (v0.6.6)

```yaml
# New section -- optional, enabled by default
config_reload:
  enabled: true
  use_watchdog: true
  interval_s: 5
```

### Response truncation (v0.6.3)

```yaml
# New section -- optional, disabled by default
truncation:
  enabled: false
  max_batch_size_bytes: 950000
  cache_driver: memory        # memory | redis
  cache_ttl_s: 300
```

### Execution concurrency (v0.7.0)

```yaml
# New section -- optional
execution:
  max_concurrency: 50              # global limit
  default_provider_concurrency: 10 # per-provider default

providers:
  my_provider:
    max_concurrency: 5  # per-provider override
```

### Tool access filtering (v0.8.0)

```yaml
# New per-provider section -- optional
providers:
  grafana:
    tools:
      deny_list:
        - "delete_*"
        - "create_alert_rule"
      allow_list:
        - "query_*"
```

---

## bootstrap() API change (v0.3.0)

**Applies to:** upgrading from v0.2.x or earlier

The `bootstrap()` function now accepts an optional `config_dict` parameter for
programmatic configuration. This is backward compatible -- existing calls
without the parameter continue to work. If you were monkey-patching
configuration, use this parameter instead:

```python
# Before
import mcp_hangar.server.config as cfg
cfg._global_config = my_config
bootstrap()

# After
bootstrap(config_dict=my_config)
```

---

## Enterprise module split

**Applies to:** v1.0 (new in this release)

Starting with v0.13.0, enterprise features (auth, RBAC, behavioral profiling,
compliance export, Langfuse integration) moved from the core package to the
`enterprise/` directory. As of v1.3.0, the `enterprise/` directory was absorbed
back into `src/mcp_hangar/` and the entire codebase is licensed under MIT.

### What moved

| Feature | Old location | New location |
|---------|-------------|--------------|
| API key stores, JWT/OIDC, RBAC | `src/mcp_hangar/infrastructure/auth/` | `enterprise/auth/` |
| Role definitions | `src/mcp_hangar/domain/security/roles.py` | `enterprise/auth/roles.py` |
| Auth REST endpoints | `src/mcp_hangar/server/api/auth/` | `enterprise/auth/api/` |
| Auth bootstrap wiring | `src/mcp_hangar/server/auth_bootstrap.py` | `enterprise/auth/bootstrap.py` |
| Tool access policy enforcement | `src/mcp_hangar/domain/value_objects/tool_access_policy.py` | `enterprise/policies/` (interface stays in core) |
| SQLite/Postgres event stores | `src/mcp_hangar/infrastructure/persistence/event_store.py` | `enterprise/persistence/` |
| Langfuse integration | `src/mcp_hangar/infrastructure/observability/langfuse_adapter.py` | `enterprise/integrations/langfuse.py` |

### Impact on deployments

- **All users:** No license key or tier distinction applies. All features
  (provider lifecycle, health checks, circuit breaker, groups, load balancing,
  failover, Prometheus metrics, OTEL export, CLI, hot-reload, batch invocations,
  auth, RBAC, behavioral profiling, compliance export, Langfuse integration) are
  unconditionally available under MIT.

### Import boundary

Core code never imports from `enterprise/`. If you have custom code that imports
from internal paths that moved to `enterprise/`, update your imports:

```python
# Before (if you imported internal auth modules directly)
from mcp_hangar.infrastructure.auth.api_key_store import SQLiteApiKeyStore

# After -- use the contract interface from core
from mcp_hangar.domain.contracts import IApiKeyStore
# The concrete implementation is loaded by bootstrap when licensed
```

---

## Deprecated patterns removed in v1.0

The following were deprecated in earlier versions and are removed in v1.0:

| Deprecated | Replacement | Removed in |
|-----------|-------------|------------|
| `provider_manager.py` | `Provider` aggregate | v1.0 |
| `ProviderSpec` | `Provider` constructor | v1.0 |
| `ProviderConnection` | `Provider` aggregate | v1.0 |
| `ProviderHealth` in `models.py` | `HealthTracker` | v1.0 |
| `setup_fastmcp_server()` | `MCPServerFactory` | v0.4.0 |
| `create_fastmcp_server()` | `MCPServerFactory.create_server()` | v0.4.0 |
| `run_fastmcp_server()` | `MCPServerFactory.create_asgi_app()` | v0.4.0 |
| `RegistryFunctions` | `HangarFunctions` | v0.4.0 |
| `with_registry()` | `with_hangar()` | v0.4.0 |

**Action:** Search your code for these names. If any are found, replace them
before upgrading.

```bash
# Quick check for deprecated patterns
grep -rn "ProviderSpec\|ProviderConnection\|ProviderHealth\|provider_manager" \
  --include="*.py" your_project/

grep -rn "setup_fastmcp_server\|create_fastmcp_server\|run_fastmcp_server" \
  --include="*.py" your_project/

grep -rn "RegistryFunctions\|with_registry\|registry_list\|registry_invoke" \
  --include="*.py" your_project/
```

---

## Kubernetes operator upgrade

**Applies to:** users running the MCP Hangar operator in Kubernetes

### CRD updates

The operator CRDs remain at `v1alpha1` in v1.0. A future release will
introduce `v1beta1` with conversion webhooks (tracked as task 11.10).

If upgrading from v0.1.x, you must update the API group as described in
[Kubernetes operator API group](#kubernetes-operator-api-group-v020).

### Helm chart upgrade

```bash
# 1. Back up current values
helm get values mcp-hangar -n mcp-hangar > values-backup.yaml

# 2. Update the chart repository
helm repo update mcp-hangar

# 3. Review changes
helm diff upgrade mcp-hangar mcp-hangar/mcp-hangar \
  -n mcp-hangar -f values-backup.yaml

# 4. Apply
helm upgrade mcp-hangar mcp-hangar/mcp-hangar \
  -n mcp-hangar -f values-backup.yaml
```

### Helm values changes

Review your `values.yaml` for these additions in the mcp-hangar chart:

```yaml
# Authentication (required for enterprise features)
config:
  auth:
    jwtSecret: ""  # Set via secret reference, not plaintext

# Database (if using Postgres event store)
postgresql:
  enabled: true

# Autoscaling (new)
autoscaling:
  enabled: false
  minReplicas: 2
  maxReplicas: 10
```

---

## Observability upgrade

### Grafana dashboards

If you use the bundled Grafana dashboards from `monitoring/`, replace them with
the versions from v1.0. Key changes since v0.4.0:

- All metric names use `mcp_hangar_*` prefix (not `mcp_registry_*`).
- New dashboards: `alerts.json`, `provider-details.json` (added v0.6.4).
- Alert count reduced from 28 to 19 in v0.6.4 (removed alerts for
  not-yet-populated metrics).
- Updated thresholds: P95 latency 5s to 3s, P99 10s to 5s, batch slow 60s to
  30s.

### Prometheus alert rules

Replace `monitoring/alerts.yaml` with the v1.0 version. If you have custom
rules, update metric names:

```yaml
# Before
- alert: MCPRegistryToolCallSlow
  expr: mcp_registry_tool_call_duration_seconds > 5

# After
- alert: MCPHangarToolCallSlow
  expr: mcp_hangar_tool_call_duration_seconds > 5
```

### New metrics (v0.5.0 - v0.12.0)

These metrics were added after v0.4.0. They are available automatically -- no
configuration change needed, but you may want to add dashboard panels:

| Metric | Added in | Description |
|--------|----------|-------------|
| `mcp_hangar_batch_calls_total` | v0.5.0 | Batch invocation count |
| `mcp_hangar_batch_duration_seconds` | v0.5.0 | Batch execution time |
| `mcp_hangar_batch_concurrency_gauge` | v0.5.0 | Current parallel executions |
| `mcp_hangar_batch_inflight_calls` | v0.7.0 | Global in-flight call gauge |
| `mcp_hangar_batch_concurrency_wait_seconds` | v0.7.0 | Slot acquisition wait time |
| `mcp_hangar_tool_access_denied_total` | v0.8.0 | Tool access policy denials |
| `mcp_hangar_tool_access_policy_evaluations_total` | v0.8.0 | Policy evaluations |
| `mcp_hangar_rate_limit_hits_total` | v0.6.5 | Rate limiter triggers |
| `mcp_hangar_http_requests_total` | v0.6.5 | HTTP client requests |

---

## Step-by-step upgrade procedure

### PyPI package users

```bash
# 1. Check current version
pip show mcp-hangar

# 2. Upgrade
pip install --upgrade mcp-hangar==1.0.0
# or with uv:
uv pip install mcp-hangar==1.0.0

# 3. Verify
mcp-hangar --version

# 4. Test configuration
mcp-hangar serve --dry-run  # if available, or start and check logs

# 5. Update environment variables (see sections above)
# 6. Update any custom code imports (see sections above)
# 7. Restart
mcp-hangar serve
```

### Docker users

```bash
# 1. Pull new image
docker pull ghcr.io/mcp-hangar/mcp-hangar:1.0.0

# 2. Update docker-compose.yml image tag
# image: ghcr.io/mcp-hangar/mcp-hangar:1.0.0

# 3. Update environment variables in docker-compose.yml
# Replace HANGAR_* with MCP_*

# 4. Restart
docker compose up -d
```

### Kubernetes users

```bash
# 1. Back up CRDs and custom resources
kubectl get mcpproviders -A -o yaml > mcpproviders-backup.yaml
kubectl get mcpprovidergroups -A -o yaml > mcpprovidergroups-backup.yaml
kubectl get mcpdiscoverysources -A -o yaml > mcpdiscoverysources-backup.yaml

# 2. Update Helm chart
helm repo update
helm upgrade mcp-hangar mcp-hangar/mcp-hangar -n mcp-hangar -f values.yaml

# 3. Verify operator is running
kubectl get pods -n mcp-hangar
kubectl logs -n mcp-hangar deploy/mcp-hangar-operator

# 4. Verify CRDs
kubectl get crd | grep mcp-hangar

# 5. Check provider status
kubectl get mcpproviders -A
```

---

## Troubleshooting

### "ModuleNotFoundError: No module named 'mcp_hangar.provider_manager'"

The `provider_manager` module was removed. See
[Deprecated patterns removed in v1.0](#deprecated-patterns-removed-in-v10).

### "NameError: name 'RegistryFunctions' is not defined"

The old registry names were removed in v0.4.0. See
[Rebrand: registry to hangar](#rebrand-registry-to-hangar-v040).

### "Unknown environment variable HANGAR_*"

v1.0 only reads `MCP_*` variables. See
[Environment variables](#environment-variables).

### CRD conflicts after operator upgrade

If old CRDs from the `mcp.hangar.io` API group remain, delete them manually:

```bash
kubectl delete crd mcpproviders.mcp.hangar.io
kubectl delete crd mcpprovidergroups.mcp.hangar.io
kubectl delete crd mcpdiscoverysources.mcp.hangar.io
```

Then reinstall CRDs from the updated chart.

---

## Getting help

- GitHub Issues: https://github.com/mcp-hangar/mcp-hangar/issues
- Changelog: See `CHANGELOG.md` for the complete version history.
- Architecture: See `ARCHITECTURE.md` for system design documentation.
