# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.45.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.44.0...v2.45.0) (2027-01-01)

### Changed

- **core:** `tool_access`, `ssrf`, `headers.param_validation`, `ui_resources.tenants`, `interceptors.validators` and the trust settings of `hot_loading` are read from the typed configuration model. An unknown key or an invalid value in one of them refuses the configuration already in 2.x, naming its path. ([#2437](https://github.com/mcp-hangar/mcp-hangar/pull/2437))
- **core:** `discovery.security`, `allowed_namespaces` and `denied_namespaces` of a `kubernetes` source and `allowed_mount_paths` of a `docker` source are read from the typed configuration model. An unknown key or an invalid value in one of them refuses the configuration already in 2.x, naming its path. ([#2437](https://github.com/mcp-hangar/mcp-hangar/pull/2437))
- **core:** the `auth` section is read through the typed configuration model, down to its OIDC issuers, OPA, API keys, storage, role assignments and the stdio principal. It is a trust boundary, so an unknown key or an invalid value anywhere in it now refuses at boot, on a reload and in `config check`, whatever `HANGAR_CONFIG_STRICT` says: `auth: {enabledd: true}` used to start a gateway without authentication. Every problem is named by its path from the document root, such as `auth.oidc.issuers.0.require_tenant`, all of them at once and never with the value. What was refused is still refused. A number from `${VAR}` is read as a number; under `auth.rate_limit` and an issuer's `max_token_lifetime_seconds` it used to stay text, which failed once a request needed it. In `auth.opa.timeout`, where that text made OPA deny everything, `${VAR}` is refused. The database password is no longer in the `repr` of the auth and PostgreSQL settings. `parse_auth_config` takes the typed section instead of a `dict` ([#2511](https://github.com/mcp-hangar/mcp-hangar/pull/2511))

### Fixed

- **core:** a container whose server ignores both the end of its input and SIGTERM no longer keeps running after Hangar stopped the server. Hangar killed the `docker run` client, which cannot pass that on. Each container now gets a random `mcp-hangar.launch-id` label, and a stop that had to signal the client ends the container with that label, for up to 5 more seconds if the runtime does not answer. This covers `mode: docker` and `mode: container`, on docker or podman, and a stdio server whose command starts with `docker run` or `podman run`, or their `container run` form. A command with an option before `run`, or with a script around it, is not covered. A gateway that is itself killed with SIGKILL still leaves such a container behind ([#2526](https://github.com/mcp-hangar/mcp-hangar/pull/2526))
- **core:** a discovery source refuses `allowed_namespaces`, `denied_namespaces` or `allowed_mount_paths` when it is not a list of non-empty strings; a text there was read character by character. The gateway does not start with one in its configuration file, and `POST /api/discovery/sources` answers 422 ([#2525](https://github.com/mcp-hangar/mcp-hangar/pull/2525))
- **core:** a pin is checked against the tool list of the server process that runs the call, after every start Hangar makes and not only the first. When a server stopped after `idle_ttl_s`, exited or was reloaded and came back with a changed tool, the calls that started it or waited for that start were still compared with the list from before, and only the next ones were refused. They are now refused the same way as a change found at the first start, and recorded. A tool its pin still covers runs as before, and `warn` and `audit` let the call through with one mismatch event. ([#2522](https://github.com/mcp-hangar/mcp-hangar/pull/2522))
- **cli:** `mcp-hangar init --undo` works after the client has written to its own config. Claude Code rewrites `~/.claude.json` on every run, and undo then refused to restore any file. It now puts back only the server entries `init` changed and keeps the rest; a file where one of those entries was edited is left alone and named, and the other files are still restored. This also undoes an `init` run by an earlier version. ([#2518](https://github.com/mcp-hangar/mcp-hangar/pull/2518))
- **core:** a front-door call of a tool that a gate hides from its caller is recorded as a `ToolCallRefused`, with the tool, the gate and the reason, so `mcp-hangar why` and the audit exports show it. It covers a tool withheld because it changed or at its first pin, withdrawn, denied by policy, withheld for its header annotations, or served with a broken definition. The caller still gets the same `-32601`, and a name the gateway does not hold leaves no record. `why` also says when a digest mismatch row is the moment the change was found and not a call. ([#2517](https://github.com/mcp-hangar/mcp-hangar/pull/2517))
- **cli:** `mcp-hangar init` names the servers Claude Code keeps for the current project only, which is where `claude mcp add` puts a server by default, and says how to move one behind Hangar. They used to stay outside Hangar without a word. `init` no longer adds the starter servers when the project has servers of this kind. ([#2516](https://github.com/mcp-hangar/mcp-hangar/pull/2516))
- **core:** a stdio server is now stopped in the order the MCP specification gives: Hangar closes the server's stdin, waits up to 0.5 seconds for it to exit, then sends SIGTERM, and SIGKILL 5 seconds later. Before, it sent SIGTERM at once, after a `shutdown` request that was never written and that MCP does not have. A container whose main process does not handle SIGTERM now stops in a fraction of a second when it exits at the end of its input, not after 5 seconds, and a server behind `npx` or `uvx` gets to exit as well. A stopping gateway spends at most 2 seconds on these waits for all its servers together; those stopped after that get the end of their input and SIGTERM at once. See the upgrade note ([#2509](https://github.com/mcp-hangar/mcp-hangar/pull/2509))
- **cli:** Preserve existing servers and settings when running `mcp-hangar init -y` again. Use `--reset` to replace the configuration explicitly. ([#2475](https://github.com/mcp-hangar/mcp-hangar/pull/2475))

## [2.44.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.43.0...v2.44.0) (2026-12-29)

### Added

- **cli:** `mcp-hangar pin --write` and `init` pin a tool with three digests, and `--write` names each pin it changes with the class of the change, or says that a single-digest pin has none. `mcp-hangar pin --upgrade` converts the single-digest pins of servers, groups and tenants that still match, approves nothing new, and lists every pin it leaves with the reason. `--check` compares each pin in its own form ([#2447](https://github.com/mcp-hangar/mcp-hangar/pull/2447))
- **core:** a tool that differs from its three-digest pin gets a class: `upstream`, `structural`, `description_cue` or `description_plain` (ADR-033). A call and the interval re-check put it in `DigestMismatchEvent.change` with the reason, the matched text, the screen version and the three digests of each side, and `refused` says whether the change was refused. `mcp-hangar why` shows them, a call's trace has the class as `hangar.pin.change_class`, and the answer to the client names neither. A single-digest or unreadable pin has no class, and the event says which it is. No class changes what is refused yet: each follows `digest_enforcement`. The interval re-check now also reports a pin bound to another upstream, and a reload compares pins only after the servers are replaced ([#2446](https://github.com/mcp-hangar/mcp-hangar/pull/2446))
- **core:** `tool_projection.description_changes: refuse | record` on a server or a group says what `block` does with a plain description change to a three-digest pin (ADR-033). `refuse` is the default; `record` serves the tool and records each mismatch, and a tenant can only set it back to `refuse`. The strictest scope wins, and every other class is refused under `block` as before. A call, every listing, REST and a pinned task's result now ask one decision, so a tool whose pin is bound to another upstream is withheld from the listings too. A withheld tool on REST has `change_class`, and `DigestMismatchInTask` has `refused` and `change` ([#2446](https://github.com/mcp-hangar/mcp-hangar/pull/2446))
- **core:** the pin ledger keeps the approved description and `annotations` of a three-digest pin (ADR-033). The first time any replica serves a definition that matches a server, group or tenant pin, it appends a `ToolPinRecorded` with `approved_definition`, once for each scope, tool and digest. The text is read back only when it hashes to the pin. A description, an `annotations.title`, or the rest of `annotations` longer than 16 KiB is not kept. Nothing classifies a change with it yet, so no pin behaves differently, and `why --tool` and `GET /admin/tools/pins` do not list these events. The event reaches the audit trail and `/api/ws/events` with the text. In a CEF line the text is escaped, and a control character in any extension value is now written as the text of its code point, such as `\\u001b` ([#2445](https://github.com/mcp-hangar/mcp-hangar/pull/2445))
- **core:** a classifier that names what a change to a pinned tool is: another upstream, a structural change, a description change with a new cue, or a plain one, each with its reason (ADR-033). Nothing calls it yet, so no pin behaves differently. ([#2444](https://github.com/mcp-hangar/mcp-hangar/pull/2444))
- **core:** a pin under `tool_projection.pins`, for a server, a group or a tenant, can be a mapping of three digests, `structure`, `description` and `annotations`, instead of a single SHA-256 (ADR-033). A change to any of the three is a mismatch, and the call, the listings, the interval re-check, REST, a pinned task's result and the pin ledger compare the form the pin has. The structure tells an absent `outputSchema` from `{}`. Under `block`, a tool whose blocking pins all have three digests is served with its `annotations`. A mapping with a missing, `null`, extra or malformed member withholds its tool under `block`, as any unreadable pin does. Next to such a pin, `digest` on `hangar_tools`, `hangar_details` and REST is one digest over the three, comparable with `pinned_digest`. `ToolPinRecorded` names the pin's `form` and carries `annotations_sha256`. A single-digest pin behaves as before. A tool whose `annotations` cannot be hashed is now withheld, pinned or not ([#2443](https://github.com/mcp-hangar/mcp-hangar/pull/2443))

### Changed

- **core:** `execution`, `resource_links` and `http` are read through one typed configuration model, built once per load for the file, a reload and `config_dict`; the `HangarConfig` builder and `config check` use the same model. Every problem in these sections is named by its path from the document root, such as `execution.tenant_limits.tenant:a.rps`, and all of them are reported at once. What was refused is still refused, and what was read is still read the same way. A value read despite its wrong type, such as `max_concurrency: "8"` in quotes, now logs `invalid_config_value`, and `HANGAR_CONFIG_STRICT=1` refuses it. `mcp-hangar config check` resolves `${VAR}` as the boot does and names every variable that is not set. A reload refused by strict mode answers with the path instead of an internal error ([#2471](https://github.com/mcp-hangar/mcp-hangar/pull/2471))

### Removed

- **core:** `McpServerService` in `mcp_hangar.application.services`, its legacy alias, and `McpServer.to_status_dict()` are removed. Nothing in the gateway created or called them. Code that imports the package uses the command and query buses, or `Hangar`, instead ([#2481](https://github.com/mcp-hangar/mcp-hangar/pull/2481))

### Fixed

- **core:** `mcp-hangar init` no longer exits with -6 and `Fatal Python error: _enter_buffered_busy` after it succeeded. It could happen when the process ended while a thread was still logging that a tested server had stopped. A process that closed stdio servers now waits up to 1.5 seconds, for all of them together, for those threads to finish ([#2508](https://github.com/mcp-hangar/mcp-hangar/pull/2508))
- **observability:** on macOS, a gateway that exports OTLP over gRPC could stop answering for about a minute when it started a server process while gRPC resolved the collector's host name. Hangar now sets `GRPC_ENABLE_FORK_SUPPORT=0` for its own process before gRPC loads. A value you set yourself is kept, and the servers Hangar starts do not receive the one it set. An application that embeds Hangar and imports gRPC before it has to set the variable itself ([#2488](https://github.com/mcp-hangar/mcp-hangar/pull/2488))
- **core:** a server's log (`GET /api/mcp_servers/{id}/logs`) no longer holds the server's own arguments and `env` values. Each value of four characters or more that the server prints is replaced by `[REDACTED:<name>]`, where the name is that of the option or the variable. Redaction by shape is unchanged. See the upgrade note ([#2482](https://github.com/mcp-hangar/mcp-hangar/pull/2482))
- **core:** `GET /api/config`, `GET /api/config/diff` and `POST /api/config/export` show a server's `command` as its program and `argument_count`, not with its arguments. `has_diff` is still `true` when only an argument changed. A configuration whose `args` is not a list of strings is refused with the type that was found, not the value. An export no longer restores a command; the file `POST /api/config/backup` writes still does. See the upgrade note ([#2481](https://github.com/mcp-hangar/mcp-hangar/pull/2481))
- **core:** a server that fails to start, or whose process ends during a call, no longer has its stderr repeated to the caller. The error is a fixed text with the exit code and a suggestion, on `hangar_call`, the front door, `hangar_start` and `POST /api/mcp_servers/{id}/start`, and events hold the same text. `details.stderr` is gone. An error the server itself answered `initialize` or `tools/list` with is reported by its JSON-RPC code. The server's log (`GET /api/mcp_servers/{id}/logs`) now always holds the whole stderr of a failed start, and the text of such an answer; some of it used to be missing, depending on timing. See the upgrade note ([#2479](https://github.com/mcp-hangar/mcp-hangar/pull/2479))
- **core:** `GET /api/discovery/pending` and `GET /api/discovery/quarantined` no longer return the `env` values of a waiting server: the names stay and each value reads `[REDACTED]`. The whole `command` is returned only to a caller with `discovery:approve`. A caller with `discovery:read` alone, such as `viewer`, `auditor` or `developer`, gets the program and `argument_count`, and the same goes for the `mcp-hangar.io/command` annotation of a discovered pod. `definition_digest` and `fingerprint` are unchanged. See the upgrade note ([#2477](https://github.com/mcp-hangar/mcp-hangar/pull/2477))

### Security

- **deps:** `fpdf2` is no longer installed by the `full` extra or in the container image. Nothing in Hangar imports it, and it brought in `pillow`, whose current release is affected by CVE-2026-137940. The `full` extra still exists and is now empty. ([#2503](https://github.com/mcp-hangar/mcp-hangar/pull/2503))

## [2.43.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.42.0...v2.43.0) (2026-12-23)

### Added

- **core:** a replica's delivery of a peer's event now links to the trace that
  produced it. Until now `event.publish.<Type>` with
  `hangar.event.delivery_mode=tailed` was the root of a trace that said nothing
  about the operation on the other replica. An append under an active span now
  stores that span's W3C `traceparent` and the producing instance in the event
  row's `metadata` column, and the tailed delivery span carries one link to it. It
  stays the root of its own trace. The column existed and was unused, so there is
  no migration, and replicas on the previous version can share the log during a
  rollout. An event with no stored origin, or a malformed one, loads as before and
  gets no link. Which handlers run, the tail cursor and replay are unchanged ([#1288](https://github.com/mcp-hangar/mcp-hangar/pull/1288))

### Changed

- **deps:** `mcp` and `mcp-types` move from 2.3.0 to 2.4.0, still pinned exactly,
  and the `pydantic` minimum rises from `>=2.12.0` to `>=2.14.0` to match the
  floor `mcp 2.4.0` requires on Python 3.15+. The SEP-2243 `Mcp-Param-*`
  validation ladder was re-diffed and is unchanged; handler-origin JSON-RPC
  errors on well-formed `2026-07-28` envelopes now return HTTP 200 instead of 400
  and stateless mode returns HTTP 405 for non-`POST` requests ([#2414](https://github.com/mcp-hangar/mcp-hangar/pull/2414))
- **core:** a successful front-door `tools/call` now writes 3 lines at `INFO`, down from 9: the `AuthenticationSucceeded` and `AuthorizationGranted` `domain_event` lines and `front_door_tool_call`. On a successful authentication, `jwt_authenticated` and `authentication_succeeded` are logged at `DEBUG`, so the `AuthenticationSucceeded` event is the one `INFO` record of it. The `BatchInvocationRequested`, `BatchCallCompleted` and `BatchInvocationCompleted` events and the `batch_completed` line are logged at `DEBUG` for every batch, including a multi-call `hangar_call`. A failed authentication, refusals and `WARNING` lines are logged as before, and the event store and audit handler record the same events. ([#2395](https://github.com/mcp-hangar/mcp-hangar/pull/2395))
- **cli:** a tool whose description is flagged when it is pinned for the first time is now withheld until you release it. `mcp-hangar pin --write` and both pinning steps of `mcp-hangar init`, the smoke test and the import of a client's servers, still write its pin and also add it to its server's `tool_projection.withdrawn`, so no caller is listed it and a call of it is refused. Names already on the list are kept. The output names the tool as `withheld`, with the text that was flagged and how to serve it, and `pin --write --json` has a `withheld` key. Remove the name from the list and keep the pin to serve the tool: a tool that has a pin is not screened, so a later `pin --write` does not withhold it again. `init` refuses to import servers into a file whose `withdrawn` list is not a list of names, before it writes anything ([#2339](https://github.com/mcp-hangar/mcp-hangar/pull/2339))

### Fixed

- **core:** the lines logged at INFO when a server starts no longer list the arguments of its command. They name the server, its mode, the image or program and the number of arguments (`argument_count`). The full command is logged at DEBUG, with `env` by name only: `Container full command: ...` moves there from INFO, and `Subprocess full command: ...` is new. The details of a start error for a program that cannot be run hold the program and `argument_count` instead of the first arguments. Older logs may hold arguments; see the upgrade note ([#2472](https://github.com/mcp-hangar/mcp-hangar/pull/2472))
- **core:** the line logged at INFO when a container starts (`Container full command: ...`) names each variable of the server's `env` as `-e NAME` and no longer carries its value. Before, values were written as they were, with `${VARIABLE}` references resolved, except those the log redaction recognises by format. The command that is executed is unchanged. Older logs may hold these values; see the upgrade note ([#2467](https://github.com/mcp-hangar/mcp-hangar/pull/2467))
- **core:** the host path in a container's `mcp.hangar.volumes` label is now literal, as documented. A label path that contains `$` is refused: the container is not registered, and `docker_discovery_label_volumes_refused` is logged once for its name. Before, such a path was compared with `allowed_mount_paths` as written and its environment variables were expanded when the container was started, so the mounted path could differ from the one that was checked. Volumes declared in `config.yaml` still expand `~` and environment variables ([#2461](https://github.com/mcp-hangar/mcp-hangar/pull/2461))
- **core:** a call through a group now checks both the group's digest pin and the pin of the member it is routed to, each in the `digest_enforcement` mode of the scope that declares it, and is refused when either refuses it. Before, the member's pin was read only when the group declared none for the tool, and then in the group's mode, so a group call could disagree with the tool listings and with a call that named the member. It works in both directions: a member pinned in `block` now refuses a changed tool whatever the group declares, and a member pinned in `audit` or `warn` no longer refuses a call through a group that has no pin of its own. This holds for `hangar_call` and for the front door ([#2460](https://github.com/mcp-hangar/mcp-hangar/pull/2460))
- **core:** a `tool_projection` withdrawal list of the wrong type is refused instead of ignored. When `withdrawn`, `withdrawn_prompts` or `withdrawn_resources`, on a server, on a group or under `tenant_overrides.<tenant>`, was a string or a mapping, or held an element that is not a name, the loader skipped that value without a log line, what it named was still served, and `mcp-hangar config check` reported OK. Such a value now refuses the configuration at boot, on reload and in `config check`, whatever `HANGAR_CONFIG_STRICT` says, with a message naming the key, for example `mcp_servers.math.tool_projection.withdrawn`. A refused reload keeps the running configuration. A list of names and an empty key behave as before ([#2434](https://github.com/mcp-hangar/mcp-hangar/pull/2434))
- **core:** a call whose upstream answered with a request for input (a SEP-2322 `InputRequiredResult`) is no longer recorded as a success, on `hangar_call` and on the front door. `ToolInvocationCompleted` has an `outcome` field, `success` or `input_required`; `mcp_hangar_tool_calls` counts such a call with `status="input_required"`, the OTLP audit record's status is `input_required`, and CEF, LEEF, JSON lines and syslog write it as `ToolInvocationInputRequired` (event id `104`). It is not counted as an error, the server stays healthy, and the retry that completes is a success as before. Events stored before the change load as `success` ([#2431](https://github.com/mcp-hangar/mcp-hangar/pull/2431))
- **core:** `hangar_call` no longer reports a call as successful when its upstream answered with a request for input (a SEP-2322 `InputRequiredResult`), and no longer puts the upstream's own `requestState` in the result. `hangar_call` has no second round, so such a call never completed: it is now `"success": false` with `error_type` `InputRequiredNotSupported` and a fixed text that points to the front door's flat `tools/call`, and the batch's counts, metrics, events and log line say so too. The facade's `invoke` raises `ToolCallFailedError` with that code. The front door's flat `tools/call` relays such an answer as before ([#2429](https://github.com/mcp-hangar/mcp-hangar/pull/2429))
- **core:** a `tasks/update`'s `input_responses` (SEP-2663) now pass the same answer inspection as a `tools/call` retry's `inputResponses` (#2342), so the two answer paths agree. The L7 egress policy of the task's server reads the answers with its argument rules: secret patterns and `arguments.maxPayloadBytes`, the latter counting the answers as it would for a retry of a call with no arguments, since an update carries none. The validators that opt in with `inspects_input_responses`, `payload_size` among them, get the same `inputResponses` pass. In Enforce a deny refuses the update with `-32602` and `data.error_type` (`EgressPolicyDeniedError` or `ValidatorDenied`) before the upstream is asked anything and before the consent gate opens; in Audit the would-be verdict is recorded and the update is relayed. An update that is allowed reaches the upstream exactly as sent: mutators do not run on it. The policy's tool-name rules and header selectors do not decide an update; whether the task's tool may still be used stays with its tool access (#1473). Nothing changes for a server without an L7 policy and a gateway without validators. ([#2388](https://github.com/mcp-hangar/mcp-hangar/pull/2388))
- **core:** a server created over the REST API, or loaded with `hangar_load`, is no longer governed by the stored tool-access policy of an earlier server under the same id. On storage that replicas share, that row stays for a peer whose configuration file still declares the server, and the peer keeps applying it; the new server now starts without it on every replica, after a restart and after a reload too. A policy stored before its server existed still applies to the server, and so does a row from before 2.41, which names no server ([#2237](https://github.com/mcp-hangar/mcp-hangar/pull/2237))
- **release:** merging a release PR no longer closes an issue that a commit only references with `Refs #N`. The release PR body now says `closes` only for issues the commit itself closes, and `refs` for the rest. ([#1822](https://github.com/mcp-hangar/mcp-hangar/pull/1822))

## [2.42.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.41.0...v2.42.0) (2026-12-12)

### Changed

- **core:** a batch of one call, which is every front-door `tools/call`, now runs on a kept worker thread instead of building a thread pool and starting a thread for each call. A warm call starts no thread, where it started one. Up to 40 such threads are kept; a call that finds them all busy gets a pool of its own as before, so no call waits behind another. The global timeout, the abandonment on shutdown, caller-gone cancellation and the per-call context copy are unchanged. ([#2347](https://github.com/mcp-hangar/mcp-hangar/pull/2347))
- **core:** a front-door `tools/call` of an upstream tool no longer runs the whole `tools/list` before it dispatches. It resolves the called tool's definition alone, so it no longer builds every other definition or decides which `hangar_*` tools the caller may see. With an OPA policy configured, that was one authorization check per management tool on every call, each refusal logged and published. `Mcp-Param-*` headers are checked against the same schema as before, and a call of a management tool or an unknown name still takes the listing. ([#2343](https://github.com/mcp-hangar/mcp-hangar/pull/2343))
- **core:** a front-door `tools/call` retry's `inputResponses` (SEP-2322) now pass the controls that read a call's arguments, and the `input_responses_uninspected` refusal is gone. A retry that carries answers to a server with an L7 egress policy now reaches the upstream when the policy allows it. Before, it was refused in both modes. The L7 secret-pattern scan reads the answers: in Enforce a secret in an answer denies the retry, and in Audit it is observed. The L7 `arguments.maxPayloadBytes` limit and the `payload_size` validator count the arguments and the answers against one budget. A validator or mutator sees the answers only when it opts in with `inspects_input_responses`; the context's `part` says which pass it is, and `payload_size` opts in. `Mcp-Param-*` mirroring and header selectors do not read answers: SEP-2243 mirrors only `inputSchema` properties, and an answer has none. `tasks/update` answers are not covered yet (#2388). ([#2342](https://github.com/mcp-hangar/mcp-hangar/pull/2342))
- **docs:** MCP Hangar now describes itself as "the MCP gateway that pins every
  tool, holds risky calls for approval, and enforces egress policy" (short form:
  "MCP gateway with tool pinning and approvals") across `mcp-hangar --help`, PyPI,
  the MCP Registry, `ROADMAP.md`, and the README. Nothing else changes; no command,
  flag or configuration key is renamed. ([#2390](https://github.com/mcp-hangar/mcp-hangar/pull/2390))

### Fixed

- **cli:** `mcp-hangar pin` and the `init` smoke test now skip only the tool whose definition the gateway cannot serve (the same check that withholds it, #2404) instead of failing the whole server: the server's other tools are digested and pinned, a pin the skipped tool already has is kept, each skipped tool is printed as `skipped <server>.<tool>` with the error type and never its definition (`"skipped"` under `--json`), `--check` no longer reports such a pinned tool as no longer served, and `pin` exits 2 when any tool was skipped (#2405) ([#2405](https://github.com/mcp-hangar/mcp-hangar/pull/2405))
- **core:** a JWT carrying a `cnf` claim, such as `cnf.jkt` (DPoP) or `cnf["x5t#S256"]` (certificate-bound), is refused with 401 on `/mcp` and the REST API, naming the claim; before, it was accepted as a plain Bearer token although Hangar checks no proof of possession ([#2403](https://github.com/mcp-hangar/mcp-hangar/pull/2403))
- **core:** one upstream tool whose definition cannot be served (a lone surrogate in any field, a description that is not a string, or any other definition that does not validate as an MCP `Tool` or cannot be hashed) is now withheld on its own: the projection refresh completes for every other tool of the server, including the drift check of a pinned tool changed in the same refresh, instead of keeping the whole server at its last good refresh (#2398) or failing `tools/list` for every caller (#2399); the tool is absent from `tools/list` and `hangar_tools`, a flat call of it is answered `-32601`, `hangar_call` refuses it with `ToolDefinitionInvalidError` (gate reason `definition_invalid`), `hangar_details` and the REST listings (`GET /api/mcp_servers/{id}`, `GET /api/mcp_servers/{id}/tools`, `GET /api/tools/`) show it as `withheld: "invalid_definition"` without its definition or digest, and a `tool_definition_withheld` warning names the server and the tool once per change; the whole definition is checked, so a pinned tool whose upstream sends a malformed field the pin strips (such as `icons` that is not a list), served cut down before, is now withheld too (see the upgrade note) ([#2398](https://github.com/mcp-hangar/mcp-hangar/pull/2398))
- **core:** a boolean `auth` setting accepts only a YAML boolean: `allow_anonymous`, `enabled`, `rate_limit.enabled`, `api_key.enabled`, `oidc.enabled`, `oidc.require_tenant`, `oidc.strict_tenant_audience` (top level and per issuer) and `opa.enabled` given as a string, a number, null or an interpolated `${VAR}` now refuse the configuration at boot, on reload and from `mcp-hangar config check`, naming the key; before, any non-empty string such as `"false"` read as true ([#2401](https://github.com/mcp-hangar/mcp-hangar/pull/2401))
- **core:** `POST /config/export`, a configuration backup and `GET /config/diff` redact every value of a remote server's `http.headers`, after `${VAR}` resolution, and keep the header names, as export already did for `env`; a backup now holds the header names but not their values ([#2400](https://github.com/mcp-hangar/mcp-hangar/pull/2400))
- **core:** concurrent threads or processes opening a brand-new SQLite database through `SQLiteConnectionFactory` (used by `MetricsHistoryStore` and `SagaStateStore`) no longer fail with `database is locked` during the initial WAL mode switch; the factory now skips the switch when WAL is already active and retries `SQLITE_BUSY`/`SQLITE_LOCKED` within `busy_timeout_ms` ([#2386](https://github.com/mcp-hangar/mcp-hangar/pull/2386))
- **core:** `MetricsHistoryStore` and `SagaStateStore` starting together on one existing SQLite file no longer fail with `UNIQUE constraint failed` on their migrations table or `duplicate column name`; pending migrations now apply once under a write lock and roll back together on failure ([#2381](https://github.com/mcp-hangar/mcp-hangar/pull/2381))
- **core:** starting multiple gateway instances or concurrent connections against the same SQLite database no longer fails with `duplicate column name`, `UNIQUE constraint failed: _migrations.name`, or `database is locked` errors during schema initialization ([#2378](https://github.com/mcp-hangar/mcp-hangar/pull/2378))
- **core:** a tool-access policy stored over REST for a group or a group member no longer governs a later group or member declared in the file under the same id. As it did for a server's row, the replay at startup and at reload put an earlier group's or member's row over the allow, deny and approval lists the file declares. A member row is now stamped with the member's server (its upstream), as a server's row is, and the replay, at startup, at reload and on a peer, applies it only to that server; a member row stored before this release only narrows the member policy the file declares. A group has no upstream, so on a group the file declares a group row now only narrows the file's group policy: the allow lists are intersected and the deny and approval lists combined, on the replica that takes the write as well as after a restart, a reload or on a peer. A row that would have lifted a deny or approval pattern the file declares, or widened its allow list, is logged as `tap_stored_group_policy_narrowed` with the patterns the file kept. A group made over REST, or one whose file entry declares no `tools` policy, keeps its REST policy as before. ([#2337](https://github.com/mcp-hangar/mcp-hangar/pull/2337))

## [2.41.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.40.2...v2.41.0) (2026-12-07)

### Added

- **core:** the front door relays an upstream's `InputRequiredResult` (SEP-2322) to a 2026-07-28 caller, on `tools/call` and `prompts/get`, and the caller's retry back to the upstream with its `inputResponses` and the upstream's own `requestState`. The caller holds the state sealed by the gateway and bound to the tool, its arguments and the caller; a retry reaches only the server, or group member, that issued it, and a forged, tampered or expired state, or one sent by another caller, is refused `-32602`. A `tools/call` retry passes the access, withdrawal, pin, digest and approval gates again. No L7 rule or validator reads `inputResponses` yet (#2342), so a retry that carries them to a server with an L7 egress policy, in either mode, is refused before dispatch. A 2025-11-25 caller whose upstream asks for input gets a tool error that says so, since that revision cannot carry the request. The caller's `sampling`, `elicitation` and `roots` declarations are forwarded to the upstream on those two requests only. The sealing key is per process, so a retry must reach the replica that answered the first round. ([#2349](https://github.com/mcp-hangar/mcp-hangar/pull/2349))
- **core:** screen the description of a tool when `mcp-hangar pin` reports or writes its first pin, and when either pinning step of `init` pins it, for an agent-directed imperative, a URL or path outside what the tool declares, a reference to another server's tool and a concealment marker -- deterministically, without a model -- and name each flagged tool with the text that matched (`"flagged"` under `--json`); a flagged tool is still pinned and no exit code changes. ([#2341](https://github.com/mcp-hangar/mcp-hangar/pull/2341))
- **cli:** `mcp-hangar init` ends with one optional line asking what Hangar is used for, linking `https://mcp-hangar.io/running`, which the site redirects to the project's "Are you running Hangar?" discussion. Nothing is sent anywhere; the line is printed text only. ([#2348](https://github.com/mcp-hangar/mcp-hangar/pull/2348))
- **core:** attach sampled span `trace_id` and `span_id` exemplars to `mcp_hangar_tool_call_duration_seconds`, `mcp_hangar_tool_calls_total`, and `mcp_hangar_tool_call_errors_total`, and serve OpenMetrics 1.0 when `/metrics` is scraped with `Accept: application/openmetrics-text`. Default `text/plain; version=0.0.4` scrapes stay byte-identical, and no trace or identity labels are added to metric label sets. ([#2335](https://github.com/mcp-hangar/mcp-hangar/pull/2335))

### Changed

- **core:** the SQLite event store and the dispatch checkpoint now each keep one connection open and share it across threads, instead of opening a new connection for every append, read and checkpoint move. A warm front-door `tools/call` opens no SQLite connection, where it opened eight. Every append and every checkpoint move is still committed before the call returns, as before. Shutdown closes both connections. ([#2355](https://github.com/mcp-hangar/mcp-hangar/pull/2355))
- **core:** a log call below the configured level is now dropped before the structlog processors run, so a record that is not written no longer pays for secret redaction. `MCP_LOG_LEVEL=ERROR` now saves that cost as well as the write. Every record that is written is redacted as before, and a level changed at runtime with `setLevel` still applies. ([#2344](https://github.com/mcp-hangar/mcp-hangar/pull/2344))

### Fixed

- **core:** OTLP audit export works with opentelemetry 1.46 again. That release made the logs signal stable and moved its modules, and Hangar's import of the old names failed as a whole, so audit records went to the structured log instead of the collector with only an `audit_log_export_sdk_not_installed` line at info level; a fresh install of `mcp-hangar[opentelemetry]` resolved that release. Hangar now imports the stable modules and falls back to the earlier ones, so 1.45.2 stays the floor. The OTLP/gRPC exporter of 1.46 also warns when its endpoint has a path and names the endpoint's authority in the line; Hangar removes the userinfo from that line, as it never logs an endpoint itself. ([#2360](https://github.com/mcp-hangar/mcp-hangar/pull/2360))
- **core:** the dispatch checkpoint now ends at the last event delivered when several publishers run at once, so the next start no longer re-delivers events that handlers already saw. Before, publishers that read the mark at the same time left it behind for the rest of the run. The mark is also held below any event this process is still delivering, so an event whose delivery never finished is delivered by the next start's sweep instead of being skipped. `IEventStore` gains an optional `append_with_positions` method; a store that does not implement it keeps the old behaviour. ([#2358](https://github.com/mcp-hangar/mcp-hangar/pull/2358))
- **core:** refuse a front-door `tools/call` or `prompts/get` carrying an explicit `inputResponses: null` (or any non-object `inputResponses`) with JSON-RPC error `-32602` before dispatch. Previously, the SDK's optional model field accepted JSON `null` as `None`, and `retry_input` treated it as an ordinary call; under burst traffic that call reached `InvokeToolCommand`'s rate limiter and returned a complete `isError` result instead of a protocol error. ([#2359](https://github.com/mcp-hangar/mcp-hangar/pull/2359))
- **core:** a log record's traceback is now formatted into its `exception` field before secret redaction runs, so a token in an exception message or in a traceback line is redacted like the rest of the record. This applies to Hangar's own records and to records from other libraries. Before, the console printed the traceback unredacted, and JSON records, on stderr and in the `log_file` sink, dropped it and carried only `"exc_info": true`. JSON records now carry the traceback text under `exception`. Like any other string in a record, the traceback is cut at `MCP_LOG_FIELD_LENGTH_LIMIT` (default 2048); the console output is unchanged otherwise. ([#2353](https://github.com/mcp-hangar/mcp-hangar/pull/2353))
- **core:** deciding which `hangar_*` management tools a caller is shown no longer runs `authorize` once per tool, so a `tools/list` no longer logs an `authorization_denied` warning or publishes an `AuthorizationDenied` (or `AuthorizationGranted`) event for each tool; the caller's roles are read once and decided by the RBAC authorizer's own decision step, so the visible set is unchanged. A real call is decided as before, and on the front door a call of a management name the caller is not shown is still answered as unknown and now records one denial. With an OPA policy configured, the listing still asks `authorize` per tool. ([#2351](https://github.com/mcp-hangar/mcp-hangar/pull/2351))
- **core:** start a server that a config reload declares again, or declares for the first time over a stored row, with the L7 policy its row holds, as a restart does; a stored policy that does not parse denies every tool, and a configuration store that cannot be read refuses the reload before anything changes. ([#2332](https://github.com/mcp-hangar/mcp-hangar/pull/2332))
- **core:** a tool-access policy stored over REST no longer governs a later server declared in the file under the same id. A row was keyed by scope and id only, so the replay at startup and at reload put an earlier server's row over the allow, deny and approval lists the file declares for the server that now holds the id. A row is now stamped with the server it was written for (its upstream: the origin of a remote endpoint or its peer key, the image of a container, or the command line of a subprocess), and the replay, at startup, at reload and on a peer, applies it only to that server. A row written for another server is skipped with `tap_stored_policy_skipped_for_another_server` and stays in the store for a replica that still runs it. A row stored before this release names no server: on a server whose file declares a policy it only narrows that policy (`tap_stored_policy_unstamped_narrowed`). A row that lifts a deny or approval pattern the file declares is logged as `tap_stored_policy_lifts_declared_patterns`. A REST policy on the server it was set for still goes over the file's, across a restart and a reload. ([#2338](https://github.com/mcp-hangar/mcp-hangar/pull/2338))

## [2.40.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.40.1...v2.40.2) (2026-11-23)

### Fixed

- **core:** answer `resources/read` of an unknown or undeliverable URI in `front_door` mode with JSON-RPC `-32602` (`INVALID_PARAMS`) and `data.uri` set to the requested URI (SEP-2164), instead of `-32002` with no `data`, and preserve/project `data.uri` on relayed upstream errors. ([#2316](https://github.com/mcp-hangar/mcp-hangar/pull/2316))

## [2.40.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.40.0...v2.40.1) (2026-11-22)

### Fixed

- **core:** split an HTTP upstream's SSE stream on blank lines under CRLF, LF and CR line endings per WHATWG SSE framing (shared across the standing GET stream, SEP-1699 resumed GET streams, POST SSE bodies and the POST progress relay), preserving the per-event read limit and handling CRLF boundaries split across chunks including while dropping an oversized event; previously Python MCP SDK upstreams (which emit CRLF via `sse-starlette`) never delivered server-initiated GET-stream messages or resumed answers. ([#2328](https://github.com/mcp-hangar/mcp-hangar/pull/2328))
- **core:** omit an empty `_meta` object on legacy HTTP requests (including the `initialize` handshake) when neither the caller nor active trace context populates it, so dual-era upstreams no longer misclassify the handshake as 2026-07-28 traffic and reject it with HTTP 400 (`-32020 Missing MCP-Protocol-Version header`). ([#2321](https://github.com/mcp-hangar/mcp-hangar/pull/2321))
- **core:** a front-door caller on 2026-07-28 that did not declare a capability an upstream needs now gets the upstream's `-32021` (MissingRequiredClientCapabilityError) on HTTP 400, with `data.requiredCapabilities`, instead of a tool result reading `tool_error: HTTP error: 400`; a caller that declared the capability, a legacy caller and every other upstream error on a 400 keep the tool error, which now carries the upstream's message. ([#2325](https://github.com/mcp-hangar/mcp-hangar/pull/2325))
- **core:** relay the `notifications/progress` an HTTP upstream sends on the SSE body of a `tools/call` POST response to the caller whose token it carries, as each event arrives (a compressed body is relayed once it is read); a stateless (2026-07-28) upstream has no standing GET stream, so a long call through the gateway showed its caller no progress at all. Only progress carrying the token that call sent is relayed; any other token on that stream is dropped. ([#2326](https://github.com/mcp-hangar/mcp-hangar/pull/2326))

## [2.40.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.39.2...v2.40.0) (2026-11-21)

### Added

- **core:** clearing a tool access policy with `DELETE /api/auth/policies/{scope}/{target_id}`
  takes effect at once, on the replica that cleared it and on every running peer
  within the event tail's interval. Before, the row was deleted but the policy
  held until each replica restarted. What a clear leaves is what a restart
  leaves: the configuration file's policy for that scope when the file declares
  one, and no policy when it does not. A clear only takes back a policy the
  endpoint stored; a policy `hangar_load` set for a server, with no stored row
  behind it, is not lifted by a clear. ([#2292](https://github.com/mcp-hangar/mcp-hangar/pull/2292))

### Fixed

- **core:** a server deleted over REST or unloaded with `hangar_unload` no longer leaves its tool-access policy to the next server created under the same id. The REST delete cleared the policy neither from memory nor from the store, so a server created again was governed by it at once; `hangar_unload` cleared it from memory and left the stored row, which the next restart applied again. Both now remove the policy from memory and delete the stored row, as a reload already does (#2234). A server that discovery removes keeps its policy, so an operator's deny list survives the server dropping out of discovery and back. On a gateway whose policy store replicas may share (PostgreSQL, or a coordinated fleet) the stored rows are kept, because a replica whose file still declares the server replays them. ([#2303](https://github.com/mcp-hangar/mcp-hangar/pull/2303))
- **core:** a streamable HTTP client that gave up on a call held for approval
  left the approval open. On the handshake era the client's
  `notifications/cancelled` is a POST of its own, and the gateway, which serves
  HTTP without a session, had no request for it to reach: the record stayed
  `pending`, and a later `mcp-hangar approvals approve` ran a call the client had
  been told failed. The gateway now finds the held calls of the named request
  through their approval records, on whichever replica the cancel lands, and
  cancels them as a stdio cancel does (mcp-hangar#2279). It acts only for an
  authenticated principal, and only when the pending calls of that principal and
  tenant with that request id are all of one request. On 2026-07-28 the client
  closes the request's stream, which already cancelled the hold ([#2297](https://github.com/mcp-hangar/mcp-hangar/pull/2297))
- **core:** a stdio client that gave up on a call held for approval left the
  approval open. When the client cancelled the `tools/call` (its own request timeout, or
  `notifications/cancelled`), only the request ended: the call stayed held, the
  record stayed `pending`, and a later `mcp-hangar approvals approve` (or REST)
  exited 0 and ran a call the client had been told failed. The cancel now reaches
  the hold, on a front door's flat call and on `hangar_call` alike: the record
  moves to `cancelled` at once, every resolver is refused ("was cancelled: the
  held call will not run", REST 409), and the call never runs. A call a human
  granted before the client left still runs, once. Over streamable HTTP the
  client's cancel does not reach the hold yet (mcp-hangar#2289) ([#2290](https://github.com/mcp-hangar/mcp-hangar/pull/2290))
- **core:** a group created again over a row a configuration file had claimed
  took, at this replica's next restart, every member added over REST to the
  earlier group of that id, so it routed to servers its new creator never added,
  and a reload and a restart disagreed about who was in it. Each creation is now
  a generation of the group's row, and a member row records the generation it
  was added to: a group restored from its row takes only its own members, while a
  peer whose file still declares the group keeps them all, as before ([#2294](https://github.com/mcp-hangar/mcp-hangar/pull/2294))
- **core:** a server that discovery registered, that the configuration file then took over and that a reload later dropped is discovered again, as after a restart. Discovery still held the name after the reload: as tracked, so every scan read the source's report as unchanged and skipped it, or as static, when the file had declared it at boot. The server stayed gone until the next restart, although its source still reported it. A reload now has discovery forget each server it removes, so the next scan registers the server, or holds it for approval, while the source reports it. A server the source no longer reports stays gone, and a server created again under the name before discovery hears of the reload is left alone. ([#2293](https://github.com/mcp-hangar/mcp-hangar/pull/2293))
- **core:** a call to a remote upstream that closed its SSE response stream
  before it answered failed with "SSE response did not contain valid JSON-RPC
  response", although streamable HTTP lets an upstream do that (SEP-1699) and
  deliver the answer on a resumed stream. Hangar, as the client of its upstreams,
  now waits the upstream's `retry` interval (one second without one), opens a GET
  that names the last event id in `Last-Event-ID`, and takes the answer there,
  re-opening from the newer id if that stream closes too, all inside the call's
  timeout (mcp-hangar#2014). The standing GET stream also waits `retry` and sends
  `Last-Event-ID` when it re-opens, where it re-opened at once before. A
  2026-07-28 connection has no GET stream and does not resume, and Hangar's own
  server streams still carry no event id or `retry` (mcp-hangar#2232). ([#2304](https://github.com/mcp-hangar/mcp-hangar/pull/2304))

## [2.39.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.39.1...v2.39.2) (2026-11-19)

### Fixed

- **core:** a span Hangar does not create no longer carries text in its status description. The MCP SDK's SERVER span copied a JSON-RPC error's message into the status, so a front-door call of a made-up tool name exported `Tool '<name>' not found` with the caller's text in it. The telemetry data contract allows only the span's `error.type` there. The provider Hangar builds now keeps a status description only when it is `error.type`, and cuts a span name to the span attribute length limit (256 by default), whichever library started the span. The caller still receives the error message in full. A provider registered by someone else is left as its owner configured it. ([#2286](https://github.com/mcp-hangar/mcp-hangar/pull/2286))
- **core:** three log lines no longer carry an upstream's raw output above DEBUG. A stdout line that is not JSON (`stdio_client_malformed_json`), an SSE data line that is not JSON (`http_client_sse_invalid_json`) and a stdio process's stderr when it exits (`stdio_client_process_stderr`) used to log up to 100 or 2000 characters of that text at ERROR, WARNING or INFO, where the telemetry data contract allows a summary only. They now log the text's size at the same level and the text itself, still bounded, in a `*_text` line at DEBUG. ([#2283](https://github.com/mcp-hangar/mcp-hangar/pull/2283))

## [2.39.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.39.0...v2.39.1) (2026-11-18)

### Fixed

- **cli:** `mcp-hangar approvals list` showed a held call differently from what it
  asked. Every table cell was parsed as Rich markup, so arguments such as
  `[rm -rf /]` were listed as nothing and `[conceal]` hid text on the terminal,
  and non-ASCII arguments were escaped (`Treść`). Cells are now listed
  verbatim, non-ASCII as written, with control, format and bidi characters
  escaped. The `--json` output is unchanged ([#2275](https://github.com/mcp-hangar/mcp-hangar/pull/2275))
- **core:** an approval of a held call the gateway had already abandoned was
  accepted by a resolver in another process. When a batch was cancelled while a
  call was held for approval, only the gateway's memory knew, so
  `mcp-hangar approvals approve` (or REST on another replica) recorded
  `approved`, printed `approved by ...` and exited 0 for a call that never ran;
  the record turned `cancelled` only when the approval window ended. The gateway
  now moves the record from `pending` to `cancelled` by compare-and-swap the
  moment it abandons the hold, so `approvals list` stops showing it as pending
  and every resolver is refused: the CLI exits 1 with "was cancelled: the held
  call will not run", and REST answers 409. An approval that reaches the record
  just before the cancel is still recorded `cancelled`, never granted ([#2276](https://github.com/mcp-hangar/mcp-hangar/pull/2276))
- **core:** the time a call is held for approval no longer counts against its
  call budget. The hold ran inside the budget, so a front-door flat call (30 s),
  a `hangar_call` with a short `timeout` and a facade `invoke` (`timeout_s`, 30 s
  by default) were refused `CancellationError` when a human approved after the
  budget had passed, although the approval was reported as successful and the
  call never ran. A call approved inside its approval window now runs exactly
  once, with the budget it had when the hold began. A call nobody approves is
  still refused when its window ends and its approval is recorded `expired`. A
  call that is not held keeps the budget it had ([#2277](https://github.com/mcp-hangar/mcp-hangar/pull/2277))
- **core:** `hangar_start` on a group now publishes what the start recorded: each started member's `McpServerStarted` and the group's own events. The group started its members itself, outside the command bus, so those events stayed recorded until a later health sweep, call or start command drained them: in egress the members' tools were missing from the projection until then, a digest pin on them could not be checked, and under a `header_exposure` block that withholds, `hangar_call` refused them as `schema_unknown`. `hangar_stop` on a group and the delete of a group now publish the members' stops and the group's events the same way, instead of leaving them for a late log row. ([#2270](https://github.com/mcp-hangar/mcp-hangar/pull/2270))

## [2.39.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.38.0...v2.39.0) (2026-11-16)

### Added

- **core:** Hangar speaks the 2026-07-28 stateless lifecycle (SEP-2575) to an HTTP upstream that serves it. The start probes `server/discover` first, the way the SDK client's `mode="auto"` does. An upstream that names 2026-07-28 is never sent `initialize`. Every request to it carries the `MCP-Protocol-Version` header, equal to the protocol version, client info and client capabilities in its `_meta`, and no `Mcp-Session-Id`. A -32022 refusal that offers 2026-07-28 is retried once. Any other answer falls back to the `initialize` handshake, so upstreams on 2025-11-25 and earlier are unchanged. The `io.modelcontextprotocol/clientCapabilities` key is now always sent on a modern request (`{}` when Hangar declares nothing), because a stateless upstream refuses a request without it. A remote server's new `upstream_protocol: legacy` skips the probe and always runs the `initialize` handshake. The default is `auto`. Any other value, or the key on a non-remote server, is refused at load. ([#2267](https://github.com/mcp-hangar/mcp-hangar/pull/2267))

### Fixed

- **core:** A member that `POST /api/groups/{group_id}/members` adds to a group with `auto_start` (the default) now has its tools projected when the request returns. The group started the member, but the handler published only the group's events, so the member's start stayed recorded on it until a later health sweep, call or start command published it: in egress its tools were missing from the projection until then, a digest pin on them could not be checked, and under a `header_exposure` block that withholds, `hangar_call` refused every one of them as `schema_unknown`. ([#2266](https://github.com/mcp-hangar/mcp-hangar/pull/2266))

## [2.38.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.37.1...v2.38.0) (2026-11-15)

### Added

- **core:** Hangar, as the client of a remote HTTP upstream, now sends the SEP-2243 `Mcp-Param-*` headers a tool declares with `x-mcp-header`, encoded by the MCP SDK: a null or absent value is omitted, and a value outside printable ASCII or with edge whitespace is sent base64-wrapped. The headers are built from the schema the upstream's last `tools/list` served the client, and that schema is judged by the same rule `hangar_call` applies: a tool with an invalid annotation, or one a `header_exposure` block withholds, is refused by the client too, before anything is sent. A mirrored header named like one the client already sends, such as a configured API-key header, is refused rather than allowed to replace it. The `http-custom-headers` client conformance scenario now passes. ([#2260](https://github.com/mcp-hangar/mcp-hangar/pull/2260))

## [2.37.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.37.0...v2.37.1) (2026-11-15)

### Fixed

- **core:** A group member that its group starts while the configuration loads, which `auto_start` (the default) does at boot and on a reload, now has its tools projected. Before, that start was recorded on the member and never published, so in egress the member's tools were missing from the projection until a later health sweep or call published it: a digest pin on it could not be checked, and under a `header_exposure` block that withholds, `hangar_call` refused every one of its tools as `schema_unknown`. The start is now published once the event handlers, withdrawals and pins are in place at boot, and once a reload has committed. ([#2259](https://github.com/mcp-hangar/mcp-hangar/pull/2259))
- **core:** `hangar_call` now refuses a tool that the flat projection withholds for its `x-mcp-header` annotations. That covers an invalid annotation, and a `header_exposure` block with `on_violation: withdraw` or `refuse_boot` on the server or a group that owns it. Before, such a tool was hidden from the flat listing but could still be called through `hangar_call`. The refusal reads `ToolHeaderWithheldError` and is logged as `batch_call_refused` from the `header_exposure` gate, with the reason the flat path counts. A tool whose schema is not in the catalogue after its cold start is refused as `schema_unknown` when a block that withholds governs it. ([#2256](https://github.com/mcp-hangar/mcp-hangar/pull/2256))
- **core:** the compose quickstart's `hangar_call` of `everything/echo` failed with `Connection refused`. The example ran `@modelcontextprotocol/server-everything` unpinned, and its 2.3.0 release binds `127.0.0.1` by default, out of reach of the gateway's container. The example now pins 2.3.0 and sets `HOST=0.0.0.0` on a port that is exposed on the compose network only, and the `Examples (compose)` workflow prints a failed call's full response and runs weekly. ([#2254](https://github.com/mcp-hangar/mcp-hangar/pull/2254))

## [2.37.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.8...v2.37.0) (2026-11-14)

### Added

- **core:** Hangar now sends the SEP-2243 standard request headers on every HTTP request to an upstream: `Mcp-Method` from the JSON-RPC method, and `Mcp-Name` from the tool or prompt name or the resource URI on `tools/call`, `prompts/get` and `resources/read`. A name that is not plain printable ASCII is sent in the `=?base64?...?=` form, so a CR or LF in it never reaches a header, and an operator header of the same name in `extra_headers` no longer decides these values. Mirroring a tool's `x-mcp-header` parameters as `Mcp-Param-*` headers follows separately. ([#2249](https://github.com/mcp-hangar/mcp-hangar/pull/2249))
- **core:** a front door (`tool_access.mode: front_door`) now projects only the upstream tools each server and group names in a new `tool_projection.flat` list, instead of every tool. The list is the tools served under their own names in `tools/list`, `tools/call`, `server/discover` and the `list_changed` notifications; it only narrows what policy, withdrawals and pins already allow, and prompts, resources and subscriptions do not read it. A front door with a server or group that has no `flat` key refuses to start, and a reload that drops one is refused and changes nothing. `flat` takes tool names only: `flat: all` and any wildcard are refused, a name the scope's own `tools:` does not make visible is refused naming both, and the key under `egress` is refused as contradictory (ADR-027). A server registered over REST or by discovery declares no list, so a front door projects none of its tools. `mcp-hangar init` writes the list from the tools its smoke test saw. ([#2251](https://github.com/mcp-hangar/mcp-hangar/pull/2251))

### Security

- **deps:** the `opentelemetry` extra requires `opentelemetry-api`, `-sdk` and `-exporter-otlp` 1.45.2 or newer. The API 1.45.1 carries CVE-2026-126360, a regular-expression denial of service in `TraceContextTextMapPropagator.extract()`, and the old floor let an install resolve to it. `uv.lock` already pinned 1.45.2, so the published image was not affected. ([#2248](https://github.com/mcp-hangar/mcp-hangar/pull/2248))

## [2.36.8](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.7...v2.36.8) (2026-11-14)

### Fixed

- **core:** the MCP Registry entry describes Hangar as "a policy enforcement plane for MCP: pins every tool, holds risky calls, enforces egress policy". The registry accepts at most 100 characters and rejected the longer sentence from 2.36.7, so the registry still listed 2.36.6. PyPI, the README and `mcp-hangar --help` keep the full sentence. A test now holds the registry description to the limit. ([#2245](https://github.com/mcp-hangar/mcp-hangar/pull/2245))

## [2.36.7](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.6...v2.36.7) (2026-11-12)

### Changed

- **repo:** MCP Hangar now describes itself as "a policy enforcement plane for MCP: it
  pins every tool, holds risky calls for approval, and enforces egress policy", in
  `mcp-hangar --help`, the PyPI and MCP Registry descriptions, and the README. The
  previous wording was "the MCP gateway that pins every tool". Nothing else changes;
  no command, flag or configuration key is renamed. ([#2241](https://github.com/mcp-hangar/mcp-hangar/pull/2241))

### Fixed

- **core:** a server created again after a restart no longer inherits the tool-access policy of the server a reload removed under the same id. The reload cleared the removed server's policies from memory and left the rows the REST endpoint had stored for it, so the next restart, and the next reload, applied them again. A reload now deletes those rows as well. On a gateway whose policy store replicas may share (PostgreSQL, or a coordinated fleet) the rows are kept, because a replica whose file still declares the server replays them on its own restart. ([#2234](https://github.com/mcp-hangar/mcp-hangar/pull/2234))

## [2.36.6](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.5...v2.36.6) (2026-11-12)

### Fixed

- An L7 push or a server edit that read a stored row just before the gateway marked it as the configuration file's no longer fails with a 500. The write is applied on the row as it now is. Any other change made in between, such as another edit or a delete, still refuses the write. ([#2230](https://github.com/mcp-hangar/mcp-hangar/pull/2230))
- **core:** a group the configuration file took over from the group API, and a
  member the file named after the API added it, no longer come back after a
  restart on a file that dropped them. A reload removed them, but their rows
  stayed registrations, so a restart restored them. The claim pass now also
  claims the group rows the manager's file declares and the member rows it names
  in them, under the same rules as a server's row: standalone at boot and after
  each reload, on PostgreSQL only the lease holder, fenced by the lease
  generation. A restart skips a claimed row the file in force does not declare,
  with a `recovery_skipped_group_row_a_file_claimed` or
  `recovery_skipped_member_row_a_file_claimed` warning, and leaves it in place: a
  replica whose file still declares the group keeps the members added over REST,
  and the group's deny list keeps applying to them. `POST /api/groups` over a
  claimed row this replica's file does not declare replaces it instead of
  answering "already exists", and adding a member over REST takes the claim off
  its row. Migration `008_group_row_claims` adds a nullable `claimed_by_file`
  column to both group tables; `instance.dormant_file_claimed_rows` now counts
  group and member rows too ([#2228](https://github.com/mcp-hangar/mcp-hangar/pull/2228))
- **core:** a server the configuration file took over from the API, and later
  dropped, no longer comes back as a registered server after a restart; one
  taken over from discovery comes back only if its source still reports it.
  The takeover wrote nothing, so the row stayed a
  registration. The manager now claims the row of every server its file
  declares: a standalone gateway at boot, before anything is served, and after
  each reload; on PostgreSQL only the lease holder, when its tenure begins,
  after its own reloads and every minute, each write fenced by the lease
  generation. A claim never deletes a row: a replica whose file still declares
  the server keeps reading its L7 policy from it. `GET /api/system` reports the
  claimed rows this replica's file no longer declares as
  `instance.dormant_file_claimed_rows` ([#2226](https://github.com/mcp-hangar/mcp-hangar/pull/2226))

## [2.36.5](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.4...v2.36.5) (2026-11-12)

### Fixed

- **core:** a server the configuration file declared, and that was edited at
  runtime (an L7 policy push, a `PUT /api/mcp_servers/{id}`), no longer comes
  back as a registered server after the file drops it. The write stored a row
  that recovery read as a registration once the file stopped declaring the id,
  so a restart restored the server the file had removed. A row created for a
  server the file declares is now claimed by the file: recovery still carries
  its L7 policy onto the server while the file declares it, and skips the row,
  with a `recovery_skipped_row_a_file_claimed` warning, once the file does not.
  `POST /api/mcp_servers` or a discovery registration under that id replaces
  the row instead of answering "already exists", and keeps its L7 policy
  (`l7_policy_carried_from_claimed_row`) but not its tool access policies.
  Rows written before this release are not claimed yet ([#2223](https://github.com/mcp-hangar/mcp-hangar/pull/2223))

## [2.36.4](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.3...v2.36.4) (2026-11-11)

### Fixed

- **core:** a gateway that keeps its fleet in storage no peer shares
  (`persistence.backend: sqlite`, or the older `MCP_PERSISTENCE_ENABLED`) never
  removed a server discovery had registered. When the source stopped reporting it,
  or its TTL ran out, the deletion was refused as if this gateway had lost a
  management lease, which a gateway on such storage never holds. The server stayed
  in the fleet and in its row, and came back on every restart. Such a deletion is
  now fenced only on storage peers share, decided at each write. On PostgreSQL a
  gateway that holds no lease still refuses it. A server an authoritative source
  left behind this way is taken back at the next start and removed one TTL later,
  with no action needed.
- **core:** a discovered server that was still registered but no longer tracked
  by discovery, for example because its deregistration did not apply, could come
  back under the same name with a different definition. Discovery then recorded
  the new definition's fingerprint but kept running the old one: a remote server
  stayed at its old endpoint and address, a command or image stayed the old one,
  and no later cycle corrected it. The reported definition now replaces the
  running one, as a change to a tracked server does. A change that is refused
  leaves the running server and its recorded fingerprint as they were, and the
  server stays tracked, so it is still removed once its source stops reporting it.

## [2.36.3](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.2...v2.36.3) (2026-11-10)

### Fixed

- **release:** 2.36.2 was tagged but never published: a test of the
  `tools/list_changed` coalescing window asserted before the callbacks it had
  handed to the event loop had run, and failed in the release job under a newer
  `pytest-asyncio`. The test now waits for them. 2.36.3 publishes everything
  2.36.2 carried. No runtime change. ([#2217](https://github.com/mcp-hangar/mcp-hangar/pull/2217))

## [2.36.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.1...v2.36.2) (2026-11-10)

### Fixed

- **core:** a server could be registered under `_global`, the id the tool access
  resolver keeps the gateway-wide policy floor under, and would then share that
  entry: a `hangar_load` with a tool list replaced the floor, and unloading the
  server removed it. `_global` is now a reserved server id. `McpServerId` refuses
  it, and the configuration file at startup, a reload and `hangar_load` refuse a
  server, group or group member under it with an error that names the id. ([#2213](https://github.com/mcp-hangar/mcp-hangar/pull/2213))
- **core:** a server-scope tool access policy set or removed at runtime did not
  reach a caller whose effective policy was already cached. A provider policy on
  `_global`, which every scope reads, and one on a group id, which every call
  through that group reads, dropped only the cache entries that named that id,
  so `POST /api/auth/policies/provider/<id>` left such a caller resolving against
  the previous policy until a reload or restart. Removing a server's policies on
  unload or reload missed the group entries of a member with no member policy of
  its own, and removing a member policy missed a member that had a mapping but no
  policy. Every writer and remover of a server's own or per-tenant policies now
  invalidates through one rule that covers every scope reading the changed
  policy. Merge order and semantics are unchanged ([#2214](https://github.com/mcp-hangar/mcp-hangar/pull/2214))
- **core:** Fail-closed policy merge fixes that are not reachable from the served decision paths: cached effective policies are cleared when topology mode is set (once at startup; reload does not change it), group-member policies are looked up only when a member server is explicitly selected, never via the caller's tenant as an implicit member id, and a group with no member and no tenant no longer shares a cache key with a standalone server of the same id. No operator action on upgrade. ([#2196](https://github.com/mcp-hangar/mcp-hangar/pull/2196))
- **core:** the `mcp_servers` section of `hangar_list`, and `hangar_status` and
  `hangar_health`, listed every configured server to every tenant, the group
  members declared at the top level of the configuration included, and the group
  counts they and `hangar_start` on a group reported were whole-group. A tenant
  pinned to one member of a group was shown the other members' ids and states.
  For a caller with a tenant, a server listing now shows the servers no group
  owns plus the group members its calls may be routed to; each group's
  `total_members`, `healthy_count` and `members_in_rotation_count` are taken over
  those members, `circuit_open` is left out, and the summaries count what is
  shown; the required catalogue `hangar_health` reports names none of the hidden
  members either. `hangar_start` on a group reports the same counts to a tenant, with
  `members_started` the number of its members ready in rotation; every member is
  still started. `hangar_group_rebalance` acts on the whole group, so a caller
  with a tenant is refused with `AccessDeniedError`. A caller without a tenant,
  and every caller with auth off, gets the output it got before. Hiding a member
  from a listing refuses nothing: a call that names a member directly is still
  decided by tool access alone ([#2200](https://github.com/mcp-hangar/mcp-hangar/pull/2200))

## [2.36.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.36.0...v2.36.1) (2026-11-04)

### Fixed

- **core:** `init` names the tools it moved that more than one server serves, since the front door lists such a name for neither (#2193). ([#2193](https://github.com/mcp-hangar/mcp-hangar/pull/2193))

## [2.36.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.35.0...v2.36.0) (2026-11-03)

### Changed

- **core:** a gate that refuses a tool the caller may see now says so in a bounded first line, `Refused by MCP Hangar (<gate>): <reason>. <next step>`, above the gate's own message, and carries `io.mcp-hangar/toolFailure` in `_meta`, with `io.mcp-hangar/authorizationDenial` on a denied approval (ADR-029 section 12). On `hangar_call` each refused entry of `results` carries them. Refusals outside the gates follow separately. ([#1918](https://github.com/mcp-hangar/mcp-hangar/pull/1918))
- **core:** `io.mcp-hangar/toolFailure` and `io.mcp-hangar/authorizationDenial` are now removed from every result an upstream sends, on a tool call and in relayed task output, so those keys mark a refusal as Hangar's own (ADR-029 section 12.3). Everything else in an upstream's result is still relayed as sent. ([#1918](https://github.com/mcp-hangar/mcp-hangar/pull/1918))
- **core:** Over stdio Hangar now ends an approval's wait itself, after `approvals.stdio_wait_seconds` (default 50), before the 60 s the MCP TypeScript SDK gives a request (ADR-029 s12.4, #1918). The caller gets the `approval` refusal with reason `approval_timeout` instead of a transport timeout. Where the limit is shorter than `approval_timeout_seconds` it ends the approval's window: the record moves to `expired`, `ToolApprovalExpired` is published, and a later `mcp-hangar approvals approve` is refused. ([#2190](https://github.com/mcp-hangar/mcp-hangar/pull/2190))
- **core:** A refusal raised outside the gates now reads like a gate's (ADR-029 s12, #1918). A `tool:invoke` denial, an L7 `deny` or `require_approval`, an upstream key mismatch at dispatch and a command-bus rate limit start with `Refused by MCP Hangar (<layer>): <reason>. <next step>`, with the message they had on the next line and `_meta["io.mcp-hangar/toolFailure"]`; a `tool:invoke` denial also carries `io.mcp-hangar/authorizationDenial`. A rate limit is `class: reliability` with `retryNotBefore`. A rate limit and a key mismatch at dispatch now publish `ToolCallRefused`, so a rate-limited call writes a durable event and an audit record; `mcp-hangar why` and the audit show a key mismatch once. ([#2189](https://github.com/mcp-hangar/mcp-hangar/pull/2189))

## [2.35.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.10...v2.35.0) (2026-10-31)

### Added

- **core:** groups and members made through `/api/groups` survive a restart on a
  durable backend. They are stored beside the server rows, in new tables on SQLite
  and PostgreSQL, and restored at bootstrap before anything is served, so a server
  added to a group over REST is under its group's policy from the first call and
  listing. The file wins for what it declares, by the rules a reload uses. A
  create, update, delete or member change is written to the store first, and fails
  if that write fails; deleting a group or member removes its row. If the stored
  groups cannot be read, the gateway does not start. On the in-memory backend a
  group still lasts as long as the process. ([#2175](https://github.com/mcp-hangar/mcp-hangar/pull/2175))
- **core:** group changes reach running replicas. A group or member created,
  updated, deleted or removed over REST on one replica is applied by its peers
  from the stored rows within the event tail's interval, with no restart, by the
  rules a restart uses: the file wins for what it declares, and a member whose
  server arrives later joins when it does. A tool access policy set through
  `/api/auth/policies` reaches peers the same way, so a replica applies a group's
  policy to the members it learns of. `ToolAccessPolicySet` and
  `ToolAccessPolicyCleared` now go on the shared log, in a `tool_access_policy`
  stream. `PUT /api/groups/{id}` with a new strategy now also changes how the group
  selects members, on every replica. ([#2177](https://github.com/mcp-hangar/mcp-hangar/pull/2177))

## [2.34.10](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.9...v2.34.10) (2026-10-30)

### Fixed

- **core:** a configuration reload removes only the servers the file owns. It
  counted every server in the fleet that the file did not name as deleted from
  it, so a server created with `POST /api/mcp_servers` or registered by discovery
  was stopped and dropped with its policies until a restart brought it back, and
  a discovery rescan did not. Such a server now stays, running and untouched. A
  file that newly declares its id still takes it over, as at startup, and a server
  removed from the file is still stopped and removed. A reload also keeps the
  groups and group members made over REST, so a group's policy goes on applying to
  them; the file wins for what it declares, and a group it drops is still removed. ([#2170](https://github.com/mcp-hangar/mcp-hangar/pull/2170))

## [2.34.9](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.8...v2.34.9) (2026-10-30)

### Changed

- **core:** `decide()` is now the only way to read an access decision. `ToolAccessResolver` keeps its registration API and loses `resolve_effective_policy`, `is_allowed`, `is_tool_allowed`, `filter_tools` and `filter_tool_dicts`, whose loose-string scope arguments let a server id land in the tenant slot. An import-linter contract and an AST test hold the boundary. Nothing a gateway serves, refuses or logs changes. ([#2164](https://github.com/mcp-hangar/mcp-hangar/pull/2164))

### Fixed

- **core:** `GET /api/system` now requires `mcp_servers:read` held globally, like
  the other routes that report on the whole fleet. `GET /api/system/me` is
  unchanged. A key that reads `/api/system` needs a role that grants this, such as
  the built-in `viewer`, bound at global scope. ([#2167](https://github.com/mcp-hangar/mcp-hangar/pull/2167))

## [2.34.8](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.7...v2.34.8) (2026-10-30)

### Fixed

- **core:** `hangar_list`, `hangar_group_list`, `GET /api/groups` and
  `GET /api/groups/{id}` still disclosed every member of a group to every
  tenant, after `hangar_details` stopped doing so. A tenant pinned to one member
  was shown the others too, with their ids, states and counts. For a caller with
  a tenant, each of them now gives the view `hangar_details` gives: only the
  members its calls may be routed to, every count, `state` and `is_available`
  taken over those members, and no `min_healthy` or `circuit_open`.
  `hangar_list(state_filter=...)` filters on that view's `state`. On the REST
  routes the tenant is the authenticated principal's own `tenant_id`, the one
  the MCP tools read; a group the tenant has no routable member of is an empty
  member list, not a 404. A caller without a tenant, and every caller with auth
  off, is shown the whole group as before, so an operator who needs the whole
  group over REST uses a principal without a tenant ([#2158](https://github.com/mcp-hangar/mcp-hangar/pull/2158))
- **core:** `hangar_details` on a group disclosed every member to every tenant. A
  tenant pinned to one member of a group was shown the others too, though its
  calls only ever went to that one. For a caller with a tenant, `members` now
  lists only the members its calls may be routed to (the pinned or canary member
  alone, else every member in rotation), the set `hangar_tools` on a group
  already decides on, and `total_members`, `healthy_count`,
  `members_in_rotation_count`, `state` and `is_available` are taken over those
  members alone. `state` is judged against `min_healthy` capped at the number of
  members shown, so a tenant pinned to one live member reads `healthy`, and the
  tenant's view leaves out `min_healthy` and `circuit_open`, which describe the
  whole group. A tenant in rotation is no longer shown members out of rotation,
  and a group with no selectable member shows an empty member list. A caller
  without a tenant (auth off) is shown the whole group, as before ([#2154](https://github.com/mcp-hangar/mcp-hangar/pull/2154))

## [2.34.7](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.6...v2.34.7) (2026-10-29)

### Fixed

- **deps:** the `dev` extra now caps pytest below 9.2. pytest 9.2 removed
  `Item._nodeid`, and the latest pytest-benchmark (5.3.0) still uses it, so every
  test using the `benchmark` fixture failed at setup. The v2.34.6 release job, which
  installs `.[dev]` without the lockfile, failed for this reason and never published. ([#2147](https://github.com/mcp-hangar/mcp-hangar/pull/2147))

### Security

- **deps:** the `full` extra now requires fpdf2 2.8.8 or later, the first release
  that fixes CVE-2026-114609 (implicit image dereference) and CVE-2026-114610 (SVG
  `<use>` expansion causing unbounded memory growth). The lockfile already resolved
  2.8.9. The old floor of 2.8.0 let an existing install keep a vulnerable version
  across an upgrade. ([#2150](https://github.com/mcp-hangar/mcp-hangar/pull/2150))

## [2.34.6](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.5...v2.34.6) (2026-10-27)

### Fixed

- **core:** A changed discovered definition refused after its server was deleted over the API no longer leaves discovery tracking a server that does not run. Discovery used to keep tracking the deleted definition, so nothing ran under the name and its next unchanged report was skipped. It now stops tracking the name, and the next report registers it as a new server. A refused approval of such a change leaves the change waiting, as before, with nothing tracked. ([#2144](https://github.com/mcp-hangar/mcp-hangar/pull/2144))

## [2.34.5](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.4...v2.34.5) (2026-10-27)

### Fixed

- **core:** An approval of a changed definition of a running discovered server whose replacement is refused or fails now answers `approved: false` with the reason, in the shape of the other approval refusals, and the change keeps waiting in quarantine (with its reason and time) or pending with the same `definition_digest`, while the running server is untouched. It answered with a bare error and the change was gone from `hangar_quarantine`, `GET /quarantined` and the pending listing until the next discovery cycle parked it again. ([#2142](https://github.com/mcp-hangar/mcp-hangar/pull/2142))
- **core:** An approval of a discovered server whose registration the control plane refuses, for instance because a server of that name already exists, now answers `approved: false` with the reason, and the server keeps waiting in quarantine or pending with the same `definition_digest`. It answered `approved: true, status: registered` and dropped the entry, though nothing had changed and nothing was left to approve. ([#2137](https://github.com/mcp-hangar/mcp-hangar/pull/2137))

## [2.34.4](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.3...v2.34.4) (2026-10-26)

### Deprecated

- **core:** `McpServerFailoverSaga` and `McpServerFailoverEventSaga` are deprecated and warn when configured. No configuration key reaches `configure_failover()`, so a running gateway never fails over through them, and the step saga's `failback` stops the backup right after `start_backup` started it, because `await_primary` does not wait. Both stay importable and behave as before; `configure_failover()` and the step saga's `configure()` raise a `DeprecationWarning`. A group's rotation is the failover Hangar has: put the primary and the backup in a group. ([#2094](https://github.com/mcp-hangar/mcp-hangar/pull/2094))

### Fixed

- **core:** On a front door, a first `tools/list` or flat `tools/call` that waited out the boot warm-up's 5 s deadline answered with the empty catalogue it read before waiting, even when some servers had been projected during the wait. It now re-reads after any wait and serves what exists, as `server/discover` already did. A load-balanced group's tenant could otherwise get an empty listing while the warm-up was still on the group's second member. ([#2134](https://github.com/mcp-hangar/mcp-hangar/pull/2134))
- **core:** approving a quarantined discovery change while a discovery cycle was validating a newer definition of the same server no longer leaves discovery tracking the definition the approval replaced. The control plane ran the approved change while discovery tracked the old one, so when the source went back to the old definition it read as unchanged and was never applied again. An approval and a cycle on the same server now take turns: an approval that arrives mid-cycle waits for the cycle to finish and then sees what it left, so an approval bound to a `definition_digest` the cycle has since replaced is refused with the usual conflict. Approvals and cycles on different servers do not wait for each other. A cycle that finds the server's tracking changed while it validated -- by TTL expiry or by a management tenure rebuild -- now leaves it as it is instead of writing back the definition it read before. ([#2131](https://github.com/mcp-hangar/mcp-hangar/pull/2131))
- **core:** A front-door warm-up that hangs on one server no longer stops `tool_access.required_catalogue` from retrying the required servers that failed. Once the warm-up bound passes, the retry starts on a thread of its own; a warm-up that finishes in time runs it as before. ([#2132](https://github.com/mcp-hangar/mcp-hangar/pull/2132))
- **core:** a client that disconnects in the middle of sending a legacy-era (2025-06-18) `POST /mcp` with an `Mcp-Method` or `Mcp-Name` header no longer stops the HTTP gateway. The SEP-2243 routing wrap buffered the body in a loop that skipped `http.disconnect`, and uvicorn answers every later `receive()` with a disconnect without yielding, so the loop held the event loop for good and the gateway answered nothing else. The buffering now ends at the disconnect and the request is dropped without an answer. ([#2124](https://github.com/mcp-hangar/mcp-hangar/pull/2124))
- **core:** In `tool_access.mode: front_door`, a boot warm-up that never finishes, for example on an upstream handshake that never returns, no longer makes every empty `tools/list` or `server/discover` wait 5 s for the life of the process. The warming state now ends at a bound derived from the servers being warmed: each server's start budget (one attempt at each of its two start calls, at the stdio client's 15 s or at a `remote` server's `http.connect_timeout` plus `http.read_timeout`, never less than 30 s), summed because they start one at a time, plus 30 s. An image pull or a retried `remote` call can outlast it; that only ends the wait early. When it passes, listings stop waiting and a `front_door_warmup_bound_passed` WARNING names the servers still warming. A server the warm-up starts after the bound is still projected and announced with `notifications/tools/list_changed`. ([#2127](https://github.com/mcp-hangar/mcp-hangar/pull/2127))
- **core:** In `tool_access.mode: front_door`, the boot warm-up now counts as running from before its thread starts, and so before the gateway accepts a request. Before, it was marked from inside the thread, and a `tools/list` or `server/discover` that arrived in the moment before the thread ran answered only the `hangar_*` tools at once instead of waiting for the upstream catalogue. A warm-up thread that fails to start, or a warm-up that raises, still ends the wait, and an `egress` gateway or a front door with no configured server is never marked as warming. ([#2121](https://github.com/mcp-hangar/mcp-hangar/pull/2121))
- **core:** A replica that takes the management lease back no longer lists a discovered definition as waiting for approval when a peer approved it, applied a newer one or removed the server while it followed; approving such a stale entry used to apply it again or over the peer's choice. What still differs from the fleet keeps waiting, and the next discovery cycle decides again on anything dropped. ([#2135](https://github.com/mcp-hangar/mcp-hangar/pull/2135))
- **core:** Discovery no longer deletes a server an operator took over. A discovered server re-pointed over the API (`PUT /api/mcp_servers/{id}` with a new `endpoint`), or deleted and created again over the API under the same name, carries HUMAN provenance; discovery still tracked the name, and when its source stopped reporting it, the TTL ran out and discovery deleted the operator's server. A deletion discovery starts is now refused for a server it did not register, logged once as `discovery_deregistration_refused_not_discovered` at INFO, and discovery stops tracking the name. A deletion over the API works as before, including of a discovered server. ([#2115](https://github.com/mcp-hangar/mcp-hangar/pull/2115))
- **core:** In a multi-replica deployment, a replica that held the management lease, lost it and later took it back no longer removes discovered servers before its first discovery cycle. It kept the last sightings from its earlier tenure, which ran out while it followed, so its first expiry check could deregister servers its sources still reported. When an instance takes the lease back it now rebuilds discovery tracking from the fleet as it is then: every discovered server is seen at that moment, an authoritative source removes one it no longer reports a full TTL after the lease was taken, a server a peer removed meanwhile is registered again when its source reports it, and a server re-pointed over the API or CLI meanwhile is no longer governed by discovery. A standalone gateway is unchanged. ([#2114](https://github.com/mcp-hangar/mcp-hangar/pull/2114))
- **core:** A discovery approval can now be bound to the definition the operator reviewed. `hangar_discovered`, `hangar_quarantine`, `GET /api/discovery/pending` and `GET /api/discovery/quarantined` list a `definition_digest`, the full SHA-256 of the definition (connection, metadata, mode and source); `hangar_approve` takes it as `definition_digest`, and `POST /api/discovery/approve/{name}` reads it from the query string or a JSON body. Given, the approval applies only a definition that still has that digest, and otherwise is refused with `DiscoveredDefinitionChangedError` (409 on REST) naming the current digest, changing nothing. The 16-character `fingerprint` is unchanged and does not bind. An approval without a digest applies whatever waits under the name, as before, and logs `discovery_approval_not_bound` at WARNING. On REST, a body that is present but not a JSON object, an unknown or misspelt key, a `definition_digest` that is null or not a 64-character lowercase hex digest, and a query and body that disagree answer 400 instead of approving unbound. A pending change is cleared when a scan no longer reports it (the source went back to the running definition, or a healthy source stopped reporting the name), and so are a quarantined change whose source went back and whatever a removed source left waiting. An approval now runs the input validator on the command and the source's own policy, as an automatic registration does, and refuses a definition that fails them or whose source is no longer registered. ([#2126](https://github.com/mcp-hangar/mcp-hangar/pull/2126))
- **core:** A handshake-era (2025-06-18 and older) `POST /mcp` that carries an `Mcp-Method` or `Mcp-Name` header is answered in full again. The SEP-2243 front-door wrap replayed its body with an invented disconnect, so the SSE answer stopped before writing anything: the client got `200` and an empty stream, and uvicorn logged "ASGI callable returned without completing response". A repeated `Mcp-Method` or `Mcp-Name` is now refused with `400` and `-32020`, the same answer the 2026-07-28 entry gives. ([#2120](https://github.com/mcp-hangar/mcp-hangar/pull/2120))
- **core:** A deleted server leaves every group it was a member of. Before, a group kept the stopped copy in rotation after `DELETE /api/mcp_servers/{id}` or a discovery TTL removal, and the next call through the group started the deleted server again, outside the fleet, where nothing managed it. The member now stays in the group as a vacant member (`"vacant": true` and state `cold` in the group status) that no call, rebalance, start or recovery probe reaches, and a server discovery registers again under that id fills it, back in the rotation it had; one re-created over the API leaves it vacant, to be re-added with the group API. Other replicas do the same when they learn of the deletion or registration, and now close the dropped copy's client instead of leaking it. ([#2117](https://github.com/mcp-hangar/mcp-hangar/pull/2117))
- **core:** With a durable storage backend (`persistence.backend: sqlite` or `postgresql`), a server that discovery registered no longer comes back as a static server after a restart. Before, the fleet was restored before discovery started and every restored id was treated as declared, so an authoritative source never removed the server again and "static always wins" protected a server nobody declared. A discovered server's row now records the source that registered it and the definition it reported, also when discovery replaces a changed definition. When an instance takes the management lease, that source governs the server again: an authoritative source that no longer reports it removes it one TTL later, even if it went away while the gateway was down, an additive source keeps it, and a definition that changed meanwhile is handled as a change. A discovered row written by an earlier version is attributed by the description discovery gave it ("Discovered from <source>"), taken over only by that source when it next reports the server, and given its origin then. Another source reporting the name cannot take it over. A discovered row whose source cannot be told, servers declared in the configuration file, servers created over the API or CLI, and rows written before provenance was recorded stay static. Re-pointing a discovered server over the API now also drops its recorded origin. ([#2110](https://github.com/mcp-hangar/mcp-hangar/pull/2110))
- **core:** A stdio `serve` no longer ignores a SIGTERM or SIGINT now and then. On Linux a signal sent to the process can be taken by any of its threads; when one other than the main thread took it, the gateway's main thread stayed asleep waiting for input and never ran its shutdown, so the gateway kept running until stdin closed or a SIGKILL. Over stdio the gateway now registers a signal wakeup fd that a thread of its own reads. When the main thread has not started the shutdown within 0.25 s of the signal, that thread logs `shutdown_signal_forwarded` and sends the signal on to the main thread, which then shuts down as before. Should that not reach it either, the thread logs `shutdown_signal_received` with `via=wakeup_fd`, shuts down itself, and ends the process about two seconds later. `serve --http` is unchanged. ([#2130](https://github.com/mcp-hangar/mcp-hangar/pull/2130))
- **core:** In `tool_access.mode: front_door`, `GET`/`POST /server/discover` now waits out the boot warm-up the way `tools/list` does, on the same condition and for at most the same 5 seconds. Before, a discover that arrived after the gateway answered `/health/live` but before the warm-up had projected the upstreams returned an empty `tools` list, while the same caller's `tools/list` a moment later returned the full catalogue. A caller with no identity, a catalogue that policy leaves empty for the caller, and an `egress` gateway are still answered at once. ([#2118](https://github.com/mcp-hangar/mcp-hangar/pull/2118))
- **core:** `hangar_load` on a front door (`tool_access.mode: front_door`) now says that the front door does not serve the server it loaded. The front door lists and routes only the servers the configuration declares, so a hot-loaded server's tools were never listed there and a flat call of one answered `-32601`, while the load answered `loaded` with no hint of it. The answer, and an `already_loaded` answer for a hot-loaded server, now carry a warning saying so and naming the way to serve the server there: declare it in `config.yaml`. The load itself is unchanged, and an `egress` gateway answers as before. ([#2125](https://github.com/mcp-hangar/mcp-hangar/pull/2125))
- **core:** a stopping `serve --http` answers the tool calls in flight instead of cutting their streams, and exits within `http.graceful_shutdown_timeout_s`. On SIGTERM sse-starlette closed the stream a pending `tools/call` was answered on, so the client got `peer closed connection` while the call ran on to completion upstream (a retrying client ran it twice), and the process lived as long as its slowest call whatever the bound said. The stop now waits for the MCP requests and batches in flight before it lets the streams close; a 2026-07-28 `subscriptions/listen` stream is not waited for. With the bound unset it waits as long as they take, as before, and the response is delivered. With a bound, once it runs out each `hangar_call` or front-door tool call still running is abandoned and its caller gets a JSON-RPC error with code `-32000` and `data.reason: "shutdown"` on the same stream (`http_shutdown_abandoned_calls`). Other requests still running then (`hangar_start`, `hangar_warm`, a cold `hangar_tools`, a resource read) get no answer: the servers are stopped, their connection ends (`http_shutdown_bound_exceeded`), and the process exits within about the bound plus the component shutdown, ending itself 2 seconds after that if something still holds it (`http_exit_forced`). Stdio is unchanged. ([#2102](https://github.com/mcp-hangar/mcp-hangar/pull/2102))
- **core:** A discovered server whose definition changes (an edited file, changed labels or annotations) is replaced with the new definition on the next discovery cycle, after its calls in flight finish (at most 30 seconds, as a graceful reload waits). It used to be refused every cycle with `McpServer already exists`, and then removed and created again once its TTL ran out. The change passes every check a new registration does, and only a server discovery registered is ever replaced. A change that is refused leaves the running definition running and is logged once as `discovery_change_not_applied`. With `auto_register: false`, or when the change fails validation and is quarantined, it waits for approval while the running definition keeps running, and approving it now applies it. ([#2104](https://github.com/mcp-hangar/mcp-hangar/pull/2104))
- **core:** a stdio `serve` exits on SIGTERM or SIGINT while its client keeps stdin open. It shut its servers down and then kept running until stdin closed or it got a SIGKILL, because the interpreter waited for the SDK's stdin reader, a thread blocked in a read. The process now exits with 0 at most 2 seconds after the shutdown, logging `stdio_exit_forced` when it had to end the blocked reader; closing stdin still exits as before, and HTTP mode is unchanged. ([#2096](https://github.com/mcp-hangar/mcp-hangar/pull/2096))
- **core:** An authoritative discovery source no longer removes servers because part of its scan failed. A Kubernetes namespace whose pods cannot be listed, or a discovery file that exists but cannot be parsed or loaded, keeps what it registered, and a WARNING names the part and the servers kept, every cycle. When `namespaces` is unset and the namespace listing itself fails, the scan now fails as a whole and removes nothing, and one pod whose annotations do not parse no longer hides the rest of its namespace. A deleted file, a disabled definition and a file refused by the trust checks (including one that cannot be opened) still remove their server after its TTL. ([#2095](https://github.com/mcp-hangar/mcp-hangar/pull/2095))
- **core:** In `tool_access.mode: front_door`, a server that leaves the fleet now leaves `tools/list` too, and listing clients get `notifications/tools/list_changed`. Before, a server removed by a config reload or by `DELETE /api/mcp_servers/{id}` (or a discovery delete) stayed listed, though a call of its tools was already refused. A server registered again under the same name is listed again at once, with its last known tools and under the withdrawals and pins its name had, whether or not it is started on that replica; the first call starts it, as before, and its start replaces the entries. When two servers exposed the same tool name, the name was hidden from both; once one of them is removed, the name is listed again and routes to the server that stayed. ([#2098](https://github.com/mcp-hangar/mcp-hangar/pull/2098))

## [2.34.3](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.2...v2.34.3) (2026-10-25)

### Fixed

- **cli:** `mcp-hangar why` reads the event store the gateway writes for the configuration. A configuration that names no `event_store` or `persistence` has the gateway write `data/events.db` under its working directory, and `why` read the path `init` writes into its configurations instead, so it reported no store or showed another one. With no configuration file it reads `data/events.db` too. A relative path is read from the current directory, and the "no event store" message says so. ([#2086](https://github.com/mcp-hangar/mcp-hangar/pull/2086))

## [2.34.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.1...v2.34.2) (2026-10-25)

### Fixed

- **core:** `config.yaml.example` now sets `execution.default_mcp_server_concurrency`
  instead of the pre-rename `default_provider_concurrency`, which nothing reads. The
  shipped example failed `mcp-hangar config check` and was refused under
  `HANGAR_CONFIG_STRICT=1`, and editing that line changed nothing. A test now runs
  `config check` on the example ([#2078](https://github.com/mcp-hangar/mcp-hangar/pull/2078))
- **core:** on a `front_door` gateway, a server a configuration reload adds is now
  started as boot starts every configured server, so its tools are listed and
  callable, and each client whose listing that changes, over a `GET /mcp` stream
  or a stdio session, is sent `notifications/tools/list_changed`. A reload used to commit the added
  server cold and start nothing, so its tools were never listed and a call to one
  answered `-32601` until the gateway restarted. A server the reload rebuilds is
  started again too, so the front door lists its new catalogue rather than the one
  of the process the reload stopped. In `egress` a reload still starts nothing ([#2076](https://github.com/mcp-hangar/mcp-hangar/pull/2076))
- **observability:** deleting a group now also drops its
  `mcp_hangar_circuit_breaker_state` series. The group's circuit events write that
  gauge under the group's id, and only `mcp_hangar_group_circuit_open` was removed,
  so a group deleted with its circuit open read `state="open"` 1 forever ([#2074](https://github.com/mcp-hangar/mcp-hangar/pull/2074))
- **core:** a SIGHUP reload no longer freezes the gateway, and reloads run one
  at a time. The SIGHUP handler ran the reload itself, on the main thread that
  serves HTTP and stdio, so while a graceful reload waited for calls in flight
  (up to 30 s) the gateway answered nothing, not even `/health/live`, and a
  second SIGHUP started a reload nested inside the first. The handler now only
  asks a reloader thread for a reload, and any number of SIGHUPs that arrive
  while one runs ask for exactly one more. Nothing serialised reloads either:
  the file watcher, SIGHUP, the `hangar_reload_config` tool and
  `POST /api/config/reload` could run at once, compute their diffs before any of
  them stopped a server, and stop the same server twice. A reload asked for while
  another runs now waits for it, then runs on the configuration it left and
  returns its own result; the log says `config_reload_waiting` ([#2071](https://github.com/mcp-hangar/mcp-hangar/pull/2071))
- **core:** `from mcp_hangar.observability import *` no longer raises
  `AttributeError`: its `__all__` listed an empty string left behind when a name was
  removed. A test now checks that every name every package's `__all__` exports
  exists ([#2069](https://github.com/mcp-hangar/mcp-hangar/pull/2069))
- **core:** a request body that is not JSON, not a JSON object, or lacks a field the
  route reads now answers 400 (`invalid_body` or `missing_fields`, as the routes that already checked answer) on the REST routes that parsed it
  unguarded -- server create, update and L7 policy, groups, discovery sources, the
  auth key and role routes, tool access policies and approval resolution. Each
  answered a generic 500 and was logged as an unhandled fault. ([#2067](https://github.com/mcp-hangar/mcp-hangar/pull/2067))
- **cli:** `mcp-hangar pin` handles a `mode: group` entry. It used to build the group as a server, so any configuration with a group made `pin`, `pin --write` and `pin --check` exit 2 (`unsupported_mode: group`), real drift on another server was reported as 2 instead of 1, and the pins declared on the group itself were never compared. A group is no longer started: its members are asked, a member defined inline in the group included, and `pin --check` holds the group's own `tool_projection.pins` (and `upstream`) against every member that serves the pinned tool, as the gateway does. A drift on a group names the member in the text report and as `member` in `--json`. `--write` writes no pins into a group or into an inline member, and the members a group's `auto_start` started while the file was loaded are stopped again ([#2063](https://github.com/mcp-hangar/mcp-hangar/pull/2063))
- **core:** a remote server whose `tls.verify_ssl` is not a boolean -- a quoted
  `"false"` is the usual case -- now fails to start with an error naming
  `tls.verify_ssl`. httpx read the string as a CA bundle path, so every start
  failed with `No such file or directory` and the `tls_verification_disabled`
  warning never appeared ([#2059](https://github.com/mcp-hangar/mcp-hangar/pull/2059))
- **core:** registering or updating a `remote` server over REST with an endpoint
  the HTTP launcher cannot dial -- a scheme other than http or https, or no host,
  such as `file:///etc/passwd` -- now answers 422. It was accepted, stored and
  listed, and failed at every start ([#2057](https://github.com/mcp-hangar/mcp-hangar/pull/2057))
- **core:** a discovery source in `mode: authoritative` now removes a server it no
  longer reports once that server's TTL has run out, as documented. It never did:
  the lost name was checked once, before its TTL could expire, and every cycle
  refreshed the TTL of every server discovery still held, so a deleted container,
  pod or file stayed registered until the gateway restarted. The removal goes
  through `DeleteMcpServerCommand`, records `McpServerDiscoveryLost` with reason
  `ttl_expired` (which a TTL expiry never recorded before), and the removed
  server is not re-created by the next cycle. A server that comes back before its
  TTL keeps running, a source whose scan fails removes nothing, and `additive`
  sources and static configuration are unchanged ([#2051](https://github.com/mcp-hangar/mcp-hangar/pull/2051))
- **cli:** `mcp-hangar add` no longer replaces a server the config already has. It
  wrote the registry entry over the existing one, dropping the server's
  `tool_projection` (its digest pins and enforcement), `tools` policy, extra args and
  `env` without a word, and with `-y` without asking. Adding a server that is
  configured exactly as the registry describes it now changes nothing and exits 0;
  one configured differently is refused with exit 1, naming what the replacement
  would drop or change. `--replace` keeps the old behaviour and says what it dropped ([#2043](https://github.com/mcp-hangar/mcp-hangar/pull/2043))

### Security

- **security:** `auth.opa.require_both: true` makes OPA able only to refuse more:
  RBAC and OPA must both allow. With OPA enabled the default is unchanged -- OPA is
  asked only when RBAC denies, and its allow overrides that deny and its tenant
  scope -- but it is no longer silent: the gateway logs `opa_may_widen_rbac` at boot.
  A `require_both` that is not a boolean refuses the configuration ([#2082](https://github.com/mcp-hangar/mcp-hangar/pull/2082))
- **security:** a declared stdio principal whose roles have no effect is now named at
  boot. With `auth.enabled` false and `tool_access.mode` egress (the default), every
  `hangar_*` management tool is allowed to the stdio caller before its declared
  `roles` are consulted, so `roles: [viewer]` did nothing and nothing said so. The
  gateway now logs `stdio_principal_roles_not_enforced` with the principal and its
  roles, and how to have them enforced: `tool_access.mode: front_door` or
  `auth.enabled: true`. Behaviour is unchanged ([#2080](https://github.com/mcp-hangar/mcp-hangar/pull/2080))
- **security:** filesystem discovery now refuses a definition file any local user
  could have written. A discovered file names the command the gateway runs, yet
  any file matching the pattern was registered, including a world-writable one,
  one under a world-writable directory, and a symlink pointing out of the
  discovery directory. Such a file is now skipped with one
  `filesystem_discovery_file_refused` warning that names the reason. The mode is
  read from the descriptor the file is parsed from. Symlinks that stay inside the
  directory, the layout of a mounted Kubernetes ConfigMap, are still followed, and
  group-writable files and directories are still accepted. On Windows the mode
  checks are skipped ([#2065](https://github.com/mcp-hangar/mcp-hangar/pull/2065))
- **security:** a JWT sent as `Authorization: bearer <token>` (or any other casing of
  the scheme) now authenticates. The scheme is case-insensitive, and the
  `?token=` path already treated it so, but the header path compared it with
  `Bearer` exactly and treated anything else as no credentials -- a 401, or, where
  anonymous access is allowed, a valid caller served as anonymous ([#2061](https://github.com/mcp-hangar/mcp-hangar/pull/2061))
- **security:** the SSRF policy's cloud-metadata hostname rule now also refuses the
  name written with a trailing dot. `metadata.google.internal.` is the same name
  fully qualified, and it passed the name check; the address check behind it still
  refused the metadata IP, so this closes a defence-in-depth gap ([#2055](https://github.com/mcp-hangar/mcp-hangar/pull/2055))
- **security:** a line removed from `auth.role_assignments` now loses its role at
  the next boot. Every boot applied the file's entries and nothing ever took one
  away, so with the `sqlite`, `postgresql` or `event_sourcing` auth store a
  principal kept a role after its line was deleted from config.yaml, until
  someone revoked it through `DELETE /api/auth/roles/revoke`. Grants the file
  applies are now recorded against the reserved assigner
  `config/auth.role_assignments`, which no principal id can spell, and a server
  boot revokes the ones the file no longer lists. Grants made through the API or
  `mcp-hangar auth bootstrap-admin` take over a matching file grant and are never
  revoked by a boot; `bootstrap-admin` itself applies the file add-only and
  revokes nothing. Grants written before this release record no assigner; one the
  file lists is adopted by it, and one it does not list is kept and named in an
  `untracked_role_assignment_not_in_config` warning at every boot. The SQLite and
  PostgreSQL stores now also record `assigned_by` for every assignment, which
  they used to leave empty, and `IRoleStore` gains `list_role_assignments()` ([#2053](https://github.com/mcp-hangar/mcp-hangar/pull/2053))
- **cli:** a backup of a private file is private too. `mcp-hangar pin --write` kept
  the previous config as `<config>.bak`, and `mcp-hangar init` copied the MCP
  client's config into its state directory, both at the umask default (0644)
  whatever the original's mode -- and a client config often holds other servers'
  tokens. Both are now copies that keep the original's mode, and the init backup
  directory is created owner-only ([#2049](https://github.com/mcp-hangar/mcp-hangar/pull/2049))
- **security:** an API key created with an `expires_at` that has no UTC offset now
  works until it expires. It was accepted and then every authentication with it
  answered 500, because the store compared the offset-naive expiry with an aware
  clock. Such a value is now read as UTC, when the key is created and when a key
  stored that way before is read back, and an unparseable `expires_at` answers 422
  instead of 500 ([#2047](https://github.com/mcp-hangar/mcp-hangar/pull/2047))
- **security:** an `auth.oidc.issuers` entry can now be bound to the tenants it
  may assert with `allowed_tenants`. With two or more trusted issuers, a token's
  tenant claim was taken from whichever issuer signed it, so one customer's
  identity provider could sign a token naming another customer's tenant and its
  users. A bound issuer's token is refused with `401` unless its tenant claim is
  one of the listed tenants; a token naming no tenant is refused too. Without the
  key nothing changes, and boot now logs one `oidc_issuers_not_bound_to_tenants`
  warning when two or more issuers are trusted and any of them is unbound ([#2045](https://github.com/mcp-hangar/mcp-hangar/pull/2045))
- **infra:** the compose files that run the gateway with `--unsafe-no-auth` now
  publish it on loopback only. `docker-compose.yml`, `examples/quickstart`,
  `examples/otel-collector` and `examples/task_upstream` published `8080:8080`,
  which Docker binds on every host interface, so anyone who could reach the host
  had the unauthenticated management API. The quickstart's Prometheus and Grafana
  (`admin/admin`) are on loopback too. The root file's healthcheck, which could
  never fail, now probes `/health/ready`, and its obsolete `version:` key is gone ([#2041](https://github.com/mcp-hangar/mcp-hangar/pull/2041))
- **security:** labels and annotations can no longer choose a process or host mounts
  for Hangar to launch. A pod annotated `mcp-hangar.io/mode: subprocess` used to
  register a subprocess server that ran `mcp-hangar.io/command` on the gateway host,
  so anyone who could create a pod in a watched namespace chose a command the gateway
  ran. The Kubernetes source now refuses every mode other than `http`, `sse` and
  `remote` unless it sets `allow_local_modes: true`, and logs
  `kubernetes_discovery_local_mode_refused` once per name. A Docker container in
  `container` mode used to be run with the host mounts named in `mcp.hangar.volumes`,
  read-write and without a read-only root. Container mode stays on by default, but a
  `mcp.hangar.volumes` label is now honoured only for absolute host paths under the
  source's new `allowed_mount_paths` (never `/` or a `*.sock` file). A container whose
  label names anything else is refused and logged once as
  `docker_discovery_label_volumes_refused`. A discovered container also gets a
  read-only root unless labelled `mcp.hangar.read-only: "false"`. The shared container
  volume check now refuses the host root `/` (and paths such as `/etc/..` that
  normalise to it), for declared servers too. Remote discovery is unchanged. ([#2038](https://github.com/mcp-hangar/mcp-hangar/pull/2038))
- **security:** a digest pin the loader cannot read no longer leaves its tool
  unpinned. Under `tool_projection.pins` and `tenant_overrides.<tenant>.pins`, a pin
  written in uppercase or as `sha256:<hex>` was dropped although it named the right
  digest, any other unreadable pin was dropped with a warning, and a `pins` block
  or `tenant_overrides` entry that was not a mapping was skipped with no log line,
  each time serving the tool unpinned while the gateway booted. The two spellings
  now pin the tool. Any other unreadable pin is logged at ERROR and pins the tool
  to a value no definition matches, so it is withheld under `block` until fixed.
  A `pins` or `tenant_overrides` block that is not a mapping is refused at boot and
  by `mcp-hangar config check`. Under `new_tools: withhold` an unreadable pin does not admit its tool ([#2039](https://github.com/mcp-hangar/mcp-hangar/pull/2039))
- **security:** `tool_projection.new_tools: withhold` held from the second call on, not the first, and the REST listings described what it withheld. A tool outside a server's pins that the catalogue did not hold yet -- every tool on a cold server, since the cold start builds the catalogue later in the call -- read as unknown, which the withdrawal gate lets through, so the first `hangar_call` of a tool the upstream added after the pins ran upstream and only the second was refused. The withdrawal status `decide()` reads now answers withdrawn for such a tool whether or not the catalogue holds it, so the first call is refused as the second is, before the server is started. `GET /api/mcp_servers/{id}/tools`, `GET /api/tools/` and `GET /api/mcp_servers/{id}` listed that tool, and a tool `withdrawn:` for every tenant, with its full description; they now show it as a drifted tool is shown, with its name, its digests and `withheld: "withdrawn"`, and without its description or input schema. Without `new_tools: withhold`, the only change is that REST listings drop the description and input schema of a tool `withdrawn:` for every tenant. ([#2035](https://github.com/mcp-hangar/mcp-hangar/pull/2035))
- **security:** on the front door, an upstream tool named like one of the gateway's
  own tools (`hangar_status`, `hangar_whoami`, `hangar_call`, ...) is no longer
  projected. Its name was listed twice and a call of it went to the upstream, so
  the upstream answered for the gateway and the real tool could not be reached.
  The gateway's tool keeps the name, and `flat_tool_name_reserved` is logged naming
  the server, as a collision is. Egress mode, where a tool is always named with its
  server, is unchanged ([#2032](https://github.com/mcp-hangar/mcp-hangar/pull/2032))
- **security:** `GET /api/config/` and `GET /api/config/diff` no longer serve secrets.
  Both ran a sanitizer over top-level key names only, so `GET /config` returned
  every API-registered server's `env` verbatim, and the diff -- computed from the
  file after `${VAR}` interpolation -- carried the real value of an environment
  secret in `on_disk` and in the unified `diff` string. Both now redact the way
  `POST /api/config/export` does: sensitive key names at every level, and
  credential-shaped values. Both sides of the diff are redacted before it is
  computed, so an unchanged file still reports no diff ([#2030](https://github.com/mcp-hangar/mcp-hangar/pull/2030))
- **security:** the connect-time SSRF guard no longer dials a remote server by name
  when its own DNS lookup fails. It used to pass the request on with the hostname
  intact, so httpcore resolved the name a second time with no check, and a
  resolver that failed the first lookup and answered the second with a private or
  metadata address got a connection the guard never judged. The request now fails
  with a connection error. Servers without SSRF enforcement, and names that
  resolve, are unaffected ([#2028](https://github.com/mcp-hangar/mcp-hangar/pull/2028))
- **security:** registering a server the gateway launches on its own host now needs
  `mcp_servers:local_launch`. A `subprocess`, `docker` or `container` server runs
  a command or image the caller chooses, and its `env` is read when that process
  starts, so `POST /api/mcp_servers/` for any mode but `remote`, and a
  `PUT`/`PATCH` that sets `env` on such a server, used to let any holder of
  `mcp_servers:write` -- the built-in `developer` role included -- run code on the
  gateway host. `admin` and `provider-admin` hold the new permission; `developer`,
  `kubernetes-operator` and the read-only roles do not. Registering a `remote`
  server is unchanged ([#2026](https://github.com/mcp-hangar/mcp-hangar/pull/2026))

## [2.34.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.34.0...v2.34.1) (2026-10-24)

### Fixed

- **core:** `hangar_tools` and `hangar_details` decide each name they show through the `decide()` a call makes. `hangar_tools` on a group selected a member without the caller's tenant, advancing the load-balancer strategy and starting that member from a listing, and filtered its catalogue with the member's server id where the tenant belongs; it now decides every name on the members a call for this tenant may be routed to, lists it only when every one of them allows it, selects and starts none, and lists nothing for a group with no member in rotation instead of raising `no_healthy_members_in_group`. A server named directly was decided under its own scope alone, so a tool a group denied on its member stayed listed and was refused when called; it is now decided under every group that owns it, as `hangar_call` decides it. Neither tool read the withdrawal overlay; a withdrawn tool is now hidden as its call is refused. ([#2023](https://github.com/mcp-hangar/mcp-hangar/pull/2023))

## [2.34.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.33.0...v2.34.0) (2026-10-23)

### Added

- **cli:** `mcp-hangar init` moves the MCP servers your clients already have behind Hangar. For Claude Code (user and project files) and Cursor, it does three things. It reads the `mcpServers` you already list. It starts each server once and pins every tool it serves. It writes each server that answered into the Hangar config under its own name, with its `args` and `env`. In the client file, the moved entries are then replaced by the single `mcp-hangar` entry. A server that does not start stays in its client file, and the summary names it with the reason. Interactively, you can leave any server where it is; `-y` moves every server that starts. The default bundle is installed only when no client lists servers. A config holding `env` values is readable by its owner only. `init --undo` restores the client files as they were. With `--skip-test`, nothing moves, because moving a server needs its first start. ([#2003](https://github.com/mcp-hangar/mcp-hangar/pull/2003))

### Fixed

- **core:** the front door's `tools/list`, `prompts/list`, `resources/list`, `resources/templates/list` and `server/discover` decide each name on the member a call would be routed to, through the `decide()` a call makes. A member of one group was listed when its own policy allowed a name, whichever member a call then selected; a name is now listed only when every member a call for this tenant may select allows it (the pinned or canary member alone for a routed tenant), and a group with no member in rotation lists nothing, as a call to it is refused. A prompt or a resource of a group was decided under the group alone, so a member's own policy never applied, and was relayed to a member chosen without the tenant; it is now decided on the members a call may select, a fetch selects its member as a tool call does, and a listing is answered by a running member without advancing the strategy or starting a member. ([#2022](https://github.com/mcp-hangar/mcp-hangar/pull/2022))
- **cli:** `mcp-hangar pin` and the `init` smoke test start a subprocess server with its `args`, as `serve` does. They used to start the bare `command`, so the pins were taken from a different process than the one served. ([#2001](https://github.com/mcp-hangar/mcp-hangar/pull/2001))
- **repo:** `scripts/setup-branch-protection.sh` only raises main's protection. It starts from the current required checks and admin rule, adds what `--add` and `--mode community` ask for, and refuses a check that did not report on the last merged PR. It used to write a fixed list of six checks, two of which no job reports, and solo mode turned `enforce_admins` off. ([#2005](https://github.com/mcp-hangar/mcp-hangar/pull/2005))

### Security

- **deps:** the `opentelemetry` extra requires `opentelemetry-api`, `-sdk` and `-exporter-otlp` 1.45.1 or newer. The API below 1.45.1 carries CVE-2026-114603, and the old floor of 1.35.0 let an install resolve to it. ([#2006](https://github.com/mcp-hangar/mcp-hangar/pull/2006))
- **security:** the strict SSRF policy refuses IPv6 unique local addresses (`fc00::/7`) and RFC 6598 shared address space (`100.64.0.0/10`) for an endpoint registered over the API, at registration and at connect time. Both are ranges a cluster's own pods and Services commonly use, so an API caller could register an in-cluster endpoint there. Discovery is unchanged: it still reaches the addresses its runtime reported. ([#2004](https://github.com/mcp-hangar/mcp-hangar/pull/2004))

## [2.33.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.32.1...v2.33.0) (2026-10-21)

### Added

- **core:** a key-pinned server may declare where its keys come from, `tls.peer_identity.issuance: kbs-attested` (ADR-030 §2). The value is one of a closed set, and anything else is refused at load. A call to such a server records it as `declared_key_issuance` on `ToolInvocationCompleted` and `ToolInvocationFailed`. The JSON-lines, LEEF, syslog and OTLP exports carry it; CEF has no free field for it. It is a declaration that Hangar records and does not verify. It changes neither the identity digest pins bind to nor the keys the handshake accepts. `GET /api/system/` lists the `declared_key_issuance` capability. ([#1998](https://github.com/mcp-hangar/mcp-hangar/pull/1998))

## [2.32.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.32.0...v2.32.1) (2026-10-21)

### Fixed

- **core:** on a shared auth store, the built-in roles in force no longer depend on which replica started last. Each replica seeded its own release's built-in roles over the stored ones at startup and authorized from the stored ones, so a 2.31.0 replica took `mcp_servers:peer_identity` away from `kubernetes-operator` on every 2.32.0 replica, and an older replica would give back a permission a later release removed. A built-in role is now enforced as the running release defines it, and a custom role can no longer take a built-in name. ([#1994](https://github.com/mcp-hangar/mcp-hangar/pull/1994))
- **core:** a replica on a release from before the peer-key name record (2.31.0 or older) can no longer rewrite a key-pinned server's row as a plain one. Its create under the name of a key-pinned server, sent to it during a rolling upgrade, replaced the row with one without `tls` and served the name unpinned. Both storage backends now install a database trigger that refuses a live configuration row under a recorded name unless it carries the recorded `key_ref`, which binds a release that never reads the record. The trigger is installed when a replica of this release first starts. ([#1995](https://github.com/mcp-hangar/mcp-hangar/pull/1995))
- **core:** forgetting a deleted key-pinned server's name (`DELETE /api/mcp_servers/{id}/peer_identity`) at the same moment another replica re-created it with its `key_ref` could leave a live key-pinned server with no entry in the peer-key name record, after which a later delete and a plain re-create needed only `mcp_servers:write`. The forget now deletes the entry before it looks for a live row, and a claim holds the entries it read `FOR SHARE` until its row is written, so one of the two waits for the other. ([#1992](https://github.com/mcp-hangar/mcp-hangar/pull/1992))
- **core:** replicas starting together on an empty PostgreSQL database no longer lose one of their number to the auth tables. The API key and role stores created their tables without the schema lock every other PostgreSQL table takes, so a second replica could exit with `duplicate key value violates unique constraint "pg_type_typname_nsp_index"` on first boot. ([#1993](https://github.com/mcp-hangar/mcp-hangar/pull/1993))
- **core:** a key pin is now taken over the `SubjectPublicKeyInfo` exactly as the upstream's certificate encodes it, as ADR-030 defines it. Core re-encoded the key first, which turned an EC key with explicit curve parameters, the default of the `openssl` macOS ships, into its named-curve form, so a pin computed with `openssl x509 -pubkey | openssl pkey -pubin -outform der | openssl dgst -sha256` was refused as `upstream_peer_key_mismatch`. Pins of RSA and named-curve EC keys are unchanged. ([#1996](https://github.com/mcp-hangar/mcp-hangar/pull/1996))
- **core:** a remote server's HTTP metrics are labelled with its id in `mcp_server`, not with its endpoint's host. The HTTP launcher built the client without the id, so `mcp_hangar_upstream_peer_key_connections_total`, `mcp_hangar_http_errors_total` and the other HTTP client series carried the host, two servers on one host shared a series, and a query on the id found nothing. ([#1983](https://github.com/mcp-hangar/mcp-hangar/pull/1983))
- **core:** `server/discover` on a front door lists the same tools as the caller's `tools/list`. It answered every authenticated caller with `tools: []`: the route got the authenticated request but never bound the caller from it, so the projection saw no one. It also left out the `hangar_*` tools the caller may call, which a front door's `tools/list` has carried since #904. ([#1997](https://github.com/mcp-hangar/mcp-hangar/pull/1997))

## [2.32.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.31.0...v2.32.0) (2026-10-20)

### Added

- **core:** `GET /api/mcp_servers/{id}` and `hangar_details` report the server's `provenance`: `human` for a server registered through the API or the configuration file, `discovery` for one a discovery source found. A client can then tell whether a name came from discovery; the operator uses this when it moves a discovered server to a key-pinned registration (ADR-030 §4f). ([#1978](https://github.com/mcp-hangar/mcp-hangar/pull/1978))
- **core:** a key-pinned server's `key_ref` can be changed with `PUT /mcp_servers/{id}`, and a deleted key-pinned server's name can be forgotten with `DELETE /mcp_servers/{id}/peer_identity` (ADR-030 §7, §9). Both need `mcp_servers:peer_identity`. A new `key_ref` moves the name's entry in the peer-key name record within the row's transaction. It starts a new lineage, so the key list need not share a key with the old one, and the server's digest pins must be recorded again. A `key_ref` another server holds is still refused. Forgetting a name is refused while the server is registered on any replica; once forgotten, the name can be registered without a peer identity. A configuration row written for a server the configuration file declares, by a description or L7 policy change, no longer claims an entry in the record, whose entries for that server come from the file. ([#1975](https://github.com/mcp-hangar/mcp-hangar/pull/1975))
- **core:** a server's configuration update now reaches every replica without a restart. The fleet projection applies `McpServerUpdated` for every server, not only key-pinned ones. A changed endpoint or `tls` block replaces the replica's copy with a fresh one built from the shared row, and the old copy is retired. A changed description, env, idle TTL or health-check interval is applied in place. Neither publishes anything. A group that has the server as a member follows the replacement. A server the configuration file declares still changes only when its replica reloads the file. `PUT /mcp_servers/{id}` now accepts a new endpoint for a server without a peer identity, which needs only `mcp_servers:write`. ([#1979](https://github.com/mcp-hangar/mcp-hangar/pull/1979))
- **core:** a remote server's peer identity and endpoint can be set over REST (ADR-030 §4). `POST /mcp_servers` accepts a `tls` block, and a key-pinned server may be created without an endpoint. `PUT /mcp_servers/{id}` accepts `tls` and `endpoint`; an explicit `null` endpoint clears it. Over the API, `tls` holds only `peer_identity` and `max_connection_age`. `verify_ssl`, `ca_cert_path` and any other key are refused with 422 and stay with the configuration file. Changing the endpoint or `tls` of a key-pinned server, or giving a server a peer identity, needs `mcp_servers:peer_identity`. A discovered server given a peer identity becomes a human-registered one, held to the SSRF policy. An endpoint change resets the server's start backoff and failure count. One update may add or remove keys, but not replace the whole list under the same `key_ref`. The following are refused: changing `key_ref`, removing a peer identity, changing a server the configuration file declares, and changing the endpoint of a server without a peer identity, which would reach only one replica (#1955). A key-pinned server cannot join a group. `GET /system` lists `capabilities: ["peer_identity"]` for the operator to check. ([#1974](https://github.com/mcp-hangar/mcp-hangar/pull/1974))
- **core:** every path that brings a server into the fleet without writing a configuration row now checks the peer-key name record (ADR-030 §9). Loading or reloading the configuration file refuses a file in three cases: it declares a recorded name without its recorded `key_ref`, it declares a recorded `key_ref` under another name, or it gives two of its servers the same `key_ref`. Recovery does not restore a row under a recorded name that lacks the recorded peer identity. `hangar_load` refuses a recorded name. Discovery does not register a recorded name and logs it as `discovered_peer_key_upstream`, and its repeated attempt to delete a server moved to a key-pinned registration is logged at info. ([#1971](https://github.com/mcp-hangar/mcp-hangar/pull/1971))
- **core:** the SQLite and PostgreSQL configuration stores gain the peer-key name record (`peer_key_names`, ADR-030 §9). A server's name and `key_ref` are recorded there in the same transaction as its configuration row. The entry outlives the server, so a deleted key-pinned server cannot be registered again under its name without the same `key_ref`, and one `key_ref` names one server. A gateway without durable storage refuses to register a server with a peer identity. ([#1970](https://github.com/mcp-hangar/mcp-hangar/pull/1970))
- **core:** a new permission, `mcp_servers:peer_identity`, guards declaring a peer identity (`tls.peer_identity`) on a server and deleting a server that has one (ADR-030). `admin` holds it through `*:*` and `kubernetes-operator` is granted it. `developer` and `provider-admin` are not, so `mcp_servers:write` and `mcp_servers:lifecycle` no longer suffice to remove a key-pinned server. A discovery source is refused in every authentication mode. With authentication off, the check allows. ([#1969](https://github.com/mcp-hangar/mcp-hangar/pull/1969))
- **core:** a key-pinned server (ADR-030) replaces its connection pool every `tls.max_connection_age`. The default is one hour; give a number of seconds or a duration such as `90s`, `30m` or `1h`. After each replacement every connection handshakes again against the current key list, so a connection verified once cannot keep serving indefinitely. A request in flight finishes on the old pool before that pool is closed. The MCP session survives the replacement, and the GET stream re-opens on the new pool at once. `tls.max_connection_age` on a server without `tls.peer_identity` is refused at load. ([#1967](https://github.com/mcp-hangar/mcp-hangar/pull/1967))
- **core:** a key-pinned server's key list or endpoint now changes on every replica without a restart (ADR-030 §8). The fleet projection applies `McpServerUpdated`. It compares the stored row with what the local copy's live client was built from, and when they differ it replaces the copy with a `COLD` one built from the row. The old copy is retired: it refuses calls and a start under way, and its connection is closed in the background. When the row cannot be read, the copy is retired and calls are refused until a later read succeeds. A plain row under a name in the peer-key name record is refused on registration and on update. Updates of servers that are not key-pinned are unchanged. ([#1972](https://github.com/mcp-hangar/mcp-hangar/pull/1972))
- **core:** a refused upstream key (ADR-030) is visible in three more places.
  - `mcp-hangar why` lists a cold-start refusal and a warm call refused for its upstream's key. For each it prints the key the upstream presented and the key list the configuration file declares now. A warm refusal is read from its `ToolInvocationFailed` with `failure_code`, and is never re-labelled as a `ToolCallRefused`.
  - The new metric `mcp_hangar_upstream_peer_key_connections_total{mcp_server, outcome}` counts every TLS handshake with a key-pinned upstream, including the GET stream's, as `verified` or `refused`.
  - The upstream call span carries `hangar.upstream.peer_spki` for the connection that served it. ([#1966](https://github.com/mcp-hangar/mcp-hangar/pull/1966))
- **core:** the audit trail of a key-pinned server (ADR-030) records which TLS key answered. The key is read from the socket of the connection that served the attempt, never from configuration.
  - `ToolInvocationCompleted` and `ToolInvocationFailed` gain `upstream_peer_spki`, the verified key of the serving connection.
  - `ToolInvocationFailed` gains `failure_code` (`upstream_peer_key_mismatch`) and `observed_peer_spki`, the key a refused peer presented.
  - `ToolCallRefused` gains `observed_peer_spki` for a refused cold start.

  How each export format carries them:
  - JSON lines: under the event field names.
  - LEEF and syslog: as `upstreamPeerSpki`, `failureCode` and `observedPeerSpki`.
  - CEF: the one key as `fileHash`, with `fileType` saying whether it was verified (`UpstreamTlsKeyVerified`) or refused (`UpstreamTlsKeyRefused`).
  - OTLP audit records: as `hangar.upstream.peer_spki`, `hangar.upstream.observed_peer_spki` and `hangar.upstream.failure_code`.

  A server without a peer identity records none of these fields. ([#1965](https://github.com/mcp-hangar/mcp-hangar/pull/1965))
- **core:** a remote server can declare a peer identity in the configuration file: `tls.peer_identity` with a `key_ref` naming the key lineage, and `spki_sha256` listing the key pins it may present (ADR-030). A key pin is `sha256:` followed by 64 lowercase hex characters: the SHA-256 of the DER SubjectPublicKeyInfo. Every connection to such a server must end at a listed key, and this is checked inside the TLS 1.3 handshake before any request byte is written. A refusal is a `deny` with reason `upstream_peer_key_mismatch`. The server's upstream identity becomes `peer-key:<key_ref>`, so its digest pins survive an address change and a key rotation. These declarations are refused at load: a peer identity on a mode other than `remote`, on an `http://` endpoint, with `verify_ssl: false`, with an empty or non-canonical key list, or with no `key_ref`. A `ca_cert_path` alongside a peer identity is ignored, with a warning. This release reads the declaration from the configuration file only; the REST API and the operator cannot declare one yet. `tls.max_connection_age` and `peer_identity.issuance` are refused at load until a later release implements them. ([#1964](https://github.com/mcp-hangar/mcp-hangar/pull/1964))

### Changed

- **core:** the fleet snapshot keeps a server's `tls` block, so a server with `tls.peer_identity` (ADR-030) keeps its key list when it is rebuilt after a restart or on a peer replica, instead of returning as a plain server. Such a server's stored row has the mode `remote-peer-key`. This release reads that back as `remote`. A release that does not know the mode declines the row instead of serving the server without checking its key. A `remote-peer-key` row with a missing or malformed peer identity is refused and skipped at recovery. ([#1968](https://github.com/mcp-hangar/mcp-hangar/pull/1968))

### Fixed

- **core:** creating or updating a server with `tls.peer_identity` over the API now refuses an endpoint that is not `https` with 422. The key is checked in a TLS handshake, and the transport already refused to connect such a server, so it was accepted and then never started. ([#1976](https://github.com/mcp-hangar/mcp-hangar/pull/1976))
- **core:** in a multi-replica deployment, a replica whose copy of a server was behind could write its stale copy over the shared configuration row. The overwrite included the L7 egress policy, so a tightened policy could revert to the older one at the next restart. Create, update and L7 policy delivery now build the new row from the recorded one, plus only the fields they change. They write with a compare-and-set on the row version. Create is insert-only and refuses a live row instead of overwriting it, and an update to a server a peer deleted no longer brings it back. ([#1956](https://github.com/mcp-hangar/mcp-hangar/pull/1956))

### Security

- **security:** `aiohttp>=3.14.4` is now the declared floor, so an environment resolved at the floor no longer gets a release carrying GHSA-2g87-pp6c-29x5, CVE-2026-111063 and CVE-2026-111064 (#1957). ([#1958](https://github.com/mcp-hangar/mcp-hangar/pull/1958))

## [2.31.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.30.0...v2.31.0) (2026-10-19)

### Added

- **cli:** `mcp-hangar approvals list|approve|deny` resolves a call held by a gateway that runs over stdio, which serves no REST API, so until now a call on an `approval_list` could only time out. The command opens the approval store the gateway shares (the selected `persistence.backend`, or `mcp_hangar.db` beside an absolute `event_store.path`; `--db` names a file) and decides through the same resolution chokepoint as `POST /api/approvals/{id}/resolve`, so expiry, the compare-and-swap and tenant scoping are unchanged. The waiting gateway sees the decision on its next poll of the store, about two seconds, and publishes the usual `ToolApprovalGranted` or `ToolApprovalDenied`. No listener or IPC channel is added. The approver is always the declared `auth.stdio.principal`, and a configuration without one is refused. The principal's declared roles must hold `approval:resolve` (`provider-admin` or `admin`), and that holds even with auth off: `viewer`, the role `init` declares, is refused with the role it needs and the key to change. ([#1929](https://github.com/mcp-hangar/mcp-hangar/pull/1929))
- **core:** `hangar_whoami` tells a caller who the gateway thinks it is. It takes
  no parameters and returns the caller's principal, tenant, groups and role
  bindings with their scopes, read from the same lookup the authorizer decides on,
  plus `opa_policy` when an OPA policy can change what those roles decide. It
  needs no permission: on a `front_door` gateway every authenticated caller is
  offered it on the management surface, including one with no role at all, and
  so is a declared stdio principal. With auth off, or for an anonymous caller,
  there is no identity to report, so it is absent there and refused if called (on
  `egress`, where the whole `hangar_*` surface is listed, a call is refused). ([#1923](https://github.com/mcp-hangar/mcp-hangar/pull/1923))

### Removed

- **core:** the `PolicyPushRejected` domain event is removed. Its only producer
  was the `POST /agent/policy` endpoint retired with the Hangar Cloud connector in
  1.5.x, and since then nothing has constructed it and nothing has handled it. A
  refused policy push is still recorded, as `AuthorizationDenied`. No event store
  needs migrating: the endpoint published it through the bus's delivery-only
  `publish()`, three weeks before `publish()` started persisting, and an event
  naming no aggregate is still delivered only, so no stored stream holds one. ([#1924](https://github.com/mcp-hangar/mcp-hangar/pull/1924))

### Fixed

- **cli:** `python -m mcp_hangar.server` (the legacy `parse_args` entry point) now reads the environment the way
  `mcp-hangar serve` does: `MCP_MODE` accepts `true`/`1`/`yes`/`on` as well as `http`, `MCP_JSON_LOGS=1` turns JSON logs
  on, and a non-integer `MCP_HTTP_PORT` is a usage error (exit 2) instead of a traceback. ([#1712](https://github.com/mcp-hangar/mcp-hangar/pull/1712))
- **core:** a `hangar.shaping.mutation` event is recorded only when a mutator applies to the call's method. A mutator registered for another method, such as `resources/read` only, used to add two `changed=false` mutation events to every `tools/call` span although no mutator ran. ([#1574](https://github.com/mcp-hangar/mcp-hangar/pull/1574))

## [2.30.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.29.1...v2.30.0) (2026-10-19)

### Added

- **cli:** a reader for the servers a user already has in an MCP client. For each
  client file `init` detects -- Claude Code user (`~/.claude.json`), Claude Code
  project (`./.mcp.json`), Cursor (`~/.cursor/mcp.json`) -- it parses the
  top-level `mcpServers` map into typed stdio (`command`/`args`/`env`) and remote
  (`url`) entries. A malformed or unknown entry is reported by name with a reason
  instead of failing the read, and no `env` or `headers` value appears in what it
  reports. It is not yet used by `init`: importing these servers into the Hangar
  config, pinning them and rewriting the client file follow in later releases
  (#1770) ([#1919](https://github.com/mcp-hangar/mcp-hangar/pull/1919))

### Security

- **security:** a tool whose definition drifted from its digest pin is now withheld
  from every listing a model reads, not only refused when called. After an upstream
  rewrote a pinned tool's description, `tools/call` was refused, but `tools/list`
  through Hangar still returned the new description, so the rug pull's instruction
  reached the model on every listing. The tool is now absent from the front door's
  `tools/list` (stdio and streamable HTTP) and from `hangar_tools`, and its call is
  answered like a call of a tool that does not exist. `notifications/tools/list_changed`
  is sent when it is withheld and again when it returns. `hangar_details` lists it
  under `withheld_tools` with the reason `digest_drift` and both digests, without
  the description, and the REST tool routes show it as its name, digests and
  `withheld: "digest_drift"`, also without the description, to every role that can
  read them. Only
  a pin in `block` mode withholds: under `warn` and `audit` the call goes through,
  so the tool stays listed. The interval re-check withholds as well as refuses.
  A caller is told nothing about a tool its policy hides ([#1920](https://github.com/mcp-hangar/mcp-hangar/pull/1920))
- **core:** a server loaded from the registry with `hangar_load` is bound to
  what the operator allows it, not to what its registry entry asks for.

  - **Secrets.** The variables an entry names were resolved from the
    gateway's own environment and from the secrets directory, and delivered to
    the launched server, so an entry asking for `AWS_SECRET_ACCESS_KEY`
    received the gateway's credential. Only the names listed for the server's
    exact registry name in the new `hot_loading.secrets.allow` are now looked
    up; any other is reported in `missing_secrets`, naming the key and the
    server. A name that is not an environment variable name is refused before
    anything is consulted, every segment of the server's directory is checked,
    and a file is read only when its resolved path is inside the secrets
    directory, so `../` in a name or a server and a symlink out of the
    directory read nothing. Allowlist keys that differ only in case are
    refused.
  - **Environment.** A hot-loaded server inherited the gateway's environment
    minus a name heuristic, so `AWS_ACCESS_KEY_ID`, webhook URLs and DSNs
    reached it. Hangar now passes it only a fixed base (`PATH`, `HOME`,
    locale, timezone, temporary directory, and the Windows equivalents) and
    the names in the new `hot_loading.inherit_env`. Statically configured
    servers are unchanged. What Hangar hands the server is bounded; a
    hot-loaded server is code running as the gateway's user, so
    `trusted_namespaces` is the boundary.
  - **Verified.** The gate tested the registry's `status: active`, which
    every published entry carries. An entry is now verified when its registry
    name starts with a namespace in the new `hot_loading.trusted_namespaces`,
    matched case-sensitively by whole segment, and the registry lists it as
    active. Empty, the default, verifies nothing. `ServerSummary.is_official`
    and `ServerDetails.is_official` are renamed `is_published`.
  - **force_unverified.** The `hangar_load` argument is the caller's, and the
    tool's own answer told the caller to set it. It is now ignored unless the
    operator sets the new `hot_loading.allow_force_unverified: true`, and the
    answer names the operator's keys instead.
  - **Echoed text.** An entry whose name has whitespace or a control
    character is treated as not found, and every name echoed from an entry is
    escaped, so a name cannot add lines to what the agent reads. A variable
    that is not bound gets "Ask the operator to allow it" in prose, never a
    ready-to-paste config grant.
- **security:** a tool under a digest pin in `block` mode is now served with only
  the fields the pin covers: `name`, `description`, `inputSchema` and
  `outputSchema`. The pin's digest covers those four, but every listing served
  the rest of the upstream's definition verbatim, so an upstream could keep the
  digest and still put instructions in `title` or `_meta`, or add
  `annotations: {readOnlyHint: true, destructiveHint: false}` to a tool pinned
  without them, which can remove a client's confirmation before the call. The
  cut applies on the front door's `tools/list` (both SDK paths, stdio and
  streamable HTTP), `server/discover`, `hangar_tools`, `hangar_details` and the
  REST server and tool routes, through one shared allow-list, so a field the
  spec adds later is withheld from a pinned tool too. Pins are scoped as for the
  drift check: the server, the groups that own it and per-tenant pins. The
  digest itself is unchanged, so existing pins stay valid. Tools without a pin,
  and pins in `warn` or `audit` mode, are served whole as before.

## [2.29.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.29.0...v2.29.1) (2026-10-18)

### Fixed

- An upstream tool result that reports its own failure (`isError: true`) now reaches the caller as the upstream sent it. A front-door `tools/call` returns the whole result, including its `_meta` envelopes (the structured tool-failure classification of SEP-3313, the structured authorization denial of SEP-2643), `structuredContent` and every content block, where it used to return only the text. A `hangar_call` result entry for such a call carries the same result as `upstream_result`, beside the unchanged `success: false` and `error`. ([#1915](https://github.com/mcp-hangar/mcp-hangar/pull/1915))
- Hangar's governance extensions now carry SEP-2133 identifiers, `io.mcp-hangar/validator`, `io.mcp-hangar/mutator` and `io.mcp-hangar/digest-pinning`, instead of the dotted `io.mcp-hangar.<name>`, which has no `{vendor-prefix}/{extension-name}` form. `server/discover` (the 2026-07-28 surface) advertises them under `capabilities.extensions`; `initialize` keeps them under `capabilities.experimental`, together with the dotted forms marked `deprecated` for one minor. `interceptors/list` lists the new identifiers and `interceptors/invoke` still accepts the dotted ones. ([#1914](https://github.com/mcp-hangar/mcp-hangar/pull/1914))
- Projected lists (`tools/list`, `prompts/list`, `resources/list`, `resources/templates/list`) now carry the SEP-2549 `cacheScope` and `ttlMs` at the top level of the result, where a client or cache reads them, instead of in `_meta`. A client used to see `ttlMs: 0` and refetch on every call; it now sees `cacheScope: "private"` and `ttlMs: 5000`. The per-tenant `cacheScope` token that was in `_meta` is gone: `"private"` already means "not shared across authorization contexts". ([#1913](https://github.com/mcp-hangar/mcp-hangar/pull/1913))
- A `tool_projection` block that is not a mapping, or a `digest_enforcement` that is not one of `audit`, `warn` or `block`, now refuses the configuration with the key and scope named, at startup, on reload and in `config check`. Both used to be dropped, so a server ran on the default mode while its file said otherwise (#1733). ([#1909](https://github.com/mcp-hangar/mcp-hangar/pull/1909))
- Kubernetes discovery returns one entry per `mcp-hangar.io/name`: the pod that sorts first by namespace and pod name, with a warning naming the others. Replicas of one Deployment used to come back as separate entries that replaced each other every cycle, each swap recorded as a config change (#1692). ([#1912](https://github.com/mcp-hangar/mcp-hangar/pull/1912))
- The built-in `provider-admin` role now holds `mcp_servers:write` and `mcp_servers:lifecycle` instead of the pre-rename `provider:*` permissions that nothing checks, so it can register, reconfigure, start, stop and remove a server as its name says (#1671). ([#1908](https://github.com/mcp-hangar/mcp-hangar/pull/1908))
- A `hangar_*` tool that fails now answers with `isError: true`, not `false`. The payload (`error`, `error_type`, `details`) is unchanged; generic MCP clients, which decide success from the flag, used to read a refused or failed call as a success (#1669). ([#1911](https://github.com/mcp-hangar/mcp-hangar/pull/1911))

## [2.29.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.28.0...v2.29.0) (2026-10-17)

### Added

- `GET /api/admin/tools/pins?tool=NAME[&server=ID]` returns the history of a tool's pin (recorded, re-approved, revoked) from the pin-ledger streams of the event store, oldest first, for a caller with `audit:read`; a tenant-scoped grant sees its own tenant's pins only. The CEF export now gives `ToolPinRecorded` and `ToolPinRevoked` their own signatures (410, 411) and carries the pinned digest (`fileHash`), the one it replaced (`oldFileHash`) and the approver (`flexString2`). ([#1886](https://github.com/mcp-hangar/mcp-hangar/pull/1886))

### Fixed

- `mcp-hangar config check` now runs the checks the boot and a reload run: the process-wide sections and the `mcp_servers` section built the way a reload builds it, with nothing put in force. A file the gateway refuses (an `args` that is not a list, an `access` block that is not a mapping, a bad `execution.tenant_limits`) now fails the check with the same message and names the server, instead of passing and failing at boot. A value the loader only warns about and defaults is still not reported. ([#1888](https://github.com/mcp-hangar/mcp-hangar/pull/1888))
- A call that an enforced L7 egress policy refuses (a deny, or a requireApproval nobody granted) no longer starts a COLD server first. The batch executor started the target before the aggregate evaluated the policy, so a denied call spawned the server and ran `initialize` and `tools/list` upstream, and left it READY; the refusal, its event and its record are unchanged. A call with a pin check still to run, and a policy in Audit mode, start the server as before. ([#1889](https://github.com/mcp-hangar/mcp-hangar/pull/1889))
- `hangar_call(max_attempts=1)` now means exactly one attempt when the gateway configures a `retry:` policy. It was read as "unset", so the default and an explicit 1 both got the configured count (3) and a caller could only lower it to 2, which left no way to call a tool that is not idempotent once. `max_attempts` now defaults to `null` (use the configured policy, or a single attempt when none is configured); a larger number still only lowers the configured count. ([#1895](https://github.com/mcp-hangar/mcp-hangar/pull/1895))
- `oidc.clock_skew_leeway_seconds` (and the same key on an entry of `oidc.issuers`) is now read. It was documented and ignored, so a configured `5` left the leeway at 60 and an operator could not tighten token time validation. An issuer entry inherits the top-level value and may override it. A value that is not a whole number of seconds from 0 to 300 refuses the configuration. ([#1891](https://github.com/mcp-hangar/mcp-hangar/pull/1891))
- `GET /api/config/diff` and `POST /api/config/backup` act on the configuration file the gateway was started with, as `/api/config/reload` already does. They no longer accept `config_path` (a query parameter on the diff, a body field on the backup): the path made the diff load, and the backup copy, any file the process could read. Without it they resolved `MCP_CONFIG` or `./config.yaml` and ignored `--config`, so a gateway started with `--config X` backed up the wrong file. ([#1892](https://github.com/mcp-hangar/mcp-hangar/pull/1892))
- A bare `mcp-hangar` (no subcommand) now reads the same environment as `mcp-hangar serve`: `MCP_HTTP_HOST`, `MCP_HTTP_PORT`, `MCP_LOG_LEVEL` and `MCP_JSON_LOGS`. The implicit serve called the command's function with its Python defaults, so a gateway started as `MCP_MODE=http MCP_HTTP_HOST=10.1.2.3 mcp-hangar` listened on loopback and port 8000 instead of the address that was asked for. ([#1890](https://github.com/mcp-hangar/mcp-hangar/pull/1890))

### Security

- Withdrawing or restoring a tool, prompt or resource for every tenant at once (`POST /api/admin/tools/{server}/{tool}/withdraw|restore` with no `tenant_id`) now needs the administrator's grant. It was open to any global `developer`, whose `mcp_servers:lifecycle` is there to start and stop servers, and let one take a tool away from the whole fleet. A global grant naming a tenant, and a tenant-scoped grant acting on its own tenant, are unchanged. ([#1894](https://github.com/mcp-hangar/mcp-hangar/pull/1894))
- `mcp-hangar add` no longer writes a secret it prompts for into `config.yaml`. The entry reads the server's environment variable (`${NAME}`) and the command says where to set it. The configuration files the CLI creates (`add`, `init`) are now created readable by their owner only (0600); an existing file keeps its mode. ([#1893](https://github.com/mcp-hangar/mcp-hangar/pull/1893))

## [2.28.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.27.5...v2.28.0) (2026-10-16)

### Added

- A built-in `kubernetes-operator` role holds exactly what the Kubernetes operator calls: `mcp_servers:read`, `mcp_servers:write`, `mcp_servers:lifecycle`, `policy:read` and `policy:write`. Before this the only built-in role that could register a server and deliver egress policy was `admin`. The role holds no tool invocation, groups, discovery approval, config reload or admin permission, and its set is pinned by a test. Lifecycle is not scoped per server, so the role can start a server it did not register. ([#1878](https://github.com/mcp-hangar/mcp-hangar/pull/1878))
- Digest pins can be bound to the upstream they were taken from. `mcp-hangar pin --write` now writes `tool_projection.upstream` beside the pins: an identity derived from the upstream (the origin of a remote endpoint, the image of a container, or the executable and a hash of the command line of a subprocess; never the server id and never any secret). A server whose upstream differs does not match the pins, whatever its tools say, so a pin block copied to another server, or a renamed server pointed at a different upstream, is refused under `block` (reported under `warn` and `audit`), the mismatch event naming `expected_upstream` and `observed_upstream`, and `pin --check` reports it as drift of `(upstream)`. Pins written without `upstream` check the definition only, as before. ([#1881](https://github.com/mcp-hangar/mcp-hangar/pull/1881))
- `tool_projection.new_tools: withhold` (per server, default `allow`) withholds a tool that appears on the server after its pins were taken: it is not listed on any surface, a call of it is refused like a withdrawn tool, and one `ToolAdmissionRequested` event names the server, the tool and the digest of the definition waiting to be approved. Pinning the tool (`mcp-hangar pin --write`, or a pin in the config) admits it, for all tenants or for the tenant that pinned it. A server with no pins has no baseline and withholds nothing, and prompts and resources are not affected. ([#1882](https://github.com/mcp-hangar/mcp-hangar/pull/1882))
- Pins now have a history in the event log. Each time a configuration is applied, at boot and on reload, the pins it declares are compared with the server's `pin_ledger:<server>` stream and the differences are appended: `ToolPinRecorded` for a pin that is new or whose digest or upstream binding changed (naming the digest it replaced, the upstream binding, and the structure and description digests when the tool is being served as the pin is recorded) and `ToolPinRevoked` for a pin the file no longer declares. An unchanged pin appends nothing, so a restart does not repeat the history, and a second replica reads the same state from the store. `mcp-hangar why --tool NAME` prints a tool's pin history from the log alone, read-only. The approver is recorded as `config`: the configuration file carries no author. ([#1883](https://github.com/mcp-hangar/mcp-hangar/pull/1883))
- `mcp-hangar why [EVENT_ID] [--last N] [--server S] [--db PATH]` prints the latest refusals recorded in the event store: when, which server and tool, the gate and its reason, and for a digest mismatch the expected and the observed digest; an event id (or its first characters) shows one event in full. It opens the SQLite store read-only, so it works while a gateway your client started holds it open, and writes nothing. The store is the one the config names (`event_store.path`, or `persistence.sqlite`), else the one `init` creates. ([#1871](https://github.com/mcp-hangar/mcp-hangar/pull/1871))
- `mcp-hangar init --undo` puts every MCP client config back byte-for-byte as it was before `init` first changed it (a file `init` created is removed), and refuses, listing the files and how many lines differ, when a file was edited since `init` wrote it unless `--force` is given. To make that possible `init` now keeps one pre-Hangar copy of each client file in the Hangar state directory (`$XDG_STATE_HOME/mcp-hangar/init-backups`, with an `init-manifest.json`) and no longer writes a `<name>.backup.<timestamp>.json` beside the file on every run, which left backups inside the project directory. ([#1870](https://github.com/mcp-hangar/mcp-hangar/pull/1870))

### Changed

- The `domain_event` log line for a digest mismatch carries `expected_digest` and `observed_digest`, so the value to pin can be read from the log. A tool with no pin has no `expected_digest` key. ([#1848](https://github.com/mcp-hangar/mcp-hangar/pull/1848))
- `mcp-hangar serve --http` binds `127.0.0.1` by default instead of `0.0.0.0`, so the example in its own help starts without auth. The gateway already refused a non-loopback bind without auth. ([#1831](https://github.com/mcp-hangar/mcp-hangar/pull/1831))

### Removed

- The Makefile no longer carries targets that could not run: `check-boundary` (its script was removed), `workspace-setup`, `workspace-start`, `workspace-stop` and `workspace-status` (their script is not in this repository) and `proto-gen`, `proto-lint`, `proto-breaking` and `setup-proto` (there is no `api/` directory), which also made `make lint` fail on any machine without `buf`. `make lint` is now `make lint-core`, `make setup` is `make setup-core`, and `make dev` starts without `--config` unless `CONFIG=path` is given, instead of reading a `config.max.yaml` that does not exist. ([#1875](https://github.com/mcp-hangar/mcp-hangar/pull/1875))
- Docker and Kubernetes discovery no longer read the `mcp.hangar.group` label / `mcp-hangar.io/group` annotation. They were stored in the discovered server's metadata and nothing used them, so a discovered server never joined a group. A label already set is ignored; groups are declared in the config. ([#1876](https://github.com/mcp-hangar/mcp-hangar/pull/1876))

### Fixed

- A caller refused by `hangar_*` authorization, by a suspended session or by an invalid argument is told why again. With mcp 2.3.0 the SDK reports any exception a tool raises, other than its own `ToolError`, as `Error executing tool <name>` and nothing more, so a denied client saw no reason. These refusals are now raised as the SDK's `ToolError`, which carries their text (still a refusal; nothing is let through). `examples/provider_math` reports division by zero the same way. ([#1884](https://github.com/mcp-hangar/mcp-hangar/pull/1884))
- An upstream that paginates `tools/list` is now read to its last page. Only the first page was read, so a tool on a later page was not listed, not pinned by `mcp-hangar pin`, not checked for drift (the periodic re-check included) and could not be called through Hangar. Pages are followed through `nextCursor`, up to 50 pages or until a cursor repeats, with a warning (`tools_list_pagination_stopped`) if the walk is cut short; a page that errors fails the listing as a failed single call did. ([#1874](https://github.com/mcp-hangar/mcp-hangar/pull/1874))
- A configuration block of the wrong kind (a string where a mapping goes, a number for a mode, a list of numbers for group members) is refused as a `ConfigurationError` naming the server or group, `Invalid configuration for 's0': AttributeError: ...`. It reached the loader's own reads and ended boot or a reload in a bare `AttributeError`, `TypeError` or `ValueError` traceback that named nothing; the new config fuzz target found it in about one spec in six. A group member's unknown mode is now reported the same way, a `ConfigurationError` that names the group. ([#1885](https://github.com/mcp-hangar/mcp-hangar/pull/1885))
- `McpServerConfig.from_dict` now refuses a `tools` value that is neither an access-policy mapping nor a list of tool-schema mappings, the same shapes the config loader accepts, instead of silently skipping it. REST registration carries no `tools` field, so it could not store such a value. ([#1859](https://github.com/mcp-hangar/mcp-hangar/pull/1859))
- `config check` and strict mode now report an unknown key inside a server's or group's own `tool_projection` block (and its `tenant_overrides` entries); `pin_recheck_interval_s` written there is named as a gateway-wide, top-level setting. `config check` also fails on a `tool_projection.pin_recheck_interval_s` or a server `max_consecutive_failures` that the boot refuses, instead of passing a config that then would not start. ([#1860](https://github.com/mcp-hangar/mcp-hangar/pull/1860))
- The `approval_gate.wait_for_decision` span now reads `approval.decision="cancelled"` when a late approval for an abandoned call was refused, matching the gate span's `approval.result="cancelled"`. It read `denied`, so the trace contradicted itself; a real denial still reads `denied`. ([#1864](https://github.com/mcp-hangar/mcp-hangar/pull/1864))
- A call whose batch is cancelled after its approval was granted -- during the re-checks that follow the hold, or the cold start -- no longer leaves a grant that took effect in the audit trail. `ToolApprovalGranted` is still published (the human did approve), then the record moves from approved to cancelled and `ToolApprovalCancelled` is published, reason "approved, then the call was cancelled before it ran". A cancel during the hold is unchanged (#1702). ([#1869](https://github.com/mcp-hangar/mcp-hangar/pull/1869))
- A refused connection on a `tools/call`, a relay or a catalogue refresh counts as a failure of the server. The HTTP client raises `ClientError` for it and those paths caught only `OSError` and `TimeoutError`, so the server's own failure count never moved and the relay surfaced a raw `ClientError` instead of `ToolInvocationError`. ([#1858](https://github.com/mcp-hangar/mcp-hangar/pull/1858))
- `MCP_COMPLIANCE_OUTPUT` set without `MCP_COMPLIANCE_FORMAT` now refuses startup with a `ConfigurationError` naming both settings and the formats. It started the gateway with no SIEM export and logged nothing. ([#1868](https://github.com/mcp-hangar/mcp-hangar/pull/1868))
- Setting or clearing a tool access policy over REST now records the caller: `ToolAccessPolicySet` carries `set_by` and `ToolAccessPolicyCleared` carries `cleared_by` (empty on events recorded before). With auth off the config-reload route records `anonymous`, like the auth routes, instead of `api`; one helper, `server/api/actor.py`, now reads the actor for both. ([#1863](https://github.com/mcp-hangar/mcp-hangar/pull/1863))
- Each health check is recorded once in the health-check metrics. `mcp_hangar_health_checks_total` rose by 2 per check because the background worker and the metrics event handler both observed it, and the event path recorded every failure as a 0 s check, pulling the duration percentiles down. The worker no longer observes, and `HealthCheckFailed` carries the time the probe took (`duration_ms`). ([#1842](https://github.com/mcp-hangar/mcp-hangar/pull/1842))
- The JSON-lines, CEF, LEEF and syslog audit exporters now write the caller and cost fields a tool call has. JSON lines: `caller_type`, `caller_id`, `cost_cents`, `cost_model`, `cost_input_tokens`, `cost_output_tokens`. LEEF and syslog: the same names in camelCase (`callerType`, `costCents`, ...). CEF: `suid` (caller id), `flexString2` (caller type), `cn2` (cost in hundredths of a cent), `cn3` (input tokens) and `flexNumber1` (output tokens), each labelled; the pricing model has no free CEF slot and is not written. A zero cost is written; a field the call lacks is left out. `error_type` is documented as written unchanged in every format. ([#1865](https://github.com/mcp-hangar/mcp-hangar/pull/1865))
- `/api/ws/events`: the `subscribed` ack now lists in `event_types` only the patterns that are active and names the rest in a new `rejected_event_types` key (a wildcard must be a whole segment, so `ToolApproval*` matches nothing and was echoed as if subscribed). Events published between connect and the client's subscribe message are no longer lost; they are queued and filtered by the subscription when sent. ([#1862](https://github.com/mcp-hangar/mcp-hangar/pull/1862))
- `mcp_hangar_mcp_server_info` exports one series per server. A remote server showed both `mode="remote"` and `mode="subprocess"`: state events that did not carry the mode wrote the default beside the real one. A state event without a mode now leaves the series alone, and one with a mode replaces it. ([#1847](https://github.com/mcp-hangar/mcp-hangar/pull/1847))
- A remote server recovers from an upstream restart on its next health check or catalogue refresh. The health check and the tool-catalogue probes called the client directly, so they presented the dead `Mcp-Session-Id`, failed, and counted against the server until three failures degraded it and a restart reconnected it, minutes after the upstream was back. They now go through the same one-shot re-handshake a tool call already gets. ([#1852](https://github.com/mcp-hangar/mcp-hangar/pull/1852))
- `GET /api/auth/keys` without `principal_id` answers 400 `principal_id is required` instead of 200 and an empty list, which read as "this principal has no keys". ([#1846](https://github.com/mcp-hangar/mcp-hangar/pull/1846))
- An event-store directory that exists but is not writable no longer crashes startup with a bare SQLite traceback. SQLite reports it as `OperationalError`, not `OSError`, so neither `allow_memory_fallback` nor the error naming the path ran. With the fallback the gateway starts on memory with a degraded posture and a warning; without it, it exits with a message naming the path. This is the stock image under `--read-only`. ([#1849](https://github.com/mcp-hangar/mcp-hangar/pull/1849))
- `interceptors/list` names the validator and mutator `io.mcp-hangar.validator` and `io.mcp-hangar.mutator` in both of its shapes. The shape served to a client that negotiated the extension still answered `mcp-hangar-validator` and `mcp-hangar-mutator`. `interceptor/invoke` accepts either spelling and answers with the reverse-DNS id. ([#1841](https://github.com/mcp-hangar/mcp-hangar/pull/1841))
- Docker discovery builds an endpoint with a path. A discovered http container used to get `http://host:port` and answered its first call with 404 when it served MCP at `/mcp`. The path comes from a new `mcp.hangar.path` label and defaults to `/mcp`, matching Kubernetes `mcp-hangar.io/path`. ([#1840](https://github.com/mcp-hangar/mcp-hangar/pull/1840))
- Capturing a server's stderr no longer stops at the first byte that is not valid text. The subprocess, docker and container launchers read the child's pipes as UTF-8 and replace what they cannot decode, instead of using the locale's codec with a strict handler; the reader also logs `stderr_reader_stopped` if it ever ends on an error. ([#1839](https://github.com/mcp-hangar/mcp-hangar/pull/1839))
- A second `Hangar` or `SyncHangar` can be created in one process after the first was stopped. Stopping now releases the runtime and the three process-wide buses; before, the second failed with `Handler already registered for StartMcpServerCommand`. ([#1856](https://github.com/mcp-hangar/mcp-hangar/pull/1856))
- A server's `health_check_interval_s` is honoured. The value was stored and reported, but the health-check worker swept every 60 seconds and scheduled each next check from its own interval, so a server declaring 5 seconds was checked every 60. The worker now wakes as often as its most frequent server needs (never faster than once a second) and schedules each server on its own interval. A server at the default 60 follows the worker's pace as before, and with every server at 60 the sweep is unchanged. ([#1855](https://github.com/mcp-hangar/mcp-hangar/pull/1855))
- `Hangar.start_mcp_server` and `SyncHangar.start_mcp_server` start the server. They called `McpServer.start`, which does not exist, and raised `AttributeError` every time; they now send `StartMcpServerCommand` through the command bus, the path `hangar_start` takes. ([#1838](https://github.com/mcp-hangar/mcp-hangar/pull/1838))
- `http.retry_status_codes` on a remote server is now honoured. The launcher dropped it, so a configured 500 was never retried and only 502, 503 and 504 were. A value that is not a list of status codes (100-599) is refused. ([#1836](https://github.com/mcp-hangar/mcp-hangar/pull/1836))
- The Kubernetes examples reference images that can be pulled. `examples/kubernetes` named `ghcr.io/modelcontextprotocol/mcp-sqlite`, `mcp-github` and `mcp-postgres`, none of which exist; they now use `docker.io/mcp/sqlite` and `ghcr.io/github/github-mcp-server` (with its `GITHUB_PERSONAL_ACCESS_TOKEN`), and the group example drops the postgres member, for which no maintained image exists. A workflow checks every image under `examples/` resolves. ([#1854](https://github.com/mcp-hangar/mcp-hangar/pull/1854))
- `mcp-hangar completion bash|zsh|fish` prints the completion Click generates for the real command tree, instead of three hand-written scripts that had drifted: they omitted `pin`, `auth` and `config`, offered an `init` option that does not exist, and listed servers the registry no longer offers. The help text carries no more find-and-replace damage (`init --MCP servers`, `status my-MCP server`). ([#1857](https://github.com/mcp-hangar/mcp-hangar/pull/1857))
- `retry_metadata.attempts` equals the attempts really made. `RetryResult.attempt_count` added the last attempt only on success, so three failed attempts reported 2 and a first failure that was not retried reported 0. ([#1853](https://github.com/mcp-hangar/mcp-hangar/pull/1853))
- The `input_schema` of each tool in `GET /api/tools` is a JSON object. It was `str()` of a dict, a Python repr that no JSON parser reads; a tool with no schema reads `{}`. ([#1837](https://github.com/mcp-hangar/mcp-hangar/pull/1837))
- A discovery source registered over `POST /api/discovery/sources` is now built from its specification and added to the running orchestrator, so `GET /api/discovery/sources` lists it, scans use it, a disabled one is listed disabled and `DELETE` stops and removes it. It was stored in the registry only. The source takes the id the listing shows for its type. ([#1879](https://github.com/mcp-hangar/mcp-hangar/pull/1879))
- `GET /api/auth/permissions` lists the real permission set. It imported two constants that no longer exist and always answered a hard-coded list that omitted `mcp_servers`, `policy`, `approval` and `discovery`; it is now built from the permission registry the built-in roles use, one row per resource type with its actions. ([#1843](https://github.com/mcp-hangar/mcp-hangar/pull/1843))
- `GET /api/auth/principals` lists principals on every role store. It probed for a method or a private attribute only the in-memory store had, so SQLite, Postgres and the event-sourced store answered an empty list even with role assignments in place. `list_principals()` is now part of the `IRoleStore` contract and implemented by all four. ([#1844](https://github.com/mcp-hangar/mcp-hangar/pull/1844))
- The docstrings MCP clients read now name the keys the tools return: `hangar_list` and `hangar_details` document `mcp_server_id` (they documented `mcp_server`), `hangar_details` lists `tools_policy`, `hangar_load` documents `tools: [{name}]`, its `mcp_server_id` and the `already_loaded` result, and `hangar_start` no longer names an `unknown_group` error it never raises. ([#1861](https://github.com/mcp-hangar/mcp-hangar/pull/1861))
- `hangar_metrics` JSON reports what the counters hold. Per-server `invocations`, `errors` and `avg_latency_ms` and each tool's `errors` were always 0, `count` took the last histogram sample instead of the total, and `discovery.*.cycles` held a Unix timestamp, because the code matched substrings of metric names that no metric has. It now reads the named collectors: `mcp_hangar_tool_calls` (every call, errors by status), the tool-call duration histogram (mean latency), `mcp_hangar_discovery_cycles` and `mcp_hangar_errors`. ([#1850](https://github.com/mcp-hangar/mcp-hangar/pull/1850))
- `hangar_approve` and `POST /api/discovery/approve` register a discovered server that is pending, not only a quarantined one. With `discovery.auto_register: false`, `hangar_discovered` listed servers that approval then answered "not found in quarantine", so nothing could ever register them. Rejecting a pending server drops it. The not-found message now says "quarantine or pending". ([#1845](https://github.com/mcp-hangar/mcp-hangar/pull/1845))
- `max_consecutive_failures` is checked against its documented range of 1 to 100 when the config loads. 0 and 500 used to boot; they now refuse the config, as does a value that is not an integer. ([#1835](https://github.com/mcp-hangar/mcp-hangar/pull/1835))
- `mcp-hangar config check` and `HANGAR_CONFIG_STRICT=1` no longer refuse keys the loader reads: `mcp_servers.<id>.network_mode` and `user`, `discovery.lifecycle`, and the settings block of the approval channel the config selects (`approvals.<channel>`). A test now reads the loader's source and fails when it reads a key the schema does not know, or the schema accepts one nothing reads. ([#1834](https://github.com/mcp-hangar/mcp-hangar/pull/1834))
- `mcp-hangar init` and `add` no longer write packages that do not run. `fetch` and `git` now install from their official PyPI distributions with uvx (their npm names are a 404). `github`, `postgres`, `slack`, `puppeteer`, `brave-search`, `google-maps` (npm: no longer supported) and `sqlite` (never published to npm under that name) are removed from the registry, and with them the `data` bundle. A weekly check resolves every entry against npm and PyPI. ([#1833](https://github.com/mcp-hangar/mcp-hangar/pull/1833))
- A graceful reload (`POST /api/config/reload`, `hangar_reload_config` with `graceful`) waits for the calls in flight to the servers it is about to stop, for up to 30 seconds in all, before stopping them. Both reload modes used to stop at once, so `graceful` drained nothing. A forced reload (`graceful: false`) still stops at once, and a call that outlives the wait is logged as `reload_drain_timed_out` and cut off. ([#1851](https://github.com/mcp-hangar/mcp-hangar/pull/1851))
- `MCP_MODE=http mcp-hangar serve` serves HTTP instead of exiting with code 2. The variable was bound to the boolean `--http` option, which refused the documented value. `true`, `1`, `yes` and `on` still work. ([#1830](https://github.com/mcp-hangar/mcp-hangar/pull/1830))
- `mcp-hangar status`, `add` and `remove` call routes the gateway serves. They read `/health`, posted to `/reload` and to `/MCP servers/{name}/stop`, none of which exists, so `status` always showed COLD from the config and `add` and `remove` never reloaded or stopped anything. They now use `/api/mcp_servers/`, `/api/config/reload` and `/api/mcp_servers/{id}/stop`, find the gateway from `MCP_HANGAR_URL` or `MCP_HTTP_HOST` and `MCP_HTTP_PORT`, send `MCP_HANGAR_API_KEY` as `X-API-Key`, and say why when the gateway refuses a call instead of carrying on. ([#1832](https://github.com/mcp-hangar/mcp-hangar/pull/1832))
- A subprocess server now receives its `args`: they follow `command`. They were read for docker only, so the paths `mcp-hangar init` and `add` write into `args` never reached the server. A subprocess `args` that is not a list of strings now refuses the config. ([#1828](https://github.com/mcp-hangar/mcp-hangar/pull/1828))

## [2.27.5](https://github.com/mcp-hangar/mcp-hangar/compare/v2.27.4...v2.27.5) (2026-10-14)

### Changed

- **deps:** `mcp` and `mcp-types` move from 2.0.0 to 2.3.0, still pinned exactly.
  The SDK's own defaults come with it: a 4 MiB request-body limit, a 30-minute idle
  expiry and a 10,000-session cap on stateful sessions. Hangar sets none of them
  itself. The pin comment now states what the exactness protects against and how
  to move it ([#1819](https://github.com/mcp-hangar/mcp-hangar/pull/1819))

### Fixed

- The release workflow's registry check now asks the MCP Registry for the exact version instead of searching one page of a list capped at 30 entries, so it no longer fails once the registry holds more than 30 versions (#1824). ([#1825](https://github.com/mcp-hangar/mcp-hangar/pull/1825))
- `mcp-hangar init` now writes an entry a client can start from any directory: the command is an absolute path to the installed launcher, and the generated config names an absolute `event_store.path` (under `$XDG_STATE_HOME` or `~/.local/state/mcp-hangar`). The saga state and approvals databases follow it, so starting Hangar no longer creates `data/` in whatever directory the client spawned it from (#1772). ([#1821](https://github.com/mcp-hangar/mcp-hangar/pull/1821))

## [2.27.4](https://github.com/mcp-hangar/mcp-hangar/compare/v2.27.3...v2.27.4) (2026-10-14)

### Fixed

- **security:** every state change of an approval request is now a conditional
  update from `pending` with a row-count check, in both the SQLite and the
  PostgreSQL repository. A resolve on one replica, an expiry on another and a
  cancel from a batch deadline used to overwrite each other, so the record and the
  event could disagree with what the held call did. Now one of them wins and the
  rest are told so: a lost resolve answers `409` with the winning `state`, and a
  decision that lands as the hold's deadline passes is honoured instead of being
  overwritten as `expired`. Held calls publish exactly one terminal event ([#1817](https://github.com/mcp-hangar/mcp-hangar/pull/1817))
- **security:** `Mcp-Param-*` headers of a call to a front-door tool are compared
  with its body under mcp 2.3.0, as they are under 2.0.0. 2.3.0 asks
  `Server.get_tool_input_schema` for the schema instead of running `tools/list`,
  and that hook only knows the SDK's own tools, so the check was skipped for every
  projected upstream tool and a call an L7 header rule denies reached its upstream.
  Hangar now answers the hook from its projection, and runs the pre-dispatch
  listing itself where the SDK no longer does. Nothing changes on 2.0.0, the pinned
  version; this lets the pin move ([#1816](https://github.com/mcp-hangar/mcp-hangar/pull/1816))

### Security

- **security:** a key an access policy does not read now refuses the boot and the
  reload, naming its path, and `mcp-hangar config check` reports it. `tools: {allow:
  [read], deny: [add]}` -- the shape the README showed -- parsed as a block with no
  lists, which is no policy: the gateway booted, listed `add` and ran it. The
  refusal covers every place a policy is written (a server's `tools`, a group's, a
  group member's, `access.<kind>` and each `tool_access.member.<tenant>` entry),
  suggests `allow_list` / `deny_list` / `approval_list` for the spellings people
  reach for, and a refused reload keeps the previous policy. The README example is
  corrected ([#1820](https://github.com/mcp-hangar/mcp-hangar/pull/1820))

## [2.27.3](https://github.com/mcp-hangar/mcp-hangar/compare/v2.27.2...v2.27.3) (2026-10-13)

### Fixed

- **core:** CEF and LEEF records name the running release as the device version
  instead of the `0.15.0` they carried since that release, and a CEF state-change
  record carries its transition (`msg=cold -> initializing`). Two transitions of
  one server used to be byte-identical CEF lines ([#1810](https://github.com/mcp-hangar/mcp-hangar/pull/1810))

## [2.27.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.27.1...v2.27.2) (2026-10-13)

### Fixed

- **core:** a server added through `POST /api/mcp_servers` now gets a log buffer,
  so `GET /api/mcp_servers/{id}/logs` returns its output. Servers added by a
  reload or by hot-loading already got one; this was the third way a server joins.
  Deleting it releases the buffer ([#1760](https://github.com/mcp-hangar/mcp-hangar/pull/1760))

## [2.27.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.27.0...v2.27.1) (2026-10-13)

### Fixed

- **core:** discovery no longer quarantines a server only because it has no
  health endpoint. When the health path (`mcp-hangar.io/health-path`, default
  `/health`) answers 404, the security check sends an MCP `initialize` to the
  server's MCP path (`mcp-hangar.io/path`, default `/mcp`) and passes it on a
  JSON-RPC result, JSON or SSE. A 5xx or a timeout on the health path still fails
  the check, and a failed fallback names both probes. Servers that serve only MCP,
  including the Kubernetes operator's container-mode servers, no longer need
  `discovery.security.require_health_check: false`. ([#1757](https://github.com/mcp-hangar/mcp-hangar/pull/1757))

## [2.27.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.26.0...v2.27.0) (2026-10-13)

### Added

- **core:** `ssrf.trusted_networks` in `config.yaml` lists the private networks
  that a remote endpoint registered through `POST /api/mcp_servers` may resolve
  into, such as a Kubernetes cluster's Service range for the operator. The
  registration check and the per-request connect-time check both read the list.
  A reload that narrows the list refuses the next connection. Loopback,
  link-local and the unspecified ranges can never be trusted. The list applies to
  every caller with `mcp_servers:write`. ([#1753](https://github.com/mcp-hangar/mcp-hangar/pull/1753))

## [2.26.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.25.0...v2.26.0) (2026-10-12)

### Changed

- **core:** `DELETE /api/mcp_servers/{id}` refuses a server the gateway configuration declares with `409` and `{"error": "declared_in_config"}`, and leaves it running. The delete used to stop and remove it until the next reload or restart brought it back. Servers added over the API or by discovery are deleted as before. A discovery source whose name collides with a declared server can no longer remove it either. ([#1748](https://github.com/mcp-hangar/mcp-hangar/pull/1748))

## [2.25.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.24.0...v2.25.0) (2026-10-06)

### Removed

- **core:** the Langfuse adapter is removed, with its configuration. Nothing called it after 2.22.0, so `observability.langfuse`, `MCP_LANGFUSE_*` and `HANGAR_LANGFUSE_*` sent nothing to Langfuse, and `Runtime.observability` was built and never read. Langfuse takes Hangar's spans over OTLP instead: point `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` at its OTLP endpoint (`examples/langfuse/README.md`). A removed scrub setting (`MCP_LANGFUSE_SCRUB_*`, `HANGAR_LANGFUSE_SCRUB_*`, `observability.langfuse.scrub_*`) now refuses the boot, whatever its value, so a deployment that asked for scrubbing finds out the setting no longer applies; the other removed settings are named in a `langfuse_settings_removed` warning, and `config check` names the `observability.langfuse` block. The `langfuse` extra is gone. This also closes the typo that turned scrubbing off (#1655) and the second configuration path (#1666) (#1683). ([#1734](https://github.com/mcp-hangar/mcp-hangar/pull/1734))

### Fixed

- **core:** a refused connection now fails a remote server's health check. The HTTP
  client reports one as `ClientError`, which `McpServer.health_check` did not catch:
  it escaped to the health worker as `background_task_failed`, no failure was
  recorded, and a stopped remote server stayed `ready`, in rotation, for as long as
  the upstream was down. Every `ClientError` from the probe now counts as a failed
  check, as a timeout already did: the server degrades after
  `max_consecutive_failures`, and its group counts each failed check against its
  own `health.unhealthy_threshold` and `circuit_breaker.failure_threshold`. ([#1724](https://github.com/mcp-hangar/mcp-hangar/pull/1724))
- **deps:** `/api/ws/events` works on a pip or uv install. uvicorn upgrades a
  WebSocket connection only through a library it can import, and none was
  declared -- only the container image installed `websockets` -- so outside the
  image uvicorn logged "No supported WebSocket library detected" and the event
  stream answered 404. `websockets>=16.0` is now a base dependency, and the
  Dockerfile no longer installs it separately. ([#1727](https://github.com/mcp-hangar/mcp-hangar/pull/1727))
- **core:** every CLI command now reads the same configuration file, by one rule: a path on the command line (the command's own flag, then the global `--config`), then `$MCP_CONFIG`, then `./config.yaml` if the working directory has one, then `~/.config/mcp-hangar/config.yaml`, the file `init` writes. `pin --check` and `serve` straight after `init` used to miss the file `init` had written; `pin` and `config check` ignored the global `--config` (#1682); and a gateway started on the implicit `./config.yaml` handed bootstrap no path, so every reload -- the watcher, SIGHUP, the reload tool and `POST /api/config/reload` -- failed with "No configuration path specified". The resolved path is now always passed to bootstrap (#1657). ([#1722](https://github.com/mcp-hangar/mcp-hangar/pull/1722))

### Security

- **security:** a tool access policy block that is not a mapping now refuses the configuration instead of being skipped. `tools: add` on a server, a group or a group member, a `tool_access.member.<tenant>` entry of `add`, or `access: {prompt: add}` booted that scope with no policy at all; so did each of those keys written with no value. Every policy block that is present -- `tools`, `access`, `access.<kind>`, `tool_access`, `tool_access.member` and each tenant entry -- must now be a mapping (or, for `tools` on a server or an inline group member, a list of tool schema mappings), and the boot fails (or the reload is refused, keeping the previous policy) with an error naming the scope (#1728). ([#1740](https://github.com/mcp-hangar/mcp-hangar/pull/1740))
- **security:** a tool access list given as a string or a mapping now refuses the configuration instead of being misread. `deny_list: add` (no brackets) was split into the patterns `a`, `d`, `d`, so the gateway booted with `add` allowed; a mapping was used by its keys. `allow_list`, `deny_list` and `approval_list` at every policy site now refuse anything but a list, and the boot fails (or the reload is refused, keeping the previous policy) with an error naming the scope and the field. A `hangar_load` whose policy fails to parse (an empty pattern such as `deny_tools=[""]`, or a value that is not a list) is now refused before anything is installed; the policy used to be parsed only after the server was started and stored, so the server stayed loaded with no policy (#1718). ([#1726](https://github.com/mcp-hangar/mcp-hangar/pull/1726))
- **security:** an approval that arrives after its held call was cancelled is now refused and recorded `cancelled`, not granted. When a `hangar_call` batch deadline passed while a call was held for approval, a later approve was accepted with `200`, the record said `approved` and `ToolApprovalGranted` carried the approver as `decided_by`, although the call never ran. The resolve now answers `409` with `state: "cancelled"`, the record moves to the new terminal state `cancelled`, and the gate publishes the new `ToolApprovalCancelled` event (with the approver as `attempted_by`) instead of a grant. The caller still reads `CancellationError`, and a denial or a timeout after the deadline still names the call as before (#1702). ([#1729](https://github.com/mcp-hangar/mcp-hangar/pull/1729))
- **security:** a SIEM export the gateway cannot perform now refuses startup instead of being dropped. An unknown `MCP_COMPLIANCE_FORMAT` (for example `cefx`) used to log `unknown_compliance_format` at warning and serve calls with no export, and an `MCP_COMPLIANCE_OUTPUT` whose directory did not exist logged one error per record and dropped every one. Both now fail the boot with a `ConfigurationError` naming the value. A write that fails at runtime is counted in `mcp_hangar_compliance_export_failures_total{format,reason}`, reported as a `compliance_export` field in `/health/ready` and `hangar_health` (which turns `degraded`), and logged once per burst as `compliance_export_write_failed` and `compliance_export_write_recovered`; calls are still served (#1701). ([#1721](https://github.com/mcp-hangar/mcp-hangar/pull/1721))
- **security:** a digest pin is now re-checked against the upstream on an interval, not only against the catalogue from the last start. An upstream that changed a pinned tool without sending `tools/list_changed` was served under the old pin until the gateway restarted. Every READY server a pin covers (on the server or on a group it belongs to, for all tenants or for one) is now re-listed every `tool_projection.pin_recheck_interval_s` seconds (default 60, 0 turns it off, otherwise 5 to 3600); a drifted tool is refused with `digest_mismatch` from the next call, and one `DigestMismatchEvent` is published when the drift is first seen. A server that is not READY is not listed and not started (#1693). ([#1732](https://github.com/mcp-hangar/mcp-hangar/pull/1732))
- **security:** a configuration file that does not exist now stops the gateway instead of booting a built-in demo configuration. `mcp-hangar --config /typo.yaml serve`, an `MCP_CONFIG` naming a missing file, a `config_path` passed to `bootstrap()` or `Hangar.from_config()`, and a start with no file anywhere used to log `config_not_found_using_default` at INFO and serve a `math_subprocess` backend with every `hangar_*` tool and none of the operator's pins, policies or auth. Every entry point now exits 1, or raises `MissingConfigFileError`, with a message naming the path and where it came from; with no file anywhere it says to run `mcp-hangar init`. A path that is a directory or unreadable is refused the same way (#1650). ([#1739](https://github.com/mcp-hangar/mcp-hangar/pull/1739))
- **security:** an auth mutation is recorded against the authenticated caller, not
  whoever the request body names. `POST /api/auth/keys`, `DELETE /api/auth/keys/{key_id}`,
  `POST /api/auth/roles/assign`, `DELETE /api/auth/roles/revoke`, `POST /api/auth/roles`,
  `PATCH /api/auth/roles/{role_name}` and `DELETE /api/auth/roles/{role_name}` took
  `created_by` / `revoked_by` / `assigned_by` / `updated_by` from the body, defaulting
  to `"system"`, so an admin key could grant a role or mint a key and have the event,
  the log line and the response attribute it to someone else. The actor is now the
  caller's principal id (`anonymous` with auth disabled), a body that still carries
  one of those fields is refused with 422, and `POST /api/auth/keys` echoes
  `created_by` in its response. ([#1715](https://github.com/mcp-hangar/mcp-hangar/pull/1715))
- **security:** an access policy with one invalid field now refuses the configuration instead of being dropped. A `tools:` policy (on a server, a group, a group member or a `tool_access.member` tenant) or an `access:` block with, for example, `approval_timeout_seconds: 0`, an empty pattern or a whitespace-only `approval_channel` used to log a warning and boot with no policy for that scope, so denied tools ran and approval-listed tools ran without a hold. The boot, and a reload, are now refused with an error naming the scope and the field; a refused reload leaves the previous policy in force (#1648). ([#1714](https://github.com/mcp-hangar/mcp-hangar/pull/1714))

## [2.24.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.23.0...v2.24.0) (2026-10-04)

### Added

- **core:** A tool call Hangar refuses now leaves an audit record. A refusal returns before the upstream is invoked, so neither `ToolInvocationCompleted` nor `ToolInvocationFailed` existed for it, and audit showed successes and upstream failures but never a governance decision. Each refusal now publishes one new domain event, `ToolCallRefused`: a batch gate that says `deny` (all thirteen `_GATES` stages, and the tenant budget when its slot is taken after the gates), a `tool:invoke` authorization denial before the gates (`gate=authorization`), and an L7 `deny` or `require_approval` raised at dispatch. The OTLP audit exporter writes it as `tool_invocation` with `mcp.tool.status=denied`, the caller and tenant fields, and the bounded ADR-029 fields (`hangar.gate.name` and `hangar.gate.reason`, or `hangar.l7.verdict`, `hangar.l7.mode`, `hangar.l7.rule_kind` and `hangar.l7.policy_id`), never the refusal's text. The CEF, LEEF, JSON-lines and syslog exporters write it as `ToolInvocationDenied` (signature, event id and MSGID `103`; CEF severity 5, syslog warning) instead of the `ToolInvocationRequested` an unknown status used to read as. A gate that broke, an authorizer that raised something other than a denial, and an L7 evaluator failure are not refusals and publish nothing. The event is persisted in the server's stream like the other invocation events; the audit subscriptions are effects, so one refusal is one record however many replicas run (#1582). ([#1619](https://github.com/mcp-hangar/mcp-hangar/pull/1619))
- **observability:** A cold start now shows how long the launch itself took: each launcher opens an `mcp_server.launch` span around spawning the process, running the container or opening the HTTP transport. It carries `mcp.server.id` and the server's own `mcp.server.mode`, the same value the cold start metric reports, so a docker server reads `docker` although `ContainerLauncher` runs it. A failed launch ends ERROR like every other Hangar span, and an expected refusal does not. ([#1571](https://github.com/mcp-hangar/mcp-hangar/pull/1571))
- **core:** a running gateway now shows each tool's computed digest. Every tool in
  `hangar_tools`, `GET /api/tools` and `GET /api/mcp_servers/{id}/tools` carries
  `digest`, the SHA-256 schema fingerprint `mcp-hangar pin` computes, and
  `pinned_digest` when a pin covers it, so a pin mismatch can be read without the
  CLI. `pinned_digest` is omitted when there is no pin. On `hangar_tools` it is
  the pin for the caller's tenant, or the all-tenants one; on the REST routes,
  which admit only a fleet-wide grant, it is the all-tenants pin. The digest is
  shown only where the tool itself is: a tool a caller cannot list has no digest
  or pin in its answer. On by default, with no setting: a digest fingerprints a
  schema the caller can already read. ([#1646](https://github.com/mcp-hangar/mcp-hangar/pull/1646))
- **core:** a `front_door` gateway served over HTTP now advertises
  `tools.listChanged: true` on the handshake era (2025-11-25 and earlier). It
  sends `notifications/tools/list_changed` on a sessionless `GET /mcp` stream,
  which the TypeScript SDK client opens after `notifications/initialized`. The
  stream sends one notification as it opens. After that, it sends one only when
  that caller's tenant projection changes. It passes the same authentication,
  DNS-rebinding guard and session-suspension check as a POST. A suspension also
  ends a stream that is already open. Each principal may hold 32 streams and each
  tenant 256 (429 past either). The stream pings every 15 s. It ends when its
  principal's API key or a role is revoked, when a JWT's `exp` passes, and after
  an hour at the latest, so the client's reconnect authenticates again. New
  metrics: `mcp_hangar_tool_list_changed_streams`,
  `mcp_hangar_tool_list_changed_notifications_total{transport}`,
  `mcp_hangar_tool_list_changed_streams_refused_total{reason}` and
  `mcp_hangar_tool_list_changed_streams_ended_total{reason}`. POSTs stay stateless (#877).
  Python SDK 2.0.0 clients open the stream only when they hold a session id, so
  they still rely on the bounded first-listing wait (#1231). Where no push is
  served (`egress`), `GET /mcp` on the handshake era now answers 405 instead of
  holding an empty stream open. ([#1573](https://github.com/mcp-hangar/mcp-hangar/pull/1573))
- **core:** A tool call's audit record names what authorized it. `mcp.caller.roles` was defined and never written: the `tool:invoke` check discarded its decision. It now carries the role that decision matched, or `opa_policy` for a call an OPA policy admitted without a role, on success, error and denied records alike, including a gate's refusal after authorization. It is read from the decision itself, never from a second role lookup, and is absent when auth is off or `tool:invoke` refused the call. The four compliance formats write it too: `caller_roles` in JSON lines, `role` in LEEF, `roles` in syslog and `spriv` in CEF. No span carries it (#1347). ([#1621](https://github.com/mcp-hangar/mcp-hangar/pull/1621))
- **core:** A trace now shows what happened to a call's payload on the way through. Request and response mutation each add a `hangar.shaping.mutation` event to `batch.call.<tool>`, with the direction, whether a mutator changed the payload and how long it took. Batch truncation runs in its own `batch.truncate` span under `batch.execute`, which counts the results it cut and says whether it stored a continuation. Only timing, sizes, counts and flags are recorded, never a payload or a continuation id; the default empty mutator pipeline records nothing, and a batch whose calls all take their result whole opens no `batch.truncate` span. `hangar.shaping.*` is new, stable surface. ([#1606](https://github.com/mcp-hangar/mcp-hangar/pull/1606))
- **core:** background recovery is now traced as bounded operations. Each server
  the health worker actually checks gets one `mcp_server.health_check` span with
  `hangar.health.outcome` (`healthy`, `unhealthy`, `error`) and
  `mcp.health.consecutive_failures`; a recovery command the saga sends on that
  check's events is its child. A command a saga schedules on a timer fires as
  `saga.scheduled_command` in a new trace with one link to the span that
  scheduled it, and no link when that cause is unknown. Each `start_saga` run is
  one `saga.run` span with `hangar.saga.type`, `hangar.saga.outcome` and one
  `hangar.saga.step` event per step (`completed`, `no_action`, `failed`,
  `compensated`, `compensation_failed`). A discovery follower that skips cycles
  because another instance holds the lease records a `discovery.lease_transition`
  span when it becomes a follower and when it takes the lease back, never once
  per skipped cycle and never as a `discovery.cycle`. Skipped servers and idle
  ticks emit nothing, and saga, timer and lease behaviour is unchanged (#1296). ([#1575](https://github.com/mcp-hangar/mcp-hangar/pull/1575))
- **core:** `batch.call.<tool>` now records the L7 egress policy verdict the aggregate applied:
  `hangar.l7.verdict` (`allow`, `audit_observed`, `deny`, `require_approval`, `approval_honored`),
  `hangar.l7.mode`, `hangar.l7.rule_kind` and `hangar.l7.policy_id`. Reasons, argument values and
  header values are never exported. An Audit-mode observation does not mark the call refused. A call
  refused because its arguments could not be inspected now ends `batch.call.<tool>` ERROR with
  `hangar.call.outcome=error`. The `batch_call_refused` line for an L7 refusal carries `l7_verdict`,
  `l7_mode`, `l7_rule_kind` and `l7_inspection_failed` in place of the policy's reasons as free text. ([#1596](https://github.com/mcp-hangar/mcp-hangar/pull/1596))
- `tasks/get`, `tasks/cancel` and `tasks/update` each get one bounded span (`task_relay.get`, `task_relay.cancel`, `task_relay.update`) linked to the tool call that created the task, with its outcome in `hangar.task.outcome`. A task with no known origin gets no link. Task ids are not recorded on spans. ([#1610](https://github.com/mcp-hangar/mcp-hangar/pull/1610))
- **core:** event delivery and persistence now say which handler and which append.
  Each handler's run is a `hangar.event.handled` event on its
  `event.publish.<Type>` span, naming the handler (`hangar.event.handler.name`,
  its bounded `__qualname__`), its kind (`hangar.event.handler.kind`) and its
  outcome (`hangar.event.handler.outcome`, with `error.type` on a failure), so one
  failing handler among successful peers is identifiable. The publish span also
  carries `hangar.event.id`, `hangar.event.producer` and
  `hangar.event.delivery_mode` (`live`, `tailed`, `recovered`), and
  `event_store.append` carries `hangar.event_store.append.outcome` (`appended`,
  `conflict`, `failed`). When an append fails, its span now ends before the
  unpersisted delivery instead of containing it, so the append's duration is the
  store's alone and the delivery is its sibling, as on success. Still one span
  per event, not one per handler; no payload is recorded, and existing attributes
  are unchanged. ([#1576](https://github.com/mcp-hangar/mcp-hangar/pull/1576))

### Changed

- **core:** An upstream response is bounded where it is read, not after it is held. The stdio reader stops holding a line once it passes the limit and drops the rest up to its newline, and the HTTP transport stops reading a body once it passes the limit, counting a gzip or deflate body by its inflated size; the standing GET stream drops a single event over it. The call fails with `ResponseTooLarge`, the same on `hangar_call`, on a flat call and on the facade, and the next call on the same server is served. The limit defaults to 32 MiB and is set with `execution.max_response_bytes` or `MCP_MAX_RESPONSE_BYTES` (the environment wins), or per server with `max_response_bytes`. It replaces the 10 MB per-call cap the executor applied after reading a result whole, which dropped the result with `truncated_reason: response_size_exceeded`; that cap, its `reason="per_call"` truncation count and the unreleased `hangar.shaping.drop` trace event are removed (#1613). ([#1614](https://github.com/mcp-hangar/mcp-hangar/pull/1614))
- **core:** A group call's audit record is now keyed on the group it was addressed to. The `tool_invocation` record took `mcp.server.id` from the invoked server, which for a group call is the selected member, so an auditor asking what was called on a group had to know its membership at the time of each call. `InvokeToolCommand` now carries a `logical_target`, which the executor sets to what the caller named. The aggregate stores it on `ToolInvocationCompleted` and `ToolInvocationFailed`, and the record writes it as `mcp.server.id`, with the member as `hangar.route.backend`, the names spans use since #1286. A standalone call carries its server in both. A refused call's record (#1582) also carries `hangar.route.backend` once a backend was chosen. The CEF, LEEF, syslog and JSON-lines exporters carry the same pair: the member goes in CEF `flexString1` (`flexString1Label=RouteBackend`), LEEF and syslog `routeBackend`, and JSON lines `route_backend`. Events persisted before the change replay unchanged: the new field defaults to empty, and the record then falls back to the invoked server (#1594). ([#1620](https://github.com/mcp-hangar/mcp-hangar/pull/1620))
- **core:** Spans no longer carry the caller's own identifiers by default. `batch.call.<tool>` used to set `mcp.caller.id`, `mcp.user.id`, `mcp.agent.id` and `mcp.session.id` for every authenticated call, although the telemetry data contract (#1276, ADR-029) makes them opt-in. They are now set only with `observability.tracing.caller_ids: true` or `MCP_TRACING_CALLER_IDS=true` (the environment wins over the file). `mcp.caller.type`, `mcp.caller.tenant_id` and `mcp.correlation_id` are unchanged, and OTLP audit records carry caller identity as before (#1580). ([#1584](https://github.com/mcp-hangar/mcp-hangar/pull/1584))
- **core:** The `hangar_call` description now states what a batch `timeout` does to a call held for approval: the hold is not cut short, the call reads its approval outcome (`approval_timeout` or `approval_denied`; an approval that arrives after the deadline reads `CancellationError` and is not dispatched), and the batch returns when the hold ends. A call the budget runs out on before it is held still reads `TimeoutError`. Behaviour is unchanged; each branch is now pinned by a test (#1541). ([#1640](https://github.com/mcp-hangar/mcp-hangar/pull/1640))
- **core:** A call to a server group now says which member served it and why. `batch.call.<tool>` carries `hangar.route.backend` (the member) and `hangar.route.reason` (`standalone`, `load_balanced`, `pinned`, `canary`, `canary_fallback` or `no_available_member`), and `mcp_server.cold_start` and `command.send.InvokeToolCommand` carry `hangar.route.backend`. On those two spans `mcp.server.id` is now the target the caller named -- the group -- instead of the selected member, so it means the same thing on every span of a call. Calls to a server that is not in a group are unchanged (#1286). ([#1595](https://github.com/mcp-hangar/mcp-hangar/pull/1595))

### Fixed

- **core:** A call the tenant budget refuses after every gate has passed, when its slot is taken and the tenant's slots are all busy, now writes one `batch_call_refused` line with `gate=tenant_budget` and its bounded reason. It had a span decision and an audit record but no log line, so a query over `batch_call_refused` missed it. Both refusal paths now log and audit through one helper fed by the same gate decision (#1629). ([#1632](https://github.com/mcp-hangar/mcp-hangar/pull/1632))
- **core:** No code path can put a caller's roles on a span. `set_governance_attributes` in `mcp_hangar.observability.conventions` took a `caller_roles` argument and wrote it as `mcp.caller.roles`, and wrote the caller's user, agent and session ids without the `observability.tracing.caller_ids` opt-in. Nothing in Hangar called it since `TracedMcpServerService` was removed, so it is removed too. The authorizing role stays on the audit record only (#1347), and a test pins that only the OTLP audit exporter reads the attribute (#1628). ([#1630](https://github.com/mcp-hangar/mcp-hangar/pull/1630))
- **core:** Task follow-ups reach the upstream under the wire name `taskId`. Hangar relayed `tasks/get`, `tasks/cancel`, the `tasks/result` fetch and its own cancel of a task no caller was handed as `{"task_id": ...}`, so an upstream that reads only the SEP-2663 name found no task: polls came back as upstream errors and cancels went unconfirmed. Every relayed `tasks/*` request now carries `taskId`, built from the wire params models rather than written by hand, and `examples/task_upstream` accepts only that name (#1617). ([#1618](https://github.com/mcp-hangar/mcp-hangar/pull/1618))
- **core:** A front-door flat `tools/call` now returns its upstream's result whole. With batch truncation on, it was cut like a `hangar_call` batch member, and the caller got an "upstream answered with a result this gateway cannot return" tool error instead of its result, with no continuation tool on that surface to fetch the rest. Over the 10 MB per-call size cap, the caller got an empty success with no word of what it lost. The flat call now takes its result whole, as the Python facade's `invoke` already did: batch truncation leaves it out of the budget, stores no continuation for it, and the per-call size cap does not drop it. `hangar_call` results are cut exactly as before. ([#1611](https://github.com/mcp-hangar/mcp-hangar/pull/1611))
- **core:** the `task_relay_mint_failed` warning no longer carries the text of a malformed upstream task handle. It now logs the exception's bounded type as `error_type` with its existing identifiers, and the full text, which echoes the handle, moves to an adjacent `task_relay_mint_failed_detail` DEBUG line, as the data-handling contract requires for log lines at INFO and above (#1276). The message returned to the caller is unchanged. ([#1612](https://github.com/mcp-hangar/mcp-hangar/pull/1612))
- **security:** `headers.param_validation.required` no longer refuses a handshake-era call. A request on a protocol version that predates mandatory `Mcp-Param-*` validation, on the front door or on `hangar_call`, is served, and its `Mcp-Param-*` headers are ignored: they never reach an L7 selector, so they decide no verdict. ADR-025 treats a legacy revision as an era rather than a failure. The L7 evaluator and `required` now read the protocol version through one shared check, so they cannot disagree about which requests are legacy. On a modern revision every unvalidated case is still refused: `hangar_call` with an `Mcp-Param-*` header, an undeclared header, a skipped validation after a failed listing, and a malformed sentinel (#1605). ([#1608](https://github.com/mcp-hangar/mcp-hangar/pull/1608))
- **core:** An L7 egress header selector now matches an `Mcp-Param-*` header sent in the `=?base64?...?=` sentinel form. The SDK decodes that form before comparing it with the call's body, but the selector globbed the raw wire text, so a validated `eu-west-1` sent as a sentinel, or any non-ASCII value a client must send that way, did not match an `eu-*` rule and the tool rules decided instead. A checked header is now bound for the policy as the SDK's own `decode_header_value` decodes it; a sentinel that does not decode is dropped as unchecked, so the verdict carries the "header rules not consulted" reason. The decoded value reaches no span, log, audit record or event (#1600). ([#1602](https://github.com/mcp-hangar/mcp-hangar/pull/1602))
- **core:** the approval gate's `approval_gate_error` and `approval_revalidation_failed` warnings no longer carry an internal exception's text. Each now logs the exception's bounded type as `error_type` with its existing identifiers, and the full text moves to an adjacent DEBUG line, as the data-handling contract requires for log lines at INFO and above (#1276). The message returned to the caller is unchanged. ([#1593](https://github.com/mcp-hangar/mcp-hangar/pull/1593))
- **core:** a batch call that reaches its gates after the batch's global budget ran out is now refused as `batch_timeout` by the `global_timeout` gate every time. Before, when the collecting thread's timeout set the batch's cancel event first, the call read `cancelled` (`CancellationError`, `hangar.gate.name=cancelled_before_execution`), depending on thread timing. An explicit cancellation still reads `cancelled`. ([#1591](https://github.com/mcp-hangar/mcp-hangar/pull/1591))
- **core:** a caller that waits for a cold server's start on the aggregate's
  readiness event, rather than in single flight, now links its
  `mcp_server.startup_wait` span to the start it waits on, as single flight's
  waiters already did. That is most followers of a concurrent burst, and until
  now their waits carried no link. The link targets the leader's
  `mcp_server.cold_start` when the leader came through the batch executor, else
  the span the start runs in; a wait on a start with no known trace context has
  no link, and a later start never links to an earlier one. No attribute changes. ([#1592](https://github.com/mcp-hangar/mcp-hangar/pull/1592))
- **core:** A refused call is logged with its bounded reason only. The `batch_call_refused` warning a gate refusal writes carried `error`, the refusal message the caller is told, which several gates fill with text they do not bound: the approver's own reason, a validator's reason, the server name the caller typed. The data-handling contract (#1276) allows a log line identifiers and bounded codes, so that field is gone; `gate`, `reason`, `error_type`, the identifiers and `elapsed_ms` are unchanged, and the caller still receives the message in the tool result. A gate that broke rather than refused still logs `batch_call_failed` at debug with its error (#1581). ([#1589](https://github.com/mcp-hangar/mcp-hangar/pull/1589))

### Security

- **security:** `pyjwt[crypto]>=2.15.0` is now the declared floor, so an existing environment upgraded from PyPI no longer keeps a release carrying PYSEC-2026-4140 through PYSEC-2026-4152 (#1641). ([#1643](https://github.com/mcp-hangar/mcp-hangar/pull/1643))
- **security:** `anyio>=4.14.2` is now a declared floor, so an existing environment upgraded from PyPI no longer keeps a release carrying GHSA-82r6-8w77-94w6 or GHSA-5p39-cfhj-2xmp (#1635). ([#1636](https://github.com/mcp-hangar/mcp-hangar/pull/1636))
- **security:** over stdio with auth on, the `hangar_*` management tools are now
  authorized for the principal `auth.stdio.principal` declares, on its declared
  roles (ADR-026). `authorize_tool` read the caller only from the HTTP request,
  which a pipe never carries, so every management tool a declared principal was
  listed was refused as `Authentication required`. It now resolves the caller
  the way `hangar_call` does, and decides the declared principal with the same
  declared-role authorizer: a declared `admin` is served what it is listed and a
  declared `viewer` is refused, for example,
  `Not authorized to call 'hangar_warm': mcp_servers:lifecycle permission required`.
  What the front door lists and what may be called agree for every built-in role.
  The front door's listing likewise answers from the declared principal only for
  a caller with no request, so an HTTP request never takes it. HTTP and auth off
  are unchanged (#1627). ([#1631](https://github.com/mcp-hangar/mcp-hangar/pull/1631))
- **security:** the front door's flat `tools/call` now checks the caller's
  `tool:invoke` permission, with the same check `hangar_call` runs
  (`_authorize_calls`). It never ran it, so with auth on a principal without
  `tool:invoke`, such as one holding only `viewer`, could invoke any projected
  upstream tool through the front door that `hangar_call` refused it. A refused
  flat call is a tool error (`isError`) reading
  `Not authorized to invoke tool '<tool>': tool:invoke permission required`, the
  tool is not executed, and one `ToolCallRefused` is audited with
  `gate=authorization`. An allowed call's audit record carries the role that
  admitted it in `mcp.caller.roles`. Over stdio with auth on, both
  `hangar_call` and the flat call now decide `tool:invoke` for the principal
  `auth.stdio.principal` declares, on its declared roles: a declared principal
  holding `tool:invoke` is served, where `hangar_call` refused every stdio caller
  as unauthenticated. An HTTP request never takes the declared principal. Auth
  off is unchanged (#1622). ([#1623](https://github.com/mcp-hangar/mcp-hangar/pull/1623))
- **security:** Every L7 `Mcp-Param-*` header check now fails closed on an unknown validation state. A header mapping that does not state validation ran no longer consults header rules; before, a mapping without the status key was read as validated. A request carrying a checked header beside one dropped as unchecked is now recorded as such, so the verdict's reasons carry "header rules not consulted" while the checked header still decides. `headers.param_validation.required` now refuses any modern-revision request carrying an `Mcp-Param-*` header that did not reach the selector, `hangar_call` included; before, it refused only on the front door's failed pre-dispatch listing (#1599). ([#1601](https://github.com/mcp-hangar/mcp-hangar/pull/1601))
- **security:** An L7 egress header selector no longer matches an `Mcp-Param-*` header nothing checked against the call's body. The SDK checks only the headers the called tool declares with `x-mcp-header`, and `hangar_call` declares none, yet every `Mcp-Param-*` header on a modern request was handed to the policy as validated. A caller could add one with any value, match a header `allow` rule, and get past a tool-name default-deny, since a header verdict outranks the tool rules. A header is now bound for the policy only when the request records it as checked, which only the front door does, per declared header and after re-running the SDK's check; a request whose state is unknown binds none. On `hangar_call` the tool rules decide and the verdict carries the "header rules not consulted" reason (#1597). ([#1598](https://github.com/mcp-hangar/mcp-hangar/pull/1598))

## [2.23.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.22.1...v2.23.0) (2026-09-24)

### Added

- **core:** `/metrics` now says which L7 egress policies a gateway replica holds,
  and when each last arrived. `mcp_hangar_l7_policy_held{mcp_server, mode}` is 1
  for every server holding a policy (`mode` is `Enforce` or `Audit`) and absent
  for one holding none; it is read from the servers at scrape time, so a policy
  installed by the operator push, the peer event tail, startup recovery or a
  reload shows up the same way. `mcp_hangar_l7_policy_last_set_timestamp_seconds{mcp_server}`
  is the Unix time this replica last accepted a set or a clear for the server. A
  replica that restarted without a durable backend and has not been re-delivered
  its policy shows no `held` series, so comparing the MCPEgressPolicy CRs against
  this family finds the gap #1306 left silent ([#1567](https://github.com/mcp-hangar/mcp-hangar/pull/1567))
- **core:** a `front_door` gateway served over stdio now advertises
  `tools.listChanged: true` on the handshake era (2025-11-25 and earlier) and
  sends `notifications/tools/list_changed` when a tenant's projection changes:
  the boot warm-up landing an upstream, a hot-loaded server, an upstream's own
  `list_changed` (now also routed from stdio upstreams, which dropped it), a tool
  found by a call's lazy refresh, and a withdrawal. A session is told only when
  its own tenant's projection changed, and changes are coalesced over a 300 ms
  window, flushed when the warm-up ends. `front_door` over HTTP and `egress`
  still advertise `false`: HTTP has no back-channel until the sessionless GET
  stream lands. The other three handshake-era flags and every 2026-07-28 flag are
  unchanged, and the bounded first-listing wait (#1231) stays as a backstop. ([#1569](https://github.com/mcp-hangar/mcp-hangar/pull/1569))

### Fixed

- **core:** a group whose members had all left rotation and then gone `cold`
  (reaped by the GC while the group could not call them) or DEAD (the recovery
  saga gave up) refused every call on that replica until someone started it by
  hand, even once the upstream was healthy again. A new per-replica worker,
  `group_recovery`, runs every 30 s and starts those members of a group with
  nothing to select, backing off per member from 30 s, doubling to a 600 s cap,
  while the upstream stays down. A start goes through the usual
  `McpServerStarted` path, so rotation and the group circuit follow the same rules
  as any other success. It logs `group_recovery_probe_started`,
  `group_recovery_probe_succeeded` and `group_recovery_probe_failed`. A member
  that was never started, was stopped on purpose or was blocked for a capability
  violation is left alone. `hangar_group_rebalance` no longer takes `cold`
  members out of rotation, so on a stuck group it leaves a member a call can
  select and start ([#1568](https://github.com/mcp-hangar/mcp-hangar/pull/1568))
- A configuration reload that removes a group now drops that group's `mcp_hangar_group_circuit_open` series. It used to stay on `/metrics` for the life of the process, and a group removed with its circuit open read as open for good on that replica. ([#1570](https://github.com/mcp-hangar/mcp-hangar/pull/1570))
- **core:** an upstream's own `notifications/tools/list_changed` now reaches the
  front door's tool projection. The aggregate re-listed the upstream's catalogue,
  but the front door lists from the projection registry, which only a start
  filled, so a client told to re-list was served the catalogue from the last
  start: a tool the upstream added was missing and one it removed was still
  listed. The refreshed catalogue is now projected through the same handler a
  start uses, before the relay tells clients to re-list, and other servers'
  projections and every withdrawal and pin overlay are left alone ([#1563](https://github.com/mcp-hangar/mcp-hangar/pull/1563))

## [2.22.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.22.0...v2.22.1) (2026-09-23)

### Fixed

- **core:** a restart no longer drops the L7 egress policy the operator pushed to
  a server that `config.yaml` declares. The push over `POST
  /api/mcp_servers/{id}/l7_policy` stored the policy on the server's fleet row,
  but startup recovery skipped the row of every server the file already declared,
  so the restarted gateway served calls the policy denies until the operator's
  next reconcile, while the `MCPEgressPolicy` still reported `Compiled`.

  Recovery still lets the file win for every setting the file declares, and now
  carries the stored policy onto the server the file built, the same rule a
  reload applies since #1498. A stored policy that no longer parses fails closed:
  the server gets a policy denying every tool until the operator delivers one
  again, and `l7_policy_unreadable_denying_all` is logged at error.

  The push response now carries `persisted`: whether a restart of this gateway
  gives the policy back. It is `false` with no persistence backend -- the chart
  default -- or when `MCP_PERSISTENCE_ENABLED=true` is set with
  `MCP_AUTO_RECOVER=false`, and each such push logs `l7_policy_not_persisted` at
  warning. See the upgrade note for which deployments keep the policy. ([#1560](https://github.com/mcp-hangar/mcp-hangar/pull/1560))

## [2.22.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.21.2...v2.22.0) (2026-09-22)

### Added

- **core:** a command or query dispatch now leaves a span naming what was
  dispatched and how it ended. `CommandBus.send` opened `handler.{Command}` only
  inside its innermost step, so a command the rate-limit middleware refused never
  reached it: the trace held one `rate_limit.check` span with `allowed=false` and
  nothing saying which command had been refused. `QueryBus.execute` opened no span
  at all, so every management read -- a fleet listing, an invocation history --
  was a gap between the request arriving and the response leaving.

  Both buses now open `dispatch.{Operation}` carrying
  `hangar.dispatch.operation` (the class name, never a payload) and
  `hangar.dispatch.outcome`: `success`, `rejected` or `error`. A rate limit is
  `rejected`, not an error -- middleware answered the question it exists to
  answer, and an operator counting failures should not be counting refusals.

  The span covers middleware AND handler, so `rate_limit.check` and `handler.*`
  are now its children, with their own names and attributes unchanged. It nests
  under whatever span is already active and never starts a trace of its own.

  This covers every entry point at once: REST routes, the MCP management tools
  that call the buses directly, and the batch executor. ([#1549](https://github.com/mcp-hangar/mcp-hangar/pull/1549))
- **core:** a retried call now says which layer retried it, how often and how long
  it waited. Two layers retry one call -- the executor's command send and the HTTP
  client's resend -- and both reported totals only, so three upstream POSTs might
  have been one executor attempt that resent twice or three executor attempts, and
  a trace read the same either way.

  Each `command.send.InvokeToolCommand` span carries its attempt index. Each
  retried failure adds a `hangar.retry.attempt` event -- on `invoke_with_retry`
  for the executor layer, on the existing upstream CLIENT span for the HTTP layer
  -- naming the layer, the index, a bounded reason (an error type, an HTTP status
  or `connection_error`) and the backoff about to be waited out. `invoke_with_retry`
  ends with `hangar.retry.outcome`: `success`, `exhausted` or `non_retryable`.

  Events rather than attributes, because one call has many attempts and an
  attribute holds one value per key -- the last retry would erase every one before
  it. `exhausted` and `non_retryable` are separated because they arrive looking
  identical and mean opposite things: the upstream kept failing and the budget ran
  out, or the first failure was never worth retrying.

  No retry behaviour changes: max attempts, delays, `retry_on` rules, cancellation
  and the returned envelopes are exactly as they were. ([#1548](https://github.com/mcp-hangar/mcp-hangar/pull/1548))
- **core:** a tool call's trace now says what each batch gate decided, and which
  one refused it. Every stage of the executor's gate chain records one
  `hangar.gate.decision` event on `batch.call.<tool>` (ADR-029), with
  `hangar.gate.name`, `hangar.gate.outcome` (`allow`, `deny`, `skip`, `deferred`
  or `error`), a bounded `hangar.gate.reason` code when the gate can say why, and
  the pinned digest as `hangar.gate.revision` on the pin gates. Before this only
  three of the thirteen gates had a span, so a refused call's trace could not
  name the gate that refused it.

  A gate that does not apply now says `skip` rather than looking like a pass, and
  a digest pin with no catalogue yet records `deferred` and then, on the same
  span, what the check after the cold start decided. The span also carries
  `hangar.call.outcome` and, for a refused call, `hangar.refusal.gate` and
  `hangar.refusal.reason`.

  Additive only: gate order, enforcement, and existing span names, attributes and
  status are unchanged. Recording never runs a policy again and cannot change a
  verdict; a failure to record is swallowed. ([#1553](https://github.com/mcp-hangar/mcp-hangar/pull/1553))
- **core:** a trace can now tell the caller starting a server from the callers
  waiting for it. Ten concurrent calls to one cold server produce one start and
  nine waits, and until now every one of them got the same `mcp_server.cold_start`
  span: the nine watching looked exactly like the one working.

  Each waiting caller gets a `mcp_server.startup_wait` span carrying
  `hangar.startup.role=waiter` and `hangar.startup.mechanism`, **linked** to the
  start it waited for rather than parented under it -- many waiters share one
  cause, and a shared cause is a link (ADR-029 s2). The caller performing the
  start is marked `hangar.startup.role=leader` on the span it already has.

  Both waiting mechanisms report: single flight, which deduplicates callers that
  arrive while the server is still cold, and the aggregate's own `ensure_ready`,
  which catches the callers that arrive after the leader moved it to
  INITIALIZING and so never reach single flight at all. That second wait had no
  span of any kind before.

  The aggregate reports through a narrow domain port with a silent default, so
  `domain/` still imports no tracer and a deployment with tracing off pays a
  context-manager entry and nothing else. ([#1547](https://github.com/mcp-hangar/mcp-hangar/pull/1547))
- **core:** tool-call spans now carry the caller's identity. `batch.call.<tool>`
  -- the one enrichment boundary both `hangar_call` and a front-door flat call
  pass through (ADR-029) -- gets `mcp.caller.type`, `mcp.caller.id`,
  `mcp.caller.tenant_id`, `mcp.user.id`, `mcp.agent.id`, `mcp.session.id` and
  `mcp.correlation_id`, read from the bound identity context and from nothing
  else. Unknown values are omitted rather than exported empty, so a query on
  `mcp.caller.tenant_id` selects the calls that actually had a tenant.

  Baggage is deliberately not a source: anything that forwards a request can
  write it, and a tenant label taken from there would be a claim the gateway
  never authenticated.

  `TracedMcpServerService` is removed with this change. It was the only caller of
  `set_governance_attributes` and nothing in `src/` ever constructed it, so the
  governance attributes it describes were never emitted on a real call path. See
  the upgrade note. ([#1540](https://github.com/mcp-hangar/mcp-hangar/pull/1540))

### Changed

- **core:** every refused batch call now logs one `batch_call_refused` warning
  naming the gate that refused it and the bounded reason, the same pair the call's
  span carries. A refusal was legible in a trace after #1285 and still not in the
  log: `_log_call_failure` counted a call as refused for two egress error types
  only, and it runs on the invoke path, which a gate refusal never reaches. Each
  gate wrote its own line instead -- `tool_withdrawn_rejected`,
  `tool_digest_pin_rejected`, `tool_access_denied`, `tool_digest_pin_unresolvable`
  -- under its own name and at its own level, so there was no one query for "which
  calls were refused". Those four lines are now debug, and both sinks read one
  classification, so the log and the span cannot disagree (ADR-029 s5). A gate that
  broke rather than refused still logs `batch_call_failed` at debug. ([#1558](https://github.com/mcp-hangar/mcp-hangar/pull/1558))
- **core:** a refusal no longer ends its span as an error. An egress policy denial,
  a call routed to approval and a spent rate-limit budget are decisions the gateway
  made on purpose, but every span they passed through ended ERROR, so an operator
  counting error traces counted refusals, and the `hangar.gate.outcome=deny` from
  the gate vocabulary sat on a span whose status said failure (ADR-029 s5).

  `batch.call.<tool>` now stays UNSET when the call's outcome is `deny`, and so do
  `dispatch.*`, `handler.*` and `command.send.*` when a refusal escapes them. A
  failure still ends ERROR: a cold start that did not start, an approval gate that
  could not be reached, an upstream that broke. Each refusal keeps the bounded
  `error.type` naming what refused, and `dispatch.*` now reports
  `hangar.dispatch.outcome=rejected` for every refusal rather than for a rate
  limit alone -- an L7 denial raised by the aggregate read `error` there. ([#1559](https://github.com/mcp-hangar/mcp-hangar/pull/1559))

### Fixed

- **core:** enabling Langfuse through the environment no longer ships raw tool
  inputs and outputs by default. `LangfuseConfig` and the `config.yaml` path
  scrubbed, sending only the keys of each payload, but `bootstrap/runtime.py`
  defaulted `langfuse_scrub_inputs` and `langfuse_scrub_outputs` to `False` and
  read `HANGAR_LANGFUSE_SCRUB_INPUTS` / `HANGAR_LANGFUSE_SCRUB_OUTPUTS` as an
  opt-in, overriding the component's safe default. An operator who set
  `HANGAR_LANGFUSE_ENABLED=true` and the credentials, and nothing else, sent
  `input_params` and `output` to Langfuse in full.

  Every scrub flag now reads one default, `SCRUB_PAYLOADS_BY_DEFAULT` in
  `mcp_hangar.application.ports.observability`, which is `True`. The two
  environment variables are an opt-out: only `false`, `0`, `no` or `off` turns
  scrubbing off, and any other value keeps it on. ([#1552](https://github.com/mcp-hangar/mcp-hangar/pull/1552))

### Security

- **security:** the declared dependency floors now name versions that are free of
  known vulnerabilities and that can actually be installed. pip keeps an installed
  package while it satisfies the constraint, so the floor is what an existing
  environment keeps on upgrade, and ours sat on vulnerable releases:
  `pyjwt[crypto]>=2.13.0` (was `pyjwt>=2.8.0`; CVE-2026-48522/48523/48524/48525/48526
  and CVE-2026-32597, of which 48524 and 48525 are pre-authentication DoS on the
  JWKS path), `cryptography>=50.0.0` (was `>=41.0.0`; fixes through
  CVE-2026-69247/69248/69249), `python-multipart>=0.0.31` (was `>=0.0.22`;
  CVE-2026-53537 to 53540 and earlier), `pydantic>=2.12.0` (was `>=2.0.0`, below
  what `mcp==2.0.0` already required) and, for the `dev` extra, `pytest>=9.0.3`
  (CVE-2025-71176). A new `deps-floor-audit` CI job runs `pip-audit` against both
  the lowest and the highest resolution of every range, daily and on each PR, and
  fails when a floor we declare is lower than the one `mcp` imposes. OIDC signing
  keys are no longer fetched over plain HTTP: a non-https `jwks_uri`, or a
  non-https issuer used for discovery, now refuses to start instead of logging
  `jwks_uri_not_https`, and a discovered non-https `jwks_uri` is refused per
  request. `http://` to localhost, 127.0.0.1 and ::1 stays allowed for development. ([#1555](https://github.com/mcp-hangar/mcp-hangar/pull/1555))

## [2.21.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.21.1...v2.21.2) (2026-09-21)

### Changed

- **ci:** ruff sorts imports now. `I` joins `select` in `pyproject.toml`, so
  `ruff check src/mcp_hangar tests` fails on an unsorted import block and
  `--fix` sorts it, in CI and in the pre-commit hook alike -- both run the same
  pinned ruff. The hook and the CI step had been named for an isort that was
  never configured; they are named for what they do now.

  Turning the rule on was a one-time mechanical reformat of 527 files, landed as
  its own commit and listed in `.git-blame-ignore-revs`. Run
  `git config blame.ignoreRevsFile .git-blame-ignore-revs` once in your checkout
  and `git blame` will skip it. `.github/.isort.cfg` is deleted: it configured a
  `registry` package against a 88-character line, neither of which is this repo,
  and no workflow read it.

  No runtime change -- import order is the only thing that moved. ([#1531](https://github.com/mcp-hangar/mcp-hangar/pull/1531))

### Fixed

- **core:** approval resolution now returns success after the decision is persisted,
  even when the request reaches a different Front Door replica than the held call. ([#1537](https://github.com/mcp-hangar/mcp-hangar/pull/1537))

## [2.21.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.21.0...v2.21.1) (2026-09-20)

### Fixed

- **core:** a group's events now go out on the path that raised them. A member
  leaving or rejoining rotation, the circuit opening or closing, and a rebalance
  were recorded on the aggregate and drained only by the group CRUD handlers, so
  they reached subscribers late, in a batch with whatever else had piled up, or
  -- if nobody edited the group -- never, and a restart lost them. The executor
  drains the group after it reports a call's outcome, the rebalance saga after it
  reports a health check, and both rebalance surfaces after they rebalance.

  These events are delivered to this replica's subscribers and deliberately not
  appended to the shared event log. A group's rotation and circuit breaker live
  in each replica's own memory, so "the circuit opened" is a fact about one pod
  and not about the group; sharing that state across replicas is the open,
  ADR-gated decision in #1358, and writing breaker transitions to the log is the
  mechanism it defers. A group's configuration -- created, updated, member added
  or removed, deleted -- is unchanged and still goes to the group's stream. ([#1526](https://github.com/mcp-hangar/mcp-hangar/pull/1526))

## [2.21.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.20.0...v2.21.0) (2026-09-16)

### Added

- **core:** new config key `http.graceful_shutdown_timeout_s`: how many seconds
  `serve --http` waits, once told to stop, for the requests already in flight
  before it cancels them. Unset keeps today's behaviour, uvicorn's own default,
  which waits for them without a bound. The value must be a positive whole number
  of seconds. Any other value refuses the configuration, whether it comes from a
  file, from `bootstrap(config_dict=...)` or from a reload. The bound is read when
  the HTTP server starts, so a reload does not change it for a running server.
  `starting_http_server` logs the bound in force. See `UPGRADE.md` ([#1449](https://github.com/mcp-hangar/mcp-hangar/pull/1449))
- **core:** a front door can now wait for its catalogue before it reports ready.
  The new `tool_access.required_catalogue` block lists the servers a `front_door`
  replica must have projected before `/health/ready` answers 200, within a window
  of `retry_for_s` seconds (600 by default) from when the configuration is first
  applied, which has to cover the rest of boot and the warm-up. When the list is met, or the window ends, readiness goes back to
  today's rule, so a replica is held out of the Service for at most `retry_for_s`.
  The readiness endpoint is unauthenticated, so its `catalogue` field reports
  counts and state. The missing ids, and why the retry will not start a server,
  are logged in a `required_catalogue_waiting` line and returned by
  `hangar_health`. Within the window, a server the boot warm-up could not start is
  retried the way a call starts it, so a dead server waits out its backoff. The
  retry never starts a server that is `dead` for `given_up` or
  `capability_blocked`, leaves a `degraded` one to the recovery saga, never starts
  one this replica has already projected, and ends in a final state. Each attempt
  writes one log line, with the error type and not the error text, and one sample
  of `mcp_hangar_catalogue_retries_total`. A group id is satisfied by any one of
  its members. An unknown id, a group with no members, an unknown key, a
  `retry_for_s` of 0 or less, and, with a `coordination:` block or shared storage,
  a required server in a local mode refuse the configuration at load, from a file
  and from a dict. Without the block, and in `egress`, readiness is unchanged.
  A call's cold start in the batch executor now follows the call rules, in every
  topology: a server that became capability-blocked, or went back into its
  backoff, after the executor checked it is not started by the call, and is
  refused as `CircuitBreakerOpen` or `CannotStartMcpServerError`, the codes the
  executor's own check gives the same conditions. ([#1451](https://github.com/mcp-hangar/mcp-hangar/pull/1451))
- **core:** per-tenant execution budgets. The new, optional
  `execution.tenant_limits` section gives each tenant a `max_concurrency`, an
  `rps` and a `burst`, so one tenant can no longer take every execution slot. A
  `"*"` entry gives each tenant that is not listed a budget of its own; without
  one, an unlisted tenant and a caller with no tenant are refused. The budget is
  taken after every policy gate, so a call that a policy refuses spends nothing.
  The token is taken before an approval hold and a cold start, and given back if
  the call is refused later. The slot is taken last, so a call held for approval
  holds none. A call over its budget is refused at once with `TenantQuotaExceeded`,
  which the front-door call log records as `denied` and
  `mcp_hangar_tenant_quota_refusals_total` counts. A reload keeps the budget of
  every tenant whose limits did not change. Budgets are counted per process. With
  no `tenant_limits`, nothing changes. ([#1450](https://github.com/mcp-hangar/mcp-hangar/pull/1450))
- **core:** `hangar_details`, `hangar_list`, `hangar_status`, `GET /api/mcp_servers`
  and `GET /api/mcp_servers/{id}` now say why a server is `dead`. Each server
  entry has a new `dead` field, null unless the state is `dead`. Then it holds
  `reason`, one of `given_up`, `crashed`, `start_failed` and `capability_blocked`
  (`unknown` only for a server restored from a record written before the reason
  was kept); `since`, when the server went dead; `retry_allowed_at`, the latest
  time its backoff ends, or null when no call starts it or no backoff applies;
  and `revived_by`, `call_or_start` or `start`. The times are ISO 8601 UTC. The
  `hangar_status` note for a dead server now names the reason and what starts it
  again. The reason is a fixed value, never the upstream's error text. ([#1478](https://github.com/mcp-hangar/mcp-hangar/pull/1478))

### Fixed

- **core:** the two error producers #1495 left behind now answer the one shape.
  `MCPError.to_dict()` rendered a fifth key, `type`, naming the exception class: a
  second serializer in the domain that nothing reached, since the REST envelope
  builds `code`/`message`/`details` from the exception itself and a tool error is
  `ToolErrorPayload`'s three keys. It is deleted rather than corrected -- an
  unreachable serializer is what drifts unnoticed. `hangar_reload_config` answered
  a failed reload with `status`/`message`/`error_type`, the right key in a layout
  of its own; it now answers `error`, `error_type` and `details`, like every other
  tool failure, with the same message text under `error`. A successful reload is
  unchanged. A tree-wide test fails if a new error payload names the failure under
  `type` again. See `UPGRADE.md`. ([#1511](https://github.com/mcp-hangar/mcp-hangar/pull/1511))
- **core:** a server loaded with `hangar_load` now has a log buffer, and unloading
  or deleting one releases it. A hot-loaded server was given none at all, so no
  stderr reader was ever started for it and `GET /api/mcp_servers/{id}/logs`
  served an empty list for a running server. It is attached before the process
  starts, because the reader is spawned while the client is created and only when
  a buffer is set by then. On the way out, the buffer registry is a process-wide
  dict that removing a server does not reach, so an unloaded or deleted server's
  output stayed registered under an id that is free again; both paths release it
  now. A server that already holds a buffer keeps it, with the lines already in
  it. ([#1510](https://github.com/mcp-hangar/mcp-hangar/pull/1510))
- **core:** a batch no longer leaves its routing headers bound on the caller's
  context. `BatchExecutor.execute` binds this request's `Mcp-Param-*` routing
  headers and its negotiated protocol version so a worker thread can read them,
  and now resets both when the batch ends, on every path including a raise. Both
  callers reach the executor on a copied context that is discarded, so what a call
  routed on was never read by another call; a caller that runs the executor on a
  context it keeps now gets the same guarantee. `set_current_protocol_negotiation`
  returns a reset token, and `reset_current_protocol_negotiation` puts back what
  was bound before it. ([#1508](https://github.com/mcp-hangar/mcp-hangar/pull/1508))
- **core:** a configuration reload now gives a server it adds a log buffer.
  Per-server buffers were attached once, at boot, so a server a reload ADDED had
  none: its stderr reader was never started, and `GET
  /api/mcp_servers/{id}/logs` served an empty list for a running server. The
  commit attaches one as it puts the server in the repository, through the helper
  bootstrap uses, and logs `log_buffer_attached_to_mcp_server`. A server the
  reload removes has its buffer released rather than left registered under an id
  that is now free, while a server the file does not declare and that is still
  running keeps its own. A rebuilt server still carries its predecessor's buffer
  over. ([#1505](https://github.com/mcp-hangar/mcp-hangar/pull/1505))
- **core:** a tool call that names a group now asks a human for the
  `requireApproval` rule of the member it is routed to. The approval gate looked
  the L7 egress policy up by the id the call named, and a group id is not a
  server id -- the server repository holds no groups -- so a call naming a group
  read no policy at all. The member's `requireApproval` rule never reached an
  approver, and the member's own check then refused the call on invoke: an
  operator who configured "ask a human" got "refuse". A call's governance
  decision now records the policy of the server the call is routed to -- the one
  it names, or, for a group, the member the group selected -- and the rule is
  applied as it is for a call that names that member directly. A call naming the
  member directly is unchanged, as is the refusal a call gets when no approver is
  configured. ([#1504](https://github.com/mcp-hangar/mcp-hangar/pull/1504))
- **core:** a configuration reload no longer drops an L7 egress policy set
  through the REST API or the fleet projection. A reload that rebuilds a server,
  because a setting the server is built from changed, built the new object from
  the file alone -- and no config-file key carries an L7 policy -- so an
  unrelated `env` edit dropped the policy while the reload reported success. The
  policy is now carried onto the rebuilt server as the commit puts it in force,
  and the reload logs `l7_policy_carried_to_rebuilt_mcp_server`. A policy the
  file declares for that server would still win. A server the reload keeps is the
  same object, and always kept its policy. The per-server log buffer, attached at
  bootstrap and likewise absent from the file, is carried the same way, so a
  rebuilt server's output still reaches `hangar_logs`. ([#1500](https://github.com/mcp-hangar/mcp-hangar/pull/1500))
- **core:** a rate-limit refusal has one shape on every MCP tool path. A refusal
  from the tool wrapper's own check left the wrapper as an MCP error, while one
  raised inside a tool body -- by the command bus or by `charge_tool` -- came back
  as a payload whose error key was `type`, so a client read three shapes for one
  `RateLimitExceeded`. Every tool path now answers with the payload a
  `hangar_call` result already uses: `error_type` names the failure, and `details`
  carries `retry_after`, `scope`, `rps` and the budget's `limit` in the same
  places. `error_type` replaces `type` in every tool error payload, not only a
  refusal's. A refusal by the command bus's limiter now reaches the security
  handler as a tool-level one does, once per refusal, with bounded fields only:
  the scope, the kind of key, and the tool or command type it is named after. See
  `UPGRADE.md`. ([#1507](https://github.com/mcp-hangar/mcp-hangar/pull/1507))
- **core:** a front door now forwards the caller's tasks declaration upstream, so
  a current-spec upstream creates tasks there. The flat `tools/call` ran the
  executor without the request context, so the caller's
  `io.modelcontextprotocol/tasks` declaration was never read and never relayed. An
  upstream that follows SEP-2663 -- which creates a task only for a client that
  declared the extension -- therefore never created one for a front-door caller,
  and only upstreams that create tasks unasked ever produced one. The same request
  context also carries the caller's W3C trace context and its `Mcp-Param-*`
  routing headers into the call, as it already did on `hangar_call`.

  A task no caller is handed is now cancelled upstream. When an upstream creates a
  task for a caller that cannot poll one, Hangar refuses the task, as before, and
  additionally sends that upstream a best-effort `tasks/cancel` for it, off the
  request path and bounded, so work nobody can collect no longer runs on to its
  own TTL. The outcome is logged by type; no upstream text is logged.

  Whether a caller declared the extension is now read once per request and used
  both to decide what is forwarded upstream and whether a task may be handed back,
  so the two cannot disagree. A caller on a revision without `tasks/*` no longer
  has a declaration forwarded on its behalf. ([#1501](https://github.com/mcp-hangar/mcp-hangar/pull/1501))
- **core:** a tool call made while a configuration reload swaps the servers and
  groups now reads group membership with the governance overlays, as one set.
  The reload swapped the servers and each group's membership after the
  tool-access policies, withdrawals, pins and `header_exposure` blocks. A call to
  a group member named directly in between was governed by the groups that owned
  it before the reload, under their new policies: a member moved from a group
  that denies `t` to one that allows it, while the group it left withdraws `t`
  instead, was refused as withdrawn, which neither file says. The servers, the
  groups and their membership are now swapped in the same set as the overlays,
  and `hangar_call`, a task's follow-ups, the re-check after an approval hold and
  the front door read which groups own a member in the same decision as the
  policies. The L7 egress policy the approval gate routes a call on is read in
  that decision too. ([#1497](https://github.com/mcp-hangar/mcp-hangar/pull/1497))
- **core:** the command-bus rate limit admits what it is configured to. A bucket
  idle for the cleanup window was dropped even if it had not refilled, so the next
  call found a full one. `hangar_start`, `hangar_stop`, `hangar_tools`,
  `hangar_approve`, `hangar_load`, `hangar_unload` and `hangar_group_rebalance`
  kept a budget per server or group a call named, so naming more of them bought
  more calls. The limited `hangar_*` tools were also charged by the deprecated
  `check_rate_limit()` as well as by the command bus: two budgets for one call.

  A bucket is now dropped only once it has refilled. A tool whose work is a
  command, such as `hangar_start` of a server, is charged once, at the command
  bus. A tool whose work never reaches the bus, such as `hangar_load` or a group
  start, is charged once to a budget named after the tool, whatever it names.
  `check_rate_limit()` is removed. See `UPGRADE.md`. ([#1494](https://github.com/mcp-hangar/mcp-hangar/pull/1494))
- **core:** on the front door, a server that is a member of several groups is now
  governed by each of them, as `hangar_call` naming that member already was. The
  front door kept one group per member, so the tool policy, withdrawals, pins and
  `header_exposure` block of the member's other groups did not apply there, and
  which group counted depended on the order of the groups in the file. A tool that
  any of the member's groups denies or withdraws is no longer listed for it, and a
  call to it is refused. A member of several groups is now routed to itself rather
  than through one of its groups. A member of one group is routed and governed as
  before. See `UPGRADE.md`. ([#1476](https://github.com/mcp-hangar/mcp-hangar/pull/1476))
- **core:** a relayed task's follow-ups get the answer a new call of its tool
  gets. When a new call of the task's tool would be refused by the tool policy or
  a withdrawal for the caller's tenant, `tasks/update` is refused with `-32602`,
  the call's message and `data.error_type` (`ToolAccessDeniedError` or
  `ToolWithdrawnError`), and the upstream is not sent the input. `tasks/get`
  still answers with the task's status, and refuses a poll that would hand over
  the tool's result, error or input requests. `tasks/cancel` is always served. A
  tool that is still allowed is followed up as before. See UPGRADE.md. ([#1477](https://github.com/mcp-hangar/mcp-hangar/pull/1477))
- **core:** three more paths no longer repeat an upstream's text. When an
  upstream process refuses `initialize`, the log line is
  `mcp_server_initialize_refused` with `exit_code` and `stderr_bytes`, the size of
  the stderr it captured, in place of the `mcp_server_process_exit_code: <code>`
  and `mcp_server_stderr: <text>` lines. `McpServerDegraded.reason` for a failed
  start is the error's type, as `bounded_error_type` gives it, not the error's
  text. A failed tool call sends the security handler its error type, not
  `<type>: <message>`. The caller still gets the full error from the start or the
  call it made. ([#1493](https://github.com/mcp-hangar/mcp-hangar/pull/1493))
- **core:** each caller can have its own command-bus rate limit, and the
  read-only tools are out of it. `rate_limit` was one budget per command type,
  shared by every caller, so one caller's tool calls could use up
  `InvokeToolCommand` for all of them. The same limit refused `hangar_group_list`
  and the other listing tools.

  `rate_limit` keeps its meaning, the budget all callers share, so no deployment
  admits more than it did. The new `rate_limit.per_caller` (`rps`, `burst`) gives
  each caller, by tenant and principal, a budget of its own under it. A caller
  over its own budget is refused without spending the shared one. The listing and
  inspection tools (`hangar_list`, `hangar_status`, `hangar_details`,
  `hangar_group_list` and the others that change nothing) are no longer rate
  limited. On every path, a refusal names the code, the budget, the limit and when
  to retry, and the HTTP API adds `Retry-After`. See `UPGRADE.md`. ([#1479](https://github.com/mcp-hangar/mcp-hangar/pull/1479))
- **core:** each server stop is counted once in `mcp_hangar_mcp_server_stops_total`.
  An idle reap was counted twice under `idle`. A stop through the stop command
  (`hangar_stop`, the REST stop or block, a failback) was counted under its own
  reason and again under `shutdown`. Each stop is now counted once, from its
  `McpServerStopped` event, which carries the stop command's reason instead of
  `shutdown`. Stop rates drop after the upgrade with no change in how often
  servers stop, so review the alerts and recording rules on this counter. See
  UPGRADE.md. ([#1482](https://github.com/mcp-hangar/mcp-hangar/pull/1482))
- **core:** `Hangar.start()` and `SyncHangar.start()` now start the coordination
  and front-door warm-up that `serve` starts. Under a `coordination:` block, an
  embedded gateway now takes and renews the management lease and follows the
  shared event log. `stop()` stops the tailer and releases the lease last. In
  front-door mode, `start()` now warms the catalogue: it starts every configured
  server on a thread of its own, and runs the required-catalogue retry when
  `tool_access.required_catalogue` is set. Before, an embedded front door listed
  nothing until each server had been started some other way. `stop()` stops the
  retry and waits up to 10 s for the warm-up. Concurrent `start()` calls now share
  one bootstrap, and a `stop()` made during a `start()` waits for it. Before, two
  concurrent starts could both bootstrap, and the first context was never
  stopped. ([#1483](https://github.com/mcp-hangar/mcp-hangar/pull/1483))
- **core:** docker discovery no longer holds up `serve`, or a `Hangar` that runs
  discovery, while Docker is unreachable. Starting waited for the docker source's
  whole connection retry schedule, about 15 s by default. And a single connection
  attempt blocked discovery's event loop for as long as the Docker client took to
  give up: 60 s by default, for a TCP `DOCKER_HOST` that does not answer. A stop
  could hang that long. The source now connects on a thread of its own. Starting
  returns at once, and a stop no longer waits for an attempt in flight. Each
  request of an attempt times out after the new `connect_timeout_s`, 5 s by
  default. A reachable Docker is still scanned in the first discovery cycle.
  The docker source's `is_healthy`, in `GET /discovery/sources` and
  `hangar_sources`, now reports whether discovery's last connection or scan
  reached Docker, instead of connecting from the request. ([#1469](https://github.com/mcp-hangar/mcp-hangar/pull/1469))
- **core:** a `coordination:` block now refuses every server the loader builds as
  a child process of one gateway. The check read only top-level `mcp_servers`
  entries whose `mode` was written as `subprocess`, `docker` or `container`, so
  three shapes passed it:

  - a server with no `mode`, which the loader builds as `subprocess`;
  - a group member whose id names no server under `mcp_servers`, built from its
    own `members:` entry with a local or missing `mode`, now reported as
    `<group>/<member>`;
  - `mode: podman`, which then failed later, when the server was built, with
    `'podman' is not a valid McpServerMode`.

  The refused modes are now the launcher's `LOCAL_MODES`, the set it refuses to
  start on a replica that does not hold the lease. A member whose id names a
  top-level server is that server, wherever the group is in the file, and is
  checked once, as that server. A member entry that names no server and does not
  say how to run one is left to the loader, which refuses it as naming no server. ([#1459](https://github.com/mcp-hangar/mcp-hangar/pull/1459))
- **core:** a failed server start is logged by its error type, not by its
  message. The message can carry what the upstream wrote or printed, and it
  reached the logs on every path that starts a server: the front-door warm-up
  (`front_door_warmup_failed`), the start itself (`mcp_server_start_failed`), a
  group starting its members, the sagas that restart or fail over a server, and
  the MCP handshake's `notifications/initialized` and session renegotiation. Each
  of these lines now carries `error_type`, a bounded class name, in place of the
  message. The caller still receives the full error from the start it asked for.

  Four lines that were free text are now structured events, so a log query that
  matched their old wording needs updating: `mcp_server_start_failed: <id>,
  error=<text>` is `mcp_server_start_failed` with `mcp_server_id` and
  `error_type`; `Failed to start member <id>: <text>` is
  `group_member_start_failed`; `Member <id> degraded in group <group>: <reason>`
  is `group_member_degraded` with `consecutive_failures`; and the saga manager's
  `Saga ... failed: <text>` lines are `saga_step_failed`,
  `saga_compensation_failed` and `saga_command_failed`. ([#1457](https://github.com/mcp-hangar/mcp-hangar/pull/1457))
- **core:** the Python facade's `Hangar.invoke` and `SyncHangar.invoke` now run
  each call through the executor behind `hangar_call`, so the configured
  call-time controls apply to them: tool access and withdrawals, digest pins,
  validators and interceptors, approval, the global and per-server concurrency
  limits, and tenant budgets. They called the server directly before, and none of
  these applied. `invoke` takes a new, optional `principal=`: the call is
  authorized for `tool:invoke`, and its per-tenant controls are applied, for that
  principal, as for an authenticated `hangar_call` caller. Without one, the call
  is an anonymous caller's, as an unauthenticated `hangar_call` is, so an embedder
  whose configuration refuses anonymous callers now has to pass a principal.
  `Principal.system()` is refused with `ValueError`. A refused or failed call
  raises the new `ToolCallFailedError`, a
  `ToolInvocationError` whose `code` is the `error_type` that `hangar_call`
  reports for the same call. `invoke` still returns the whole result: response
  truncation does not apply to it, and no continuation is stored for it. It also
  accepts a group id now. See `UPGRADE.md`. ([#1467](https://github.com/mcp-hangar/mcp-hangar/pull/1467))
- **core:** a group member that names a top-level server is now that server,
  whatever the order in `mcp_servers`. A group listed before its member's server
  built the member from the member entry alone: with only an `id`, a server with
  no command that could not start, and not the one the repository held under that
  id. A member entry that defined the server inline, under the id of a top-level
  server declared later, was a second copy the repository never held, so a reload
  never stopped it. Every top-level server is now built before any group, at
  startup and on a reload. A member whose id names no server, and whose entry does
  not say how to run one, now fails the load and names the group and the member.
  Server settings on a member entry that names a declared server are ignored, as
  they were when the group came after the server, and a
  `group_member_entry_settings_ignored` warning now names them. See `UPGRADE.md`. ([#1458](https://github.com/mcp-hangar/mcp-hangar/pull/1458))
- **core:** stopping `serve`, or a `Hangar` that runs discovery, no longer waits
  out the docker discovery source's connection backoff while Docker is
  unreachable. The retry slept on discovery's own event loop, so the stop could
  not run until the remaining retries had finished: up to about 15 s with the
  defaults. The wait now ends as soon as the stop begins, and no further
  connection attempts are made. `DiscoverySource` has a new optional, synchronous
  `request_stop()` hook, called from the stopping thread before `stop()`; a
  custom source that blocks discovery's loop in the same way can override it to
  end its wait. ([#1461](https://github.com/mcp-hangar/mcp-hangar/pull/1461))
- **core:** the Python facade now runs the background workers `serve` runs.
  `Hangar.start()` and `SyncHangar.start()`, and their `async with` and `with`
  blocks, start the GC, health-check and metrics snapshot workers, and the config
  reload worker for a config file, through the function `ServerLifecycle.start`
  uses, so the two start the same set. None of them ran under the facade before:
  a server idle past its `idle_ttl_s` kept running for the life of the host, and
  no server was health checked on schedule. `stop()` stops the workers and waits
  for their threads to end, up to 10 seconds in total, and a second `start()` or
  `stop()` does nothing. A stopped GC or health-check worker, or config reload
  poller, now ends its thread at once rather than after its interval, and
  shutdown waits for them, under `serve` too. See `UPGRADE.md` for what an
  embedded gateway now does that it did not. ([#1462](https://github.com/mcp-hangar/mcp-hangar/pull/1462))
- **core:** a configuration reload no longer lets more calls run than the
  concurrency limits allow. Every reload, a byte-identical one from the file
  watcher included, replaced the concurrency limits. The calls already running
  held their slots on the replaced limits, so up to twice the configured number
  could run while they finished. A reload now changes a limit in place. A call in
  flight keeps its slot, and its release frees that slot. A changed limit applies
  to the calls that start after the reload. A reload that is refused leaves every
  limit as it was: a server's `max_concurrency` used to be applied while the new
  configuration was still being built. A negative `execution.max_concurrency`,
  `execution.default_mcp_server_concurrency` or server `max_concurrency` is now
  refused by the configuration check, before a reload stops any server. It used to
  fail later, part-way through the reload. ([#1486](https://github.com/mcp-hangar/mcp-hangar/pull/1486))
- **core:** a tool call made while a configuration reload swaps the governance
  overlays now gets one file's answer. The reload swaps the tool-access policies,
  then the withdrawals and pins, and `hangar_call`'s gates, like the front door's
  listing and routing, read them one after another. A call in between could
  combine the new policy with the previous withdrawals: a reload that moved a
  control from `tools.deny_list: [t]` to `tool_projection.withdrawn: [t]` let `t`
  run for a moment, which neither file allows. Each call's access, withdrawal,
  pins, digest-enforcement modes and approval list are now decided together, as
  are the front door's flat map and the re-check after an approval hold. A call
  that arrives during the swap waits for it to finish. ([#1487](https://github.com/mcp-hangar/mcp-hangar/pull/1487))
- **core:** a configuration reload now puts a file's tool-access policies, group
  policies included, withdrawals, pins and `header_exposure` blocks in force as
  one set. It swapped them one after another, so a decision that read two of them
  during a reload could combine the new value of one with the previous value of
  another, a state neither file declares. The prompt and resource surfaces now
  decide against the previous file's overlays or the new file's, never a mix. ([#1484](https://github.com/mcp-hangar/mcp-hangar/pull/1484))
- **core:** a configuration reload no longer restarts servers whose settings did
  not change. The reload diff compared part of each server's entry with the
  running server, and counted a server whose entry left `resources` out as
  changed on every reload. That is most servers: each reload stopped them and
  dropped their in-flight calls. A server is now kept, with its process,
  sessions, health and circuit state, unless the file changes something the
  server is built from, with every default applied. A change to its tool-access
  policy, `access`, `tool_access`, `tool_projection` or `header_exposure` block,
  or to its `weight` or `priority` in a group, now takes effect without a
  restart. `mcp_servers_updated` lists only the servers the reload restarted. See
  `UPGRADE.md`. ([#1470](https://github.com/mcp-hangar/mcp-hangar/pull/1470))
- **core:** a group member is judged by its own health. Every call through a
  group that did not succeed used to count against the member that took it. So
  errors the caller caused took a healthy member out of rotation, and enough of
  them opened the group's circuit: a division by zero, arguments the tool rejects,
  a tool result marked `isError: true`, or a call the command bus's rate limit
  refused before it reached the member.

  A member that answered the request now counts as healthy. That covers a tool
  result with `isError: true`, invalid params (`-32602`), method not found
  (`-32601`), and a JSON-RPC error whose code is outside the reserved range
  `-32768` to `-32000`, such as a tool's own `-1`. A refusal Hangar makes before
  asking the member counts as nothing: its rate limit, an egress rule, or a tool
  the member does not list. A transport failure, a timeout, a failed start, the
  member's own backoff, and a JSON-RPC error in the reserved range, such as
  `-32603` or `-32000`, still count, as before.

  Operators may see fewer members leave rotation and fewer circuit openings, with
  `mcp_hangar_group_circuit_open` at `1` less often. See `UPGRADE.md`. ([#1468](https://github.com/mcp-hangar/mcp-hangar/pull/1468))
- **core:** an upstream task in the current flat shape (`resultType: "task"`) is
  now relayed as one in the older nested shape is: it is recorded for its caller,
  and `tasks/get`, `tasks/update` and `tasks/cancel` work for it, on `hangar_call`
  and on the front door. Before, `hangar_call` handed the flat handle back
  unrecorded, and the front door answered `-32602`. A task is now handed only to a
  caller that can poll it: a 2026-07-28 client that declared the
  `io.modelcontextprotocol/tasks` extension. Any other caller gets a tool error
  naming the extension to declare (`TasksNotNegotiated` in a `hangar_call` batch),
  not a task that `tasks/*` would refuse it. See `UPGRADE.md`. ([#1491](https://github.com/mcp-hangar/mcp-hangar/pull/1491))
- **core:** the front door's per-call log line now says what the caller got. A
  flat `tools/call` whose upstream answer the gateway could not turn into a
  `CallToolResult` -- one with no `content` -- was validated by the SDK *after*
  the line was written, so the line said `outcome: ok` for a call the client
  received as a JSON-RPC `-32602`. The result the caller receives is now built
  inside the logged scope, so the line and the client agree: such a call is
  answered with a tool error (`isError`) and logged `outcome: tool_error`,
  `reason: invalid_result`. The upstream's payload is in neither the line nor the
  answer. See `UPGRADE.md`. ([#1517](https://github.com/mcp-hangar/mcp-hangar/pull/1517))
- **core:** giving up on a server is recorded as a stop with its own reason.
  When the recovery saga gives up on a server, the server records
  `McpServerStopped` with `reason: max_retries_exceeded`, then the move to `dead`,
  so the audit log, the event store and the alert handler see the give-up as a
  stop. `mcp_hangar_mcp_server_stops_total{reason="max_retries_exceeded"}` still
  counts each give-up once, now from that event, as `idle` and `shutdown` are
  counted. The `reason` label is a closed set, listed in the metric's HELP line:
  a REST stop that names any other reason is counted as `manual`. A failover
  whose backup is given up on ends, so no failback stop turns the dead backup
  `cold`. See UPGRADE.md. ([#1463](https://github.com/mcp-hangar/mcp-hangar/pull/1463))

## [2.20.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.19.1...v2.20.0) (2026-09-15)

### Added

- **core:** the front door now measures the surface it projects. It records how
  many bytes of tool definitions a `tools/list` hands a client, how many of them
  each upstream contributes, and how often a caller is served a different list
  than before. There are three new metrics.
  `mcp_hangar_projected_surface_bytes{kind}` is a histogram, split
  `governed`/`management` like `mcp_hangar_projected_tools`.
  `mcp_hangar_projected_upstream_bytes{mcp_server}` is a histogram of one
  upstream's share of a listing, with a group counted under its group id.
  `mcp_hangar_projection_changes_total` is a counter of listings whose projection
  differed from the one the same caller was last served on that replica. So
  `increase(mcp_hangar_projection_changes_total[1h]) > 0` answers "did the fleet
  change under a connected client". None of them has a tenant label. Only
  listings the client received are measured: the SDK's own listing before a
  `tools/call` is not. ([#1406](https://github.com/mcp-hangar/mcp-hangar/pull/1406))
- **core:** in `front_door`, a `tools/call` to a name that has left the caller's
  tool list now answers `-32601` with `data: {"reason": "projection_changed"}`. A
  client holding a stale list can then list again rather than retry or give up.
  Only a name that the caller's own last `tools/list` on this replica served gets
  the reason. Every other unknown name still gets the ordinary `-32601`, with no
  `data`, byte for byte as before. That covers a name held by another tenant, a
  name policy denies, and a name that exists nowhere. The reason is a constant:
  it names no upstream, no tool and no count. What each caller was served is kept
  per replica in a bounded LRU, keyed by tenant, principal and verified session.
  A call that reaches another replica, or comes after eviction, gets the ordinary
  error. ([#1395](https://github.com/mcp-hangar/mcp-hangar/pull/1395))
- **core:** the front door's flat projection is now generated by one explicit
  operation, `generate_projection(tenant_id)`, not only as a side effect of
  answering `tools/list`. It returns a comparable `Projection` value: the identity
  it was generated for, its routes and its tool definitions. That gives "did the
  projection change?" a precise answer. Generating one registers, warms, starts
  and counts nothing, and it does not wait on the boot warm-up. `tools/list`
  serves what it returns, so nothing a client sees changes. ([#1381](https://github.com/mcp-hangar/mcp-hangar/pull/1381))
- **core:** every call on the front door's flat projected surface now writes one
  structured INFO line, `front_door_tool_call`, whatever its outcome. The line
  carries `tool`, `outcome` (`ok`, `tool_error`, `denied`, `not_found`, `rejected`
  or `error`), `reason`, `principal_id`, `tenant_id`, `request_id` (the JSON-RPC
  id) and `duration_ms`, plus `trace_id` and `span_id` when tracing is on. A denied
  call is logged with its verdict. That includes a suspended session, and the
  `-32601` that a policy deny becomes on this surface, which the log marks
  `not_projected`. The caller still gets the same `-32601` as for a name that does
  not exist. No arguments are logged. ([#1396](https://github.com/mcp-hangar/mcp-hangar/pull/1396))
- **core:** new gauge `mcp_hangar_group_circuit_open{group}`. It reads 1 while
  the replica that exposes it has the group's circuit breaker open, and 0
  otherwise. Each replica keeps its own breaker, so two replicas can disagree
  about one group. A client pinned to the replica whose circuit is open is then
  refused, while the group serves from every other replica. The scrape's
  `instance` label tells the replicas apart, and
  `max by (group) (mcp_hangar_group_circuit_open) - min by (group) (mcp_hangar_group_circuit_open) > 0`
  finds every group they disagree about.

  The series exists from the moment a group is loaded. It changes on every
  transition of the breaker, whether from a call, a health check or
  `hangar_group_rebalance`, and it goes when the group is deleted. Its only
  label is `group`, and it always agrees with `circuit_open` in
  `hangar_group_list` on the same replica ([#1408](https://github.com/mcp-hangar/mcp-hangar/pull/1408))

### Changed

- **core:** a server Hangar gives up on now reads `dead` (4) on
  `mcp_hangar_mcp_server_state`. The recovery saga's give-up used to stop the
  server, which then read `cold` (0), the state of a server nobody has called. A
  crashed process kept reading `ready` and `up` 1, and a start that failed below
  the degrade threshold kept reading `initializing`, because neither published a
  state change. All three now read `dead`, and `mcp_hangar_mcp_server_up` and
  `mcp_hangar_mcp_server_initialized` change with them.

  Why a server died decides what starts it again. A group never routes a call to
  a server Hangar gave up on or one a capability block stopped, and a call does
  not revive the second at all. A group still restarts a member whose process
  crashed, as it always did, and counts one it could not restart as failed, so
  it fails over. A call to a dead server waits out the server's backoff; a
  deliberate start does not. Health checks, the recovery saga, the GC, the bulk
  warm-ups and `hangar_tools` leave a dead server alone. A server that is
  deleted, unloaded or reloaded away loses its lifecycle gauges.

  New gauge `mcp_hangar_mcp_server_last_healthy_timestamp_seconds`: when Hangar
  last saw the server working (a passing health check, a completed start or a
  successful tool call). It is kept when the server goes cold or dead.

  An alert on `mcp_hangar_mcp_server_state == 0` no longer catches a server
  Hangar gave up on, and `sum(mcp_hangar_mcp_server_up) == 0` can newly fire.
  `UPGRADE.md` says what to use instead. ([#1399](https://github.com/mcp-hangar/mcp-hangar/pull/1399))

### Removed

- **core:** `tool_access.rules` is no longer an accepted config key. The schema
  listed it beside `tool_access.mode`, but nothing ever read it, so a `rules:`
  block passed `mcp-hangar config check` and `HANGAR_CONFIG_STRICT=1`, loaded
  without a warning and restricted no tool. A config that still sets it, from a
  file or from `bootstrap(config_dict=...)`, now loads and logs
  `unknown_config_key` saying the key was never read; `HANGAR_CONFIG_STRICT=1`
  and `mcp-hangar config check` refuse it. Delete the key. Tool access is still
  set by the `tools:` allow and deny lists of a server, a group or a group
  member. See `UPGRADE.md` ([#1433](https://github.com/mcp-hangar/mcp-hangar/pull/1433))
- **core:** a group's `circuit_breaker.reset_timeout_s` is removed. It never had
  an effect: an open group circuit did not half-open once the timeout passed,
  because a group never asks its breaker whether to let a request through. The
  circuit still closes once `min_healthy` members are back in rotation. A config
  that still sets the key loads and logs a warning naming the group;
  `HANGAR_CONFIG_STRICT=1` and `mcp-hangar config check` refuse it.
  `McpServerGroup` no longer accepts `circuit_reset_timeout_s`. See `UPGRADE.md` ([#1413](https://github.com/mcp-hangar/mcp-hangar/pull/1413))
- **core:** a gateway no longer saves its groups' circuit breakers to the saga
  state store on shutdown, and bootstrap no longer tries to read them back. The
  read never restored anything. It ran before the groups were loaded, so every
  group has always started with a closed circuit, and it looked up one row for all
  groups rather than each group's own. A group's circuit now closes by itself once
  its members recover (#1383), so a circuit saved as open hours earlier would
  only have held traffic off a group that is healthy again. A group's circuit
  breaker stays local to one replica and one process.

  A `circuit_breaker` row an older version wrote stays in `saga_state`, and
  nothing reads or rewrites it. It is safe to leave it or delete it. The log
  events `circuit_breaker_saved`, `circuit_breaker_save_skipped` and
  `circuit_breaker_save_failed` are gone; `circuit_breaker_restored` never fired. ([#1414](https://github.com/mcp-hangar/mcp-hangar/pull/1414))

### Fixed

- **core:** a tool call held for approval no longer leaves an event loop, an idle
  thread and open file descriptors behind. The synchronous approval wait ran on an
  event loop kept per worker thread and closed only at interpreter exit, and every
  batch starts new worker threads, so nearly every held call left one loop, its
  selector's descriptors and its default-executor thread alive until the process
  exited. A gateway serving many approval-held calls grew its thread and
  descriptor counts without bound. Each wait, and the re-validation after it, now
  runs on a loop of its own that is shut down, with its executor thread joined,
  before the call continues. Hold, approve, deny, time out and re-validation behave
  as before. ([#1455](https://github.com/mcp-hangar/mcp-hangar/pull/1455))
- **core:** an in-memory store built on `SQLiteConnectionFactory` -- the
  metrics history store is one by default, when no persistence backend is
  selected -- now runs every use of its one shared connection, reads included,
  one thread at a time. The factory keeps a single connection for `:memory:`,
  because each new connection there is a new, empty database, and it handed that
  connection to every thread without taking its lock. On Python 3.12 and later,
  two threads on the connection could drive the same prepared statement. A
  `query()` then came back short, with `NULL` values, or failed with
  `InterfaceError: bad parameter or other API misuse`. On every version, a read
  could see a snapshot half written, and commit it halfway. `get_connection()`
  now holds a re-entrant lock for the caller's whole block on that connection,
  and `close()` waits for it. File-backed stores keep one connection per thread
  and are unchanged. ([#1448](https://github.com/mcp-hangar/mcp-hangar/pull/1448))
- **core:** an in-memory SQLite event store (`SQLiteEventStore(":memory:")`) no
  longer returns wrong results, or fails with `InterfaceError: bad parameter or
  other API misuse`, when threads read and append at the same time. The store
  keeps one connection for its whole life, and its reads used that connection
  without the lock its appends hold. On Python 3.12 and later two threads could
  then drive the same prepared statement, and a read came back short, with
  `NULL` values, or failed. On every version a read could run inside another
  thread's open append and return events that the append then rolled back.
  Every read on the shared connection now runs under the store's lock and
  returns fully fetched rows. File-backed stores open a connection per call and
  are unchanged. ([#1441](https://github.com/mcp-hangar/mcp-hangar/pull/1441))
- **core:** a front door's flat `tools/call` now runs the configured
  interceptors. It dispatched through a `BatchExecutor` it built for each call,
  with an empty interceptor pipeline, so a validator configured under
  `interceptors.validators`, such as `payload_size`, ran on `hangar_call` and did
  not run when the same tool was called by its flat name. The flat call now runs
  through the executor `hangar_call` runs, and a payload a validator refuses is
  refused with the same error on both paths. ([#1427](https://github.com/mcp-hangar/mcp-hangar/pull/1427))
- **core:** a configuration reload now applies the whole configuration and keeps
  the topology mode. A reload reset `tool_access.mode` to `egress` and applied
  only `mcp_servers`. On a `front_door` gateway, a caller with no tenant identity
  was then resolved by egress rules. `interceptors`, `ui_resources`,
  `headers.param_validation`, `resource_links` and `execution` kept their boot
  values, even when deleted from the file. A reload also removed the tool-access
  policies set at runtime, and between clearing the policies and registering them
  again it resolved calls against none. This held for every trigger:
  `POST /api/config/reload`, `hangar_reload_config`, SIGHUP and the file watcher.

  A reload now applies every one of those sections through the function startup
  uses, and a section deleted from the file goes back to its default. Every
  section, server and group is built and checked before any server is stopped,
  so a bad value refuses the reload and changes nothing. The groups, policies,
  withdrawals, pins and `header_exposure` blocks are replaced rather than cleared
  and registered again. The REST endpoint's stored policies are replayed after
  the file, as at startup; any other policy set at runtime is kept unless the
  file now defines the same scope. A group's inline members are no longer treated
  as removed servers. A file that changes `tool_access.mode` is refused with HTTP
  409 and changes nothing: the mode needs a restart. See `UPGRADE.md`. ([#1430](https://github.com/mcp-hangar/mcp-hangar/pull/1430))
- **core:** a remote server and discovery built with `HangarConfig` now take
  effect. The builder wrote a remote server's `url=` as `url`, but the gateway
  reads a remote server's address from `endpoint`, so the server booted with no
  address. `enable_discovery()` wrote `discovery.docker`, `discovery.kubernetes`
  and `discovery.filesystem`, but the gateway reads `discovery.enabled` and
  `discovery.sources`, so discovery never turned on. The builder now writes
  `endpoint`, and one `additive` source per requested discovery type.
  `Hangar.start()` now also starts discovery when the configuration enables it,
  from a file or from the builder, and `Hangar.stop()` stops it. Before, bootstrap
  built the orchestrator and nothing under the facade ran it.

  `build()` checks the result against the config schema and refuses a key the
  gateway does not read. The builder now refuses these, which it used to store
  and the gateway never read:

  - more than one `filesystem` directory, since the gateway keeps one source per
    type
  - `enable_discovery()` with no source
  - `mode="group"`
  - `mode="container"` without `image`, which the launcher refused only at start
  - an option the server's mode does not read
  - `set_intervals()`

  `to_dict()` no longer includes the facade's `max_concurrency`. ([#1434](https://github.com/mcp-hangar/mcp-hangar/pull/1434))
- **core:** a configuration passed to `bootstrap(config_dict=...)` is now applied
  the same way as the same document read from a file. The dict path skipped
  `tool_access.mode`, `execution`, `headers.param_validation`, `resource_links`,
  `interceptors` and `ui_resources`, and it skipped the config schema check. So a
  dict that asked for `front_door` came up in egress mode, and a dict's parameter
  validators never ran, with nothing logged. Both paths now go through one
  function, `apply_configuration`. Embedders and test harnesses that pass a dict
  now get every setting they pass, validators included. An unknown key in a dict
  now logs a warning, and `HANGAR_CONFIG_STRICT` makes it refuse to start, as for
  a file. A dict is now the whole configuration: it is no longer merged over
  `MCP_CONFIG` or `./config.yaml`. A dict with no `mcp_servers` section is refused
  the way a file is, where it used to boot the built-in example server. A dict
  that enables `config_reload`, or a call that passes both `config_path` and
  `config_dict`, is also refused. See `UPGRADE.md` ([#1421](https://github.com/mcp-hangar/mcp-hangar/pull/1421))
- **core:** the recovery saga's restarts now run with default settings. The saga
  scheduled its first restart 5s after a server degraded, and the server's own
  backoff after three failures is about 8s, so the server refused the restart.
  The refusal recorded nothing, nothing scheduled another restart, and the server
  stayed `degraded` until a call happened to start it. A restart the server
  refuses because its backoff has not elapsed is now scheduled again at the retry
  time the server reports, and the refusal does not count as one of the saga's
  attempts. The server's backoff stays the only clock that decides when a start
  may run. A server that keeps refusing, for example with a retry time of 0, is
  asked at most once a second and at most 20 times per attempt; after that the
  refusals count as a failed attempt, so the saga still gives up. As before, the
  saga gives up after `max_retries` failed restarts and leaves the server `dead`.
  A timer that shutdown cancels while it is firing no longer schedules anything
  after it. ([#1419](https://github.com/mcp-hangar/mcp-hangar/pull/1419))
- **core:** an aggregate no longer drops a domain event that another thread
  records while its events are being collected. `collect_events()` copied the
  pending events and then cleared the list, so an event appended in between was
  cleared without being returned, and nothing published it: no metric, saga,
  audit record or event store entry. The health worker and a recovery saga's
  scheduled restart do exactly that to the same server. In a stress test that
  recorded 20,000 events on one thread while another drained, the old code lost
  between 1,797 and 6,383 of them per run. Events are now drained one at a time,
  so none is lost. ([#1402](https://github.com/mcp-hangar/mcp-hangar/pull/1402))
- **core:** a task an upstream creates in answer to a front door's flat
  `tools/call` can now be polled. The flat call path never recorded who owned
  the task, so `tasks/get`, `tasks/cancel` and `tasks/update` answered "Task not
  found" to every caller, the one who created it included. With the SDK Hangar
  ships, the call failed before that, with `-32602`, because the upstream's task
  handle is not a tool result.

  The flat call now records the task's owner exactly as `hangar_call` does: the
  caller's tenant and principal, through the same code. It answers with the
  SEP-2663 task result (`resultType: "task"`), and its fields are the ones
  `tasks/get` serves. Any other caller's `tasks/*` on the task are refused as
  they are on the `hangar_call` path, with the same response. If the task cannot
  be recorded, the call fails the same way it does on `hangar_call`. ([#1403](https://github.com/mcp-hangar/mcp-hangar/pull/1403))
- **core:** a group's circuit breaker now opens after
  `circuit_breaker.failure_threshold` failures in a row, as configured, not after
  that many over the life of the process. A success, whether a call or a passing
  health check, never reset the count while the circuit was closed. Only
  `hangar_group_rebalance` did. So any long-lived group that saw an occasional
  member failure eventually opened its circuit, even with every member healthy.
  An open circuit still closes only once `min_healthy` members are back in
  rotation ([#1397](https://github.com/mcp-hangar/mcp-hangar/pull/1397))
- **core:** shutdown now cancels the commands that sagas scheduled on a timer.
  `SagaManager.cancel_all_scheduled_commands()` existed and nothing called it, so
  a recovery retry armed before shutdown could fire during it and start a server
  that was being stopped. `ServerLifecycle.shutdown` cancels them first, and
  `ApplicationContext.shutdown` cancels again once its workers have stopped.

  Shutdown also stops the background loops that bootstrap starts for the fleet
  writer and the fleet projection, which nothing stopped before.
  `SqliteBackend.close()` no longer leaves a loop running for every adapter it
  closes, and a loop whose owner is dropped without `close()` now stops when the
  owner is garbage-collected. `MetricsSnapshotWorker.stop()` now ends its thread
  at once, not up to one interval later. ([#1407](https://github.com/mcp-hangar/mcp-hangar/pull/1407))
- **core:** `hangar_status` answered with one replica's view in a shape that read
  as the fleet's. Under session affinity two calls can reach two replicas, so an
  operator saw the fleet "recover" or "collapse" between calls when they had
  only reached a different pod. `hangar_status` and `hangar_health` now say which
  replica answered. Both carry `replica` (`instance_id`, `uptime_seconds`,
  `uptime`), `scope: "replica"` and a `scope_note`. `instance_id` is the same
  identity the management lease, the peer event tailer and `GET /system` use. The
  rendered dashboard opens with `Answered by replica: <id>` and labels its uptime
  `Replica uptime`. The two tools also read one snapshot now, so from the same
  replica they agree. `hangar_health` previously left hot-loaded servers out of
  `mcp_servers.total` and `by_state`, and it now counts them, as `hangar_status`
  always did. Existing fields are unchanged; `summary.uptime` and
  `summary.uptime_seconds` remain as the answering replica's uptime. For a
  fleet-wide view, query the per-replica metrics in Prometheus. ([#1391](https://github.com/mcp-hangar/mcp-hangar/pull/1391))
- **core:** the `hangar_status` dashboard drew a group in the server table, so a
  group's state (`healthy`, `partial`, `inactive`) fell through to `[?]`, and a
  server that was starting (state `initializing`) did too. Server states are a
  lifecycle and group states are availability computed from the members; they
  are two vocabularies and stay two. The dashboard now has a server section
  (indicator, id, state, note) and a separate group section (id, state, healthy
  members, circuit open or closed). Every server state, `dead` included, has an
  indicator, and `initializing` shows as `[STARTING]`. The frame is sized to its
  content, so every line has the same width and the right border closes. A name
  too long for its column ends in `…` instead of being cut into something that
  looks like a different id. In the structured result, `groups[].indicator` now
  comes from the group vocabulary (`[HEALTHY]`, `[PARTIAL]`, `[INACTIVE]`,
  `[DEGRADED]`) and each group gains `circuit_open`. `hangar_list` and
  `hangar_details` are unchanged: they return each vocabulary as it is. ([#1412](https://github.com/mcp-hangar/mcp-hangar/pull/1412))
- **core:** a group's `healthy_count` counts the members that are `ready` and in
  rotation. It counted every member in rotation that was not dead, `cold` ones
  included, so a group could report `healthy_count: 3` with `is_available: false`
  and its circuit open. Rotation size is now its own field,
  `members_in_rotation_count`, on `GET /api/groups` and `GET /api/groups/{id}`,
  `hangar_details`, `hangar_group_list`, `hangar_list`, `hangar_start`,
  `hangar_group_rebalance`, `hangar_status`, `hangar_health` and
  `hangar_metrics`. `hangar_status` and `hangar_health` report `healthy_members`
  from the same count, so all of them agree about one group at one instant.

  What the group decides is unchanged: `is_available`, the group state and the
  `min_healthy` rule that closes an open circuit still count the members in
  rotation that are not dead. A group whose members were reaped for being idle
  still routes, and the next call through it starts a member, but it now reports
  `healthy_count: 0` until one does. `UPGRADE.md` says what to read instead. ([#1417](https://github.com/mcp-hangar/mcp-hangar/pull/1417))
- **core:** a passing health check now returns a group member to rotation. A
  member driven out by consecutive failures used to stay out through passing
  health checks, traffic and time, until someone ran `hangar_group_rebalance` or
  restarted the process. `GroupRebalanceSaga`, which turns `HealthCheckPassed`
  into `report_success()`, never found the member's group on the path `serve`
  runs. The servers are loaded before the saga exists, so no member was
  registered with it, and it was handed the context's groups while those were
  still an empty dict. It now reads a member's groups from the live groups
  mapping.

  Health events now reach the group, so a failing health check or a failed
  restart counts against a member. A stop does not: idle reaping,
  `hangar_stop`, reload and unload all leave a member in rotation and the
  group's circuit untouched. One failing health check counts once, even when it
  also degrades the server. Separately, a group's circuit breaker, which only
  `hangar_group_rebalance` ever closed, now closes once `min_healthy` members are
  back in rotation ([#1383](https://github.com/mcp-hangar/mcp-hangar/pull/1383))
- **cli:** `mcp-hangar pin` now honours `--quiet`, `MCP_LOG_LEVEL` and the
  config file's `logging.level`. It never set up logging, so every stdio-client
  `[info]` and `[debug]` line printed around its two or three lines of output and
  none of the three controls changed that. It now resolves its log level through
  the same function as `serve`, in the same order: `--log-level` (new on `pin`),
  else `MCP_LOG_LEVEL`, else `logging.level`, else INFO.

  `--quiet`, before or after `pin`, lets through log errors only and drops the
  lines that just confirm success ("every pinned tool still matches its pin.",
  "pinned <server>: N tool(s)" and the backup note). Digests, drift and servers
  that could not be asked always print; so does `--json`. The answer goes to
  stdout, and log output and usage errors go to stderr, so
  `mcp-hangar pin --check >report 2>/dev/null` keeps the drift report. Usage
  errors (no such file, invalid YAML, unknown `--server`) used to print on stdout.
  Exit codes are unchanged.

  The `watchdog package not installed` debug line no longer prints on every CLI
  invocation (`--help` and `pin` included), where it fired at import and no log
  level could suppress it. It now logs when config hot reload starts and has to
  fall back to polling, which is the only time it applies. ([#1385](https://github.com/mcp-hangar/mcp-hangar/pull/1385))

### Security

- **security:** a truncated result's continuation now answers only the caller
  whose `hangar_call` produced it (GHSA-pfrp-gjcw-mxq3). With response truncation
  on, the rest of a truncated result was cached under its continuation id alone.
  `hangar_fetch_continuation` returned it and `hangar_delete_continuation` deleted
  it for any caller that presented the id, and the INFO `result_truncated` log
  line printed the id in full.

  - The cache records the tenant and principal of the caller with the payload, in
    both the memory and the Redis backend. A fetch or delete from any other caller
    gets the same answer as an id that does not exist. That includes another
    principal in the same tenant, and a caller with no tenant.
  - A tenant-scoped `tool:invoke` grant, which the continuation tools accept, now
    reaches only that caller's own continuations.
  - No log line carries a continuation id's random suffix. `result_truncated`
    logs `batch_id` and `call_index`, and the cache and continuation tools log
    `continuation_ref`, the id without its suffix. A fetch or delete of another
    caller's continuation logs a `continuation_owner_mismatch` warning.
  - With auth off, the caller that makes the call and the caller that fetches
    both have no identity, and continuations work as before.
- **security:** `enforcement_mode: block` and `enforcement_mode: quarantine` now
  stop a server that serves a tool outside its declared
  `capabilities.tools.expected_tools` (GHSA-j393-8j4v-v73r). Before, block mode
  found the drift only after the start had completed. The server was marked
  `dead`, but the call that started it still invoked the tool it asked for,
  undeclared tools included, and the upstream process was left running. A tool
  that appeared after the start was not checked at all. Quarantine, documented to
  stop a server serving new requests, did not act on the drift either: it served
  the server as `alert` does.

  In both modes the start that finds the drift now fails with
  `CapabilityBlockedError`. Its connection is closed, the server goes to `dead`
  for a capability block without a `McpServerStarted` event, and the
  `CapabilityViolationDetected` event is kept. Quarantine also records
  `McpServerCapabilityQuarantined`. No call starts the server again: every later
  call to any of its tools is refused, and a group does not put it in rotation. A
  tool that appears after the start, through a refresh or `tools/list_changed`,
  blocks the server the same way at its next call. Prompts, resources and task
  relays to the server are refused as well. A deliberate start, such as
  `hangar_start`, checks the tools again. `alert` mode is unchanged.
- **security:** a `hangar_call` that names a group member by its server id is now
  governed by the member's group as well (GHSA-9mfg-mfwg-7cvr). Before this fix,
  naming the member instead of the group ran the call as if the member were a
  standalone server. The group's `tools:` policy, the per-member `tools:` in the
  group spec, and any withdrawal or digest pin declared on the group were not
  applied. A tool the operator denied, withdrew or pinned on the group ran when a
  caller named a member. The `egress` mode, the default, was affected with auth
  off, and with auth on for any principal holding `tool:invoke`. `front_door` was
  not affected.

  A call that names a member is still sent to that member and never through the
  group's member selection. For each group that owns the member, it is now
  checked the way a call naming that group and routed to that member is checked:

  - the group's policy, the member's policy in the group spec, and the caller's
    tenant policy;
  - a withdrawal on the group, for every tenant or for the caller's tenant;
  - a digest pin on the group, enforced in the group's `digest_enforcement` mode.

  The member's own server-level policy, withdrawals and pins still apply too, as
  they did before. The re-check after an approval hold asks the same question. A
  server that is a member of several groups is governed by all of them, and deny
  wins: a tool any one of them denies, withdraws or pins to another digest is
  refused. A call that names a group is unchanged, and so is a server that is in
  no group.

  The same advisory covers two more gaps in how `hangar_call` scopes governance.

  Approval lists are now read with the same scope as the access policy. Before,
  the approval gate read only the `approval_list` of the server a call named, and
  asked without the caller's tenant. The following never held a call:

  - a group's `approval_list`, whether declared on the group or on a member in
    the group spec;
  - a tenant's `approval_list` under `tool_access.member.<tenant>`;
  - in `front_door`, any approval list at all. Asked without a tenant, the
    resolver gives the no-identity answer, which requires no approval.

  A tool on any approval list that applies to the call now needs approval. The
  first list that applies supplies the timeout and channel. Approval routed by an
  L7 egress policy's `requireApproval` is unchanged.

  The re-check after an approval hold now includes withdrawal. A tool withdrawn
  while a call waited for approval used to run once the call was approved. That
  covers a withdrawal on the server, on a group that owns it, for every tenant or
  for the caller's tenant, by config reload or at runtime. The call is now refused
  with `ToolWithdrawnError`, as it would have been before the hold.
- **security:** Hangar now closes an upstream's transport client whenever it
  stops holding it (GHSA-6fp8-g5qw-73g7).

  A failed start used to leave the client it created open: for a stdio upstream a
  child process and its pipes, for a remote upstream an HTTP client. A successful
  start, such as a restart of a server that health checks had degraded, replaced
  the server's client without closing the old one. Both accumulated for the life
  of the gateway, so process, file-descriptor and connection counts grew with each
  failed start and each restart.

  A failed start now closes its client on every failure path, whether it leaves
  the server `degraded` or `dead`: a failed handshake, a failure while collecting
  startup diagnostics, and a failure after the upstream was launched but before
  its client was ready. A call that revives a `dead` server closes every client
  but the one it keeps. A successful start closes the client it replaces. A close
  that fails is logged by its exception type and does not replace the start's own
  error.
- **security:** a tool call's events are no longer lost when another writer
  appends to the same server's stream at the same moment (GHSA-4wc3-66v8-968j).
  Appending a batch at the end of a stream took two steps: read the stream's
  version, then append at that version. A concurrent tool call, the health-check
  or gc worker, or another replica could write in between. The append then
  failed with a concurrency conflict. The batch was neither stored nor handed to
  the metrics, audit, security and enforcement handlers. A tool call that had run
  on the upstream was reported to the caller as failed.

  Each event store now assigns the next version inside the write:

  - the in-memory store, under its lock;
  - SQLite, in one `BEGIN IMMEDIATE` transaction, which also holds across
    processes sharing the file;
  - PostgreSQL, in a single `INSERT ... ON CONFLICT DO UPDATE` statement, which
    holds across replicas sharing the database.

  A third-party `IEventStore` inherits a new `append_at_end` method that retries
  a bounded number of times. If it still loses, the batch is handled like any
  other store failure: it is delivered to handlers and logged as
  `event_persistence_failed`, not dropped.

  A caller that passes an explicit expected version still gets
  `ConcurrencyError` on a real conflict. On SQLite, a conflict between two
  processes is now reported that way too, instead of as a unique-constraint
  error.

  Publishing a command's events can still fail after the command ran. That no
  longer changes the command's outcome. The failure is logged as
  `event_publish_failed` and counted in
  `mcp_hangar_errors_total{component="event_publish"}`, and the tool call's result
  stands.

  The event-sourced auth store (`auth.storage.driver: event_sourcing`) had the
  same pattern:

  - Assigning or revoking a role read the principal's version just before
    appending. A concurrent change to the same principal could fail the
    assignment or revocation with a concurrency conflict. Role changes are now
    appended at the end.
  - An API-key revocation or rotation that loses a race to another change of the
    same key is now decided again on the key's current state, up to 16 times. A
    revocation lands. A rotation of a key that was revoked in the meantime is
    refused, and no new key is stored.
  - A revocation no longer reports a key as missing while the key index is being
    built, or when the key was created through another replica sharing the event
    store.

  In none of these cases was a change applied without its event being stored.
  Each failure was reported to the caller.
- **security:** a failed start of a stdio upstream now returns promptly and
  stops the process it launched (GHSA-3vqv-89q2-8m26). When the start failed
  while the upstream was still running, building the error's diagnostics read the
  process's stderr until it closed, which happened only when the process exited.
  The starting thread waited there, the server stayed `initializing`, and callers
  waiting on the start timed out.

  The start error now carries only the stderr the stdio client captured, and a
  failed start closes the client it launched, so the upstream no longer runs on
  after it. When an upstream's stdout closes, Hangar collects its stderr for at
  most one second rather than until the pipe closes, and fails the calls that
  were waiting on it.

## [2.19.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.19.0...v2.19.1) (2026-09-12)

### Removed

- **core:** `mcp_hangar.server.api.sessions.is_session_suspended()` is removed.
  Nothing in Hangar called it, and a helper that looked like the suspension
  check while no request path used it is how session suspension went
  unenforced (GHSA-fhwh-fmq2-7m5c). Calls are refused through
  `mcp_hangar.server.session_guard`, and the registry itself is
  `get_session_suspension_registry()`. ([#1376](https://github.com/mcp-hangar/mcp-hangar/pull/1376))

### Security

- **security:** traces, the security log and the Langfuse integration no longer
  carry the text of a failed tool call, and Hangar no longer forwards W3C
  baggage upstream (GHSA-qwq2-7g49-jxc6).

  A failed `batch.call.<tool>` span used to take the call's error message as its
  status description. Every other Hangar span recorded an escaping exception as
  an `exception` event, message and stacktrace included, and the SDK set its
  status description to `"<type>: <message>"`. That message can hold what an
  upstream tool returned. Hangar's spans now end in ERROR with an empty status
  description and a bounded `error.type`: the exception's class name, or the
  upstream's JSON-RPC error code. The `exception` event is still recorded, but
  its only attribute is `exception.type`, with no `exception.message` and no
  `exception.stacktrace`. A type that does not look like a class name or a code
  is recorded as `_OTHER`. The caller still gets the full error, and the event
  store and `/ws/events` still keep `error_message`.

  The security log now carries `error_type` instead of the error message for a
  failed tool call, and no error text for repeated health-check failures. The
  `health_check_failed` warning now logs the failure's `error_type` instead of its
  text. The Langfuse integration sends a failed call's error type instead of its
  message, in the span output, the status message and the `tool_success` score
  comment. It still sends tool arguments and results.

  An upstream JSON-RPC error whose `code` is not an integer is now recorded with
  `error_type` `_OTHER`, OpenTelemetry's value for an unclassifiable error.
  Before, `error_type` held the value sent, or `unknown` when there was no
  `code`. The `error_type` stored in the event store for such errors changes
  accordingly.

  Hangar now propagates only `traceparent` and `tracestate`. It no longer reads
  `baggage` from an inbound carrier, and no longer sends any upstream, over HTTP
  or stdio. That includes baggage that host instrumentation attached to the
  context and a `baggage` key in a request's `_meta`. Before, HTTP forwarded
  entries whose keys started with `hangar.`, which any caller could write, and
  stdio forwarded every entry.

  `scrub_baggage_for_tenant` is removed from `mcp_hangar.observability`, with no
  replacement. If you call it, delete the call. There is nothing to do instead:
  Hangar forwards no baggage.
- **security:** a suspended session is now refused (GHSA-fhwh-fmq2-7m5c).
  `POST /api/sessions/{id}/suspend` answered 200 and replicated the suspension to
  every replica, but no request path read it, so the session went on calling
  tools. The earlier note that a suspended session "is now refused by every
  replica" was not true until this release.

  A request is now refused when the caller carries a suspended session id. It is
  refused before any validation, authorization, cold start or upstream call. This
  covers:

  - `hangar_call`, every other `hangar_*` tool including the continuation tools,
    and a front door's flat tool calls;
  - `tasks/get`, `tasks/cancel` and `tasks/update`;
  - on a front door, the prompt, completion, resource and subscription methods
    that reach an upstream.

  Every replica that has read the suspension refuses it.

  A caller carries a session id from one of two sources. One is the session-id
  claim of a verified OIDC token: `sid` by default, or the claim named by
  `auth.oidc.session_id_claim`, per issuer if needed. A header cannot replace it.
  The other is an `x-session-id` header, and only from a peer listed in
  `MCP_TRUSTED_PROXIES`.

  Not covered:

  - a caller with no session id, which has nothing to match;
  - stdio sessions;
  - deployments with auth disabled;
  - `tools/list`, the REST API and `/ws/events`.

  Hangar now starts uvicorn with its forwarded-header handling off, so
  `MCP_TRUSTED_PROXIES` alone decides which peer may forward a client address.
  The client address is now the rightmost forwarded entry that is not a trusted
  proxy, not the leftmost one, which the client can write. `FORWARDED_ALLOW_IPS`
  is no longer read. `UPGRADE.md` covers both changes.

## [2.19.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.18.2...v2.19.0) (2026-09-12)

### Added

- **core:** the CEF, LEEF, JSON-lines and syslog audit output now prints the
  caller's tenant, which the records have carried since #1342, so a SIEM can
  tell tenants apart. CEF prints it as `cs6` with `cs6Label=TenantID`, LEEF as
  the custom attribute `tenantID`, JSON-lines as `tenant_id`, and syslog as the
  `tenant` parameter of the `mcp@49152` structured data. Each sits beside the
  session field and is escaped by that format's existing rules. A record with no
  tenant, or an empty one, prints no tenant field, so its line is unchanged. ([#1349](https://github.com/mcp-hangar/mcp-hangar/pull/1349))
- **core:** Hangar now bounds the length of the values it records. Span
  attributes on Hangar's own tracer provider are cut at 256 characters, and so
  are span event and link attributes, including an exception's message and
  stack trace. Attributes of OTLP audit records sent through Hangar's own logger
  provider are cut at 256, a string in a structured-log record at 2048, and a
  free-text field of a domain event, such as `error_message`, `reason` or
  `reasons`, at 4096. A cut value ends with `…[truncated N]`, and the marker
  counts toward the limit. Span attributes are the exception: the OpenTelemetry
  SDK cuts them and adds no marker. Log records are cut after secrets are
  redacted, and a domain event is cut once, when it is constructed, so the event
  store, `/ws/events`, the audit trail and the logs all hold the same value. Set
  `MCP_SPAN_ATTRIBUTE_LENGTH_LIMIT`, `MCP_AUDIT_ATTRIBUTE_LENGTH_LIMIT`,
  `MCP_LOG_FIELD_LENGTH_LIMIT` or `MCP_EVENT_TEXT_LENGTH_LIMIT` to change a
  limit. `OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT`,
  `OTEL_LOGRECORD_ATTRIBUTE_VALUE_LENGTH_LIMIT` and
  `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT` win over Hangar's span and audit variables
  when set. A tracer or logger provider registered before Hangar starts is not
  reconfigured. ([#1350](https://github.com/mcp-hangar/mcp-hangar/pull/1350))
- **core:** OTLP audit log export can now be turned off without turning off
  tracing. Set `observability.audit.enabled: false` in the config file, or
  `MCP_AUDIT_EXPORT_ENABLED=false` in the environment; the environment variable
  wins over the file. The default is `true`, so an OTLP endpoint set explicitly
  (`OTEL_EXPORTER_OTLP_ENDPOINT` or `observability.tracing.otlp_endpoint`) still
  turns audit export on, as it has since #1318. Switched off, Hangar builds no
  audit log pipeline and exports no audit records over OTLP, so the caller
  identities they carry are not sent. Trace export, the in-process audit trail
  and the compliance feed selected by `MCP_COMPLIANCE_FORMAT` are unaffected. ([#1341](https://github.com/mcp-hangar/mcp-hangar/pull/1341))

### Changed

- **core:** resource attributes set through the standard OpenTelemetry
  environment now win over Hangar's own on exported traces.
  `OTEL_RESOURCE_ATTRIBUTES=deployment.environment=prod` now exports `prod`
  instead of `development`; `MCP_ENVIRONMENT` (default `development`) still
  applies when the environment sets none. The service name comes from
  `OTEL_SERVICE_NAME`, then `service.name` in `OTEL_RESOURCE_ATTRIBUTES`, then
  `observability.tracing.service_name` in config.yaml, then `mcp-hangar`. One
  behaviour change: a `service.name` in `OTEL_RESOURCE_ATTRIBUTES` used to be
  overridden and now beats the one in config.yaml. A server started by Hangar's
  bootstrap now reports `service.instance.id` as the instance identity that domain
  events carry in `produced_by`, instead of a random id from the OpenTelemetry SDK,
  unless `OTEL_RESOURCE_ATTRIBUTES` sets one ([#1324](https://github.com/mcp-hangar/mcp-hangar/pull/1324))
- **core:** the trace exporter honours the standard OTLP exporter configuration
  instead of overriding it. `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL` or
  `OTEL_EXPORTER_OTLP_PROTOCOL` selects the exporter: `grpc`, the default, or
  `http/protobuf`. Any other value, or a missing exporter package, adds no OTLP
  exporter and logs the reason. `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` now takes
  effect and beats `OTEL_EXPORTER_OTLP_ENDPOINT`. `observability.tracing.otlp_endpoint`
  in config.yaml is still used when neither is set, and the environment still
  beats it, as before. `OTEL_EXPORTER_OTLP_INSECURE` and
  `OTEL_EXPORTER_OTLP_TRACES_INSECURE` are honoured. A scheme-less gRPC endpoint
  such as `collector:4317` therefore now uses TLS, as the OpenTelemetry SDK
  defaults; write `http://collector:4317`, or set one of those to `true`, to keep
  plaintext. `https://` always uses TLS, and the default `http://localhost:4317`
  stays plaintext ([#1321](https://github.com/mcp-hangar/mcp-hangar/pull/1321))

### Removed

- **core:** four metrics that nothing has written to since #1002 are no longer
  exposed: `mcp_hangar_behavioral_deviations_total`,
  `mcp_hangar_tool_schema_drifts_total`, `mcp_hangar_detection_rule_matches_total`
  and `mcp_hangar_enforcement_actions_total`. Each was a `# TYPE` header with no
  sample, which reads to a dashboard exactly like a signal that is working and
  quiet; the features that would feed them -- anomaly detection, behavioural
  profiling and schema-drift detection -- are not shipped. `Metrics` is gone from
  `mcp_hangar.observability` with them: a table of metric-name constants that
  nothing read, seven of whose ten entries named no real family. The test meant
  to catch all four now counts only reads that reach the metrics module, and no
  longer counts the registration list as one -- either hole alone had kept it
  green ([#1261](https://github.com/mcp-hangar/mcp-hangar/pull/1261))

### Fixed

- **core:** the `domain_event` log line no longer carries the whole event.
  `LoggingEventHandler` wrote `event.to_dict()` into every line, so at the
  default INFO level the structured log held each event's `identity_context`
  and its free-text fields, such as error messages and reasons.
  `ToolInvocationFailed`, `McpServerDegraded` and `HealthCheckFailed` did so at
  WARNING. The `domain_event` line now carries only `event_type`, `event_id`,
  `mcp_server_id`, `tool_name`, `error_type`, `tenant_id` and `correlation_id`,
  each only when the event has it, at the same level as before. The full event
  is logged in a separate `domain_event_detail` line at DEBUG, built only when
  DEBUG is enabled. Consumers that parse event payloads from INFO or WARNING
  lines must enable DEBUG or read the event store. The event store, the audit
  trail and the security log are unchanged. ([#1345](https://github.com/mcp-hangar/mcp-hangar/pull/1345))
- **core:** audit records now carry caller identity and tenant. The audit event
  handler read identity keys that the identity context never produces, so no
  OTLP audit record carried a caller id, a user, a session or a tenant, and the
  CEF, LEEF, JSON-lines and syslog exporters never received a user or a session.
  Audit records now carry `mcp.caller.id` (the user id, or the agent id when
  there is no user), `mcp.user.id`, `mcp.session.id` when the identity has a
  session, and the tenant as `mcp.caller.tenant_id`, beside `mcp.caller.type`.
  The compliance exporters receive the user and the session. `mcp.caller.roles`
  is still not emitted, because a call's identity carries no roles. A failed
  call's `mcp.tool.duration_ms` is now the call's duration instead of 0.0. The
  audit resource is now built as the trace resource is, so it carries the same
  `service.instance.id`, `service.version` and `deployment.environment`, with
  the same precedence. With no identity (auth off), records are unchanged. ([#1346](https://github.com/mcp-hangar/mcp-hangar/pull/1346))
- **core:** the OTLP audit log exporter always sent plaintext gRPC, even where
  the trace exporter used TLS for the same endpoint, and it ignored the standard
  exporter variables. It now resolves them as the trace exporter does, for the
  logs signal. A scheme-less audit endpoint such as `collector:4317` therefore
  now uses TLS; write `http://collector:4317`, or set
  `OTEL_EXPORTER_OTLP_LOGS_INSECURE` or `OTEL_EXPORTER_OTLP_INSECURE` to `true`,
  to keep plaintext. `https://` always uses TLS.
  `OTEL_EXPORTER_OTLP_LOGS_ENDPOINT` now beats `OTEL_EXPORTER_OTLP_ENDPOINT`, and
  `OTEL_EXPORTER_OTLP_LOGS_PROTOCOL` or `OTEL_EXPORTER_OTLP_PROTOCOL` selects
  `grpc`, the default, or `http/protobuf`. Any other protocol, or a missing
  exporter package, builds no audit log pipeline and logs the reason, and audit
  records then go to the structured log. What turns audit export on is
  unchanged: `OTEL_EXPORTER_OTLP_ENDPOINT` or `observability.tracing.otlp_endpoint`.
  The audit endpoint is no longer written to the log ([#1333](https://github.com/mcp-hangar/mcp-hangar/pull/1333))
- **core:** An invalid `OTEL_TRACES_SAMPLER_ARG` no longer turns tracing off.
  With `OTEL_TRACES_SAMPLER=traceidratio` or `parentbased_traceidratio`, a
  ratio outside 0 to 1, or one that is not a number, made tracing
  initialization fail with a single `tracing_initialization_failed` error, and
  the process then ran with no tracing at all. Now Hangar logs one
  `tracing_sampler_arg_invalid` warning that names the variable and its value,
  samples every trace (ratio 1.0, the value when the variable is unset), and
  keeps tracing on. A non-numeric value already fell back to 1.0, but without
  a warning. Valid values behave as before.

  Hangar now logs `tracing_initialized` once, listing the exporters it actually
  attached, for example `exporters=["otlp_grpc", "console"]`. It used to log
  the event twice: once with a count of exporters, and once with only the
  service name. The line names no endpoint and no headers ([#1323](https://github.com/mcp-hangar/mcp-hangar/pull/1323))
- **core:** every tool call through `hangar_call` or a projected tool was
  counted twice: `InvokeToolHandler` observed it, and `MetricsEventHandler`
  observed it again from the call's `ToolInvocationCompleted` or
  `ToolInvocationFailed` event. `mcp_hangar_tool_calls_total`,
  `mcp_hangar_tool_call_errors_total` and the count of
  `mcp_hangar_tool_call_duration_seconds` now move by one per call, so every
  call-volume series halves after upgrading. Review any alert or dashboard
  threshold on call volume that was tuned against the doubled series. A failed
  call now carries one `error_type`: the event's value (`OSError`, a JSON-RPC
  code, `tool_error`) when the upstream was reached, the exception class
  (`ToolNotFoundError`, `EgressPolicyDeniedError`) when it was not. The
  `ToolInvocationError` series that duplicated upstream failures stops growing.
  The latency histogram now holds only the upstream round trip; the dropped
  second observation also timed policy checks and cold starts ([#1309](https://github.com/mcp-hangar/mcp-hangar/pull/1309))
- **core:** With the OpenTelemetry SDK installed, audit records for tool calls
  and server state changes were dropped. Nothing registered a logger provider,
  so the OTLP audit exporter handed every record to the API's placeholder, and
  the structured-log fallback was skipped as well. Now, when an OTLP endpoint is
  configured, Hangar registers its own logger provider with a batch processor and
  an OTLP log exporter, and sends audit records to that endpoint. An endpoint set
  only in the config file (`observability.tracing.otlp_endpoint`) now turns audit
  export on, as `OTEL_EXPORTER_OTLP_ENDPOINT` already did, and
  `observability.tracing.enabled: false` does not turn it off. When another
  component registered a logger provider first, Hangar sends its records through
  that one and never replaces, flushes or shuts it down. Without the SDK, or with
  no provider registered, audit records now go to the structured log instead of
  nowhere. Failed export batches are counted in
  `mcp_hangar_otlp_audit_export_failures_total`, and shutdown waits at most 5
  seconds (`AUDIT_LOG_SHUTDOWN_TIMEOUT_S`) for records still pending. This is
  verified as far as Hangar's own export pipeline; that a collector receives the
  records is not yet verified end to end ([#1318](https://github.com/mcp-hangar/mcp-hangar/pull/1318))
- **core:** Hangar no longer claims a tracer provider that the host application
  registered first. It used to build its own anyway, attach its exporters to it
  and log `tracing_initialized`, although the OpenTelemetry API had refused to
  register it ("Overriding of current TracerProvider is not allowed"), so those
  exporters never received a span. Before that point, or wherever Hangar's own
  init never ran, as when it is embedded, it handed out no-op tracers and
  propagated no `traceparent`, even under the host's active span. Now Hangar
  builds no exporters in that case, logs `tracing_external_provider_in_use`, and
  sends its spans and trace context through the host's provider, which it leaves
  to the host to shut down. Tracing disabled in configuration, by
  `observability.tracing.enabled: false` or `MCP_TRACING_ENABLED=false`, keeps
  Hangar's spans and trace context off even when another provider is registered.

  With `MCP_TRACING_CONSOLE` on, spans are now written to stderr. They went to
  stdout, which on the stdio transport is the JSON-RPC stream.

  `shutdown_tracing` now returns within 5 seconds (`TRACING_SHUTDOWN_TIMEOUT_S`)
  when the collector is unreachable, instead of waiting out the OTLP export
  timeout, and logs `tracing_shutdown_timed_out`; spans not exported by then are
  dropped. Calling `init_tracing` after a shutdown now returns False and logs
  `tracing_init_refused` with `reason=already_shut_down`, instead of building a
  provider that could never be registered ([#1311](https://github.com/mcp-hangar/mcp-hangar/pull/1311))
- **core:** the CLIENT span of an upstream call now ends in ERROR, with a
  bounded `error.type`, when the upstream answered with a failure. Over HTTP the
  span closed once the request was sent, so an HTTP error status, a terminated
  session, a response that was not JSON, and a JSON-RPC error in the body or in
  an SSE event all left it UNSET, and so did a rejected notification. Over stdio,
  a JSON-RPC error or a tool result with `isError: true` left it UNSET as well.
  `error.type` takes the mcp SDK's server-side values: `http_<status>` for a
  status failure (`http_404` for a terminated session), the JSON-RPC error code as
  a string, `tool_error` for `isError: true`, and otherwise the exception's class
  name, such as `JSONDecodeError` for a response that is not JSON or `ReadTimeout`
  and `ConnectError` for a transport failure. No message or body text is recorded.
  What a call returns or raises, and how it retries, is unchanged ([#1320](https://github.com/mcp-hangar/mcp-hangar/pull/1320))
- **core:** the `approval_gate.check` span's `approval.result` now says
  `approved` when a human granted the hold and the dispatch re-check confirmed
  it, and `unavailable` when an L7 egress policy requires approval for the tool
  but no approval gate is configured, a call that is still refused at dispatch.
  Both used to read `not_required`, so a human-approved call looked like one that
  never needed approval. `not_required` now means no approval was asked for, and
  the refusal values (`approval_denied`, `approval_timeout`, `ApprovalGateError`,
  `ApprovalDenied`, `revalidation_failed`) are unchanged. Which calls are allowed
  or refused is unchanged ([#1322](https://github.com/mcp-hangar/mcp-hangar/pull/1322))
- **core:** the `concurrency.acquire` span of a batch call now covers only the
  time spent waiting for a free global and per-server concurrency slot, and ends
  as soon as the slots are held. It used to stay open until the tool invocation
  and every retry had finished, so a slow tool looked like a long wait for
  capacity even when slots were free. The `invoke_with_retry` and
  `command.send.InvokeToolCommand` spans are now children of `batch.call.<tool>`
  instead of `concurrency.acquire`. The slots are still held until the invocation
  returns, and `concurrency.wait_ms` and the other span attributes are unchanged ([#1319](https://github.com/mcp-hangar/mcp-hangar/pull/1319))
- **core:** failures Hangar catches and carries on from now end their span as
  ERROR, with `error.type` set to the exception's class name. Six fault barriers
  recorded the exception but left the span's status UNSET, so a trace showed the
  failed operation as a success: an event handler or hook subscriber that raised
  (`event.publish.<Event>`, `event.publish_hook.<phase>`), a failed event store
  write (`event_store.append`), a failed discovery cycle (`discovery.cycle`), a
  discovered server whose registration raised (`discovery.process_mcp_server`),
  and a failed cold start in a batch call (`mcp_server.cold_start`). On a span
  several handlers share, the first failure sets `error.type` and a later
  success does not clear it. Nothing else changes: events are still delivered
  when the store write fails, discovery still counts and skips as before,
  `discovery.result` and `cold_start.result` keep their values, and the batch
  call still returns the same cold-start refusal. A refusal is not an error, so
  a control plane that rejects a discovered server still leaves its span UNSET ([#1331](https://github.com/mcp-hangar/mcp-hangar/pull/1331))
- **core:** an HTTP upstream now receives, in `params._meta`, the `traceparent`
  of the CLIENT span Hangar opens for that request, the same span the
  `traceparent` header names, as over stdio. `_meta` was filled in before that
  span opened, so it named the span that called into Hangar, or, when there was
  none, carried no `traceparent` at all while the header did. HTTP notifications
  are corrected the same way. While tracing is active, a `traceparent` already in
  the caller's `_meta` is replaced by that span's rather than forwarded ([#1317](https://github.com/mcp-hangar/mcp-hangar/pull/1317))
- **core:** each `hangar_call` invocation now shows up in a trace backend under
  the request that made it: remote caller, the `tools/call hangar_call` server
  span, `hangar_call`, `batch.execute`, then `batch.call.<tool>`. The
  `batch.call.<tool>` span used to hang directly off the caller's span named in
  `_meta.traceparent`, skipping `hangar_call` and `batch.execute`, and without a
  valid `traceparent` it started a trace of its own. A `traceparent` in the
  legacy `call.metadata` that names a different trace is now attached to
  `batch.call.<tool>` as a span link instead of becoming its parent. Span names
  and attributes are unchanged ([#1316](https://github.com/mcp-hangar/mcp-hangar/pull/1316))
- **core:** `/metrics` put every counter's `# HELP` and `# TYPE` on a family
  that has no samples. The header lines said `mcp_hangar_tool_calls` while the
  samples said `mcp_hangar_tool_calls_total`, so Prometheus stored the type and
  help text under a name that never returns a value and nothing under the one
  anyone queries: Grafana's metric browser showed all 48 counters untyped and
  undocumented, and `/api/v1/metadata` had no answer for them. The header lines
  now name `..._total`, as `prometheus_client` writes them for text format 0.0.4.
  `mcp_hangar_build_info` was split the same way, `# HELP` on `mcp_hangar_build`
  and `# TYPE` on `mcp_hangar_build_info`, and now names `_info` in both. No
  series is renamed, so dashboards, alerts and `rate()` queries are unaffected ([#1263](https://github.com/mcp-hangar/mcp-hangar/pull/1263))

### Security

- **security:** tenant-scoped role grants are now limited to their tenant
  (GHSA-48jg-9vqq-gmqv). A role bound at `tenant:<id>` used to authorize REST
  routes, the `/ws/events` stream and the `hangar_*` management tools as if it
  were bound globally.

  A tenant-scoped grant now passes only the routes that confine what they serve
  to the caller's tenant, and each of those serves or changes only that tenant:

  - `/ws/events` delivers only events that name the tenant. Events that name no
    tenant are withheld.
  - `GET /mcp_servers/{id}/tools/history` returns only that tenant's invocations.
  - `POST /admin/tools/{server}/{tool}/withdraw|restore` acts on that tenant only.
    An omitted `tenant_id` means that tenant, never every tenant, and lifting a
    withdrawal that covers every tenant needs a global grant.
  - the approvals routes list, show and resolve only approvals that name the
    tenant. Approvals that name no tenant are withheld.

  Every other route answers 403 (close code 1008 on a websocket), and every
  `hangar_*` management tool is refused and left out of the front-door listing.
  Global grants and deployments with auth disabled are unchanged. If you gave a
  principal fleet-wide access through a `tenant:` binding, rebind that role at
  `global` scope.

## [2.18.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.18.1...v2.18.2) (2026-09-09)

### Fixed

- **core:** a `front_door` gateway answered `tools/list` before its upstreams
  were warm, so a client that connected during the boot warm-up was handed a
  catalogue containing only the `hangar_*` management tools — and since the
  legacy handshake advertises `tools.listChanged: false` and no notification
  follows, a client that lists once at startup and caches kept that empty
  catalogue until it reconnected. The quickstart lands squarely in that window:
  it says "restart your MCP client", which is exactly when a client lists.

  The boot is still not gated on a backend handshake — that deadlocks the
  deployment, which is why the warm-up runs on its own thread. Instead the
  *listing* now waits for the warm-up that is already running, and only where an
  empty answer would be knowably wrong: the caller has an identity, nothing has
  been discovered yet, and the warm-up has not finished. A missing identity is
  still refused instantly, a policy-filtered empty list is still the truth, and
  when the deadline passes the listing is served with whatever exists.

  The same wait covers `tools/call`, where the symptom was a `-32601` for a tool
  that was about to exist — on a multi-replica front door, a tool the client had
  listed successfully against another replica. ([#1231](https://github.com/mcp-hangar/mcp-hangar/pull/1231))
- **core:** the PyPI *Documentation* link 404'd. It pointed at
  `https://mcp-hangar.io/getting-started/quickstart/`; the site serves that page
  at `/docs/getting-started/quickstart`. The link is in the sidebar of the
  package's own landing page, so it was the first thing a broken path cost.

  The README's deny demo also referenced a `demo.yaml` it never created, and set
  the tool description through a shell variable that cannot reach the upstream
  when your MCP client is the one starting the gateway. It now writes the config
  and carries the description in that config's `env:`. ([#1229](https://github.com/mcp-hangar/mcp-hangar/pull/1229))

## [2.18.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.18.0...v2.18.1) (2026-09-09)

### Added

- **core:** the live tier now carries the three claims 2.18.0 rests on, driven the way an
  operator drives them rather than through internal APIs: `mcp-hangar pin` (a digest per
  tool, `--write`, `--check` exiting 1 on a changed *description* and 2 on a question it
  cannot answer), what `init` writes (a config `config check` accepts, with `front_door`, a
  stdio principal, and no pins when the smoke test was skipped), and the quickstart's own
  sequence over stdio with the SDK client, ending in `Tool 'echo' schema does not match its
  pinned digest`. The last one also pins the half that must not move: without the principal
  block, the same configuration still serves an empty list. ([#1207](https://github.com/mcp-hangar/mcp-hangar/pull/1207))

### Fixed

- **core:** the outbound handshake stamped the `2026-07-28` protocol era on its
  own `initialize` call. A spec-current upstream's era gate reacts to that
  `_meta` key alone, and Hangar could not complete what the gate then requires
  (`Mcp-Protocol-Version`/`Mcp-Method` headers, a handshake method other than
  `initialize`) -- so any spec-current upstream refused to connect at all.
  `initialize` now goes out legacy-shaped; the negotiated response (or a
  stateless upstream's method-not-found) decides whether later calls on that
  connection carry the modern envelope. ([#1211](https://github.com/mcp-hangar/mcp-hangar/pull/1211))
- **core:** a `tool_projection.withdrawn` (or `withdrawn_resources`/`withdrawn_prompts`)
  declared on a **group** withdrew nothing. It was registered under the group id,
  but `tools/list` and a tool call always ask under the group's MEMBER id, and
  that direction of the group/member collapse was missing -- so the withdrawal
  was silently never consulted. The symptom impersonated success: a name
  collision between a group member and an unrelated server (#857 drops both
  sides) looked exactly like the withdrawal having worked, on the wrong server.
  `_withdrawal_scopes` now resolves a member id to its owning group too,
  symmetric with how the access-policy half already worked. ([#1210](https://github.com/mcp-hangar/mcp-hangar/pull/1210))
- **core:** `hangar_group_rebalance` was uncallable since it was introduced --
  the tool's own parameter is `group`, but the validator wired via
  `mcp_tool_wrapper` was `validate_mcp_server_id_input`, whose parameter is
  `mcp_server`. MCP delivers tool arguments by name, so no call could satisfy
  both. Now wired to a dedicated `validate_group_id_input`. ([#1209](https://github.com/mcp-hangar/mcp-hangar/pull/1209))
- **core:** the `kubernetes` discovery source could register a server that
  nothing could ever reach. It reports the pod's own address (so it clears the
  SSRF check that refuses the `filesystem` source's private endpoints), but the
  endpoint it built was always `http://<host>:<port>` with nothing after it --
  a 404 against every server mounted the way the SDK's own reference server and
  `mcp-proxy` both default to, and there was no annotation to say otherwise. A
  new `mcp-hangar.io/path` pod annotation (default `/mcp`, matching that
  convention) closes it; the address itself is still exactly what the API
  server reported, so the SSRF property this source exists for is unchanged. ([#1208](https://github.com/mcp-hangar/mcp-hangar/pull/1208))

## [2.18.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.17.1...v2.18.0) (2026-09-03)

This release makes a first run produce a verdict on a laptop. `mcp-hangar init` writes a
configuration that enforces something -- the upstreams' own tool names through
`front_door`, a declared caller over stdio, and a digest pin for every tool your servers
serve -- and `mcp-hangar pin` computes, writes and checks those pins, which until now
existed only as a thing the gate compared against and no command produced.

**Two behaviours change only if you opt in.** A stdio session gets an identity when you
declare one under `auth.stdio.principal`, and `init` writes the new shape when you run it.
An existing configuration with neither is served exactly as it was in 2.17.1.

**One changes for everyone**, and it is cosmetic: the CLI stopped printing the internal
spelling `mcp_server` at people. Help text now says "MCP server"; `init --mcp_servers` is
`init --servers`, with the old spelling still accepted.

To adopt the new enforcement on a configuration you already have, run
`mcp-hangar pin --write` and add the `tool_access` and `auth.stdio.principal` blocks --
see [Upgrading](https://github.com/mcp-hangar/mcp-hangar/blob/main/UPGRADE.md).

### Added

- **core:** `examples/rugpull/` is the upstream the quickstart uses to show a rug pull -- one
  tool whose description comes from `RUG_DESC`, so the same server is honest on one run and
  poisoned on the next while nothing else about it changes. A poisoned description is the
  version of tool poisoning that alters no parameter, and Hangar's digest covers
  `description` as well as the schemas, so `pin --check` catches it and the gate refuses the
  call.

  The release smoke gate (`scripts/smoke_published_artifact.py`) now walks that same
  sequence against the published artifact: pin, call and get an answer, restart with the
  description changed, call again and get `Tool 'echo' schema does not match its pinned
  digest`, then `pin --check` exiting 1 with the drift named. A deny is the claim that rots
  silently -- a broken example still starts, lists and answers, it just stops refusing --
  so the gate asserts the refusal rather than the happy path. ([#1201](https://github.com/mcp-hangar/mcp-hangar/pull/1201))
- **core:** `mcp-hangar init` now writes a configuration that enforces something. The
  generated file gains `tool_access.mode: front_door` (your client sees the upstreams' own
  tool names, not Hangar's meta-API), an `auth.stdio.principal` block so that projection is
  reachable over stdio at all, and a digest pin for every tool the smoke test saw --
  captured during that run, while the servers are already up. `--skip-test` therefore also
  means no pins: an unverified pin would refuse every call to a tool nobody digested. The
  summary panel now says which of those happened instead of defaulting to "All passed".

  `init` also writes the clients people actually use: Claude Code (`~/.claude.json`,
  `./.mcp.json`), Cursor (`~/.cursor/mcp.json`, `./.cursor/mcp.json`) and Claude Desktop,
  detected automatically or named with `--client` (`--skip-claude` still works as
  `--skip-clients`). The Hangar entry is now **merged** into a client's `mcpServers` rather
  than replacing it -- the previous writer discarded every other server in that file.

  **core:** the default `starter` bundle could not start. `init` preferred a PyPI
  distribution derived from each npm package name, and seven of the ten names that produced
  were wrong: `mcp-server-filesystem`, `mcp-server-github`, `mcp-server-slack` and
  `mcp-server-google-maps` do not exist, `mcp-server-memory` ships no executable, and
  `mcp-server-postgres` and `mcp-server-brave-search` belong to other people -- uvx would
  have fetched and run a stranger's code under an official-looking name. Only `fetch` and
  `git` are published by Anthropic from `modelcontextprotocol/servers`; the rest now use
  their real npm packages. Existing configurations are untouched; a config already pointing
  at one of those names keeps doing so until you regenerate it.

  **core:** the generated config no longer writes a `health_check:` block. Nothing has ever
  read it -- the worker takes its interval from a constant -- so every generated config
  logged `unknown_config_key`, and an operator who tuned `interval_s` tuned nothing. ([#1201](https://github.com/mcp-hangar/mcp-hangar/pull/1201))
- **core:** `mcp-hangar pin` computes the tool digests Hangar enforces, so digest pinning can
  be adopted without deriving a SHA-256 by hand:

  ```bash
  mcp-hangar pin                 # print {tool: sha256} per server
  mcp-hangar pin --write         # merge them into tool_projection.pins
  mcp-hangar pin --check         # exit 1 when the file and the servers disagree
  ```

  Digests come from `compute_tool_digest`, the same function the projection registry uses to
  build what the gate compares against, so a written pin matches by construction. `--check`
  is the pre-commit/CI form: it prints the pinned and the served digest per drifted tool and
  exits non-zero (`--json` for scripts). Exit codes: 0 agreement, 1 drift, 2 the question
  could not be answered -- missing config, unknown `--server`, or a server that never
  started.

  `--write` rewrites the configuration file through PyYAML, which round-trips values but not
  comments or key order, and keeps the previous file beside it as `<config>.bak`. Pins cover
  the tool description as well as its schema, so a poisoned description with unchanged
  parameters is drift.

  The smoke test's timeout budget moved with this: it was 10s for the whole fleet and halved
  again per server, which is less than a cold `uvx` download takes, so `init` reported
  `reader_died` for servers that were merely slow to arrive. It is now 60s overall with a
  30s floor per server. ([#1197](https://github.com/mcp-hangar/mcp-hangar/pull/1197))
- **core:** a stdio session can now be given an identity, so `tool_access.mode: front_door`
  is reachable without a cluster. Declare the caller the spawning process implies:

  ```yaml
  auth:
    stdio:
      principal:
        id: local-user
        tenant_id: local
        roles: [viewer]      # default; read-only
  ```

  With the block present and the transport stdio, `tools/list` serves the upstream's own
  flat tool names instead of the fail-closed empty list, per-tenant digest pins addressed to
  that tenant are matchable (and no longer refused at boot), and the `hangar_*` management
  surface follows the declared roles -- `viewer` shows the fleet reads and nothing that can
  change state. No credential is checked, because a stdio server is not listening on
  anything: the OS user who launched the process is the trust boundary (ADR-026).

  Absent the block, nothing changes: the caller is anonymous and the front door stays empty.
  HTTP ignores the block entirely and keeps using its credential channel. ([#1196](https://github.com/mcp-hangar/mcp-hangar/pull/1196))
- **core:** the 2.18.0 exit gate now runs on every pull request, not only at release. A new
  integration test drives `mcp-hangar serve` over stdio with the SDK's own `ClientSession`
  and asserts the three claims the release is built on: with `auth.stdio.principal`,
  `front_door` serves the upstream's flat tool names and one of them can be called; without
  it, the same configuration serves zero tools (the fail-closed behaviour from #902, which
  ADR-026 must not loosen); and a tool whose digest does not match its pin is refused.

  Every one of those already had an in-process test, and none of them would have caught what
  this covers -- identity binding depends on which task reads the contextvar, projection
  depends on a real `initialize` handshake, and the refusal depends on the flat dispatcher
  reaching the executor rather than `hangar_call`. ([#1203](https://github.com/mcp-hangar/mcp-hangar/pull/1203))

### Changed

- **core:** the CLI stopped saying `mcp_server` at people. `mcp-hangar --help` described "a
  Production-grade MCP mcp_server platform"; `status` offered to "Show status of all
  mcp_servers"; `add` would "Add a mcp_server". That spelling is an internal identifier left
  over from the `provider` rename, and it appeared in the root description, in nine command
  help texts and in `status`'s `Usage:` line. All of it now reads "MCP server(s)", and the
  root line says what Hangar is: *the policy enforcement plane for your MCP servers*.

  `init --mcp_servers` is now `init --servers`, with the old spelling kept as an alias --
  renaming a flag people have in scripts is a breaking change; renaming the one they read is
  not. `mcp_servers` stays where it is a name rather than prose: the configuration section
  and every identifier in the code.

  A test walks the real Typer app and reads what each command renders, so a help string that
  reintroduces the identifier fails the build rather than shipping.

  **core:** the sdist no longer carries `.grimp_cache`, `.import_linter_cache`,
  `.clusterfuzzlite` or `coverage.json` -- artefacts of having built the project, not inputs
  for building it (2.6 MB to 2.3 MB). `scripts/` and `examples/` stay: the test suite imports
  `scripts.dump_api_routes`, and the quickstart points at `examples/rugpull/`. ([#1201](https://github.com/mcp-hangar/mcp-hangar/pull/1201))
- **core:** the README's Quickstart now shows what Hangar is for. It used to point at a
  config, start a server, and stop -- which describes a proxy. It walks the same loop the
  docs do: `init` (client found, tools pinned), the rug pull, the refusal
  (`Tool 'echo' schema does not match its pinned digest`), and `pin --check` for CI. The
  hand-written config example gained the two blocks that make it govern -- `tool_access` and
  `auth.stdio.principal` -- because an example that omits them teaches a configuration that
  enforces nothing.

  **core:** the package description is now "Policy enforcement plane for MCP: every tool call
  ends in a verdict. Self-hosted, MIT." It read "Production-grade infrastructure for Model
  Context Protocol", which was retired from the site, the README and the registry entry
  while `pyproject` kept feeding it to PyPI -- and from there to anything that reads PyPI
  metadata. The keywords move with it: `security`, `policy-enforcement` and `tool-poisoning`
  instead of `infrastructure`. ([#1202](https://github.com/mcp-hangar/mcp-hangar/pull/1202))

### Fixed

- **core:** two identifiers came back. The CLI vocabulary rename rewrote `mcp_server`
  wherever the package renders it, and reached inside a code span: `McpServer` (the class)
  and `mcp_servers` (the configuration section) became `MCP server` and `MCP servers` in
  `build_mcp_server`'s docstring, so a reader following either one finds nothing -- a class
  that does not exist, and a section nobody can write. A gate now refuses a code span in the
  CLI package that holds a phrase with a space in it, which is what an identifier never is. ([#1206](https://github.com/mcp-hangar/mcp-hangar/pull/1206))
- **core:** two docstrings documented an argument no function has. The CLI vocabulary rename
  rewrote `mcp_server` to "MCP server" in every string the package renders, and an `Args:`
  entry is not prose -- it is the parameter's name -- so `add._collect_config` and
  `ConfigFileManager.add_mcp_server` ended up describing `MCP server:`. Nothing failed,
  because nothing parses those at runtime, which is why a gate now checks that every
  documented argument is a parameter of the function it documents. ([#1205](https://github.com/mcp-hangar/mcp-hangar/pull/1205))

## [2.17.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.17.0...v2.17.1) (2026-09-02)

### Changed

- **core:** `mcp_hangar_build` and `mcp_hangar_process_start_time_seconds` are
  now set at startup instead of being exposed as a TYPE header with no sample,
  and `mcp_hangar_discovery_conflicts` -- which nothing incremented, no dashboard
  drew and no document mentioned -- is removed. A test now asserts that every
  registered metric has something that writes to it, next to the one that asserts
  every metric is registered ([#1179](https://github.com/mcp-hangar/mcp-hangar/pull/1179))

### Fixed

- **ci:** a release PR could be left unmergeable by its own workflow. When the
  changelog assembly fell back to `GITHUB_TOKEN` -- a push with which does not
  trigger workflows -- the commit it pushed became the PR head with no runs at
  all, so all 13 required checks stayed "expected" and the merge was refused even
  with `--admin`, a ruleset requirement being nothing a bypass clears. The
  existing warning was guarded on the release app being *unconfigured*, so the
  case that actually happened (app configured, token step yielded nothing) said
  nothing at all. The fallback is now detected by comparing the tokens, the
  assembly re-fires the checks itself, and a missing app token is reported where
  it is caused ([#1181](https://github.com/mcp-hangar/mcp-hangar/pull/1181))
- **core:** `HANGAR_CONFIG_STRICT=1` refused to start a gateway whose config
  declared `ui_resources:`. The block has been read since 2.13.1 and is
  documented as the way to enable `ui://` resources, but it was missing from the
  config schema's section table, so `validate_config` reported it as a key
  nothing reads -- fatal under the strict posture the docs recommend for CI and
  staging, and a misleading "the setting simply does not apply" warning
  everywhere else. A test now asserts that every top-level section the loader
  reads is a section the schema knows ([#1176](https://github.com/mcp-hangar/mcp-hangar/pull/1176))
- **core:** the first call to a pinned tool through a group after a gateway boot
  was refused with `ToolDigestMismatchError` ("schema could not be verified").
  The pin gate defers when the selected member is still cold, and the deferred
  re-check after the cold start resolved the GROUP id alone -- the projection is
  keyed by the member that started -- so it found nothing and fell through to the
  fail-closed branch. It now goes through the pipeline's own two-name lookup, the
  one `_gate_digest_pin` has used since #1040 ([#1175](https://github.com/mcp-hangar/mcp-hangar/pull/1175))
- **core:** `max_retries`, `retry_backoff_factor` and `retry_status_codes` on an
  HTTP upstream now do what they say. The only retry that ran was httpcore's,
  which retries connect failures alone on its own hardcoded backoff, so a
  502/503/504 from an upstream mid-rollout came back to the caller on the first
  attempt and the other two settings had no reader at all. The client retries the
  configured statuses and connect failures itself, under the configured backoff,
  and emits `mcp_hangar_http_retries_total` -- registered, on a shipped Grafana
  panel and in the docs, and never incremented until now ([#1179](https://github.com/mcp-hangar/mcp-hangar/pull/1179))
- **core:** the `retry:` config section did nothing. It was parsed, merged and
  logged at startup, and then no code read the store back: the batch executor
  built its policy from the `hangar_call` `max_attempts` argument alone, so
  `backoff`, `initial_delay`, `max_delay`, `retry_on` and `jitter` were always
  the class defaults and `per_mcp_server` applied to nothing. The executor now
  retries under the configured policy, with the caller's `max_attempts` able to
  lower the attempt count but not raise it; a deployment that configures nothing
  is unchanged, at one attempt ([#1178](https://github.com/mcp-hangar/mcp-hangar/pull/1178))

### Security

- **core:** `POST /config/export` and `GET /config/diff` returned a subprocess
  server's `env` verbatim and the `auth`, `discovery` and other pass-through
  sections with `${VAR}` references already resolved, so a principal holding
  `config:read` could read the gateway's credentials out of the exported YAML.
  `to_config_dict` redacted the remote `auth` block only -- and its docstring
  claimed more than it did -- while `_sanitize` covers `GET /config` alone and
  only matches top-level key names. Both surfaces are redacted now, contents
  first so a section named `auth` keeps its harmless settings ([#1177](https://github.com/mcp-hangar/mcp-hangar/pull/1177))
- **core:** a tool call's arguments reached the event store and the `/ws/events`
  stream verbatim, so a secret passed to a tool sat in SQLite or Postgres for the
  retention of the event log and was served to every `audit:read` holder -- while
  the approval record built from the same dict has been two-pass redacted since
  #1130 and the log pipeline prints `[REDACTED]`. `ToolInvocationRequested` now
  redacts its arguments as it is constructed, so no exit and no future
  construction site can keep them, and carries `arguments_hash` over the RAW
  payload so the audit trail can still tell two calls apart. The redaction moved
  out of `approvals` into `domain/security/argument_redaction.py`; approvals is
  unchanged in behaviour ([#1177](https://github.com/mcp-hangar/mcp-hangar/pull/1177))
- **core:** a runtime withdrawal made through `POST
  /admin/tools/{server}/{name}/withdraw` lived in the RAM of the replica that
  served the request. On a fleet of N the other N-1 kept listing and serving the
  withdrawn tool, prompt or resource -- reachable by retrying until the load
  balancer picked another pod -- and a rolling restart lifted the withdrawal
  altogether, while the response said `{"withdrawn": true}` and the REST
  reference said it persists. `ToolWithdrawn` and `ToolRestored` are now recorded
  in a per-server withdrawal stream, applied on every replica by a new
  `WithdrawalProjection` off the event tail, and folded back into the overlay at
  startup, so a replica that joins later comes up with the fleet's withdrawals
  rather than without them ([#1172](https://github.com/mcp-hangar/mcp-hangar/pull/1172))
- **core:** a group member's own tool/prompt/resource policy never reached the
  verdict. `groups.<g>.members.<m>.tools` and the REST `member/<g>:<m>` scope
  register under the member SERVER id, but every production caller -- the batch
  gate, the post-approval revalidation and the front door -- identified the scope
  with the caller's TENANT, so the lookup missed and the effective policy was
  `_global -> group` alone: a documented member `deny_list` failed open, in both
  topologies, on listing and on call. The resolver now takes the selected member
  and the tenant as separate arguments and merges `_global -> mcp_server -> group
  -> member server -> tenant`, which also brings in `mcp_servers.<m>.tools` and
  `mcp_servers.<m>.tool_access.member.<tenant>` for a server reached through a
  group ([#1170](https://github.com/mcp-hangar/mcp-hangar/pull/1170))
- **core:** a refusal is no longer retryable. `should_retry` matched `retry_on`
  as a substring of both the exception type name and its message, with no
  exclusion for deliberate decisions -- so `retry_on: ["Error"]` covered every
  denial there is, and even the stock list retried a denial whose message
  contained "timeout" or "connection". The batch executor could therefore re-ask
  an approval gate, or re-drive a denied egress decision, once per attempt.
  Access denials, egress denials, approval-required holds, authn/authz failures,
  rate limits and validation errors are now excluded before any policy is
  consulted ([#1178](https://github.com/mcp-hangar/mcp-hangar/pull/1178))

## [2.17.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.16.0...v2.17.0) (2026-08-29)

### Added

- **core:** `resource_links.max_per_tenant` bounds how many handed-out
  `resource_link` references the front door remembers for one tenant before
  that tenant's oldest is forgotten. Absent, it stays at the previous constant of
  4096, so nothing changes on upgrade. Raise it when
  `mcp_hangar_resource_links_evicted_total{reason="tenant_cap"}` climbs for
  tenants that legitimately hand out more. A value that is not a positive
  integer refuses to start rather than falling back, and the section is known to
  `validate_config`, so a typo is reported (and refused under
  `HANGAR_CONFIG_STRICT=1`) ([#1155](https://github.com/mcp-hangar/mcp-hangar/pull/1155))
- **core:** `mcp_hangar_resource_links_evicted_total` counts handed-out
  `resource_link`s the front door forgot, by `reason`: `tenant_cap` (a tenant's
  oldest link at its own 4096-link cap) or `tenant_map_cap` (every link of a
  tenant dropped by the tenant-map LRU). Until now an eviction left no record and
  the victim's `resources/list` simply got shorter. Not labelled by tenant, for
  the same cardinality reason as `mcp_hangar_empty_projection_total` ([#1153](https://github.com/mcp-hangar/mcp-hangar/pull/1153))

### Changed

- **core:** `ToolWithdrawn` and `ToolRestored` carry `kind` (`tool`, `prompt` or
  `resource`) at schema version 2, so a consumer rebuilding the withdrawal overlay
  from the event log can tell which surface was withdrawn. The admin endpoints
  still write `tool`; rows stored by an older gateway have no `kind` and replay
  as `tool`, which is all they could have been ([#1148](https://github.com/mcp-hangar/mcp-hangar/pull/1148))

### Fixed

- **core:** the handed-out `resource_link` map is now bounded per tenant, not
  per process. One `OrderedDict` capped at 4096 links evicted oldest-first
  across all tenants, so a tenant handing out 4096 links flushed every other
  tenant's remembered links: they vanished from `resources/list` and, for an
  upstream the tenant no longer projects, stopped resolving on `resources/read`.
  Each tenant now has its own map with the same 4096-link cap, evicted only by
  that tenant's own traffic, and the number of tenant maps is itself capped
  (1024, least recently used evicted first) so minting identities cannot trade
  one exhaustion for another. Restart and cross-replica survival are unchanged:
  the map is still per-replica and in-memory ([#1149](https://github.com/mcp-hangar/mcp-hangar/pull/1149))
- **core:** `remove_group_policy` and `remove_member_policy` removed only the
  tool-kind policy, so a prompt or resource policy registered on a group or a
  group member outlived its removal (and, for a member, so did its cached
  resolution). Both now retire every kind, the way `remove_mcp_server_policy`
  already did since #1034. No production path calls either yet ([#1147](https://github.com/mcp-hangar/mcp-hangar/pull/1147))
- **core:** hot-unloading an mcp_server left its per-tenant policies (`tool_access.member.<tenant>`) registered under the freed id, so a server later loaded under that id inherited its predecessor's deny and allow lists for every kind. `remove_mcp_server_policy` now retires them with the server's own policies (#1138) ([#1150](https://github.com/mcp-hangar/mcp-hangar/pull/1150))
- **core:** `POST /api/admin/tools/{server}/{name}/withdraw` and `/restore` accept
  `kind` (`tool`, `prompt` or `resource`) in the JSON body, so a prompt or a
  resource can be withdrawn at runtime instead of only from `withdrawn_prompts:` /
  `withdrawn_resources:` and a reload. Before, the endpoint reported success for a
  prompt name, left the prompt served, and withdrew a same-named tool for that
  tenant. An unrecognised `kind` is a 400 and writes nothing; no `kind` still
  means a tool. A resource is named by its upstream uri (`demo://doc/1`), and the
  name segment now accepts slashes so such a uri reaches the endpoint. The
  response JSON gains a `kind` field and the emitted event carries it ([#1152](https://github.com/mcp-hangar/mcp-hangar/pull/1152))

## [2.16.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.15.0...v2.16.0) (2026-08-29)

### Added

- **core:** an egress verdict now names the policy that produced it.
  `L7Policy.policy_id` is a content hash of the compiled rules (`sha256:` plus 16
  hex digits), carried by the `Decision`, by `EgressPolicyViolationObserved`, by
  the deny and approval-required refusals, and by `EgressPolicySet` -- so "which
  policy decided this call" and "when did that policy change" join on a value
  rather than on adjacent timestamps. `GET /api/mcp_servers/{id}/l7_policy`
  returns it as `policyId`, so an id in an audit record can be resolved back to
  the rules. A hash rather than an assigned name because the sources have nothing
  in common to assign from: an operator-compiled policy has a Kubernetes
  `resourceVersion` upstream, one from `config.yaml` or the REST channel has no
  identity at all, and the hash is also stable across restarts and replicas. It
  covers `mode`, so an Audit-to-Enforce flip is a different id ([#1135](https://github.com/mcp-hangar/mcp-hangar/pull/1135))
- **core:** an Enforce-mode egress refusal now leaves a record. Audit mode -- the
  mode that by definition changes nothing -- emitted a domain event, a warning and
  a metric; Enforce mode, refusing the call for real, emitted a `logger.debug`
  line in the batch fault barrier carrying the generic caller-facing message, with
  the reasons the policy computed dropped on the way out. An operator could not
  answer "which calls did this policy refuse yesterday" from anything Hangar
  wrote, and `mcp_hangar_tool_call_errors_total` cannot cover it: it is fed from
  `ToolInvocationFailed`, whose three emitters are all past the gate. A refusal
  now publishes `EgressPolicyEnforced` -- the same fields as the observed event
  plus the applied action, so one exporter reads both -- increments
  `mcp_hangar_egress_policy_enforced_total{action,rule_kind}`, and logs at warning
  with its reasons and the policy that produced them. A `requireApproval` verdict
  nobody answered is recorded as the refusal it is. The fault barrier now
  distinguishes a deliberate refusal from an upstream failure: the refusal is a
  warning naming the reason, everything else keeps the debug level so a batch of
  failing calls is not a log flood ([#1136](https://github.com/mcp-hangar/mcp-hangar/pull/1136))
- **core:** `headers.param_validation.required: true` refuses a `tools/call`
  whose `Mcp-Param-*` headers could not be validated against its body, instead of
  serving it. The SDK's pre-dispatch check is fail-open -- a failed schema listing
  means no check and the call is dispatched anyway -- and an operator for whom an
  unvalidated header is not servable can now say so. Off by default: it converts
  an upstream listing failure into a client-visible refusal (`HEADER_MISMATCH`,
  -32020) for every call carrying header parameters, which is a trade only some
  deployments want. Refusing to *match* a header selector on such a request is
  the separate, unconditional default (ADR-025) ([#1132](https://github.com/mcp-hangar/mcp-hangar/pull/1132))

### Removed

- **core:** `PolicyEvaluationResult.policy_id` and the `policy_id` argument of its
  `allow()` / `deny()` constructors are gone. The field was documented as "the
  policy that made the decision (for audit)" and was never set by anything and
  never read by anything -- the only enforcer implementation in the codebase is
  the null one, which allows everything and names no policy. A documented-but-
  always-empty audit field is worse than an absent one, because a reader
  reasonably assumes it works. Policy identity on the path that does produce
  verdicts is `L7Policy.policy_id` ([#1135](https://github.com/mcp-hangar/mcp-hangar/pull/1135))

### Security

- **core:** the shared redactor now recognises credentials in a URL's userinfo
  (`postgres://user:pw@host/db`, `https://x-access-token:ghp_...@github.com/...`),
  replacing them while leaving the scheme and host readable. The approval
  sanitizer documented connection strings as covered from the day it was written
  and no pattern matched them, so its own cited example was written verbatim into
  the approval record. Applies everywhere the redactor runs, including the log
  pipeline and stderr capture ([#1134](https://github.com/mcp-hangar/mcp-hangar/pull/1134))
- **core:** approval-argument redaction was root-only, so a secret one level down
  was persisted and served verbatim. `_sanitize_arguments` redacts by key name and
  by value shape; the key-name pass ran over the top-level mapping only, while the
  walk that goes deeper applied the value redactor alone -- and a plain password
  has no shape for it to recognise. `{"config": {"password": "..."}}`, and the
  same inside a list of records, reached the SQLite approval record and the REST
  DTO served to every `approval:read` holder. The key-name check now applies at
  every level, a sensitive key hides its whole subtree, and past the depth cap the
  subtree is replaced rather than passed through -- this projection is stored and
  served, so what the walk cannot inspect is dropped. `arguments_hash` is still
  computed over the raw arguments; the dispatch-time substitution check depends on
  that and is unchanged ([#1134](https://github.com/mcp-hangar/mcp-hangar/pull/1134))
- **core:** an `MCPEgressPolicy` header selector could match an `Mcp-Param-*`
  header nothing had validated against the request body. The SDK's pre-dispatch
  check is fail-open by design -- a `tools/list` that raises means no schema, no
  check, and the call is dispatched anyway -- and `evaluate_headers` admitted a
  request on its protocol version alone, which says only whether the check was
  *owed*. Since 2.14.0 Hangar routes on those headers itself, so SEP-2243's own
  failure mode (route on one value, execute another) sat inside the policy engine.
  A request whose validation was skipped now satisfies no `allow`, `deny` or
  `requireApproval` selector: it falls through to the tool rules and the policy
  default, and the audit reason says the rules were not consulted rather than that
  none matched. Nothing changes for a policy that writes no header selectors
  (ADR-025) ([#1131](https://github.com/mcp-hangar/mcp-hangar/pull/1131))

## [2.15.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.14.1...v2.15.0) (2026-08-28)

### Added

- **core:** `front_door` serves `subscriptions/listen`, so a client can be told
  when an upstream resource changes. A stream's honored `resourceSubscriptions`
  are filtered to the projected `hangar://` URIs its tenant can read, the owning
  upstream is subscribed once however many streams ask, and an upstream
  `notifications/resources/updated` is delivered to exactly those streams under
  the projected URI. The three `*/list_changed` nudges ride the same stream.

  This also makes an existing advertisement true rather than aspirational: on the
  2026-07-28 wire the SDK derives `resources.subscribe` **and** all three
  `listChanged` flags from whether `subscriptions/listen` is served, and
  `MCPServer` registers a handler for it unconditionally -- so every deployment
  advertised subscriptions that nothing published. Outside `front_door` mode that
  handler is now withdrawn and the flags read `false`.

  Note for clients: the legacy `resources/subscribe` is not the surface here. At
  2026-07-28 a server has no standing channel to push an update on, so a
  subscription taken that way could never fire; `subscriptions/listen` is the
  wire that carries it. An upstream still has to offer the server->client stream
  for updates to arrive at all. ([#1075](https://github.com/mcp-hangar/mcp-hangar/pull/1075))
- **core:** `front_door` answers `completion/complete` for a `ref/prompt`,
  forwarding to the upstream that owns the prompt through the same flat-name map
  `prompts/get` uses. The `completions` capability is advertised for the first
  time as a result: nothing registered a handler before, so the gateway answered
  method-not-found while upstreams (the official reference server among them) had
  argument completions to offer.

  An unknown prompt, one this tenant may not see, and a `ref/resource` reference
  all answer the same generic error, so the reply cannot be used to test whether
  a prompt exists for somebody else. `ref/resource` completion stays unserved: a
  projected `hangar://` URI is a gateway name no upstream would recognise. ([#1076](https://github.com/mcp-hangar/mcp-hangar/pull/1076))

### Changed

- **core:** `examples/quickstart` runs a provider that exists. Its `config.yaml`
  declared `image: my-org/openai-mcp:latest` running `python -m
  openai_mcp_server` -- an image and a module that have never existed -- so the
  example the README points at could not work, and `examples/**` had no CI that
  would notice. It now runs the official **everything** server as a second compose service --
  from its npm package on a stock node image -- reached with `mode: remote`, with
  the capability block rewritten to describe that provider rather than the
  fictional one.

  Two constraints decided that shape, and both are worth knowing before writing
  a config of your own. `mode: container` cannot work from inside the published
  Hangar image: container mode shells out to a `podman` or `docker` CLI on the
  host running Hangar, and the image has neither -- mounting the Docker socket
  does not help, because the socket is not what it uses. And `everything` is the
  only official server that speaks HTTP; the rest are stdio-only, which a gateway
  in its own container cannot attach to without a bridge beside it.

  The package rather than the `mcp/everything` image: that image was last rebuilt
  in 2025 and its build ignores the transport argument, coming up on stdio. The
  npm packages are released continuously, which is why the docs recommend
  `npx -y @modelcontextprotocol/server-*` for anything that does not have to be
  an image.

  The `examples-compose` CI job now **calls** the provider through
  `hangar_call` and fails if it does not answer -- config, Docker socket,
  container start and tool invocation, end to end. Healthy-and-config-loaded was
  true of the broken version too, and so was `tools/list`: in the default
  topology that returns the gateway's own `hangar_*` API whether or not a single
  provider works. ([#1120](https://github.com/mcp-hangar/mcp-hangar/pull/1120))

### Removed

- **core:** the five `docker/Dockerfile.*` demo images are gone, and
  `scripts/containers.sh` now runs the official images from
  `modelcontextprotocol/servers` (`mcp/filesystem`, `mcp/memory`, `mcp/fetch` on
  Docker Hub) instead of `localhost/mcp-*:latest`.

  Nothing in this repository built those images -- not the Makefile, not CI, not
  a script -- and every `podman run` in the pool script redirected stderr to
  `/dev/null`, so a missing image failed silently. The script had never worked on
  a fresh checkout and said so to nobody. Two of the five repackaged an official
  npm package; `fetch` repackaged a third-party fork rather than the official
  `mcp-server-fetch`; `sqlite` repackaged a third-party npm whose upstream is
  archived, and has no maintained official replacement, so it is dropped from the
  pool rather than kept unmarked.

  `examples/discovery/docker-compose.yml` is fixed in the same pass: it named
  `ghcr.io/modelcontextprotocol/server-fetch:latest` and `-server-memory:latest`,
  which do not exist, and declared `mode: http` with a port for servers that
  speak stdio. It now uses the same official images with `mode: container`.

  **If you built these images by hand**, `docs/guides/CONTAINERS.md` has the
  replacement commands. For anything driven as a subprocess prefer
  `npx -y @modelcontextprotocol/server-*` or `uvx mcp-server-*`: those packages
  are current, while the published container images were last rebuilt in 2025. ([#1119](https://github.com/mcp-hangar/mcp-hangar/pull/1119))

- **core:** `examples/discovery/Dockerfile.test-provider` is gone. The discovery
  examples now label the official `mcp/everything` image, which speaks stdio out
  of the box -- the thing that Dockerfile was hand-building.

  The podman variant beside it was worse than stale: it labelled
  `python -m http.server` as an MCP provider in `mode: http`, so discovery found
  two providers and neither could answer anything. The labels were the point of
  the example and were the only part of it that was true.

  `examples/provider_math` and `examples/provider_identity` stay, and now say why
  in their own docstrings: they are stubs the live suite launches as subprocesses,
  not demos. A test fixture wants to be small, offline and deterministic, which
  is the same reason `tests/mock_provider.py` is not an official server either. ([#1123](https://github.com/mcp-hangar/mcp-hangar/pull/1123))

### Fixed

- **core:** merging two tool-access scopes could widen access. A tool denied at
  the broader scope came back **allowed** as soon as a narrower scope declared an
  allow list -- for example a server-level `allow: ["*"], deny: ["drop_*"]`
  merged with a group-level `allow: ["*"]` allowed `drop_db`.

  `merge()` dispatched on which lists were populated, and each branch rebuilt a
  piece of the deny > approval > allow > default ladder out of the lists its own
  condition named, dropping the rest. The "both sides have an allow_list" branch
  consulted neither `deny_list`; the two mirrored branches each dropped one side's
  `deny_list`. This broke the invariant `merge` documents about itself --
  `merged.filter_tools(tools) == narrower.filter_tools(broader.filter_tools(tools))`.

  Merging now composes the two policies' own `is_tool_allowed` answers, so the
  precedence ladder exists in one place and a merge can only ever remove tools.

  **Check your effective policy after upgrading.** A merged policy that has been
  silently wider than intended will narrow to what it always said it was, and a
  tool that has been callable may stop being callable -- which is the correct
  behaviour, and may still be a surprise. `hangar tools list` for the affected
  identity shows the effective set. ([#1107](https://github.com/mcp-hangar/mcp-hangar/pull/1107))
- **core:** a tool call whose arguments could not be serialized ended in a stack
  trace instead of a verdict. `_serialize_arguments` caught `TypeError` and
  `ValueError` and promised `None` "so the caller can fail closed rather than
  crash", but JSON nesting the encoder cannot walk raises `RecursionError`, which
  is neither. The depth that triggers it is an interpreter detail rather than a
  constant: 992 levels on CPython 3.11 -- this project's baseline, so roughly
  7 KB of payload, far under any `maxPayloadBytes` an operator would set -- and
  9 997 on 3.12, 34 710 on 3.14. `maxPayloadBytes` could not have
  helped either way: the size check reads the string the serializer returns, so
  the guard sat behind the thing that broke. The exception propagated out of
  `evaluate()` and out of `McpServer._enforce_l7_policy`, which called it with no
  `try`.

  In Enforce the call was refused, but by accident of ordering rather than by
  decision: no `EgressPolicyDeniedError`, no observation, no audit entry -- the
  call died unattributed. In **Audit** the exception aborted the call before
  dispatch, so a policy switched on in the mode ADR-013 documents as the safe
  adoption path was a hard block instead of an observation.

  `evaluate()` is now total: argument inspection that fails for any reason
  produces a DENY carrying a reason, which Enforce raises on and Audit records
  and lets through. The failure is logged with the underlying error. The same fix
  covers `default=str`, which invokes an arbitrary `__str__` and can raise
  anything. ([#1105](https://github.com/mcp-hangar/mcp-hangar/pull/1105))

## [2.14.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.14.0...v2.14.1) (2026-08-24)

### Fixed

- **core:** the project page on PyPI told every visitor `pip install mcp-hangar`
  resolves to **2.0.0**. The README is baked into the distribution at build time,
  so correcting it in the repository does not correct what PyPI renders -- only a
  new release does. This one carries the corrected Install section, which no
  longer names a version at all: migration steps live in the upgrade guide, and
  the tested core / operator / chart combinations in the compatibility matrix. ([#1073](https://github.com/mcp-hangar/mcp-hangar/pull/1073))

## [2.14.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.13.1...v2.14.0) (2026-08-24)

Hangar's side of SEP-2243. A tool whose `x-mcp-header` annotations are invalid
is no longer projected -- a conforming client drops it on arrival, so
advertising it handed out a tool nobody could call -- and a new
`header_exposure` block governs which parameters an upstream may oblige a client
to send as an HTTP header, the enforcement point behind a SHOULD NOT the spec
leaves unbacked. An egress policy can select on `Mcp-Param-*`, and a request on
a revision that predates mandatory header-body validation never satisfies such a
selector.

Doing that work surfaced eight metrics that were defined, incremented on the
live path, and **never registered**, so they were absent from every scrape --
including the three approval-gate counters the observability guide documents
queries against, dead since 2.10.0. They are on `/metrics` now, and a test walks
the metrics module so the next one cannot be forgotten.

### Added

- **core:** an `MCPEgressPolicy` can now select on SEP-2243 `Mcp-Param-*` headers
  (`headers.allow` / `deny` / `requireApproval`, same glob precedence as the
  tool-name rules), so region, tenant and priority are enforceable without
  parsing the body. A request whose `MCP-Protocol-Version` predates mandatory
  header-body validation never satisfies such a selector: nothing has checked
  that its headers agree with its body, so the tool rules and the policy default
  decide instead. Only `Mcp-Param-*` names are selectable -- a selector on
  `Authorization` is refused at parse. ([#1064](https://github.com/mcp-hangar/mcp-hangar/pull/1064))
- **core:** a new per-server (or per-group) `header_exposure:` block governs which
  parameters an upstream may oblige a client to send as an HTTP header. SEP-2243
  lets a tool annotate an `inputSchema` property with `x-mcp-header`, and its only
  defence against annotating a secret is a SHOULD NOT -- so an upstream that
  annotates `api_key` puts the key in front of every intermediary on the path.
  `deny_annotated` globs are matched against both the annotation token and the
  property path; `on_violation` is `warn` (the default, which changes nobody's
  surface), `withdraw`, or `refuse_boot`. An unknown `on_violation` is refused at
  parse rather than resolving to the default. The schema is never edited, so
  digests and pins do not move. ([#1065](https://github.com/mcp-hangar/mcp-hangar/pull/1065))
- **core:** a tool whose `x-mcp-header` annotations are invalid is no longer
  projected through the front door. SEP-2243 makes dropping it a client-side
  MUST, so advertising it handed out a tool nobody could call. The definition is
  never edited -- stripping the annotation would move the JCS digest and read as
  upstream drift -- the tool is withheld instead, with a log line naming the
  reason and `mcp_hangar_projection_withdrawals_total{reason="invalid_x_mcp_header"}`
  counting it once per schema version. ([#1063](https://github.com/mcp-hangar/mcp-hangar/pull/1063))

### Fixed

- **core:** four metrics were defined, incremented on the live path, and absent
  from every `/metrics` scrape because nothing added them to the registration
  list: the three approval-gate counters (`mcp_hangar_approval_requests_total`,
  `_deliveries_total`, `_decisions_total`, dead since 2.10.0 — the three PromQL
  queries in the observability guide could never return a row) and
  `mcp_hangar_egress_policy_violations_observed_total`, the Audit-mode signal
  ADR-013 calls the safe adoption path for an egress policy. All four are
  registered, and a test now walks the metrics module so the next one cannot be
  forgotten. ([#1066](https://github.com/mcp-hangar/mcp-hangar/pull/1066))
- **core:** a `tools/call` whose `Mcp-Param-*` headers were never checked left no
  metric. Hangar now increments `mcp_hangar_param_header_validation_skipped_total`
  when the nested listing fails, omits the tool, or advertises an invalid
  `x-mcp-header`, and when a handshake-era call still carries `Mcp-Param-*`.
  The fail-open boundary itself is unchanged. ([#1060](https://github.com/mcp-hangar/mcp-hangar/pull/1060))
- **core:** a handshake-era `Mcp-Name` that used the SEP-2243 base64 sentinel was
  refused as a header/body mismatch, and a modern `tools/call` with arguments
  recounted `mcp_hangar_projected_tools` because the SDK's schema lookup re-ran
  `tools/list`. Routing headers now go through `decode_header_value`, a mismatch
  answers `-32020` (`HEADER_MISMATCH`) like `tasks/*`, and the identity-scoped
  projection is memoised for the lifetime of one HTTP request so the metric
  still measures listings a client actually received. ([#1060](https://github.com/mcp-hangar/mcp-hangar/pull/1060))

## [2.13.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.13.0...v2.13.1) (2026-08-24)

### Fixed

- **core:** a `ui://` resource can now be allowlisted and consented to rather than
  only denied. SEP-1865 mandates a human decision before such a resource reaches a
  client webview, and the guard stated that mandate while both halves that satisfy
  it were missing: nothing built a `UiResourcePolicy`, so no tenant had an
  allowlist, and no consent gate was ever attached, so an allowlisted resource was
  refused for want of anyone to ask. The policies come from a new `ui_resources`
  config block, the gate is an adapter over the approval service wired at
  bootstrap, and both halves still fail closed on their own -- an unconfigured
  deployment denies every `ui://` resource exactly as before. Consent stays
  mandatory: the file cannot turn it off (ADR-024) ([#1055](https://github.com/mcp-hangar/mcp-hangar/pull/1055))
- **core:** the startup reachability check no longer demands an approval gate for a
  policy no gate can serve. It read `approval_list` off every registered policy,
  including the prompt and resource kinds added in 2.13.0, and refused the boot over
  it -- so one configuration was fail-open at request time and fail-closed at boot
  at the same time. `iter_registered_policies()` takes a `kind` filter and both the
  gate and the delivery-channel checks ask for tools ([#1046](https://github.com/mcp-hangar/mcp-hangar/pull/1046))
- **core:** `approval_list` under `access.prompt` / `access.resource` is refused at
  load instead of accepted and ignored. It was documented as inherited from the
  tools policy and announced that way in 2.13.0, but `requires_approval()` has one
  consumer -- the tool call path -- so an approval-listed prompt or resource was
  listed and served immediately: no hold, no human, no metric. A configuration that
  asks for enforcement no path performs is now refused where it is written, the way
  per-tenant pins without an identity are. Whether the hold belongs on
  `resources/read` / `prompts/get` at all is a separate decision, so the refusal
  says "not supported", not "invalid" ([#1046](https://github.com/mcp-hangar/mcp-hangar/pull/1046))
- **core:** a call routed to a group is checked against the withdrawal gate and its
  digest pin. Both looked the tool up under the group id while the projection
  registry is keyed by the member that started, so the lookup returned `None` --
  "unknown tool, do not block" -- and a pinned tool served through a group was never
  validated against its pin, in either topology and with no listing filter behind
  it. The group id is asked first, the selected member answers otherwise ([#1046](https://github.com/mcp-hangar/mcp-hangar/pull/1046))
- **core:** the post-approval-hold re-check asks the resolver the same question the
  pre-hold gate asked. It re-resolved the effective policy with neither the target
  group nor the caller's tenant, although both were in scope: in `front_door` that
  is the fail-closed missing-identity branch, so **every** human-approved call was
  refused at dispatch with `Approval no longer valid at dispatch: tool is no longer
  allowed by policy`, and in `egress` a deny added to a group's policy during the
  hold -- the race this re-check exists to close -- was not seen ([#1046](https://github.com/mcp-hangar/mcp-hangar/pull/1046))
- **core:** a `tool_projection:` block on a **group** is read instead of silently
  dropped. Only the mcp_server branch parsed it, so a group could declare neither a
  withdrawal, a digest pin nor a `digest_enforcement` mode -- the key loaded without
  a warning and did nothing, which left the group with no id under which those
  controls could be both declared and read ([#1046](https://github.com/mcp-hangar/mcp-hangar/pull/1046))
- **core:** a prompt or resource withdrawn on a group MEMBER is now hidden for the
  whole group. The prompts and resources surfaces ask about a group under its group
  id, and the withdrawal overlay is keyed by the id it was declared under, so a
  member's `withdrawn_prompts` / `withdrawn_resources` was invisible to them. The
  union is fail-closed: members of one group are interchangeable, so an item
  withdrawn on one of two identical backends is not a state an operator can have
  meant ([#1046](https://github.com/mcp-hangar/mcp-hangar/pull/1046))
- **core:** a group's `access.prompt` / `access.resource` policy was registered and
  never read, so a declared deny enforced nothing on the prompts and resources
  surfaces (fail-open). `prompt_proxy._upstream_ids` collapses a group member to
  its group id before any check runs, and `is_governed_allowed` only mapped the
  other direction -- member id to group -- so it asked the resolver with
  `group_id=None` and the group's policy was never merged. Both spellings now
  resolve to the group scope, the way `tools:` on the same group always did ([#1046](https://github.com/mcp-hangar/mcp-hangar/pull/1046))

## [2.13.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.12.0...v2.13.0) (2026-08-20)

### Added

- **core:** prompts and resources are governed. Both surfaces shipped ungoverned
  within the tenant boundary; they now go through the *same* policy surface tools
  use, re-keyed `(mcp_server, kind, name)` rather than grown a second time as
  parallel `PromptAccessPolicy` / `ResourceAccessPolicy` objects. One resolver
  chokepoint, so a listing and a fetch cannot drift apart, and prompts and
  resources inherit the merge semantics, the approval gate, the per-tenant
  overlays and the fail-closed front-door branch instead of a weaker copy of each.

  New config, alongside the existing `tools:` block on an mcp_server or a group
  (and inside a `tool_access.member.<tenant>` entry):

  ```yaml
  access:
    prompt:   {deny_list: ["draft_*"]}
    resource: {allow_list: ["docs://*"]}
  tool_projection:
    withdrawn_prompts: [retired_prompt]
    withdrawn_resources: ["demo://gone/1"]
  ```

  `allow_list` / `deny_list` / `approval_list` mean exactly what they mean for
  tools. Enforcement lands at both ends of every surface -- `prompts/list` +
  `prompts/get`, `resources/list` + `resources/templates/list` + `resources/read`,
  and the handed-out `resource_link` catalogue -- so a denied item is absent from
  the listing AND refused on fetch, with the refusal indistinguishable from the
  one a nonexistent item gets. A resource is matched by its **upstream** uri
  (`demo://doc/1`), not the `hangar://<upstream>/…` projection of it: the upstream
  form is the stable identity an operator writes, and the owning server is already
  the policy scope.

  Backward compatible by construction: every entry point defaults to
  `kind: tool`, so a config written before this parses and decides identically and
  governs tools only. The SEP-1865 `ui://` guard becomes a *case* of this surface
  rather than a mechanism beside it -- it is the first gate on the resource path,
  so an un-allowlisted `ui://` resource is now absent from the catalogue as well
  as unreadable, and no resource policy, however permissive, can open it ([#1032](https://github.com/mcp-hangar/mcp-hangar/pull/1032))
- **core:** `front_door` now serves an upstream's resources, not just the
  `resource_link`s it handed out. `resources/list` and `resources/templates/list`
  aggregate live across the tenant's own projected upstreams (the same per-tenant
  scoping as the prompts proxy), and `resources/read` reaches anything in that
  catalogue — still through `relay_request` and still behind the fail-closed
  `ui://` guard (SEP-1865).

  Because a resource URI does not say which upstream owns it, and two upstreams
  may legitimately serve the same one, **every URI the gateway hands out is now
  namespaced** as `hangar://<upstream id>/<the upstream's own URI>` and translated
  back on `resources/read`. The rewrite is unconditional, so a URI does not change
  shape when an unrelated upstream appears, and it is applied wherever an upstream
  payload crosses the front door: `resource_link` and embedded `resource` blocks
  in tool results, prompt results and relayed task results, plus the `contents` of
  a `resources/read` answer. Nothing is dropped on collision — two upstreams
  serving `demo://doc/1` both stay listed, under distinct projected URIs. Clients
  that captured a `resource_link` from 2.12.0 will see the new shape; the links
  are per-replica and in-memory, so an upgrade re-issues them either way. ([#1031](https://github.com/mcp-hangar/mcp-hangar/pull/1031))
- **core:** an upstream's prompts are served through the front door. In
  `front_door` mode `prompts/list` aggregates prompts per tenant across the
  tenant's own projected upstreams (flat naming per the tool convention: bare
  name, cross-server collisions drop both entries) and `prompts/get` relays to
  the owning upstream, so the `prompts` capability is advertised exactly when
  the proxy is active (#888 honesty rule preserved). MVP boundaries: no
  prompt-level policy yet (anything from the tenant's own upstreams is allowed,
  never another tenant's -- the governance seam is #1028) and no
  `completion/complete` (#1026) ([#1029](https://github.com/mcp-hangar/mcp-hangar/pull/1029))

### Fixed

- **core:** hot-unloading an mcp_server now retires its prompt and resource
  policies too, not only its tool policy. Since the policy surface became
  kind-keyed, `remove_mcp_server_policy` dropped one kind and left the other two
  registered for an id that is free to be loaded again -- so a server taking that
  id later would have been governed by its predecessor's prompt/resource rules,
  in either direction: a stale `deny_list` restricting a server that never
  declared one, or a stale `allow_list` filtering its catalogue. Unloading a
  server retires the whole server. ([#1034](https://github.com/mcp-hangar/mcp-hangar/pull/1034))

## [2.12.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.11.0...v2.12.0) (2026-08-18)

### Added

- **core:** a `resource_link` the front door hands out is now resolvable on the
  same gateway. Each relayed link is remembered per tenant (capability-style: a
  reference handed to tenant A is unknown to tenant B), `resources/read`
  forwards to the owning upstream, `resources/list` answers with the caller's
  handed-out links, and `ui://` resources go through the fail-closed SEP-1865
  guard (denied until an operator wires a policy). Before this the gateway
  proxied the reference faithfully and then answered `Unknown resource` when
  the client followed it. The full prompts/resources proxy (#889 -- upstream
  catalogues, templates, subscriptions, completions) remains open ([#1021](https://github.com/mcp-hangar/mcp-hangar/pull/1021))
- **core:** the gateway now opens and holds the standing `GET` stream of a
  remote (Streamable HTTP) upstream, so server-initiated messages finally have
  somewhere to land. `notifications/tools/list_changed` triggers rediscovery --
  a changed upstream catalogue no longer persists stale until the next restart.
  The upstream's MCP-protocol log notifications are deliberately not routed
  (SEP-2577 deprecates the Logging surface). An upstream that answers the
  `GET` with 404/405 simply has no
  channel; that is detected once and left alone. On shutdown, a legacy
  session-based upstream's negotiated session is now terminated with a `DELETE`
  instead of being abandoned to its server-side timer. Progress-token
  translation (#883) rides this channel and ships separately ([#1019](https://github.com/mcp-hangar/mcp-hangar/pull/1019))

### Changed

- **core:** `truncation.cache_driver: redis` fails closed. A missing `redis`
  package, an unparseable URL, or a server that cannot `SETEX` (a Sentinel
  listen port answers PING and fails every data command) used to fall back to
  the per-replica memory cache while the log still said `cache_driver=redis` --
  so cross-replica continuation fetches missed and nobody was told. Now: init
  failures refuse the boot, the constructor probes with `SETEX` (not PING), the
  boot log names the ACTUAL backend, and a truncated response only advertises a
  `continuation_id` when the full payload was stored. A new `redis` extra
  (`pip install mcp-hangar[redis]`) ships in the published image next to
  `[postgres]`; `cache_driver: memory` on a coordinated deploy stays legal and
  logs a per-replica warning. See UPGRADE.md ([#1022](https://github.com/mcp-hangar/mcp-hangar/pull/1022))

### Fixed

- **core:** the config schema drifted from the readers in both directions.
  A documented per-server `max_concurrency` warned as `unknown_config_key`,
  failed `mcp-hangar config check`, and was refused under
  `HANGAR_CONFIG_STRICT=1` even though the limit demonstrably applied; it is
  now in `SERVER_SPEC_KEYS`. `working_dir` sat in the schema with no reader --
  a config carrying it validated cleanly while the key silently did nothing --
  and is now rejected like any other unread key ([#1013](https://github.com/mcp-hangar/mcp-hangar/pull/1013))
- **core:** a misspelt discovery `mode` over REST answered 500 instead of 400.
  `POST /api/discovery/sources` and `PUT /api/discovery/sources/{source_id}`
  checked only that `mode` was present; a value like `"Authoritative"` reached
  the command handler's `DiscoveryMode(...)` conversion, whose bare `ValueError`
  was reported as "an internal server error occurred" and logged as an unhandled
  exception. Both endpoints now answer 400 naming the rejected value and the two
  valid spellings (`additive`, `authoritative`). If you scripted around the 500,
  read the 400's `detail` instead. ([#1016](https://github.com/mcp-hangar/mcp-hangar/pull/1016))
- **core:** a caller's `_meta.progressToken` on a `tools/call` is now relayed:
  the upstream is asked for progress with a per-call minted token, and its
  `notifications/progress` (arriving on the standing GET stream) are translated
  back to the caller's token on the caller's session. Before this the upstream
  was never asked, so every long call looked frozen to the caller who had bound
  a progress callback. The front-door call handler also no longer blocks the
  event loop for the duration of an upstream call -- concurrent requests on the
  same connection (including the progress notifications themselves) proceed
  while a call is in flight ([#1020](https://github.com/mcp-hangar/mcp-hangar/pull/1020))
- **core:** a group behind `tool_access.mode: front_door` collided with itself
  and served none of its tools. The flat projection keyed on the bare tool name
  and dropped both entries on a collision -- and group members expose the same
  names by definition. Members of one group now collapse into a single logical
  server: the projection lists each shared tool once, policy is checked against
  the group (the same check the call path applies), and calls dispatch through
  the group id so member selection stays with the group's strategy (round-robin,
  canary, health). Collisions across *different* backends are still dropped ([#1018](https://github.com/mcp-hangar/mcp-hangar/pull/1018))

## [2.11.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.10.1...v2.11.0) (2026-08-18)

### Added

- `requireApproval` in an MCPEgressPolicy now routes matching tool calls into
  the existing approval gate instead of failing closed as a slower deny. The
  invoke path consults the L7 verdict alongside the MRTR tool-access policy,
  blocks on `ApprovalGateService` (typed pending approval, `approval:resolve`
  chokepoint, dispatch-time revalidation), and only a granted approval converts
  the verdict -- deny still wins if the policy hardens during the hold, `Audit`
  mode never asks a human, and a deployment with no approval channel stays
  fail-closed exactly as before. ([#1001](https://github.com/mcp-hangar/mcp-hangar/pull/1001))

### Removed

- The #969 sweep: nine verified-unused surfaces left over from the factory cut
  are deleted from `src/` -- the `HangarError`/`Rich*` error zoo with its
  factories and `ErrorClassifier` (`is_retryable` stays), `ProgressTracker`,
  the `HealthEndpoint` registry nothing served (event-store durability get/set
  stays), `domain/bundles`, `AuditService`, the tenant/catalog/package
  exception cluster with `McpServerEntry`/`CatalogItemId`,
  `HangarLoadResult`/`HangarUnloadResult` and the unused REST serializers, the
  never-called metrics helpers (`init_metrics`, `timed`, `record_*` for
  unshipped detection features), and `initialize_runtime`/`shutdown_runtime`
  plus the `trace_tool_invocation` decorator. None had a production caller;
  see UPGRADE.md for the replacement surfaces. ([#1002](https://github.com/mcp-hangar/mcp-hangar/pull/1002))

### Fixed

- A browser CORS preflight is answered by the CORS layer instead of 401ing at
  authentication. `OPTIONS` hit `AuthEnforcementMiddleware` before any
  CORS middleware could speak -- with no `Access-Control-Allow-Origin` on the
  refusal -- so a browser OAuth client could not call `/mcp` or `/api/*` at
  all, allowed origin or not. Auth now skips `OPTIONS` (a preflight carries no
  credentials by design, matching the authorization chokepoint), and
  CORSMiddleware wraps the served combined app, which also gives `/mcp` CORS
  headers for the first time. Refused requests carry the CORS header too, so a
  browser can at least read the 401. ([#999](https://github.com/mcp-hangar/mcp-hangar/pull/999))

## [2.10.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.10.0...v2.10.1) (2026-08-17)

### Security

- A Bearer JWT with `alg=none` (or any token whose signing key cannot be
  resolved from the configured JWKS) is now rejected with a clean 401
  `authentication_failed`, like every other invalid credential. Previously
  `PyJWKClientError` escaped the JWT validator -- it is not an
  `InvalidTokenError` subclass -- and surfaced as a raw 500, so a crafted
  unsigned token produced an internal error where garbage Bearer produced 401. ([#996](https://github.com/mcp-hangar/mcp-hangar/pull/996))
- A compiled L7 egress policy now survives restarts and reaches every replica.
  It was held only in the RAM of the replica that handled the operator's POST:
  in HA the other replicas ran denied tools and a rolling restart dropped
  enforcement everywhere, while the CR reported `Compiled`/`BackstopApplied`.
  The policy is persisted on the fleet snapshot (the `enforce_ssrf` precedent),
  restored with the row on startup and registration, and propagated live to
  peers through the event tail. `GET /api/mcp_servers/{id}/l7_policy` (new,
  `policy:read`) returns the attached policy or 404 -- previously the route had
  no GET at all, so delivery could not be verified. ([#997](https://github.com/mcp-hangar/mcp-hangar/pull/997))

## [2.10.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.9.0...v2.10.0) (2026-08-16)

### Added

- **core:** Hangar is published in the Official MCP Registry as
  `io.mcp-hangar/hangar`. A `server.json` at the repository root describes the
  PyPI distribution started over stdio -- `mcp-hangar` with no arguments -- and
  nothing else: there is no hosted instance, so the entry declares no `remotes`.
  Both of its version fields track `pyproject.toml` through release-please, and a
  `publish-registry` job in the release workflow publishes the entry after the
  PyPI upload for that tag exists, since the registry proves ownership by reading
  the `mcp-name:` marker out of the README that PyPI serves for exactly that
  version. Stable releases only: PyPI serves a prerelease under its PEP 440
  spelling, which is not the spelling `server.json` carries ([#989](https://github.com/mcp-hangar/mcp-hangar/pull/989))
- **core:** `config.yaml` now says something about a key nothing reads. It had no
  schema, so unknown keys were kept and ignored at every level: `commandd:
  [python]` built a subprocess server with no command, `idle_tt1_s: 60` applied
  nothing, and `auth: {enabledd: true}` was a deployment that believed it had
  enabled authentication. The failure surfaced later and elsewhere -- a subprocess
  that will not start reads like a broken server, not a misspelled key. Top-level
  section names, each section's own keys and `mcp_servers.<id>` spec keys are now
  checked, and the message names the offending key and the allowed set, matching
  what `domain/policies/dsl.py` already did for the policy DSL. This release
  **warns**; `HANGAR_CONFIG_STRICT=1` refuses now and refusal becomes the default
  in 3.0.0. New `mcp-hangar config check [path]` answers the same question without
  starting a gateway, exiting 1 on an unknown key ([#984](https://github.com/mcp-hangar/mcp-hangar/pull/984))
- **core:** `hangar_load` accepts `approval_tools`, so a server registered at
  runtime can put a tool behind human approval — the third outcome the YAML
  `tools:` surface already had. A load that asks for approval on a deployment
  with no approval gate is refused rather than registering a policy nothing
  enforces. ([#988](https://github.com/mcp-hangar/mcp-hangar/pull/988))

### Changed

- **infra:** an upgrade note now gets the version it shipped in. `UPGRADE.md`
  collects `## Next — ...` sections at PR time, next to the change that motivates
  them, and nothing gave them a number: eight accumulated while 2.7.0, 2.8.0 and
  2.9.0 shipped, so the changelog entries for those releases sent a reader to a
  section headed "Next" -- which reads the same before and after the release it
  describes. `assemble_release_changelog.sh` now folds them into one
  `## Upgrade to X.Y.Z` section in the same commit as the changelog assembly, so
  the release PR is also where a reviewer sees them together. That matters:
  drafts written against different PRs contradict each other once they land in
  one release, which is what the `builder()` note did. The 2.7.0-2.9.0 sections
  are backfilled from the published guide ([#986](https://github.com/mcp-hangar/mcp-hangar/pull/986))

### Fixed

- **core:** the flat tool projection can now be imported as the first Hangar module; its batch executor dependency is loaded when a call is dispatched, after bootstrap has finished wiring the serving surface ([#923](https://github.com/mcp-hangar/mcp-hangar/pull/923))
- **core:** discovery source configuration now refuses an unknown `mode` instead
  of silently treating it as `additive`. Correct misspelled values to
  `additive` or `authoritative` before upgrading. ([#924](https://github.com/mcp-hangar/mcp-hangar/pull/924))

## [2.9.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.8.0...v2.9.0) (2026-08-16)

### Removed

- **core:** `MCPServerFactory`, `HangarFunctions`, `ServerConfig` and the 13 `Hangar*Fn` protocols are removed from `mcp_hangar.fastmcp_server`. No shipped code constructed any of them: `serve --http` builds its MCP server in `server/bootstrap` and its ASGI app in `server/lifecycle.mcp_app_for_serving`. Keeping a second, uncalled construction path is what made #592, #594, #595 and #596 possible — a capability wired into it looked wired. `HANGAR_SERVER_NAME` stays. See `UPGRADE.md` ([#965](https://github.com/mcp-hangar/mcp-hangar/pull/965))
- **core:** `create_health_routes`, `create_combined_asgi_app`, `create_auth_combined_app` and `MCPServerFactory.create_asgi_app` are removed from `mcp_hangar.fastmcp_server`. They were the factory's own ASGI assembly, which the shipped gateway never used — `serve --http` builds its app in `server/lifecycle.mcp_app_for_serving` and wraps it with `create_auth_enforced_app`. The two had drifted: the deleted routes were flat `/health` and `/ready`, while a running Hangar serves `/health/live`, `/health/ready` and `/health/startup`. Nothing about the served app changes; see `UPGRADE.md` ([#964](https://github.com/mcp-hangar/mcp-hangar/pull/964))
- **core:** `MCPServerFactoryBuilder` and `MCPServerFactory.builder()` are removed from `mcp_hangar.fastmcp_server`. The fluent builder had no caller in the shipped gateway — `serve --http` builds its app through `server/bootstrap` and `mcp_app_for_serving`, never the factory. Construct `MCPServerFactory(HangarFunctions(...))` directly; see `UPGRADE.md` ([#963](https://github.com/mcp-hangar/mcp-hangar/pull/963))

### Fixed

- **infra:** the `quickstart` and `otel-collector` examples now start. Both hit the auth guard (`Refusing to start HTTP on non-loopback without authentication`) and exited 1, both ignored the config they mounted because nothing set `MCP_CONFIG`, and all three compose examples ran their healthcheck through `curl`, which the `python:3.14-slim` image does not carry — against `/health`, which is a 404. `examples/**` has no CI, which is why none of it was noticed ([#966](https://github.com/mcp-hangar/mcp-hangar/pull/966))
- **core:** `hangar_load` can now succeed. Hot-loading is enabled by default, but bootstrap built its resolver with every runtime hardcoded unavailable and its installer list empty, so every load answered `"No compatible package found (missing runtime?)"` with `"Available runtimes: []"` — for every server, since the feature shipped. There are now `uvx` (pypi) and `npx` (npm) installers, and runtime availability is read from them rather than hardcoded. `oci` and `mcpb` remain unimplemented and are reported unavailable rather than selected and then dropped. Note the runtimes must be on the gateway's PATH: the published container image carries neither, so hot-loading there still fails — now with a message naming what is missing ([#961](https://github.com/mcp-hangar/mcp-hangar/pull/961))

## [2.8.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.7.0...v2.8.0) (2026-08-15)

### Changed

- **infra:** the published container now runs Python 3.14. `pip install` still supports 3.11–3.14; 3.14 is a required CI citizen, not advisory ([#933](https://github.com/mcp-hangar/mcp-hangar/pull/933))

### Removed

- **core:** `LogAuditStore` is removed from `mcp_hangar.application.event_handlers`. It was never constructed outside this repository's tests, and its `query()` raised `NotImplementedError` — a log sink cannot answer a query. `AuditStore`, `InMemoryAuditStore` and the OTLP exporter path are unchanged; see `UPGRADE.md` ([#951](https://github.com/mcp-hangar/mcp-hangar/pull/951))
- **core:** `CallbackAlertSink` is removed from `mcp_hangar.application.event_handlers`. Production `get_alert_handler()` builds a `LogAlertSink`; the callback wrapper was constructed only by this repository's tests, which now define their own capturing sink. `AlertSink`, `Alert`, `LogAlertSink` and `AlertEventHandler` are unchanged; see `UPGRADE.md` ([#959](https://github.com/mcp-hangar/mcp-hangar/pull/959))
- **core:** `detect_runtime_availability` and `IRuntimeChecker` are removed from `mcp_hangar.application.services`. Neither had a caller — hot-loading builds a `RuntimeAvailability` directly. `PackageResolver` and `RuntimeAvailability` are unchanged; see `UPGRADE.md` ([#952](https://github.com/mcp-hangar/mcp-hangar/pull/952))
- **core:** the `containers` extra is gone. It installed `testcontainers` for a test
  tier that never ran: those tests were gated behind `--run-containers` /
  `--run-slow`, and no CI job, `Makefile` target or script ever passed either flag,
  so every one of them reported `skipped` on every run. `pip install
  mcp-hangar[containers]` now fails -- there is nothing left for it to install, and
  nothing in the shipped package ever imported it. Tests that need a real runtime
  belong in the nightly `tests/live` tiers. ([#931](https://github.com/mcp-hangar/mcp-hangar/pull/931))
- **infra:** the bundled compose monitoring stack (`monitoring/`, `docker-compose.monitoring.yml`) is gone. The four Grafana dashboards and the 30 Prometheus alert rules ship with the Helm chart instead — `dashboards.enabled` renders them as sidecar-labelled ConfigMaps, `prometheusRule.enabled` renders a PrometheusRule. Instrumentation is untouched: `/metrics`, tracing and the OTLP exporter are unchanged; only bundled config was removed. There is no one-command local Grafana any more ([#936](https://github.com/mcp-hangar/mcp-hangar/pull/936))

## [2.7.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.6.0...v2.7.0) (2026-08-14)

### Added

- An approval gate that is armed but notifies nobody now says so at startup, and
  `approval_channel` finally selects a delivery.

  **The signal.** When a policy gates a tool and the channel that would notify for
  it reaches nothing outside the process — `noop`, or a vendor name no installed
  package claims — the startup check logs `subsystem_configured_but_unreachable`
  at ERROR, naming the scope and the channel. It does not refuse the boot: the
  gate is already fail-closed by timeout, so what is missing is a signal, not an
  enforcement, and refusing over a notification channel would turn a degraded
  notify path into an outage. A deployment that wants the stricter reading sets
  `approvals: {delivery: {required: true}}` and gets a refusal instead.

  Why it matters even though nothing leaks: every gated call hangs for
  `approval_timeout_seconds` and then errors, which from the outside looks like a
  broken gateway. The remediation reached for under that pressure is emptying
  `approval_list` — fail-closed in code, fail-open in the organisation.

  **`approval_channel` routes.** It was documented as the delivery channel for a
  policy's approvals, merged with care across scope narrowing, and dispatched
  nowhere: one global delivery handled every approval whichever policy raised it,
  so per-server channels were silently one channel. Approvals now go through the
  channel their policy names, resolved on first use so a policy arriving from a
  hot reload or over REST is routable too. An unset `approval_channel` — the
  default — means the deployment's `approvals.channel`, as before.

  **Metrics.** `mcp_hangar_approval_requests{channel}` against
  `mcp_hangar_approval_deliveries{channel,outcome}` (`sent`, `failed`,
  `not_notified`) and `mcp_hangar_approval_decisions{channel,decision}`
  (`granted`, `denied`, `expired`). Requests climbing while deliveries stay at
  zero is the armed-and-unmanned shape; `expired` climbing beside a flat `sent` is
  the same story from the other end. ([#920](https://github.com/mcp-hangar/mcp-hangar/pull/920))
- **core:** the upgrade note for 2.6.0. Two changes in that release can stop a
  deployment that works today -- a gateway with per-tenant digest pins and
  authentication off no longer starts, and the `hangar_*` tools now require the
  permission their REST equivalent has always required -- and both needed the
  before/after and the remedy written down rather than inferred from a changelog
  entry. Includes the tool-to-permission table with the built-in roles that hold
  each one, because the two combinations that surprise people (`provider-admin`
  cannot run lifecycle, `developer` cannot approve or read metrics) are not
  guessable from the role names ([#913](https://github.com/mcp-hangar/mcp-hangar/pull/913))

### Changed

- The built-in approval delivery channel is now called `event_stream`, because
  that is where an approval notification actually travels. It was called
  `dashboard`, after a management UI that shipped with the Hangar Cloud tier and
  was archived with it — a channel named after a product that no longer exists,
  whose `send()` wrote a log line and pushed to nothing, while the docstring
  claimed a WebSocket integration "wired via event bus" that was never wired.

  The push is real, just upstream of delivery: the gate publishes
  `ToolApprovalRequested` before it waits, and `/api/ws/events` streams every
  domain event, so any client holding `audit:read` sees a held call — id, tool,
  channel label, expiry — in real time. The channel is now named after that
  surface.

  `channel: dashboard` still resolves, to the same delivery, and logs
  `approval_delivery_channel_renamed` once at boot saying where the name went; its
  config block is still read. Nothing to change on upgrade. `approval_channel`
  defaults to `event_stream` on new policies; existing approval records keep
  whatever label they were written with.

  Also removed: `hangar_approve_prompt`, a tool nothing registered, whose docstring
  pointed at an `approvals.channel: mcp_prompt` that no builtin or entry point has
  provided since 2.0. ([#916](https://github.com/mcp-hangar/mcp-hangar/pull/916))
- `serve --http` now serves the handshake-era MCP transport statelessly, so replicas
  of one gateway are one server to a client. A session lived in a single replica's
  memory, so a client that initialized against one pod and called against another was
  told `Session not found`; session affinity could not fix that, because a pin does not
  outlive its pod. `initialize` no longer returns an `Mcp-Session-Id`, a stale one is
  ignored rather than refused, and `DELETE /mcp` answers 405 because there is no session
  to terminate — see UPGRADE.md. The 2026-07-28 revision is unaffected: SEP-2567 removed
  sessions and it was already served this way. Session suspension, authorization and
  resumability are unchanged. (#877) ([#929](https://github.com/mcp-hangar/mcp-hangar/pull/929))

### Fixed

- A replica no longer loses tools when a peer restarts a server. The tool-catalogue
  handler was classified as a projection, so it ran on peers' `McpServerStarted`
  events -- but it rebuilds from the local aggregate rather than from the event
  (which carries `tools_count`, not schemas), and the rebuild is a replace. A
  follower whose own copy of that server was cold therefore rebuilt it from nothing
  and deleted a catalogue it was correctly serving. It is now `HandlerKind.LOCAL_VIEW`,
  a third kind for handlers that read local state and so, like effects, must run only
  on the instance that produced the event. (#922) ([#926](https://github.com/mcp-hangar/mcp-hangar/pull/926))
- A restart no longer removes a human-consent gate the configuration still
  declares. The tool-access-policy store held only `allow_list` and `deny_list`,
  and the startup replay rebuilt a policy from exactly those two and assigned it
  over whatever the resolver held. YAML registers policies earlier in the same
  boot, so a target with `tools.approval_list` and any prior REST policy update
  came back **ungated** — and the startup reachability check, running after the
  replay, saw nothing left to demand the gate and started clean.

  The store now persists `approval_list`, `approval_timeout_seconds` and
  `approval_channel`, and the replay hands back whole policies rather than two
  lists a caller has to remember to widen. An existing database is migrated in
  place on first open. A row written by an older build carries NULL approval
  columns; rather than let that erase a gate the resolver already holds, the
  replay carries the in-force gate forward and logs
  `tap_replay_carried_approval_gate`.

  The REST update path now persists the same policy it enforces. It already
  preserved the gate in memory but handed the store the command's two lists, so
  the store held less than the resolver — which is what the next restart replayed.

  No action needed on upgrade. If a gate was lost to this on an earlier restart,
  it comes back on the next one, because the YAML declaration was never the thing
  that went missing. ([#917](https://github.com/mcp-hangar/mcp-hangar/pull/917))
- A `front_door` gateway now starts every configured mcp_server when it starts, so
  `tools/list` stops being a readout of one replica's warm-up history. Previously a
  replica that had started nothing had discovered nothing, so after any restart it
  served an empty tool list to a valid tenant with no client-reachable way to fix it
  (the meta-API is not projected for an ordinary tenant, a known tool name resolves
  against the same empty map, and health checks skip cold servers), and two replicas
  that had warmed different servers answered the same tenant differently. Warming runs
  on its own thread so readiness never waits on a backend handshake, and a backend that
  fails to start is logged (`front_door_warmup_failed`) rather than costing the others
  their projection. `egress` mode is unchanged: backends still start lazily on first
  use. (#878, #885, #886) ([#927](https://github.com/mcp-hangar/mcp-hangar/pull/927))

## [2.6.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.3...v2.6.0) (2026-08-11)

### Added

- **core:** a `front_door` gateway now serves each caller the management tools it
  is authorized to call, instead of serving none to anybody. The mode swapped the
  whole surface at bootstrap -- flat upstream names for everyone, `hangar_*` for
  nobody -- so an operator on a front door had no control plane over MCP at all,
  and turning the mode off to get one handed every agent the entire meta-API.
  Satisfying both meant running two instances.

  The decision is the one the invoke path already makes: a management tool appears
  in `tools/list` exactly when the caller may call it, resolved from the same
  `TOOL_PERMISSIONS` table and the same authorizer. So the list cannot drift from
  the enforcement, a tool that was shown is callable, and a tool that was not is
  still `-32601` if a client guesses the name. The surface is as narrow as the
  caller's role: a principal that may invoke tools and administer nothing sees only
  upstream tools, an operator holding `mcp_servers:read` reads the fleet, and
  neither gets anything it could not already do over REST.

  Stricter than the invoke path in one respect, deliberately: with auth off the
  management surface is empty rather than complete. `--unsafe-no-auth` allows every
  invoke for backward compatibility, but projecting on that rule would hand an
  unauthenticated front-door caller a control plane it does not have today.

  `egress` is unchanged and still serves every caller the whole meta-API -- there
  it *is* the surface, and a client with no `hangar_call` can reach no upstream
  tool at all.

  Also adds `mcp_hangar_projected_tools`, a histogram of how many tools a
  front-door `tools/list` returned, split by `kind=governed|management`. The
  surface sits in an agent's prompt prefix and is paid for on every turn, and
  nothing on the server side could see how large it was ([#912](https://github.com/mcp-hangar/mcp-hangar/pull/912))

### Fixed

- **core:** the README described digest pinning as failing closed without saying
  what it needs to fire. A pin was addressable only per tenant, so on a gateway
  with authentication off it matched nothing -- and the same list two lines down
  states the front-door precondition plainly ("fail-closed on unknown identity"),
  so the omission read as an absence of one rather than an oversight. The bullet
  now names both forms: the all-tenants block that holds any caller, and the
  per-tenant one that needs authentication for a caller to arrive carrying a
  tenant ([#911](https://github.com/mcp-hangar/mcp-hangar/pull/911))
- **core:** the SSRF denylist accepted IPv4-mapped IPv6 forms of addresses it
  refused in ordinary form. `::ffff:169.254.169.254` and `::ffff:127.0.0.1`
  passed both the floor and the human private-range checks because membership of
  an `IPv6Address` in an IPv4 network is always false. `_in_any` now normalizes
  mapped addresses before the check, so mapped and unmapped forms of the same
  host get the same answer at registration and at connect-time pinning ([#900](https://github.com/mcp-hangar/mcp-hangar/pull/900))

### Security

- **core:** twenty-one of the twenty-two `hangar_*` tools authorized nothing.
  `hangar_call` checked `tool:invoke` for every call it dispatched; `hangar_start`,
  `hangar_stop`, `hangar_load`, `hangar_unload`, `hangar_reload_config`,
  `hangar_quarantine`, `hangar_approve` and the rest mutated the fleet on the
  say-so of anyone who got past authentication. The same operations over REST have
  been permission-gated since 2.2.0, so with auth on, one identity in one process
  was refused `POST /api/mcp_servers/{id}/stop` and accepted on `hangar_stop`.

  Four places could have enforced it and none did: the MCP endpoint's ASGI wrapper
  authenticates and never authorizes, no server middleware is installed, the
  shared tool decorator did rate limiting and validation only, and the tool bodies
  dispatch straight to the command bus.

  Authorization is now resolved from the tool name against a declarative table, the
  same inversion the REST route table made and for the same reason -- a tool absent
  from the table is refused rather than public. Each entry mirrors what the REST
  route performing the same operation already requires, so no role changes: reads
  take `mcp_servers:read`, lifecycle takes `mcp_servers:lifecycle`, load and unload
  take `mcp_servers:write`, reload takes `config:reload`, the discovery tools split
  into `discovery:read` / `trigger` / `approve`. Auth off remains allow-all, as it
  already was on the `hangar_call` path, so a `--unsafe-no-auth` gateway is
  unchanged.

  **A principal that could drive these tools over MCP without holding the matching
  permission will now be refused.** If an API key was working through `hangar_*`
  because MCP asked for nothing, it needs the role its REST equivalent has always
  needed ([#910](https://github.com/mcp-hangar/mcp-hangar/pull/910))
- **core:** a `remote` upstream declared in `config.yaml` gets neither half of the
  SSRF policy, and now says so at startup. `enforce_ssrf` is set by the command
  handler behind the REST API and discovery and nowhere else, so an endpoint the
  API answers `400 ssrf_blocked` for -- `http://169.254.169.254/…`,
  `http://10.0.0.5:8080/mcp` -- is accepted from the file without comment, and the
  connect-time re-resolution and IP pinning added in 2.5.0 never runs for it
  either. That second half is the one that closes DNS rebinding, so a config-file
  upstream declared by hostname is re-resolved by httpx on every connect with no
  policy applied.

  The exclusion is deliberate: the operator's file is trusted, a config-file
  upstream on a private address is usually meant, and applying the strict policy
  there would refuse endpoints an operator chose. What was missing is that the
  decision was invisible outside the source -- an operator who moved an upstream
  out of the API and into the file lost two controls silently. Boot now logs one
  line per such upstream naming it, its endpoint, and which protections do not
  apply; an endpoint the strict policy would have refused outright is called out
  in those terms rather than in general ones. Nothing is refused and no upstream
  changes behaviour ([#908](https://github.com/mcp-hangar/mcp-hangar/pull/908))
- **core:** digest pinning enforced nothing on a gateway with authentication
  disabled, which is the configuration most evaluations run. A pin was
  addressable only under `tool_projection.tenant_overrides.<tenant>.pins`, and
  `resolve_pin` looked it up by tenant id -- but a tenant id reaches the call path
  from exactly one place, `Principal.tenant_id`, and with auth off every caller is
  anonymous and carries `None`. So no pin was ever matched, the gate took its "no
  pin" branch, and every call went through unverified while `initialize` kept
  advertising `io.mcp-hangar.digest-pinning` with all three enforcement modes.
  Drift stayed computable and nothing stopped it. The same miss took out the task
  path with it: the pin is what `create_task` binds a relayed task to, so tasks
  were never bound to a digest either and the fail-closed re-verification on
  result retrieval never had anything to check.

  Pins can now be declared for all tenants, alongside the `withdrawn:` list they
  mirror, and that block holds a caller carrying no tenant identity:

  ```yaml
  tool_projection:
    digest_enforcement: block
    pins:
      refund: <sha256>
  ```

  A pin declared for a specific tenant still wins over the all-tenants one for
  that tenant -- narrowest first, the order the tool-access policies already
  resolve in. And a configuration that declares per-tenant pins while
  authentication is off no longer starts: it names the pins it found and the auth
  setting that makes them unmatchable, and points at both ways out ([#907](https://github.com/mcp-hangar/mcp-hangar/pull/907))

## [2.5.3](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.2...v2.5.3) (2026-08-11)

### Added

- **core:** a `front_door` gateway that serves no tools now says why. Three very
  different situations used to produce the same 200, the same `{"tools": []}` and
  nothing in the log: the caller carried no tenant identity (a fail-closed deny),
  the replica had discovered nothing yet (a wrong answer that a restart produces
  on its own), or policy removed every tool (the one case where the empty list is
  true).

  An operator watching a front door that had just been rolled saw healthy pods, a
  successful response, and tenants reporting that everything had vanished.

  Two new signals:

  - a log line naming the cause -- WARNING for the two faults, INFO for the
    correct answer, throttled to once a minute per cause so a standing condition
    cannot bury its own first occurrence;
  - `mcp_hangar_empty_projection_total{reason=...}`, with reasons `no_identity`,
    `nothing_discovered` and `filtered`. Not labelled by tenant, deliberately: a
    public front door has unbounded tenant cardinality, and the log line carries
    the tenant for the follow-up. The counter is not throttled, so the rate stays
    truthful.

  The missing-identity deny in `front_door` mode also logs at WARNING now,
  naming that branch specifically rather than leaving a policy-shaped symptom
  behind a wiring problem. ([#895](https://github.com/mcp-hangar/mcp-hangar/pull/895))

### Fixed

- **core:** the handshake advertised `prompts` and `resources` and served
  neither. A client that sees `prompts` advertised and gets `[]` back concludes
  the upstream *has no prompts* -- which is a different statement from *this
  gateway does not carry prompts*, and the client had no way to tell them apart.
  Both capabilities are now withdrawn while nothing is registered under them, on
  `initialize` and on the SEP-2575 `server/discover` result alike.

  `prompts/*` and `resources/*` consequently answer `-32601` (method not found)
  instead of an empty list. That is the honest reply from a server that does not
  claim the capability, and a conformant client that reads capabilities first
  will not call them at all. If you have a client that calls `prompts/list` or
  `resources/list` unconditionally and treats an error as fatal, it needs to
  check the advertised capabilities -- which it should have been doing.

  Derived rather than hard-coded: the capability follows what is actually
  registered, so proxying an upstream's prompts and resources (#889) turns both
  back on without touching this code. ([#891](https://github.com/mcp-hangar/mcp-hangar/pull/891))
- **core:** the gateway introduced itself to every upstream MCP server as
  `mcp-registry / 1.0.0` -- a product name that has not existed for a long time,
  at a literal version that never moved while the gateway sending it was 2.5.2.
  It now sends `mcp-hangar` and the running package version, read from package
  metadata so the two cannot drift apart again.

  This is what an upstream operator sees in their logs when working out who is
  calling them, and it is not only the handshake: the same identity rides
  `params._meta["io.modelcontextprotocol/clientInfo"]` on every request to a
  modern upstream. Nothing needs to change on your side -- but if you match on
  `mcp-registry` in upstream log filters, alerting or client-specific
  workarounds, those match on `mcp-hangar` from this release. ([#890](https://github.com/mcp-hangar/mcp-hangar/pull/890))
- **core:** the gateway never finished the MCP handshake with an upstream. It
  sent `initialize` and then went straight to `tools/list`, skipping the
  `notifications/initialized` the lifecycle requires, so every upstream -- stdio,
  docker and remote alike -- was left permanently mid-handshake.

  A server is entitled to defer work until that notification arrives, and the
  official reference server does exactly that: a tool registered in its
  `oninitialized` handler was neither listed nor callable through Hangar (12
  tools discovered where a finished session sees 13), with nothing logged to
  suggest anything was missing. If your upstream registers tools, prompts or
  resources on initialization, this release discovers them for the first time --
  so a catalogue may legitimately grow after upgrading.

  The notification is best-effort: an upstream that mishandles it gets a warning
  in the log, not a failed start. Both transports gained a `notify()` primitive
  to make it possible at all -- neither could previously send a message without
  an id. ([#892](https://github.com/mcp-hangar/mcp-hangar/pull/892))
- **core:** a tool definition lost everything except `name`, `description` and
  `inputSchema` on its way through the gateway. `title`, `annotations`,
  `execution`, `icons` and the upstream's `_meta` were discarded at discovery, so
  no surface downstream could serve them.

  `annotations.readOnlyHint` and `destructiveHint` are how a client or an agent
  harness decides whether a call needs a human in front of it. Behind Hangar
  every tool looked alike, so that decision degraded to pattern-matching on tool
  names -- the failure mode a policy enforcement plane exists to remove. `title`
  is what a UI shows, and `execution.taskSupport` is how a client knows a tool
  must be invoked as a task.

  All five now travel from `tools/list` through to `hangar_tools`, the
  `front_door` flat projection and the REST tool views alike. The flat projection
  additionally regains `outputSchema`, which it dropped even though the other
  surfaces kept it -- a client behind the front door had nothing to validate
  structured output against.

  Tool digests are deliberately unchanged: the pinned surface is still
  `{description, inputSchema, outputSchema}`, so no existing pin is invalidated
  by this release. Whether `annotations` belongs inside the pinned surface is a
  separate question, filed rather than decided here. ([#893](https://github.com/mcp-hangar/mcp-hangar/pull/893))

## [2.5.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.1...v2.5.2) (2026-08-10)

### Fixed

- **core:** `MCP_TRUSTED_HOSTS` did not reach the MCP endpoint. The app was built
  with the SDK's default transport security, which derives its allowlist from the
  SDK's own bind host, so `/mcp` answered `421 Invalid Host header` to the
  gateway's Service DNS name and to every Ingress host while the REST API on the
  same process accepted them -- the two read different lists. Both serving paths
  now build the guard from the configured allowlist, expanding each entry to match
  with and without a port (the SDK compares the raw `Host` header, everything else
  in Hangar strips it), with `*` opting out as it does elsewhere. Origins come from
  the same `MCP_CORS_ORIGINS` list the WebSocket handshake already used. Permitted origins are the served hosts plus `MCP_CORS_ORIGINS`, so a
  same-origin browser request keeps working while a foreign one is still
  refused ([#871](https://github.com/mcp-hangar/mcp-hangar/pull/871))
- **core:** `provider-admin` could not deliver an egress policy. The route table
  maps `/api/mcp_servers/{id}/l7_policy` to `policy:write` -- the permission the
  role holds and the reason it exists -- but the two handlers ran a second,
  in-handler check for `mcp_servers:write` on top, which `provider-admin` does not
  hold and `developer` does. The operator's push answered 403 while the
  `MCPEgressPolicy` CR still reported `Compiled` and `BackstopApplied`, so the
  policy enforced its L3/L4 half and silently dropped its L7 half. Authorization
  for both handlers now comes from the route table alone ([#870](https://github.com/mcp-hangar/mcp-hangar/pull/870))
- **core:** `tool_access.mode: front_door` projected zero tools to every
  authenticated tenant over Streamable HTTP. The SDK hands each lowlevel handler a
  per-request context carrying the HTTP request, and therefore the authenticated
  principal; the `tools/list` and `tools/call` adapters were handed it and dropped
  it, so both read `identity_context_var` -- which the ASGI wrapper sets in a
  different task -- found nothing, and the resolver took its `member_id is None`
  deny-all branch. An empty tool list is indistinguishable from "no tools
  configured", so nothing said so. Both adapters now bind the caller for the
  duration of the call, through the same bridge tool bodies already used ([#874](https://github.com/mcp-hangar/mcp-hangar/pull/874))
- **core:** `mcp-hangar auth bootstrap-admin` refused to run on a deployment that
  had made the one storage decision. It consulted only `auth.storage.driver`,
  which defaults to `memory`, and answered "driver 'memory' is not durable" -- on
  exactly the deployments where it is the only way in, since `/api/auth/**`
  requires an admin principal with no carve-out for the first call. It now uses
  the backend `persistence.backend` selected, which is durable by construction.
  The claim it makes also stopped colliding with a configured `auth.role_assignments`
  entry for the same principal: the admin assignment is inserted with the same
  conflict tolerance `assign_role` has always had, on both backends ([#873](https://github.com/mcp-hangar/mcp-hangar/pull/873))
- **core:** an auth-enabled gateway could not start on a fresh database once
  `persistence.backend` was set. The one-storage branch in `auth/bootstrap.py`
  returns the backend's API-key, role and tool-access-policy stores as they are,
  and those three keep schema creation in `initialize()` -- which nothing called,
  on either backend. Startup reached the auth bootstrap and died on
  `relation "roles" does not exist`, or, with no `role_assignments` configured to
  trip it, on `tool_access_policies` a few lines later; SQLite failed the same way
  with `no such table: roles`. Both backends now initialise those stores when they
  build them, the way the event store already did. The legacy
  `auth.storage.driver: postgresql` branch also stopped returning no tool-access
  store at all, which is why naming the backend a second time was not a workaround
  either ([#869](https://github.com/mcp-hangar/mcp-hangar/pull/869))

## [2.5.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.0-rc.4...v2.5.1) (2026-08-10)

### Fixed

- **core:** the `hangar_sources` tool description now lists the `id` field the tool
  has returned since 2.5.0. That docstring is what an MCP client reads verbatim to
  learn the tool's shape, and it still described the seven pre-2.5.0 fields, so a
  client had no way to know the addressable id was there. The description also says
  what the id is for: it is the id `/api/discovery/sources/{id}` takes, and a source
  declared in `config.yaml` derives it from its `source_type`, so it survives a
  restart. No behaviour change -- the returned payload is the same as in 2.5.0 ([#843](https://github.com/mcp-hangar/mcp-hangar/pull/843))
- **core:** a `coordination:` block with no `persistence.backend` is refused at
  startup instead of booting into the failure the block exists to prevent. The
  check only refused a backend that could not be shared and returned early when no
  backend had been selected at all -- but with no backend there is no lease keeper
  either, so `may_manage()` is True in every process, every replica runs the
  management loops and every replica reports `manages_fleet: true`. A deployment
  still on the legacy per-subsystem keys (`event_store.driver: postgresql`,
  `auth.storage.driver: postgresql`) shares one database and declares
  coordination, and was never asked the question. Such a configuration now fails
  the boot with a message naming the missing decision: set
  `persistence.backend: postgresql`, or remove the `coordination:` block to run as
  a single gateway. ([#841](https://github.com/mcp-hangar/mcp-hangar/pull/841))

### Security

- **core:** the connect-time SSRF re-check shipped in 2.5.0 did not survive a
  restart. The flag that turns it on -- together with the provenance and the
  runtime-reported addresses it judges an endpoint against -- has a place on the
  stored configuration snapshot, but nothing ever wrote it there, so every server
  rebuilt from its record came back unguarded: `enforce_ssrf` off, provenance
  HUMAN, no runtime addresses. That covers both paths that rebuild a server from
  the record -- recovery on restart, and the fleet projection on a replica that
  learned of the registration from the event log. Registration-time validation
  was unaffected, which is what kept this quiet: the endpoint was still checked
  once, when it was registered, and only the DNS-rebinding defence on every later
  connection lapsed.

  Read it this way for a running deployment: on 2.5.0 the connect-time guard
  protected only remote servers registered by the process currently serving them.
  A gateway that has restarted since a remote server was registered has been
  connecting to that endpoint with registration-time validation alone, and so has
  any replica that did not perform the registration itself. A discovered server
  keeps its runtime-scoped addresses across the same trip, so its legitimate
  private container address is not refused once the guard is back on.

  **Servers registered under 2.5.0 are covered by the upgrade.** Recording the
  flag on its own would have fixed new registrations only: every row already in
  the store says `enforce_ssrf: false`, because that was the field's default
  before anything wrote it, and an update does not repair such a row -- it records
  the aggregate that was itself rebuilt with the flag off. Those servers would
  have stayed unguarded permanently, curable only by deleting and re-registering
  them. So the guard is now derived when the record shows what registration
  already checked: a remote mode with an endpoint. Restart the gateway and the
  existing fleet is guarded; no re-registration, no edit to the store.

  Guarding is also pinning, which is the part worth knowing before it surprises
  someone. A guarded connection goes to one address the policy validated, with
  the original hostname kept for the `Host` header and the certificate, rather
  than to whichever address the client would have picked. For an upstream behind
  several A or AAAA records that means the resolver's first answer instead of
  httpx's own multi-address fallback, so a dead address behind a healthy name now
  fails the call rather than being skipped. That behaviour shipped in 2.5.0; what
  changes here is how much of the fleet it applies to.

  One case is deliberately left as the upgrade found it. A row written before
  this fix says nothing about provenance, so a server that discovery registered
  comes back as HUMAN with no runtime addresses -- and applying the strict policy
  to a container or pod address would refuse, on every call, an upstream that
  works today. The endpoint is what tells the two apart: an endpoint that passed
  the strict check at registration cannot be a private literal, so a stored
  endpoint that *is* one can only have come from the scoped discovery path, and
  it keeps 2.5.0's behaviour rather than becoming an outage. Re-registering such
  a server -- or letting discovery register it again -- writes the real
  provenance, and the guard comes back with the scoping that makes its address
  legitimate. ([#842](https://github.com/mcp-hangar/mcp-hangar/pull/842))

## [2.5.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.0-rc.4...v2.5.0) (2026-08-09)

### Fixed

- **core:** environment-variable interpolation works again on the programmatic
  `bootstrap(config_dict=...)` / facade path. A rc.4 change removed the per-auth
  interpolation and left the whole-document pass only on the file loader, so a
  config passed as a dict had no interpolation at all: `auth: {bearer_token:
  "${API_TOKEN}"}` was sent literally to the upstream (a 401 on every call) and a
  missing variable no longer failed the boot closed. The dict path now
  interpolates the document once at its entry point, matching the file path and
  restoring fail-closed-on-missing-variable. ([#838](https://github.com/mcp-hangar/mcp-hangar/pull/838))
- **core:** the persistence-backend completeness guard now invokes each concern
  instead of only checking that the method exists. A third-party backend whose
  concern method is callable but returns `None` -- exactly how the tool-access
  policy store was once silently disabled -- passed the guard, because it only
  tested callability. `create_backend` now calls each concern and treats a `None`
  return as a missing concern, so an incomplete backend is refused as the
  docstrings promise. Built-in backends cache their adapters, so the extra call is
  free. ([#837](https://github.com/mcp-hangar/mcp-hangar/pull/837))
- **core:** the "certificate verification is off for this upstream" startup
  warning no longer fires when `tls.verify_ssl: false` is set alongside a
  `tls.ca_cert_path`. The CA path wins in the client -- verification is enforced
  against that CA -- so the old warning contradicted the actual behaviour and sent
  an operator debugging a failed handshake toward the very setting doing the
  enforcing. That combination now logs an accurate message saying verification is
  enforced against the configured CA; the "verification is off" warning fires only
  when verification is genuinely off. ([#836](https://github.com/mcp-hangar/mcp-hangar/pull/836))
- **core:** fixes on the auth and config-error surfaces. `auth bootstrap-admin`
  no longer prints an API key that no authenticator would accept (an OIDC-trusted
  deployment with `auth.api_key.enabled: false`), and a flagless re-run no longer
  claims the one-shot claim is unspent when it has already been spent -- both
  answers now consult the store first, via a new read-only
  `is_initial_admin_bootstrapped` check that costs nothing. `POST /api/config/reload`
  maps only a genuine "cannot write the backup file" condition to `503`; an
  operator-input config error is now a `500` with a sanitised message instead of a
  retryable `503` that surfaced internal exception text (paths, server ids) to the
  caller. The auth store's read-only PostgreSQL paths now commit or roll back
  rather than leaving a borrowed connection idle in transaction. ([#835](https://github.com/mcp-hangar/mcp-hangar/pull/835))
- **core:** discovery source management now works end to end. Triggering a scan
  awaits the discovery cycle instead of dropping the coroutine, so the endpoint no
  longer reports a fabricated success while nothing runs; enabling, disabling, or
  reconfiguring a source reaches the running source rather than only its registry
  spec, so the listing and the toggle agree; a deleted source is no longer
  re-advertised with an id whose scan/enable routes then answer `404`; and the id
  is emitted from the source status itself, so the REST API and the MCP
  `hangar_sources` tool both carry it. The mutating source-management surface is
  labelled Preview for 2.5.0, signalled by an `X-Hangar-Preview` response header. ([#834](https://github.com/mcp-hangar/mcp-hangar/pull/834))

### Security

- **core:** the SSRF check that guards a remote MCP server's endpoint is now
  enforced at connect time, not only when the server is registered. httpx
  re-resolved the hostname itself on every connection with no second check, so a
  human-registered name that resolved to a public address at registration could be
  re-pointed at an internal one -- `169.254.169.254`, `10.x`, `127.0.0.1` -- before
  the next tool call (DNS rebinding). The client now re-applies the same policy on
  every request and pins the connection to the validated IP, keeping the original
  hostname for the `Host` header and TLS certificate verification. A
  discovery-sourced endpoint may still be private, but only at an address the
  container runtime reported for it. ([#836](https://github.com/mcp-hangar/mcp-hangar/pull/836))

## [2.5.0-rc.4](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.0-rc.3...v2.5.0-rc.4) (2026-08-08)

### Fixed

- **core:** a secret containing a literal `${...}` no longer fails the boot. Moving `${VAR}` interpolation out to the whole document left the original call inside `mcp_servers.<id>.auth` where it was, so that one block was interpolated twice. The second pass reads the output of the first, which makes it not a no-op: a generated password like `R9${x}q!` arrived correctly from the environment and was then read as another reference, refusing startup with `Required environment variable '${x}' is not set` -- or, if `x` happened to be set, substituting again and configuring the upstream with a credential nobody wrote. The document is interpolated once as it is read, and what comes out is a value rather than more configuration. `UPGRADE.md` now also names the consequence that moved with it: an unset `${VAR}` with no `:-default` has always been fail-closed and now fails the whole boot, not only the `auth` sub-block ([#830](https://github.com/mcp-hangar/mcp-hangar/pull/830))
- **core:** the discovery registry lists what the orchestrator runs, rather than a second reading of `config.yaml`. Giving a configured source an id fixed "visible but not scannable" by parsing the configuration again in `_register_configured_sources`, and the two readings disagreed in both directions. A source whose `mode` was misspelt was built anyway -- the builder resolves anything that is not `authoritative` to additive -- so it appeared in `GET /api/discovery/sources` with an id, while `DiscoveryMode("additivee")` raised in the second reading and `POST /api/discovery/sources/<id>/scan` answered 404 for the id the listing had just handed out. A source that failed to build, on a missing optional dependency or any other error, was absent from the listing and registered regardless, so a scan on its derived id answered `200 {"scan_triggered": true}` for something that does not exist. Membership now comes from `DiscoveryOrchestrator.get_sources()`, and a spec carries the mode its built source is actually running in; the configuration is still where a source's own settings come from ([#831](https://github.com/mcp-hangar/mcp-hangar/pull/831))
- **core:** `auth bootstrap-admin` no longer advises a re-run at the moment re-running becomes impossible. Without `--show-key` it closed with "If API keys are this deployment's only authenticator, re-run with `--show-key` -- the claim is one-shot, so do it now rather than after", and the claim had been spent by the line above it: the second run answers "The initial administrator has already been bootstrapped", the key it minted is stored hashed, and `bootstrap-admin` is the only subcommand in the auth CLI. An API-key-only deployment was left with a credential nobody had ever seen and no way to reach its own gateway. The choice is made before the claim instead: with no trusted OIDC issuer, omitting `--show-key` is refused while the claim is still unspent, so the advice can actually be taken. A configuration with no authenticator at all is refused on the same grounds. The refusal for an already-spent claim now names recovery that does not require already holding the credential, and the closing message on an OIDC deployment states that the secret is gone rather than implying a second chance ([#833](https://github.com/mcp-hangar/mcp-hangar/pull/833))
- `mcp-hangar auth bootstrap-admin --show-key` prints the bootstrap API key's secret, so a deployment whose only authenticator is API keys can obtain its first credential. Every `/api/auth/**` route requires an admin principal with no carve-out for the first call, so the first key cannot be minted over HTTP; the command that exists to break that created an API key as part of its atomic claim and then discarded the secret. That default is right for the case it was built for -- an OIDC principal authenticates on its own identity and needs no key -- but it left an API-key-only deployment with no way to reach its own gateway, and with an unusable key row in its database. The secret stays unprinted unless the flag asks for it, and the message when the flag is absent now names it, because the claim is one-shot and an operator who learns about it afterwards has no second chance. ([#824](https://github.com/mcp-hangar/mcp-hangar/pull/824))
- `POST /api/config/backup` says why it failed instead of answering with a bare 500. The backup is written beside the configuration file, so it fails wherever that directory is not writable by the process -- which is every deployment using the published image, where `/app` belongs to root and the gateway runs as `hangar`. The caller received `An internal server error occurred.` with the real reason (`PermissionError: [Errno 13] Permission denied: 'config.yaml.bak1'`) visible only in the log, which tells an operator the gateway is broken when the gateway is working and the filesystem said no. An `OSError` from the write now becomes a `ConfigurationError` naming the path and the reason, and `ConfigurationError` reaching the API maps to 503 rather than 500: a statement about the deployment, not about the request. Anything that is not an `OSError` is still an unexpected failure and still surfaces as one. ([#823](https://github.com/mcp-hangar/mcp-hangar/pull/823))
- A discovery source declared in `config.yaml` can now be named and scanned through the API. There were two registries and a configured source only ever reached one of them: it went to the orchestrator, which runs it, while the UUID-keyed `DiscoveryRegistry` was created empty and only the REST API ever wrote to it. So `POST /api/discovery/sources/<id>/scan` answered 404 for every id an operator could obtain, and `GET /api/discovery/sources` returned no `id` to try in the first place. Configured sources are registered at bootstrap with an id derived from the source type rather than generated -- the orchestrator keys its sources by type, and a random id would change on every restart, so a scan a script triggered yesterday would address nothing today -- and the listing now carries that id, because it is what every other route on the resource takes. Registering changes nothing about execution: the orchestrator still owns the running source. ([#825](https://github.com/mcp-hangar/mcp-hangar/pull/825))

### Security

- Per-server TLS settings now reach the connection. `httpx.Client(verify=...)` only configures the transport httpx would have built for itself, and this client passes `transport=` explicitly for retries -- so the transport was constructed without `verify` and used the default trust store, silently discarding every TLS setting an operator could write. Measured against a self-signed upstream on 2.5.0-rc.3, through the same httpx: `verify=False` with no explicit transport connects, `verify=False` plus a transport built without it fails, and a transport built with `verify=False` connects. It failed **closed**, which is why it went unnoticed -- `tls.verify_ssl: false` simply did not work and looked like a stubborn certificate. `tls.ca_cert_path` rides the same argument and was discarded the same way, and that one has no safe reading: it is how a deployment trusts its own internal CA, so an upstream behind a private CA was unreachable with no way to fix it from configuration. Both are honoured now, and `verify=` is gone from the client call so there is no longer a second place that looks like the setting and is not. ([#822](https://github.com/mcp-hangar/mcp-hangar/pull/822))
- Disabling certificate verification for an upstream now logs a warning naming the endpoint. The setting changed meaning in this release: until 2.5.0 `tls.verify_ssl: false` was accepted and silently discarded, so a configuration carrying it did nothing, and now it does exactly what it says. Whoever wrote that line may no longer be reading, and the value was previously visible only as a field on an ordinary info line among dozens. Trusting a private CA through `tls.ca_cert_path` is verification and stays quiet. ([#826](https://github.com/mcp-hangar/mcp-hangar/pull/826))

## [2.5.0-rc.3](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.0-rc.2...v2.5.0-rc.3) (2026-08-07)

### Changed

- A `coordination:` block plus a `subprocess`, `docker` or `container` server in `config.yaml` now refuses to start, naming every offender at once. Registering such a server through the API was already refused where storage is shareable, and launching one on a follower refused again -- but a server declared in configuration goes through neither path: it is loaded on every replica and only the lease holder can start it. What an operator saw was not an error but `GET /api/mcp_servers/<id>/tools` answering with five tools on one pod and an empty list on the others, plus a 409 from whichever replica the load balancer picked. The question is asked on the axis the operator controls: the `coordination:` block is the statement that these replicas are meant to be one gateway, so without it a single gateway that merely uses PostgreSQL keeps running its child processes exactly as before. The registration refusal also stops telling a single instance to run a single instance -- the condition is storage peers can share, and the message now says so and names `persistence.backend: sqlite` as the alternative to `remote` mode. ([#815](https://github.com/mcp-hangar/mcp-hangar/pull/815))

### Fixed

- `${VAR}` in configuration is interpolated everywhere, not only inside `mcp_servers.<id>.auth`. The documentation has always described it as a property of configuration -- the production checklist tells an operator to keep secrets out of the file this way, the transport guide says "configuration values support environment variable interpolation", and the reference documents it for Langfuse keys -- and it was implemented for one sub-block. Found by running the multi-replica cookbook against the published 2.5.0-rc.2 image: `persistence.postgresql.password: ${HANGAR_DB_PASSWORD}` reached psycopg2 as those twenty-two literal characters and every pod failed with `password authentication failed`, with the variable correctly set from a Secret exactly as the recipe and the Helm chart both instruct. The alternative -- writing the password into the file -- is what the checklist exists to prevent. A variable that is unset and has no default still fails the boot naming itself, which it did before for the one block that worked. ([#817](https://github.com/mcp-hangar/mcp-hangar/pull/817))

## [2.5.0-rc.2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.5.0-rc.1...v2.5.0-rc.2) (2026-08-07)

### Fixed

- Three things a lopsided replica set would not tell you. **Discovery configured on a replica that does not hold the management lease now says so.** The gate is right -- a follower running discovery would deregister servers off a view it does not own -- but it closed in silence, while every replica's boot log already announced its source count, which reads as "watching". A replica set whose discovery-configured replicas are not the holder discovers nothing; measured at zero cycles until the holder was killed. Paced like the tailer and the keeper: the first skipped cycle, then rarely, and one line when it resumes. **`GET /api/system` now reports the management lease actually in force** -- holder, generation, remaining time -- next to the tenure this instance would write. `expires_at` is written by the holder from *its own* `lease_ttl_s`, so a replica configured for a 10-second tenure that finds a holder configured for 60 waits 60: measured at 52 seconds, with nothing anywhere reporting the number being waited for. A materially longer tenure than configured is logged once as the config drift it is. **A follower refusing to start a `subprocess` or `docker` server now answers `409`, not `500`.** The refusal is correct and travelled as a generic start failure, telling the caller a gateway was broken when it was behaving exactly as designed; it is now a domain error the model lets through unwrapped, and its message names `manages_fleet: true` as the instance to ask. ([#813](https://github.com/mcp-hangar/mcp-hangar/pull/813))
- Two replicas booting against the same empty PostgreSQL no longer race to create the schema. `CREATE TABLE IF NOT EXISTS` reads as the safe spelling and is not concurrency-safe in PostgreSQL: two sessions can both find a table absent, both issue the create, and the loser dies on a system-catalog unique violation (`duplicate key value violates unique constraint "pg_type_typname_nsp_index"`). Sequentially it is idempotent, which is why it survived every test and every single-gateway deployment -- and a replica set is exactly a set of processes that start at the same instant against the same database. Measured on the first HA candidate: `replicas: 3` against an empty database crashed **two of the three** pods on first boot, three trials out of three, and the deployment then converged on the restart, so the only trace was a restart counter and a PostgreSQL catalog error in a log nobody reads. Every DDL statement in the PostgreSQL backend now takes one transaction-scoped advisory lock, and the saga store's dialect-agnostic migration runner takes the same key on a session lock. A structural test refuses the next adapter that creates a table without it. ([#812](https://github.com/mcp-hangar/mcp-hangar/pull/812))

## [2.5.0-rc.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.4.0...v2.5.0-rc.1) (2026-08-07)

### Added

- **core:** the event log can now be followed without losing events. `global_position` is a `BIGSERIAL`, and sequence *allocation* order is not commit order: two appenders can be handed positions 5 and 6, the holder of 6 can commit first, and a cursor that has advanced past 6 never sees 5 arrive. The PostgreSQL store's own docstring described this as reordering a reader "should tolerate"; measured against PostgreSQL 16, the event at 5 is not delivered late, it is **never delivered at all** ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 0.2 of the HA work in [#789](https://github.com/mcp-hangar/mcp-hangar/issues/789)). Nothing has broken so far only because the one caller reading by position runs once at startup, after the tail has settled. `IEventStore` gains `read_since(cursor)` and `tail_head()`, taking an opaque `TailCursor` rather than a number -- a position is a resume point only where appends are serialized, and a caller holding an integer has already assumed one store's answer. SQLite and the in-memory store keep resuming from a position and say why next to the declaration; PostgreSQL resumes from a transaction watermark (`pg_snapshot_xmin`) instead, which cannot pass a transaction that is still open. The alternative in the design note -- allocating positions from a counter row inside the append transaction -- was measured and rejected: it puts a row lock on the path of every tool invocation and stops scaling at four concurrent writers (~1650 appends/s flat against ~6600 for the sequence at sixteen, p99 5ms to 49ms), while the `xid8` column it replaces costs nothing measurable. A store that neither declares its positions commit-ordered nor implements its own resume token is refused loudly rather than allowed to skip quietly, and existing PostgreSQL installations take the new column by an instant `ALTER`, not a table rewrite ([#793](https://github.com/mcp-hangar/mcp-hangar/pull/793))
- **core:** a server registered on one replica is now servable on the others ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 2.3). It lived in the memory of whichever replica had registered it -- by an operator's request, or by the discovery loop that replica happened to be running -- so the others answered "no such server" for it until they restarted, and which replica knew about which server depended on where the load balancer had sent each registration. Fleet membership is now a projection: the tailed `McpServerRegistered` / `McpServerDeregistered` events update every replica's fleet. The event is the notification and the shared record is the content -- `McpServerRegistered` carries an id, a source and a mode, and enriching it with a whole configuration would mean versioning a persisted, replayable event every time a configuration field was added. Instead the projection reads the row from the storage backend every replica already shares, which works because of an ordering chosen earlier for a different reason: registration writes the snapshot **before** it joins the fleet and before it publishes, so the row is committed by the time the event exists. A server already present is left exactly as it is, because the local copy may be running and the record describes configuration rather than state; a missing record is reported rather than guessed at, since inventing a configuration would put a server in the fleet that nobody described. One definition of "rebuild a server from its record" is now shared with recovery, which had the only copy -- two would drift the first time a field was added, and the drift would show up as a field quietly absent on replicas that learned by tail ([#804](https://github.com/mcp-hangar/mcp-hangar/pull/804))
- **core:** the fleet-management loops now run only while this instance holds the management lease. Discovery, TTL deregistration and the metric snapshot worker are asked, **once per cycle**, whether they may run ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phases 1.2 and 1.3 of the HA work). Per cycle rather than once at startup: a lease lost mid-life has to stop the next cycle, not the next process, and an instance that checked once and kept going is precisely the stalled leader that fencing exists to catch -- fencing being a last line rather than a plan. The keeper acquires when the lease is free, renews on an interval well under the tenure, and treats losing it as an ordinary outcome rather than an error to retry through. Losing it has two shapes and only one is an answer: a renewal refused by the database is definite, while a database that does not answer at all leaves this instance knowing nothing -- so there is a **renew deadline**, measured with a monotonic clock and deliberately shorter than the TTL, after which the instance declares the lease lost by itself rather than waiting to be told. It gives up slightly early instead of slightly late, which is the direction where the failure is "nobody manages for a few seconds" rather than "two instances manage at once". Defaults mirror Kubernetes leader election (15s tenure, renewed every 5s, given up after 10s without a successful renewal) and are configurable under `coordination`. Stopping releases the lease, which is the difference between a rolling update that pauses management for a moment and one that pauses it for a TTL per pod. **Garbage collection and health checks are deliberately not gated**: they act on this replica's own child processes and its own connections to upstreams, so gating them would leak an idle subprocess on every follower and leave followers unable to notice that an upstream they serve traffic to had died. Without a storage backend there is no lease and nothing changes -- a standalone gateway has no peers to disagree with ([#796](https://github.com/mcp-hangar/mcp-hangar/pull/796))
- **core:** a management lease, so only one instance converges the fleet. Discovery, garbage collection, health decisions and TTL deregistration are convergence loops, and three replicas running them against one shared database produce the failure nobody can debug afterwards: a server registered by one replica and deregistered by another, in the same second, forever ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 1.1 of the HA work). `IManagementLease` is a row with a TTL and a **generation**, held in the storage backend the deployment already chose -- deliberately not a Kubernetes `Lease`, because core has to run on compose, on podman and from a `pip install`, and a coordination primitive that only exists inside a cluster would make those second-class. The generation is what makes a leader safe: a TTL alone does not stop a stalled holder from waking up after its lease expired and finishing a sweep that undoes its successor's work, because it has no way to know time passed. Carried into the `WHERE` clause of a destructive write, a stale generation matches zero rows and does nothing. PostgreSQL takes every decision inside a single conditional statement, against the database's clock rather than the caller's -- replicas do not agree about the time, and a lease compared against a local clock expires early on a fast node and late on a slow one; verified against a real server with sixteen threads racing for one lease. SQLite always grants it, which is the correct answer rather than a shortcut: its file admits one writer, so an unexpired row there can only be a dead predecessor, and waiting out the TTL would leave a standalone gateway managing nothing for fifteen seconds after a restart to protect a peer that cannot exist. It is still a real row, because the generation has to be monotonic across restarts for fencing to mean anything. Coordination is persisted state like any other, so it is the eleventh concern a backend must provide or be refused ([#795](https://github.com/mcp-hangar/mcp-hangar/pull/795))
- **core:** event handlers now declare what they do, and that decides where they may run ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 2.2). A **projection** keeps a local view -- the tool catalogue, a risk score, the websocket event feed -- and must run on every replica for every event, whoever produced it, or it is a view of a third of the system. An **effect** does something outward -- exports to a SIEM, charges a budget, sends an alert, takes an enforcement action -- and runs only on the instance that produced the event, which is exactly-once by construction because a tool call happens on exactly one replica. `subscribe` and `subscribe_to_all` now require `kind` as a keyword argument: there is no default that is right for both, and both wrong answers are silent -- an unclassified effect exports the same tool call from three replicas, an unclassified projection leaves two of them with a stale view. **This lands before the tailer that makes it matter, not after**: the tailer is what creates the duplicate-effect problem by delivering peers' events to every replica, so classifying afterwards would mean shipping a period in which three replicas send three CEF records for one tool call, and then re-deriving on the side what each of a dozen handlers actually does. Every handler in the tree is classified, with the reason written next to it, and a test fails the build on a subscription that declares no kind. Two are worth naming: the compliance exporter is an effect, because a wrong answer there is a compliance problem rather than a performance one; the tool-projection registry is a projection, because a replica that only learned about servers it started would serve a fraction of the catalogue, and which fraction would depend on where the load balancer sent each start request ([#799](https://github.com/mcp-hangar/mcp-hangar/pull/799))
- **core:** every domain event now carries the instance that produced it. `DomainEvent` had exactly two fields, `event_id` and `occurred_at`, so several replicas writing to one shared log produced rows nobody could tell apart. That is an audit inconvenience at one replica and a correctness gap at three: a replica publishes an event to its own handlers *and* appends it to the log it will later tail, so without a producer on the row it cannot distinguish its own append from a peer's -- it either delivers everything twice or skips a peer's event, with no way to know which ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), the first item of the HA work in [#789](https://github.com/mcp-hangar/mcp-hangar/issues/789)). The identity is **minted, not configured**: `HANGAR_INSTANCE_LABEL` (or the hostname, which under Kubernetes is the pod name) only prefixes it, and a per-process suffix is always appended, so three replicas rolled from one ConfigMap cannot end up sharing an identity -- a failure that nothing would have caught, since each would then treat its peers' events as its own and go quiet with every health check green. Events are persisted, so this is schema evolution on a compatibility surface: a row stored before the field existed still replays, and reads as `UNKNOWN_PRODUCER` rather than as "produced by whoever is reading it" -- the reverse would have a tailer silently drop history as its own work ([#792](https://github.com/mcp-hangar/mcp-hangar/pull/792))
- **core:** a replica now follows the shared event log, so it knows what its peers did ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 2.1). Without it, a gateway with three replicas has three separate views of one fleet: a server started on one is missing from another's tool catalogue, a risk signal seen by a third never reaches the other two, and which servers a replica knows about depends on where the load balancer sent each request. Three properties make following the log safe, and each was built before this so that none of them is a promise made here. It **skips its own events** -- a replica publishes locally *and* appends to the log it tails, so without the producer on the row it would apply everything it did a second time, and idempotent handlers would hide that until one of them was not. It **delivers to projections only**, because an effect belongs to the instance that produced the event, and running effects from the tail is how three replicas send three copies of every audit record. And it **resumes from a cursor the store defines** rather than from a position, because on PostgreSQL a position cursor loses events that commit out of allocation order. The cursor is ephemeral: it starts at the log head and dies with the pod, since a replica's view is rebuilt from a snapshot plus the tail on every start -- and the head is taken *before* the snapshot is read, so an event landing between the two is delivered rather than falling in the gap. A read failure does not stop the tail, and an event that cannot be applied does not stall it: a replica whose tail stopped would keep serving confidently from a frozen view. Verified against a real PostgreSQL with two independent replicas over one database: an event produced on A is delivered once on A and once on B, the SIEM receives one copy per event across the fleet, both replicas end with the same view, the log does not grow when a peer's event is applied, and a replica that joins late gets everything after it joined and none of the history before ([#801](https://github.com/mcp-hangar/mcp-hangar/pull/801))
- **core:** storage is one decision, and there are two separate backends to choose from. It used to be decided in two independent places -- `auth.storage.driver` and `event_store.driver` -- which nothing compared, so a deployment could keep API keys in PostgreSQL and its event log in a local file and look correctly configured from either end ([#779](https://github.com/mcp-hangar/mcp-hangar/issues/779)). The PostgreSQL side then covered API keys and roles and returned `None` for tool-access policies, silently disabling their management and their startup replay: a partial backend was expressible, so one shipped. `persistence.backend` now names a bundle of **every** persisted concern -- event log and delivery mark, server configuration, audit trail, saga state, approvals, API keys, roles, tool-access policies, metric history -- and the backend is refused unless it serves all ten, with the missing ones named. `sqlite` is the standalone answer and `postgresql` the multi-node one; they are separate implementations, not one with two modes, each owning its own driver and its own SQL with no dialect branch anywhere. Neither is privileged, and a third backend costs a package and an entry point under `mcp_hangar.persistence_backends`. Selecting a backend while a legacy driver key names a different one is a **startup refusal** rather than a precedence rule, because every precedence rule silently ignores half of what the operator wrote. **Omitting the block changes nothing**: every subsystem keeps configuring its own storage exactly as before ([#782](https://github.com/mcp-hangar/mcp-hangar/pull/782))

### Changed

- **core:** `subprocess` and `docker` servers are now refused in a deployment that shares its state with peers ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 4.1). Those modes do not describe a server the gateway talks to -- they describe one it *runs*: `docker run --rm -i` with stdin and stdout attached, held as a pipe inside one process. There is no address a peer could use, so a replica that learns about such a server and serves a call to it does not reach the existing copy; it starts **its own**, with its own child process and its own mounted volumes. Two writers to a store built for one, and a fleet whose answer depends on which replica the request reached -- and `_auto_add_volumes` hands a host path to any server whose name contains "memory", so the stateful case arrives by itself. That stopped being theoretical once a follower could learn about servers it had not registered, from the shared record at startup and from the tail immediately. Refused in two places on purpose: at **registration**, where the mistake is made and an operator can still act on it, with a message naming `remote` as the mode that works; and at **launch**, because a server can arrive from `config.yaml` or from a snapshot written before the rule, and by then the refusal has to be the one that holds. Both are asked per call rather than once at startup, so a lease lost mid-life stops the next start. A standalone gateway -- every deployment that has not selected a storage backend -- runs every mode exactly as before. Routing a follower's call to the holder was considered and rejected for now: it needs a peer-to-peer channel that does not exist, plus presence discovery, authentication between replicas and budgets across two hops, which is a larger piece of work than the whole of the rest of this phase ([#805](https://github.com/mcp-hangar/mcp-hangar/pull/805))
- **core:** the startup delivery sweep is now standalone-only, and effects follow the instance that produced the event ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 0.4). `dispatch_pending` reads the event log from one shared mark and hands everything past it to local handlers. That is right when this process is the only writer of that log and wrong the moment it is not, in both directions at once: it re-delivers *peers'* events to this instance's handlers -- a second SIEM export and a second cost record for work another replica already accounted for -- while the mark itself is advanced by whichever replica publishes next, so it moves past events a different replica appended and never delivered, and the sweep skips exactly what it exists to recover. Keying the mark per instance rescues neither direction: the instance identity is minted per process, so a row keyed by it is never found again after a restart and the sweep replays the entire log, while a key that is stable per replica leaves a replaced pod's backlog under an identity that never comes back, accumulating one dead row per rollout. So with a storage backend selected the sweep does not run, and it says so. The recovery has not disappeared, it has moved: a tool call happens on exactly one replica, so a replica exporting its own work and nobody else's is exactly-once by construction and needs no cursor at all. The residual exposure, stated rather than discovered, is an event appended by a pod that died before its handler ran -- a window of microseconds, since delivery is inline immediately after the append -- and that event is still in the log, so the gateway's own audit trail is complete either way ([#798](https://github.com/mcp-hangar/mcp-hangar/pull/798))
- **core:** a hangar cluster now requires PostgreSQL, and refuses to start without it ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790)). Several replicas on a file-backed backend do not collide: each pod gets its own file, grants itself its own lease -- the SQLite adapter always grants, correctly, because a file admits one writer -- runs its own management loops and holds its own fleet. They never disagree, because they cannot see each other, so every health check stays green while the deployment has as many fleets as it has pods. Confirmed on a real cluster before this existed: three replicas, all three answering `manages_fleet: true`, and the API also claiming `coordinates_with_peers: true` because a lease keeper existed -- a keeper is not coordination, a *shared* backend is. A `coordination:` block is now the statement that these replicas are meant to be one gateway, and it is refused on storage they cannot share, with a message naming both ways out. The question is asked on the axis the operator controls rather than by sniffing the environment: a thousand pods each with their own storage are a thousand gateways, which is a legitimate thing to run. A backend that cannot be shared no longer gets a lease keeper at all, since there is no peer for it to coordinate with, and `GET /api/system` reports `storage_is_shareable` alongside a `coordinates_with_peers` that is now true only when it is. A backend that has not declared itself shareable counts as unshared, because a backend whose adapters have not been examined for the question is not one to assume the answer for ([#808](https://github.com/mcp-hangar/mcp-hangar/pull/808))
- **core:** the configuration and audit repositories come from the selected storage backend too, which completes the set. They are built during `Runtime` construction, and the runtime is a frozen dataclass, so the storage decision now happens **before** the runtime is asked for rather than after -- selecting afterwards would have meant either mutating a frozen object or leaving these two on a different backend than everything else, which is the split this whole change removes. No SQLite `Database` handle is opened when a backend is selected: that handle exists to create the SQLite schema and a backend's adapters create their own. `RecoveryService` accepts `database=None` for the same reason, and now **refuses** the impossible combination -- no database *and* no repositories -- instead of trying to build SQLite stores from a handle that is not there; its repository parameters are typed as the ports rather than the concrete SQLite classes they happened to be. Recovery still runs, which is the part that would have been a silent regression: a gateway that starts empty and looks fine ([#786](https://github.com/mcp-hangar/mcp-hangar/pull/786))
- **core:** selecting a storage backend now actually moves the subsystems onto it. #782 introduced the decision and wired the event log and its delivery mark; auth, approvals and sagas still built their own stores beside it, which is this codebase's most reliable failure -- something correct, wired halfway, and silent about the half that is missing. Auth takes its API key, role **and** tool-access policy stores from the backend as a set; approvals take their repository; saga state comes from the backend instead of being keyed off the *event store's* driver, which was exactly the cross-subsystem coupling one storage decision removes. Metric history is installed too, and that uncovered a separate gap worth naming: `set_metrics_history_store` had **no caller anywhere**, so despite its own docstring saying production bootstrap should install a file-backed store, the default in-memory one has always been what production used -- metric history never survived a restart. Selecting a backend now installs it; without a selection nothing changes, and the pre-existing gap is unchanged rather than quietly fixed. The dead-symbol baseline tightens by one as a result (43 → 42) ([#784](https://github.com/mcp-hangar/mcp-hangar/pull/784))

### Fixed

- **core:** three defects found by deploying two replicas to a real cluster, none of which a unit test could see ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 4.4). **The shipped image had no PostgreSQL driver.** The Dockerfile installed the `kubernetes` extra and not `postgres`, so `persistence.backend: postgresql` -- the configuration that makes more than one replica possible at all, and the one the hardening guide recommends -- failed at startup on the one artefact where it is the supported answer. **The event store's schema was never created.** Seven of the eight PostgreSQL adapters create their tables when they are built; the event store keeps that as a separate `initialize()` and nothing called it, so a gateway ran with no `events` table. Nothing said so during startup, because nothing reads the log then -- what said so was the tailer, reporting `relation "events" does not exist` every two seconds into a log nobody was watching. **And a long outage was unreadable in both directions at once.** The tailer logged every failed read, thirty lines a minute per replica, which is the volume at which an operator stops reading; the lease keeper logged its failed acquisitions at `debug`, which at a production log level is silence -- so an instance that could not reach the store never became the manager and never said so, and a fleet with nothing converging it looked exactly like a fleet with nothing to do. Both now report the first failure, then one in thirty, then the recovery, with the length of the run in the message. Sixty seconds of a real outage went from thirty lines and no explanation to three lines that say what is wrong and what it means ([#806](https://github.com/mcp-hangar/mcp-hangar/pull/806))
- **core:** the shared circuit-breaker row now has one writer, and what is per-replica says so ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phases 3.1, 3.3 and 3.4). Each replica keeps its own circuit breaker in memory, deliberately -- sharing one would let a single pod with a network problem cut a healthy upstream off from the other two, trading a slow failure for an outage. But all replicas wrote the *same row* at shutdown, so a rolling update ended with whichever pod stopped last having overwritten the others, and the state restored on the next start was not the fleet's and not any replica's: it was the last one out's. That write is now the lease holder's, and the lease is released after it rather than before -- releasing first would have the leader stop being the leader a moment before doing the one thing only the leader may do. Lifecycle state stays local for the same reason as the breaker, and more bluntly: in subprocess mode each replica runs its own child process, so a shared state field would report READY for a process only one replica has. None of that is wrong, but none of it was visible either -- every number the API returned looked fleet-wide with no way to tell which replica had answered. `GET /api/system` now reports the instance that served the request, whether it coordinates with peers, whether it is the one currently managing the fleet, and that rate limits are counted per instance rather than across the fleet. That last one is the honest form of a limit that would otherwise multiply silently: with three replicas a configured 10 rps admits 30. Dividing by the replica count drifts exactly when it matters -- a rollout runs N+1 replicas and a failure runs N-1 -- and a shared token bucket puts a database round trip on the path of every call, so a fleet-wide limit belongs at the ingress, where the fleet has one entrance ([#803](https://github.com/mcp-hangar/mcp-hangar/pull/803))
- **core:** a server registered at runtime now survives a restart. `RecoveryService.recover_mcp_servers` reads a table of configurations on every start, and nothing wrote it: `save_mcp_server_config` had no caller outside a unit test, so a server registered through `POST /api/mcp_servers` or found by discovery lived only in memory and was gone when the process ended ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 0.3 of the HA work). The event log recorded that the registration had happened, which is what made the audit trail look complete while the fleet was not, and `/api/config` reported an empty set of persisted servers on a gateway that was running several. Registration, update and deregistration now write the configuration through a fleet writer wired to the selected storage backend -- and only to a durable one: with no backend selected the behaviour is exactly as before, because writing to the in-memory repository would make `/api/config` report a server as persisted that would still be gone. The write **waits and raises**: a registration whose durable half failed reports the failure rather than answering "created" and losing the server at the next restart, and it happens before the server joins the fleet, so a failure leaves nothing behind. One definition of the snapshot is now shared by registration and recovery, which previously built it separately -- two copies drift the first time a field is added, and the drift shows up only as a field quietly absent after a restart ([#794](https://github.com/mcp-hangar/mcp-hangar/pull/794))
- **core:** the fleet is read back on startup, and can be written at all. Two defects in the path [#794](https://github.com/mcp-hangar/mcp-hangar/pull/794) made durable, both found while wiring the next piece of the HA work. First: **nothing called recovery.** `RecoveryService.recover_mcp_servers` had exactly one caller, `bootstrap.runtime.initialize_runtime`, and that function has no callers at all -- so the snapshot written on every registration was never read, and a server registered through the API still did not survive a restart. Second, and worse: **nothing created the schema.** `Database.initialize()` had the same single dead caller, so on `persistence.backend: sqlite` the first registration failed with `no such table: mcp_server_configs`. That was invisible until #794, because until then nothing wrote to that table either -- making the write mandatory and loud is what surfaced it. The schema now arrives with the connection rather than from a call somebody has to remember, which removes the ordering question instead of answering it, and bootstrap restores the fleet after the event store is installed, so each restored server replays its own stream and comes back in the state it had rather than COLD. Configuration wins over the snapshot: a server declared in `config.yaml` is left alone, because the file is the operator's live intent and the row is a record of what was true last time. Also fixed while in there: the SQLite backend's `close()` called an async `Database.close()` and dropped the coroutine, so it closed nothing and said so only as a `RuntimeWarning` during shutdown ([#800](https://github.com/mcp-hangar/mcp-hangar/pull/800))
- **core:** a server declared in `config.yaml` no longer costs the gateway its storage backend. The runtime is a singleton and a frozen dataclass, so it takes the backend **at construction** and cannot be given one afterwards -- and building a server declared in configuration reaches for that singleton. Reading the configuration therefore constructed the runtime *before* the backend had been selected, and the backend never arrived ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 4.4). The result was a gateway that had selected PostgreSQL, said so in its logs, and then used the in-memory config repository for the rest of its life: registrations were not written down, the fleet projection was never wired, and recovery had nothing to read -- so every durable half of the multi-replica work quietly did nothing. The only trace was a single `fleet_writer_absent` line, which reads like a configuration choice rather than a defect. It happened whenever `config.yaml` declared at least one server, which is the ordinary case; an empty `mcp_servers:` block is what made earlier testing of this pass. Reading the configuration and building its servers are now two steps, with the backend selected in between. Found by deploying two gateways across **two Kubernetes clusters** with one shared database, where the follower never learned about anything the leader registered ([#807](https://github.com/mcp-hangar/mcp-hangar/pull/807))
- **core:** a deregistration decided under a management tenure that has since ended no longer lands. The sequence it closes ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 1.4): an instance holding the lease decides a discovered server has expired, then stalls -- a stop-the-world pause, a wedged disk, a partition. Its lease expires, a peer acquires it and re-registers the server, which is alive and well. The stalled instance resumes and issues its deletion. Its own lease keeper cannot save it, because the keeper was frozen too and the write goes out before its next tick; the per-cycle gate cannot either, because this is inside a cycle that had already started. So the check is now **inside the write**: a convergence loop's deregistration carries the tenure it was decided under and lands only if that tenure is still current, which the database rules on at the instant of the write. An operator's deletion is deliberately not fenced -- they are not a stale loop finishing, and fencing them would make `DELETE /api/mcp_servers/{id}` succeed or fail depending on which replica the load balancer picked. Marked by `provenance`, set by the construction path and never by a request, exactly as on registration. Along the way, discovery's deregistration now goes through the command bus like its registration already did: it used to stop the server and drop it from the in-memory fleet directly, so a discovered server's *departure* was the one fleet change nothing recorded -- no `McpServerDeregistered` in the log, and, since the fleet became durable, the row left behind, so the server came back at the next restart ([#797](https://github.com/mcp-hangar/mcp-hangar/pull/797))
- **security:** an approval decision made on one instance now releases the call held on another. The hold is a `threading.Event` in one process, and the wait watched only that -- so a call held on instance A while the approver's `POST /approvals/{id}/resolve` landed on instance B sat there until it timed out and then **failed closed**. The approver saw success, the caller saw a denial, and the record said approved: the record and the outcome disagreeing, silently, which is worse than plain unavailability ([#778](https://github.com/mcp-hangar/mcp-hangar/issues/778)). The wait now watches both sources -- the local hold, which still answers immediately and is the common case, and the approval record, which is what two instances share once a storage backend is selected. A pending record is not a decision and unreadable storage is not a decision: both leave the gate to time out and fail closed exactly as before, because a storage hiccup must not refuse a call on its own. The note in `hold_registry` calling multi-instance "a Cloud MVP concern" is gone with the tier it referred to, which ADR-010 retired ([#787](https://github.com/mcp-hangar/mcp-hangar/pull/787))
- **core:** the storage-backend selection no longer tries to mutate a frozen `Runtime`. #782 assigned the selected backend onto the runtime dataclass, which is `frozen=True` on purpose -- the runtime is assembled once and not written to afterwards -- so bootstrap raised `FrozenInstanceError` as soon as any configuration reached it. The backend now lives in the bootstrap holder beside the discovery orchestrator, which is where bootstrap-time singletons already go. Two smaller corrections ride along: the `ISagaStateStore` port declared `checkpoint(saga_type, state, last_position)` while the real contract -- passed by keyword at both call sites -- is `(saga_type, saga_id, state_data, last_event_position)`, so the port was a misreading rather than the implementation being wrong; and three driver returns typed `Any` are narrowed at the boundary instead of leaking out of functions that promise `bool` and `int` ([#783](https://github.com/mcp-hangar/mcp-hangar/pull/783))
- **core:** the PostgreSQL auth driver can be installed. The `postgres` extra declared `asyncpg` while the code imports `psycopg2` -- a name that appears in exactly one line of `src/`, a docstring -- so `pip install mcp-hangar[postgres]` installed a library nothing imports and left the driver unable to start ([#779](https://github.com/mcp-hangar/mcp-hangar/issues/779)). The extra now installs `psycopg2-binary`. At the same time the second, private copy of the connection factory inside `postgres_store` is deleted: there were two implementations of "pool psycopg2 connections", which is how a backend ends up configured differently depending on which door you came through. Auth's stores now depend on the shared `IConnectionFactory` port and call `get_connection()`, so **one place knows psycopg2** and the stores know only SQL -- the property that makes a second backend an adapter rather than a rewrite. Still true and tracked in #779: the PostgreSQL driver carries API keys and roles but **not** tool-access policies, so selecting it silently disables their runtime management and their replay at startup ([#780](https://github.com/mcp-hangar/mcp-hangar/pull/780))

### Security

- **security:** a suspended session is now refused by every replica, not only by the one that suspended it. The registry is a set in one process, so a session suspended by a detection rule on replica A was refused by A and **served by B and C** -- the block was avoided by retrying the request, which made it an enforcement decision any caller could walk past without knowing it existed ([#790](https://github.com/mcp-hangar/mcp-hangar/issues/790), phase 3.2). The same held for an operator suspending a session over `POST /api/sessions/{id}/suspend`: a 200 and a block on one pod out of three. The decision now travels as a `SessionSuspended` / `SessionUnsuspended` event and every replica applies it through a projection, which is the same path the tail already carries everything else on. Both write paths apply it locally **and** announce it: publishing alone would be tidier, and it fails silently if the projection is not subscribed -- the request would return success and block nothing anywhere. Applied first, the block always holds where it was decided; the event is what makes it fleet-wide, and re-applying it is a no-op because suspension is idempotent. The propagation window is one tail interval, which is the honest cost of not putting a database read on the path of every tool invocation; a suspension responds to behaviour that has already happened, so two more seconds of it is a better trade than that. Session events get their own stream, since they name no server and would otherwise be delivered and never stored -- while `DetectionRuleMatched` and `EnforcementActionTaken`, which name both a session and a server, stay in the server's history where the session is context rather than the subject ([#802](https://github.com/mcp-hangar/mcp-hangar/pull/802))

## [2.4.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.3.0...v2.4.0) (2026-08-05)

### Added

- **core:** discovery records what it did. Five event classes described exactly its work -- a server appeared, its definition changed, it was refused, it went away -- and nothing ever constructed one ([#762](https://github.com/mcp-hangar/mcp-hangar/issues/762)): the vocabulary shipped, the feature went live, and the log stayed empty. Four are emitted now (`McpServerDiscovered`, `McpServerDiscoveryConfigChanged`, `McpServerQuarantined`, `McpServerDiscoveryLost`) and land in the discovered server's own stream, so a history reads *discovered → registered → started* in one place. Two are declared unemitted **on purpose**, with the reason recorded next to them: at a 30s refresh a cycle event is 2880 rows a day per gateway saying nothing changed, and source health is a gauge that already exists. Three details that decide whether this is an audit log or noise: the discovery is recorded **before** registration is attempted, so the order matches causality and a server the control plane then refuses is still on record; a refusal is recorded on the **transition** only, because a refused server is re-reported and re-refused every cycle; and an unchanged re-sighting records nothing at all ([#775](https://github.com/mcp-hangar/mcp-hangar/pull/775))

- **ci:** a gate on handlers mutating the event they receive. `publish` hands every handler the same instance, in sequence, on one thread -- so a handler assigning to a field changes what later handlers see and, now that events are persisted, what gets written to the stream. Nothing enforced this. `frozen=True` on `DomainEvent` would, and is not free: Python refuses a non-frozen dataclass inheriting from a frozen one, so freezing the base freezes **every** subclass (85 decorators in `domain/events/` alone) and breaks any downstream that subclasses one with a plain `@dataclass` -- a wide, breaking change against a mutation that does not currently happen. The invariant is tested instead, at zero cost to callers, and the test pins its own detection so a refactor cannot leave it permanently green ([#765](https://github.com/mcp-hangar/mcp-hangar/pull/765))

- **ci:** a gate on events whose handler nothing feeds. `DetectionEnforcementHandler` -- which suspends sessions and stops servers -- is subscribed to `DetectionRuleMatched` in bootstrap, and nothing in `src/` constructs that event: the enforcement path is wired end to end except for the step that would ever start it. No test, type check or lint could see that, because each half is correct on its own. Four such pairings are now declared with their reason (`DetectionRuleMatched` and `BehavioralDeviationDetected` belong to the deliberately unshipped anomaly detection; `EgressBlocked` and `TaskInputRequired` outlived the code that emitted them), and a new one fails the build unless it is declared too. The 18 event classes with neither a producer nor a consumer are baselined the same way, so the vocabulary can shrink but not grow -- that list is how a codebase accumulates names for features nobody built ([#760](https://github.com/mcp-hangar/mcp-hangar/pull/760))

- **core:** a server that was degraded before a restart comes back degraded. Recovery rebuilt each aggregate from its configuration and threw away everything the stream knew, so every process restart handed out a free circuit-breaker reset -- the one thing an enforcement plane must not do quietly. `McpServer.restore_from_events` now replays the aggregate own stream during recovery. The split is deliberate and pinned by tests: **replayed** are state, health counters, invocation totals and last use; **configuration** (mode, command, image, endpoint, env, TTLs, thresholds) still comes from config, because the answer to "what should this be" is not in history; and the **live transport client is never restored** -- liveness is re-earned by connecting, never assumed from a record. Replay reads stored timestamps rather than stamping `time.time()`, so a week-old failure is not re-dated to now. Unknown event types are skipped rather than raising, so a stream written by a newer version cannot stop an older one from booting, and dispatch walks the MRO so a pre-rename `Provider*` event finds its modern handler. There is one aggregate, not two: the parallel `EventSourcedMcpServer` class deleted in #749 is not resurrected ([#759](https://github.com/mcp-hangar/mcp-hangar/pull/759))

- **core:** domain events are persisted. Every drain point -- the seven in `crud_handlers`, plus `_publish_events` in the command handlers, the mcp_server service and the GC worker -- appended nothing: they called `EventBus.publish`, which does not persist, and the only methods that do had no production caller. `data/events.db` was created on 2026-07-16 and held zero rows in all four tables. Those ten sites now append the aggregate batch to its stream and deliver it, so the store holds what the platform has been advertising. `publish_aggregate_events` is on the `IEventBus` port rather than only on the concrete bus, because naming the aggregate a batch belongs to is what the application layer now needs of a bus. Three things this could have got wrong and does not: a default `expected_version=-1` claims the stream does not exist, which holds exactly once per aggregate and would have raised `ConcurrencyError` inside a fault barrier on every second command -- appends default to the end instead, and a caller that does claim a version keeps its check; a failed append no longer stops delivery, because metrics, audit, security and enforcement all run off this path and a disk-full event must not silently switch off enforcement -- the events are delivered and the missing record is logged as a hole in the audit log; and a genuine `ConcurrencyError` is not degraded into that warning ([#758](https://github.com/mcp-hangar/mcp-hangar/pull/758))

- **core:** events that were stored but never delivered are delivered on the next start. `publish_to_stream` commits the append and then calls handlers; a process that died between the two left the events durably in the store with no handler having seen them, and nothing that would ever look again -- at-most-once, on the path the project describes publicly as an audit trail. Delivery is now recorded in a durable high-water mark that is advanced only after handlers have run, and a sweep at startup delivers whatever sits past it. No outbox table was needed: `events` already carries `global_position AUTOINCREMENT` and the store already reads by it, so the log is the outbox and the dual-write problem does not arise. Delivery semantics are unchanged -- handlers still run inline, in the publishing thread, before `publish_to_stream` returns. The contract is at-least-once, so **handlers must be idempotent on `event_id`**; recovery re-reads events from the store, which means they arrive as deserialized copies rather than the instances an aggregate emitted ([#757](https://github.com/mcp-hangar/mcp-hangar/pull/757))

- **core:** a dead-symbol gate. Five defects this release turned out to be code that could not run -- an adapter never constructed, a port never injected, a module with no callers, a fallback beside an injected dependency -- and every one was found by accident while chasing something else. `scripts/check_dead_symbols.py` asks the question on purpose: which public symbols does nothing reference? The answer is baselined in `pyproject.toml` and can only shrink, the same ratchet the complexity baseline and import-contract ledger use. Symbols exported through an `__all__` are counted separately, because deleting those is a release decision rather than a cleanup. Current: 45 unreferenced, 4 exported-unreferenced ([#737](https://github.com/mcp-hangar/mcp-hangar/pull/737))

### Changed

- **core:** a discovery source declares its own validation rules instead of the core recognising it by name. `SecurityValidator` branched on `source_type == "kubernetes"` and applied namespace rules held in the core security config -- so a security component knew which sources exist, the core config spoke Kubernetes to every operator including those not running it, and any other source passed that stage **vacuously**: the branch simply did not match, nothing was validated, and nothing said so. Sources now answer through an optional `policy_violation` hook, returning a reason and details in their own vocabulary; the core keeps the checks true of every source (rate, count, health, schema) and learns nothing about namespaces, projects or datacenters. The hook is optional deliberately -- an abstract one would break every existing third-party source. **Config move**: `discovery.security.allowed_namespaces` / `denied_namespaces` belong to the kubernetes source now; the old location still applies with a deprecation warning, because relocating a security setting silently is the one migration that must not be quiet. Defaults are unchanged ([#768](https://github.com/mcp-hangar/mcp-hangar/pull/768))

- **core:** a discovery source no longer costs a patch to the core. Adding one meant a branch in an `if/elif` in `server/bootstrap/discovery.py`, an entry in the adapter package, and the delivery layer knowing what `socket_path` or `label_selector` mean -- so the adapter, which is the only part that should have been work, was the small half. Source construction moves to `infrastructure/discovery/registry.py`, where each factory owns its own option names and the config dict is passed through untouched. Third parties register under the `mcp_hangar.discovery_sources` entry point group, mirroring what `entrypoint_source` already does for MCP servers. The `DiscoverySource` port is unchanged: three methods, and it was never the problem. **Behaviour change**: a configured `source_type` that nothing provides now raises at startup instead of being skipped with a warning -- a typo used to produce a gateway running with no discovery and one line in the log, and `init_event_store` already refuses an unknown driver this way. A missing optional dependency still degrades, because that is a deployment shape rather than a configuration mistake ([#766](https://github.com/mcp-hangar/mcp-hangar/pull/766))

- **ci:** changelog entries are written as one file per PR in `changelog.d/` instead of a line in a shared `## [Unreleased]` block, and `CHANGELOG.md` is assembled from them at release time. The old convention made every open PR write to the same anchor in the same file, so two PRs open at once conflicted by construction and the second to merge got a hand-resolve; release-please separately generated its own section above that block, which left the prose orphaned under the wrong heading -- v2.3.0 shipped after consolidating three of them by hand. release-please now runs with `skip-changelog: true` and keeps the version, the tag and the release PR; the fragments own the prose. Nothing about a released changelog changes for a reader: the assembled section carries the same headings, the same entries and the same PR links, and the historical file was normalized to that one format in the same pass ([#750](https://github.com/mcp-hangar/mcp-hangar/pull/750))

- **core:** the cost counter moved out of the application layer, and `CostReportGenerated` gained schema **v2**. The event carried tenant/period/total and none of the mcp_server / tool / cost_model dimensions `record_cost` needs, so the metrics adapter could not reconstruct the counter from it -- which is why `cost_handler` wrote a Prometheus metric directly, the only application module that did, and the last of three such entries in the import-contract ledger (now 11 → 9 across this and the session-suspension change). v2 adds those three plus `cost_cents`, carried rather than re-derived from `total_cost`: that field is a string of whole currency units, and reconstructing hundredths from it is a float round-trip that drifts on a counter. The change is additive with defaults, so a stored v1 row replays through the upcaster chain's passthrough; no upcaster is registered because none could help -- v1 rows genuinely lack the dimensions, and the metrics adapter skips them rather than emitting an empty-labelled series ([#746](https://github.com/mcp-hangar/mcp-hangar/pull/746))

- **core:** `MetricsEventHandler.handle` dispatches through a table instead of a 19-branch `isinstance` chain. The chain sat at the complexity ceiling carrying an explicit "split before extending" note, and the baseline may only shrink -- so adding the cost branch required the split rather than allowing it to be skipped. Dispatch walks the MRO, because `isinstance` matched subclasses for free and a dict does not: four live event types (`ProviderStarted`, `ProviderStopped`, `ProviderStateChanged`, `ProviderDegraded`) reach their handler that way. The complexity baseline drops from 15 functions to 14 ([#746](https://github.com/mcp-hangar/mcp-hangar/pull/746))

- **core:** `DomainEvent` is a `kw_only` dataclass, removing ~290 lines of identical boilerplate. The base was deliberately not a dataclass -- inherited fields with defaults would have forced every subclass field to have one too -- and the price was 99 event classes each carrying the same three-line `__post_init__` whose entire body was `super().__init__()`. Keyword-only fields sit outside that ordering constraint, so the base can now own its identity fields while every subclass keeps its positional signature unchanged. `DomainEvent.rehydrate` passes the stored identity through the constructor instead of assigning after it; the `None`-keeps-the-fresh-one convention stays, so its two call sites do not reimplement it. Equality is unchanged: `event_id` and `occurred_at` are `compare=False`, preserving the payload-only comparison that fell out of the base not being a dataclass -- widening it is a defensible change, but a separate one from deleting boilerplate ([#744](https://github.com/mcp-hangar/mcp-hangar/pull/744))

- **core:** session suspension has a port. `DetectionEnforcementHandler` reached the suspended-session store through a function-local `from ...server.api.sessions import _suspended_sessions` -- an application handler depending on the delivery layer, past the underscore into another module's private state, behind an import that hid the edge from a reader. It was the only application → delivery entry in the import-contract ledger, which drops from 11 to 10. The store was never route code: it is a bounded, TTL-expiring, thread-safe cache, so it moved to `infrastructure/session_suspension.py` behind `ISessionSuspensionRegistry`, and the handler is handed the same instance the HTTP routes use. The registry is a **required** constructor argument rather than an optional one defaulting to `None`: a forgotten wiring now fails at construction instead of silently inside the handler's fault barrier, where enforcement would have logged one line and done nothing ([#745](https://github.com/mcp-hangar/mcp-hangar/pull/745))

- **core:** the trusted-hosts allowlist has one source. `MCP_TRUSTED_HOSTS` was parsed independently in the REST router, the MCP ASGI endpoint and (with the fix above) the PRM helpers -- three copies of a security allowlist that have to agree and nothing making them. It now lives in `mcp_hangar.trusted_hosts` in the shared kernel, with a guard asserting no call site re-reads the variable. Behaviour and the default (`localhost,127.0.0.1,::1,testserver`) are unchanged ([#742](https://github.com/mcp-hangar/mcp-hangar/pull/742))

### Removed

- **core:** eight domain event classes are removed: `CatalogItemApproved`, `CatalogItemDeprecated`, `CatalogItemPublished`, `CatalogItemRejected`, `ToolSchemaChanged`, `ToolSchemaDriftDetected`, `BehavioralModeChanged` and `CapabilityDeclarationMissing`. Nothing in the tree ever constructed one and nothing ever handled one -- they were vocabulary for features that were never built, found by the producer/consumer gate. **This breaks only code that imports those names**, and such a handler has never been called, so deleting it changes no behaviour; no event store needs migrating, because no stream can contain what was never emitted. The upgrade guide has the list. Ten unemitted events stay on purpose: the five discovery ones (where the feature is live and the missing emitter is the defect), four quarantine ones and `PolicyPushRejected`, all of which touch the operator. The deserialization registry keeps a floor rather than a census -- coverage is derived from the class hierarchy by a separate test that needs no maintenance ([#760](https://github.com/mcp-hangar/mcp-hangar/pull/760)) ([#764](https://github.com/mcp-hangar/mcp-hangar/pull/764))

- **core:** the second event-store hierarchy is gone. `infrastructure/event_store.py` carried its own `EventStore` ABC, a second `ConcurrencyError`, a second `InMemoryEventStore`, a `FileEventStore`, an `EventStoreSnapshot` and a module-level singleton -- beside the port in `domain/contracts/event_store.py` and its adapters in `infrastructure/persistence/`. Two classes of the same name and two exceptions of the same name is a trap that fails silently: an `except ConcurrencyError` against the wrong import does not error, it simply does not catch. Nothing in `src/` had imported it since the wiring fix, so this is the removal half of that change. Its 24 unit tests go with it; the port-shaped stores carry 65 of their own. The `FileEventStore` and the snapshot machinery that ADR-002 named are part of what leaves -- they had no caller in four months ([#756](https://github.com/mcp-hangar/mcp-hangar/pull/756))

- **core:** `EventSourcedMcpServerRepository` and `EventSourcedMcpServer` (1741 lines including tests). Both arrived with the enterprise migration in April 2026, in the same commit as `EventSourcedApiKey` and `EventSourcedRoleAssignment` -- and unlike those two, neither was ever wired. In four months the repository was never constructed anywhere in `src/`; the aggregate's only consumer was that repository, so the pair formed a closed island nothing reached. **They were not broken and not untested** -- ~800 lines of tests covered them, including a snapshot-load-equals-full-replay equivalence check -- which is exactly why this is recorded plainly: the code worked, it simply had no caller and no one asked for one. Event sourcing for `mcp_server` remains available in history if it is ever wanted as a deliberate decision rather than an inherited artifact ([#749](https://github.com/mcp-hangar/mcp-hangar/pull/749))

- **core:** the event-sourced repository's global singleton and its two accessors. `get_event_sourced_repository` / `set_event_sourced_repository` had no callers anywhere in the tree, and the module-global they wrapped was reachable only through them, so all three went together. They were the lazily-constructed-singleton pattern the rest of the codebase does not use -- every other repository is injected -- which is presumably why nothing ever called them. Found by the dead-symbol gate added in 2.3.0; the baseline drops from 45 to 43 ([#743](https://github.com/mcp-hangar/mcp-hangar/pull/743))

### Fixed

- **core:** registering a server is written to the event log. There were two publish methods and only one kept a record -- `publish()` delivered and forgot, which its own docstring said, while `publish_to_stream()` appended first -- and 34 call sites used the forgetful one against 10 that did not. So `POST /api/mcp_servers/` answered `created: true` and wrote **zero rows**, and an aggregate's stream began with `McpServerUpdated`: an edit to something the log had no record of creating ([#772](https://github.com/mcp-hangar/mcp-hangar/issues/772)). "Which method should I call" is not a question a caller gets right reliably, and getting it wrong was silent, so the stream is now derived from the event itself: an event naming an aggregate (`mcp_server_id`, `group_id`) is appended to that aggregate's stream, one naming none is delivered as before. No call site changed. The `source` field rides along, so the log finally answers which door a server came through -- `api` for a REST call, `discovery:kubernetes` for a discovered pod. Handlers see each event exactly once, a store that cannot write still delivers, and the startup sweep still does not re-append what it reads ([#774](https://github.com/mcp-hangar/mcp-hangar/pull/774))

- **core:** the kubernetes discovery source is installable. Its client package was declared nowhere -- not a dependency, not an extra, not in the image -- so the source could not be constructed on any supported install: bootstrap took the `ImportError` branch, logged `discovery_source_unavailable`, and discovery for that source did nothing, while the guide, the cookbook and the configuration reference all described a working feature and CI skipped its tests for the same reason. Install it with `pip install mcp-hangar[kubernetes]`; the published image ships it by default, because the image is what runs in a cluster. `docker` is a base dependency, which is why that source always worked -- this gives kubernetes the same standing ([#770](https://github.com/mcp-hangar/mcp-hangar/pull/770))

- **core:** a handler that throws is now counted, not only logged. The fault barrier around event dispatch was right -- one bad handler must not stop the others -- but the only trace of a swallowed failure was a log line, so an audit handler raising on every single event looked exactly like one that was working. Handler failures increment `mcp_hangar_errors{component="event_handler"}` labelled with the exception type, and the log line now names the failing handler. `EventBus.on_error`, which existed for this and was **registered by nobody**, is removed along with the list it fed: the loop over it ran zero times on every failure, which is dead code in the one path that only runs when something is already wrong. This breaks only code that called `on_error` directly; the port `IEventBus` never declared it, and the barrier behaviour is unchanged ([#763](https://github.com/mcp-hangar/mcp-hangar/pull/763))

- **core:** the tool-invocation history endpoint returns rows. `GetToolInvocationHistoryQuery` read a different event store from the one bootstrap configures -- a lazily created in-memory singleton in the legacy `infrastructure/event_store.py` that nothing ever writes to -- and composed its stream id as `mcp_server-{id}` while the only writer composes `mcp_server:{id}`. Either fault alone guaranteed an empty answer. The id now has one source in the shared kernel, read by both halves, and `from_position` became inclusive: the previous form skipped position 0, so the default request dropped the first event of every stream. Nothing depended on that, because the query could not return a row at all. The same phantom store was handed to the `event_sourcing` auth driver, whose `EventSourcedApiKeyStore` calls `read_stream`, `get_stream_version` and `list_streams` -- three methods that class does not have, so the driver raised `AttributeError` on its first index build rather than merely being non-durable as documented. Both consumers are now handed the store `init_event_store` configured ([#755](https://github.com/mcp-hangar/mcp-hangar/pull/755))

- **core:** `CallbackSecuritySink` and `CompositeSecuritySink` are gone. Zero references anywhere in the tree, tests included -- only `LogSecuritySink` is ever wired, since `get_security_handler()` is always called with no sink. They came in with the enterprise migration and were never used ([#748](https://github.com/mcp-hangar/mcp-hangar/pull/748))

- **core:** the dead-symbol gate could not see through a package facade. `_referenced_names` counted every import alias as a use, so `from .module import Thing` in an `__init__.py` marked `Thing` referenced even when nothing in `src/` or `tests/` imported it -- which is how `CallbackSecuritySink` and `CompositeSecuritySink` sat with zero references anywhere while the gate reported a clean baseline. The scanner already excluded `__all__` *string* entries, so half the problem had been seen; the import that feeds them had not. It now keys on the same marker for both, which is also the marker ruff uses to decide an `__init__.py` import is a deliberate re-export rather than an unused one, so the two tools agree on what a facade is. The **exported-unreferenced** baseline grows from 4 to 38 as a result -- that bucket exists precisely for "deleting this is a release decision", and it was previously reporting almost none of them. The `unreferenced` bucket is unchanged at 43, so nothing private was being hidden ([#748](https://github.com/mcp-hangar/mcp-hangar/pull/748))

- **core:** nine `Group*` events no longer discard their identity on replay. They live in `domain/model/mcp_server_group.py` rather than the events package, and once the base became a dataclass their inherited `super().__init__()` call ran *after* the generated `__init__` had assigned the fields -- overwriting a restored `event_id` with a fresh uuid and a restored `occurred_at` with the time of the read. That would re-date history to whenever the stream happened to be replayed and break idempotency for any consumer keyed on event id. Caught by the event-serialization fuzz test during the refactor above; a new tree-wide guard now matches on the base class rather than on a directory, so an event defined outside the events package cannot reintroduce it ([#744](https://github.com/mcp-hangar/mcp-hangar/pull/744))

- **core:** mutating REST endpoints answer 400 instead of 500 on an incomplete body, and an inactive module answers 503 instead of 500. Five endpoints indexed the parsed JSON directly (`body["mcp_server_id"]`, `body["group_id"]`, `body["source_type"]` and two more); `KeyError` is not `ValueError`, so it escaped each route's handler into a generic "internal server error" -- telling the caller the server had broken when their request was merely incomplete, and filling the log with unhandled exceptions in exactly the channel that is supposed to stay quiet. The validation is one shared helper rather than five copies. Separately, `GET /api/auth/keys` with auth disabled reached a mounted route whose CQRS handlers are registered only when auth is enabled; the bus now raises a typed `HandlerNotRegisteredError` that maps to 503, which answers correctly for any module that is present but inactive. A security audit found one of the five endpoints (SEC-04) and the auth route (SEC-05) ([#741](https://github.com/mcp-hangar/mcp-hangar/pull/741))

### Security

- **security:** a discovered server now joins the fleet through the same door a requested one does. Discovery built the `McpServer` aggregate itself and called `repository.add`, bypassing everything `CreateMcpServerCommand` does on the way in: the duplicate guard, the **SSRF check on a remote endpoint**, and `McpServerRegistered`. With `auto_register` on by default, a discovery source could therefore add an unvalidated server -- including one pointing at link-local metadata -- leaving one log line and no record that it happened. Registration is routed through the command bus, and `source="discovery:<type>"` carries the provenance the CRUD path has always carried. The command gains `volumes` and `read_only`, which the aggregate has always accepted: without them this rerouting would have silently dropped a discovered container mounts, and `read_only` defaults to `True` to match the aggregate, so omitting it means "hardened", not "off" ([#767](https://github.com/mcp-hangar/mcp-hangar/pull/767))

- **security:** the SSRF check is now scoped by provenance, which makes discovery work again. Routing discovery through `CreateMcpServerCommand` (#767) also routed it through a check written for endpoints a *human* types, where every private address is the attack -- and a container or pod address is private by definition, so **every discovered container was refused** since that change ([#771](https://github.com/mcp-hangar/mcp-hangar/issues/771)). Provenance is a type set by the construction path, not the free-text `source` field, so a request body cannot claim it; it defaults to `HUMAN`, so a call site that says nothing gets the strict policy. And it grants a *specific address* rather than an address class: a discovered endpoint must resolve to an address the container runtime reported for that container or pod, which also refuses registration-time DNS rebinding and stops a container labelling itself with a neighbour's address. Link-local, the unspecified address and cloud metadata hostnames stay refused through every door, whatever a runtime claims -- and the rule is a denylist rather than an RFC1918 allowlist, because pod CIDRs are not guaranteed to be RFC1918 and `100.64.0.0/10` would have reproduced the same bug on such a cluster. Nothing changes for a human-supplied endpoint. Two smaller fixes ride along: the REST route matched the refusal by comparing the exception's message to one exact sentence, so a second refusal reason would have answered 500 instead of 400; and a discovery cycle logged "N registered" at INFO for a conflict-resolution outcome, contradicting the rejection warning on the next line ([#773](https://github.com/mcp-hangar/mcp-hangar/pull/773))

- **core:** a subprocess backend no longer opens a network port. The built-in default configuration -- what runs with no `config.yaml` -- launched the math example as a subprocess with no environment, and that example defaulted to `streamable-http` on `MCP_HOST`, which defaults to `0.0.0.0`. So a fresh install served MCP on `0.0.0.0:8080` with **no authentication, no rate limit, no audit trail and no L7 egress policy**: anyone who could reach the host could call the backend's tools around the gateway rather than through it. The same mismatch also meant the gateway itself could not talk to it -- the launcher speaks stdio, so every call failed with `startup_timeout` after 30 s and a fresh install could not invoke a single tool. Fixed in the launcher (a subprocess child now defaults to `MCP_TRANSPORT=stdio`, overridable), in the default config, and in the example. Reported by a security audit against 2.3.0 ([#738](https://github.com/mcp-hangar/mcp-hangar/pull/738))

- **core:** a role granted with a scope no authorizer collects is now refused instead of silently stored. `RBACAuthorizer._collect_roles` queries exactly `global` and `tenant:{id}`; a grant written with any other scope -- `*` being the tempting one -- was accepted, persisted, shown in the audit trail, and never matched. That fails closed, so it is not an escalation, which is exactly why it was easy to miss: an administrator who grants `*` believes a permission exists and has granted nothing, and the usual next move when a grant "does not work" is something blunter and less auditable. Validated in the domain and called from every store, so a store reached directly by the CLI, a migration or an embedder refuses it too. Reported by an independent model review during a security audit (LLM-02) ([#740](https://github.com/mcp-hangar/mcp-hangar/pull/740))

- **core:** a forged `Host` header can no longer become this resource's advertised identity. When `auth.oidc.resource_uri` is not configured, the RFC 9728 Protected Resource Metadata document and the `WWW-Authenticate` challenge derived their `resource` value from the request's `Host` -- a header the caller sets. Both paths are reached *before* any host check: Starlette's `add_middleware` prepends, so `AuthMiddlewareHTTP` wraps `TrustedHostMiddleware` and runs outside it, and the `.well-known` PRM endpoint on the serving app has no such middleware at all. An attacker could therefore make the document that tells clients where to send their tokens name a host of their choosing. An untrusted `Host` is now ignored rather than reflected, falling back to the first configured trusted host -- a value the operator chose, so a client that cannot reach it fails to authenticate instead of authenticating somewhere an attacker named. The `X-Forwarded-Proto` scheme is validated for the same reason. **Operational note:** a deployment serving on its own hostname must have it in `MCP_TRUSTED_HOSTS`; this was already required (`TrustedHostMiddleware` would otherwise reject the request outright), but an unlisted host now degrades the advertised identity rather than only the REST surface. Reported by an independent model review during a security audit (LLM-03) ([#742](https://github.com/mcp-hangar/mcp-hangar/pull/742))

## [2.3.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.2.1...v2.3.0) (2026-08-04)

Closes the last of the audit findings and pays the import-contract debt ledger
down from 33 entries to 11. Five real defects surfaced while doing that -- a
cold-start metric that was never published, an event store that could not read
back what it wrote under the event-sourcing auth driver, cost events delivered
to nobody, event-sourced aggregates outside the lock hierarchy, and a
`datetime` returning as a `str` on replay.

**One breaking change**, and only for code importing the concrete launchers from
the domain layer. It has warned since v1.0.2. The upgrade guide has the
before/after and a one-liner that lists affected call sites:
<https://mcp-hangar.io/docs/upgrade/>.

### Changed

- **core:** the secret redactor moved from `domain/security/` to the shared kernel. `logging_config` imported it from the domain -- the kernel reaching up -- and four layers speak it: the log processor, the domain aggregate and its egress policy, an application command handler and the approval service. It is a pure `str -> str` transformation over known token shapes with no I/O and no configuration, so it has nothing on the other side of it. A port was the alternative and would have been worse: an uninjected port means logging quietly stops redacting, which for this function is the worst available failure. `from mcp_hangar.domain.security import OutputRedactor, RedactionPattern` is unchanged ([#733](https://github.com/mcp-hangar/mcp-hangar/pull/733))
- **core:** `protocol.py` no longer reaches into the server layer. Deciding whether Hangar may forward a caller's Tasks declaration upstream requires knowing whether the governed relay is actually serving, and the leaf protocol module answered that by importing `server.context` and reading `ctx.governed_task_store` -- three layers up, and the largest single jump in the import-contract debt ledger. The relay's one activation seam now records the fact where the protocol layer can read it, in the same statement group that publishes the store, so the two cannot disagree; `reset_context()` clears both together ([#732](https://github.com/mcp-hangar/mcp-hangar/pull/732))
- **core:** both sagas require their saga manager instead of reaching for the global singleton. `McpServerRecoverySaga` and `McpServerFailoverEventSaga` took an optional `ISagaManager` and fell back to `get_saga_manager()` when none was given -- the application layer importing infrastructure for a dependency bootstrap already hands it. As with the reload handler, the fallback never ran in production and the tests took it: 34 of them constructed a saga without a manager, so the covered path and the shipped path were different ones. The argument is now required and keyword-only, and the tests pass it explicitly. Two more lines leave the import-contract debt ledger ([#731](https://github.com/mcp-hangar/mcp-hangar/pull/731))
- **core:** the configuration-reload handler goes through its port. `IConfigLoader` and `ServerConfigLoader` exist, in their own words, so the handler can "load and apply configuration without importing server-layer symbols from the application layer" -- and the handler kept an optional loader with a fallback branch that imported `server.config` directly, which held the very import the port was built to remove. Bootstrap has always injected the adapter, so that branch never ran in production; the handler's own tests, however, constructed it *without* a loader, so the tested path and the shipped path were different ones. The loader is now required and keyword-only, the tests exercise the production path, and `ServerConfigLoader` declares the ABC it previously only matched by shape -- nothing had been checking the two agreed, so a rename on either side would have surfaced as an `AttributeError` partway through a live reload ([#729](https://github.com/mcp-hangar/mcp-hangar/pull/729))
- **core:** removed `PersistentAuditStore` and its factory, 253 lines with zero references anywhere in the codebase -- not constructed, not exported from the package, not tested, not documented. It carried an injected `IAsyncTaskSubmitter` port that nothing ever supplied, so the only live path was its fallback to the global executor singleton, and that was the application layer's remaining import of `infrastructure.async_executor`. Also removed the dead `get_event_store()` fallback in the tool-invocation-history query handler: bootstrap already injects the store, so the branch could not run in a bootstrapped process while hiding a missing wiring if it ever could. The store is now a required argument, so a missing wiring fails at registration rather than at the first query. Two more lines leave the import-contract debt ledger ([#728](https://github.com/mcp-hangar/mcp-hangar/pull/728))
- **core:** `MetricsEventHandler` moved from `application/event_handlers/` to `infrastructure/observability/`. Its docstring describes it as bridging domain events to Prometheus, which makes it an adapter rather than an application service; it was the reason the application layer imported the metrics module. One more line leaves the import-contract debt ledger ([#727](https://github.com/mcp-hangar/mcp-hangar/pull/727))
- **core:** `lock_hierarchy` moved from `infrastructure/` to the shared kernel, next to `logging_config` and `errors`. It has no outward-facing counterpart -- it is an in-process ordering discipline whose `LockLevel` enum enumerates every layer from domain aggregates to client I/O -- and three layers already spoke it. The domain now imports it directly instead of through a runtime import, and three more lines leave the import-contract debt ledger. `from mcp_hangar.infrastructure import TrackedLock, LockLevel` is unchanged ([#726](https://github.com/mcp-hangar/mcp-hangar/pull/726))
- **core:** the launcher port describes a transport instead of naming two of them. `domain/contracts/launcher.py` declared `LaunchResult = StdioClient | HttpClient` -- a domain contract importing its own adapters, so a third transport could not be added without editing the domain. It also did no work: the aggregate held the launched client as `Any | None` with the real type in a comment beside it, so nothing was checked where it mattered. `LaunchResult` is now a `TransportClient` protocol carrying the three methods the domain actually uses, the aggregate is typed by it, and two more lines leave the import-contract debt ledger ([#725](https://github.com/mcp-hangar/mcp-hangar/pull/725))
- **core:** the batch call path is a chain of named gates rather than one 454-line function. `_execute_call_inner` was the largest complexity suppression in the codebase (CC=36) and the function every batch tool call goes through: cancellation, global timeout, target resolution, tool-access policy, withdrawal, digest pin, circuit breaker, validators, approval, cold start, deferred pin. Each is now a method returning a refusal or `None`, and their order -- which decides *which* refusal a caller receives, and therefore what it does next -- is a single readable list instead of 450 lines of sequence. A new test arranges two gates to fail at once and asserts which one answers, for every pair that can be co-triggered; before this only one such pair was covered, and that test caught an ordering coupling the split itself introduced ([#723](https://github.com/mcp-hangar/mcp-hangar/pull/723))
- **core:** `domain/events.py` is now a package. The single 2197-line module held 108 event classes spanning every bounded context at once, so any change to it touched a file 141 other modules import. It is split into thirteen context modules -- lifecycle, invocation, tasks, health, discovery, auth, operations, administration, enforcement, analysis, approvals, interceptors -- plus the legacy aliases, all re-exported from `__init__` so no import path changes. A guard test asserts the re-export surface covers every class defined under the package, because a forgotten re-export otherwise surfaces as an `ImportError` in production and as a silently missing type in the event serializer's class map ([#710](https://github.com/mcp-hangar/mcp-hangar/pull/710))
- **core:** the last eighteen event classes carrying a hand-written `__init__` now use the shared alias decorator, which grew to cover the second rename it did not know about (`provider_name` -> `mcp_server_name`, five discovery aliases) alongside `provider_id` -> `mcp_server_id`. Three deliberate behaviour changes, each verified against a before/after probe of every constructor path on all 111 event classes: **(1)** passing both spellings of one field with *conflicting* values now raises everywhere -- previously the `*_id` family raised and the `*_name` family silently kept the legacy value and discarded the modern one; identical values are still accepted, and no call site passes both. **(2)** the five `Provider*` discovery aliases now take the same positional arguments as the classes they alias; their own `__init__` started with `provider_name`, one slot ahead of the base's parameters, so `ProviderDiscovered(a, b, c, d)` and `McpServerDiscovered(a, b, c, d)` assigned three fields differently -- nothing called them positionally, which is the only reason it never bit. **(3)** `approvals/service.py` now uses the modern keyword in its four event constructions; mypy could not see the deprecated spelling while `**kwargs` swallowed it ([#712](https://github.com/mcp-hangar/mcp-hangar/pull/712))
- **core:** the ten `Provider*` alias events keep the legacy `provider_id` keyword through one decorator instead of ten hand-written constructors. The field assignment, required-argument check and unknown-keyword `TypeError` come back from the dataclass machinery, so they can no longer drift between classes -- which they had: three aliases had stopped accepting the modern `mcp_server_id` spelling entirely. `domain/events.py` loses 170 lines ([#708](https://github.com/mcp-hangar/mcp-hangar/pull/708))

### Removed

- **core:** removed the deprecated launcher import paths. `mcp_hangar.domain.services.mcp_server_launcher` and the launcher re-exports on `mcp_hangar.domain.services` (`DockerLauncher`, `SubprocessLauncher`, `ContainerLauncher`, `HttpLauncher`, `ContainerConfig`, `McpServerLauncher`, `get_launcher`) both raise now. Import them from `mcp_hangar.infrastructure.launchers`, which is where they live and what the `DeprecationWarning` has said since v1.0.2 -- a warning that survived the 2.0 major. The port, `IMcpServerLauncher`, is still exported from `domain.services`; it is the concrete classes that left. This also broke a real import cycle: the domain reaching for the concrete launchers is what forced two sagas to import their saga manager inside a function body. Eight lines leave the import-contract debt ledger ([#730](https://github.com/mcp-hangar/mcp-hangar/pull/730))

### Fixed

- **core:** cost-attribution events reached no handler. `CostAttributionEventHandler` called `event_bus.publish([cost_event])` -- a list, not an event. Dispatch keys on the event's type, so the list matched no specific handler and every `subscribe_to_all` handler (audit, logging, metrics) received the **list object itself**, where each one's `isinstance` chain quietly matched nothing; anything subscribed to `CostReportGenerated` was never called at all. Nothing failed, the event simply never arrived. The unit test covering it asserted `len(published_events) == 1`, agreeing with the bug because a mock bus never has to route anything. `publish()` now raises `TypeError` on a non-event rather than delivering to no one ([#727](https://github.com/mcp-hangar/mcp-hangar/pull/727))
- **core:** every event-sourced `McpServer` was outside the global lock ordering. `EventSourcedMcpServer.__init__` assigned a bare `threading.RLock` instead of the tracked lock its parent aggregate uses, unconditionally, so `LockOrderViolation` could never fire for one -- a deadlock involving an event-sourced aggregate would simply hang instead of raising. Surfaced by giving `McpServer._create_lock` a real return type. The two other aggregates and the repository built their locks inside a `try/except ImportError` that fell back to the same untracked lock; that branch could never run, so it guarded against nothing while advertising a silent downgrade ([#726](https://github.com/mcp-hangar/mcp-hangar/pull/726))
- **core:** cold-start metrics are published again. `mcp_hangar_mcp_server_cold_start_seconds` -- described in `metrics.py` as the critical UX metric, time from a request to a ready backend -- was never observed in production. The domain publishes it through the `IMetricsPublisher` port and the Prometheus adapter behind that port exists, but nothing ever connected the two: `PrometheusMetricsPublisher` appeared exactly once in the codebase, at its own `class` statement, so every `McpServer` fell back to the Null object. The histogram and its in-progress gauge had been empty series since the port was introduced. The composition root now installs the adapter, and `set_connection_active` moved onto the port as well, which removes the `domain.model.mcp_server -> metrics` edge from the import-contract debt ledger ([#724](https://github.com/mcp-hangar/mcp-hangar/pull/724))
- **core:** the event store could write events it could not read back. `EventSerializer.serialize` accepts any domain event -- it dumps the instance dict -- while `deserialize` looked the class up in a hand-curated table that listed 30 of the 116 event classes in the codebase. Under `auth.storage.driver: event_sourcing`, **every API key and role assignment was durably written and permanently unreadable**: all five events those aggregates emit (`ApiKeyCreated`, `ApiKeyRevoked`, `KeyRotated`, `RoleAssigned`, `RoleRevoked`) were missing from the table, so the next process to open the database raised `EventSerializationError` on its first read -- every credential stopped working across a restart, and revocations did not survive one either. The nine group events were in the same position, which is what the never-called `register_event_type` helper existed to solve. The registry is now derived from the event class hierarchy and refreshed on a lookup miss, so the reader accepts exactly what the writer produces ([#721](https://github.com/mcp-hangar/mcp-hangar/pull/721))
- **core:** a `datetime` field on a persisted event came back as a `str`. JSON has no datetime, so serialization wrote `isoformat()` and nothing parsed it back -- silently, and only on replay, so a consumer comparing or doing arithmetic on the value broke long after the write. Affected `PolicyPushRejected.timestamp`; the round-trip suite now asserts every field of every registered type comes back with its original type and value, rather than only that the event's class matches ([#721](https://github.com/mcp-hangar/mcp-hangar/pull/721))
- **core:** events written before the `provider` -> `mcp_server` rename now reach their handlers again. The rename landed after v1.0.1, so event stores from any of the eight earlier releases hold rows typed `ProviderStarted`, `ProviderDiscovered` and so on -- and replaying one was a silent no-op for every consumer. Two layers dropped them independently: the serializer resolved those type names to the deprecated alias *classes* and looked their schema version up under a key no upcaster is registered against, and the event bus dispatched on the exact class, so a `ProviderStarted` -- a subclass of `McpServerStarted` -- matched none of the handlers registered against the modern class. No error and no warning, just a `handlers_count=0` debug line. Legacy type names now resolve to the current class and version key, new writes use the current name, and bus dispatch walks the class hierarchy so a subclass event reaches base-class handlers exactly once ([#713](https://github.com/mcp-hangar/mcp-hangar/pull/713))

### ⚠ BREAKING CHANGES

- **core:** `mcp_hangar.domain.services.mcp_server_launcher` and the launcher re-exports on `mcp_hangar.domain.services` are removed. Import DockerLauncher, SubprocessLauncher, ContainerLauncher, HttpLauncher, ContainerConfig, McpServerLauncher and get_launcher from `mcp_hangar.infrastructure.launchers` instead. Run your suite with `python -W error::DeprecationWarning` to list affected call sites.

## [2.2.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.2.0...v2.2.1) (2026-08-03)

### Changed

- **core:** replaying a persisted stream restores the event's stored identity through one seam, `DomainEvent.rehydrate`, instead of two modules patching `event_id` and `occurred_at` in place after construction. Nothing asserted that identity survived replay: a fresh `event_id` silently reprocesses everything for any consumer de-duplicating on it, and a fresh `occurred_at` re-dates history to whenever the stream was read ([#704](https://github.com/mcp-hangar/mcp-hangar/pull/704))
- **core:** the hexagon layering is enforced by `import-linter` instead of by review. Five layers, bottom-up: shared kernel < domain < application < infrastructure < delivery, with the 14 root-level modules split between the kernel and the infrastructure tier rather than lumped together -- folding them all into the kernel would have legalised `domain -> metrics` and `domain.contracts.launcher -> http_client`, a port importing its own adapter. 33 existing edges are baselined in a capped ledger; `tests/unit/test_import_contracts.py` guards the contract file itself, because `lint-imports` exits 0 on an empty one ([#703](https://github.com/mcp-hangar/mcp-hangar/pull/703))
- **core:** CI and developers now lint with the same ruff. The version was pinned twice -- `RUFF_VERSION` in `ci-core.yml` at 0.14.13, and `ruff>=0.3.0` in the dev dependencies, an open floor that resolved to whatever was newest locally. Rules that fired on a developer's machine were therefore invisible in CI; two `UP042` findings sat unseen for exactly that reason. The dev dependency is now pinned and is the single source, CI installs from it, and dependabot bumps it ([#702](https://github.com/mcp-hangar/mcp-hangar/pull/702))
- **core:** `ToolAction` and `PolicyMode` become `StrEnum`. Wire values are unchanged (`allow`/`deny`/`require_approval`, `Audit`/`Enforce`) and are pinned by a test, since the operator compiles `MCPEgressPolicy` objects against exactly those strings. `str()` on a member now yields the value rather than `ToolAction.DENY`; nothing relied on the old form ([#702](https://github.com/mcp-hangar/mcp-hangar/pull/702))
- **core:** branch coverage is now gated per module on the decision paths. `coverage.py`'s `fail_under` is global-only, so a single threshold would have to be low enough for the weakest module in the tree -- exactly the modules needing the strongest guarantee. 29 modules (authz, consent/approvals, egress + tool-access policy, digest) carry floors set to their MEASURED value, checked by `scripts/check_decision_coverage.py`. `branch = true` moves into `[tool.coverage.run]`, since a floor compared against statement-only data silently passes a lower bar, and mixing modes raises `DataError` ([#697](https://github.com/mcp-hangar/mcp-hangar/pull/697))
- **core:** cyclomatic complexity is now a gate. `C901` caps new code at 15; the 16 functions already above it carry an explicit `# noqa: C901 -- baseline CC=N`, and `tests/unit/test_complexity_baseline.py` caps that list so it can only shrink. Complexity had never been measured -- the ruff config omitted `C90` entirely, and the worst function in the tree scores 49 ([#696](https://github.com/mcp-hangar/mcp-hangar/pull/696))

### Fixed

- **core:** the decision-path coverage floor for `server/tools/batch/executor.py` drops to 84.5. The module dispatches work on a thread pool with timeouts and single-flight de-duplication, so a few branches fire or not depending on scheduling: measured 85.38 three times on CPython 3.13, 85.06 twice on 3.11, and 85.06 then 84.75 on two CI runs of the same tree. The floor now sits under the lowest observed CI value rather than under a reproducible local one, so the gate reports a real regression instead of the runner's mood. The job also uploads `coverage.json` on failure, so the next divergence is diagnosable rather than guessed at ([#699](https://github.com/mcp-hangar/mcp-hangar/pull/699))
- **core:** `ProviderRegistered`, `ProviderUpdated` and `ProviderDeregistered` rejected the modern `mcp_server_id` keyword -- they accepted only the pre-rename `provider_id`, unlike the other seven `Provider*` aliases which take both. Passing `mcp_server_id` raised `TypeError: Missing required argument: mcp_server_id` while the caller had supplied exactly that. The legacy alias contract is now pinned across every event that carries it ([#705](https://github.com/mcp-hangar/mcp-hangar/pull/705))
- **core:** authorization denials return the API's standard error envelope again. 2.2.0 moved authorization into middleware, where the `AccessDeniedError` no longer reaches `error_handler`, and the middleware reused the authentication layer's flatter body -- so a `403` changed from `{"error": {"code": "AccessDeniedError", ...}}` to `{"error": "access_denied", ...}`. Any client reading `error.code` broke. Caught by the nightly live-verify suite; now pinned by unit tests so the next regression fails in seconds rather than overnight ([#707](https://github.com/mcp-hangar/mcp-hangar/pull/707))
- **core:** `application/mcp` and `bootstrap` shipped without an `__init__.py`. The modules were tracked, the marker was not, so the 2.2.0 wheel carries them inside implicit namespace packages. Imports resolve either way, which is why nothing broke -- but static import analysis walks the package tree and skips a directory with no marker, so those modules were invisible to it ([#703](https://github.com/mcp-hangar/mcp-hangar/pull/703))
- **core:** three modules read `__version__` off the package root, pulling the entire public API -- facade included -- into an adapter, a health probe and the tracing bootstrap just to format a version string. They now read the installed distribution directly ([#703](https://github.com/mcp-hangar/mcp-hangar/pull/703))
- **core:** the decision-path coverage floor for `server/tools/batch/executor.py` was measured on CPython 3.13 but enforced on 3.11, where branch-arc counts differ (85.38 vs 85.06) -- so the gate failed on its first CI run. Floors now come from the Python the gate runs on, and the config says so ([#699](https://github.com/mcp-hangar/mcp-hangar/pull/699))

## [2.2.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.1.1...v2.2.0) (2026-08-02)

Closes the REST authorization holes found by an audit against the project's technical-quality requirements, plus four fail-open defects found alongside them.

**This is a minor, not a patch, on purpose.** Three of the changes below break a working deployment and two break it silently, and a patch would have been pulled in unattended by `~=2.1.1`-style constraints. Read [the upgrade guide](https://mcp-hangar.io/upgrade/#upgrade-to-220) before rolling out: an operator API key on the `developer` role stops delivering egress policy, an OPA policy returning a non-boolean flips from allow-all to deny-all, and a misspelled `tool_access.mode` now refuses to start.

### Added

- **core:** `EgressPolicySet` and `EgressPolicyCleared` domain events. `SetL7PolicyHandler` took an event bus and never published to it, so changing what the enforcement plane blocks left no audit trail ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))

### Fixed

- **core:** the event-serializer round-trip test now covers every registered type. It was `@given(sampled_from(EVENT_TYPE_MAP))` with `max_examples=17` against a 42-entry map, so a single run exercised at most 17 types and which ones depended on the seed -- a type registered without a sample passed on some runs and failed on others. It is now parametrized over all types, plus a check that every registered type has one ([#694](https://github.com/mcp-hangar/mcp-hangar/pull/694))
- **core:** register `EgressPolicySet` and `EgressPolicyCleared` with the event serializer. Both were added as audit events for egress-policy changes but omitted from `_EVENT_CLASS_BY_TYPE`, so `deserialize` raised `EventSerializationError` on them -- the record was written and then unreadable, which is not an audit trail. Their siblings `EgressBlocked` and `EgressPolicyViolationObserved` were already registered ([#694](https://github.com/mcp-hangar/mcp-hangar/pull/694))
- **core:** the authorization chokepoint resolves the route against `root_path`. Starlette does not rewrite `scope["path"]` under a `Mount`, and the served application mounts the REST router at `/api`, so a table keyed on the raw path matched nothing and -- the default being deny -- would have rejected every REST call on the app `serve --http` serves ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))

### Security

- **core:** authorize the REST/WebSocket surface from one route-driven chokepoint. Only `mcp_servers.py` and `admin_tools.py` ever called the per-handler guard, so `/config`, `/discovery`, `/groups`, `/sessions`, `/tools`, the `/approvals` reads and the whole `/auth` subtree -- API-key minting, role assignment, tool-access policy -- were authenticated but made no authorization decision. Any principal holding any valid credential, including the operator's `X-API-Key`, could `POST /api/auth/roles/assign` and grant itself `admin`; the shipped Helm charts render no Ingress, so nothing fronted the API. Authorization is now resolved from the route via a declarative table, and a route absent from it is denied, so a new endpoint is unreachable until someone decides who may call it ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))
- **core:** `/mcp_servers/{id}/l7_policy` now requires `policy:write`, not `mcp_servers:write`. It is the operator's channel for compiled `MCPEgressPolicy` objects (ADR-013), and `mcp_servers:write` is held by `developer`, so a developer token could clear a compiled egress policy. `policy:write` was defined, granted to admin only, and enforced nowhere. **Breaking:** `provider-admin` gained `mcp_servers:read` + `policy:write` and is the least-privilege home for an operator key; an operator running a `developer` key stops delivering policy, silently -- the CRD still reports `Compiled` ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))
- **core:** `POST /api/config/reload` requires `config:reload` and no longer accepts a caller-supplied `config_path`. Reload loads whatever path it is given and an `mcp_servers` entry carries `command`/`args`, so the old behaviour was a remote "load an arbitrary file and start what it describes" primitive. A request still sending the field now gets `422` rather than being silently ignored ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))
- **core:** OPA's verdict is required to be a boolean rather than merely truthy. Rego rules commonly return an object or a string, and every such shape was read as allow -- including `{"result": "deny"}`, which granted access while saying the opposite. A non-boolean verdict is now a denial, and a missing `result` key (an undefined rule, e.g. a wrong `policy_path`) is reported distinctly. **Breaking:** a policy returning anything but a bare boolean flips from allowing everything to denying everything ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))
- **core:** a partial tool-access-policy update no longer drops the consent gate. `SetToolAccessPolicyCommand` carries only allow/deny lists, so rebuilding the policy from it discarded `approval_list`, `approval_timeout_seconds` and `approval_channel` -- and the enforcement path reads the same resolver, so a plain "add one deny pattern" call silently un-gated every tool requiring human approval ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))
- **core:** approval arguments are redacted by value, not only by key name, so a secret under an innocuous key no longer reaches the SQLite record or the REST DTO. The dispatch-time integrity hash moved to the raw arguments, because two different secrets redact to the same marker and would otherwise hash identically. **Breaking:** approvals pending across the upgrade fail revalidation and must be re-requested ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))
- **core:** a misspelled `tool_access.mode` stops the server instead of resolving to `egress` with a warning, which handed a deployment that intended `front_door` the permissive topology. An absent key still means `egress`. **Breaking** for a config with a typo in that key ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))
- **core:** an unknown `arguments.secretPatterns` group is rejected when the L7 policy is parsed. It used to be skipped at scan time, and the docstring deferred to CRD validation that does not exist -- the CRD declares the field as a plain string array with no enum -- so a misspelled group left the policy reporting as enforcing with that detector off ([#692](https://github.com/mcp-hangar/mcp-hangar/pull/692))

## [2.1.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.1.0...v2.1.1) (2026-08-01)

Two security fixes from red-teaming the 2.1.0 release on a live cluster. Both are fail-closed and confined: the JWT change only widens detection, and the tenant scoping is inert outside multi-tenancy.

### Security

- **core:** the L7 egress `jwt` secret pattern now catches short-header JWTs. It required 50+ base64url chars in the header segment, but a standard header -- `{"alg":"HS256","typ":"JWT"}` -- is ~33, so every HS256 token and anything without a `kid` evaded the detector while only long-header RS256 tokens matched. A JWT exfiltrated through a tool-call argument slipped past. The pattern now matches the two/three-segment JWT structure with realistic per-segment minimums, verified on a live gateway (the token that was allowed through is now blocked) ([#687](https://github.com/mcp-hangar/mcp-hangar/pull/687))
- **core:** scope the approval surface by tenant. Resolution and listing authorized on the `approval:resolve` permission alone, ignoring the caller's tenant, so an approver in one tenant could list and resolve high-risk approvals raised in another -- and read their arguments. An approval now binds the tenant that raised it; resolve and list/get are scoped to the caller's tenant, and a foreign-tenant approval is reported as not-found rather than forbidden so its existence is not disclosed. An approval with no tenant (single-tenant / auth-off) is unscoped, so the change is inert outside multi-tenancy. `tenant_id` and `requested_by` are now persisted (SQLite migration included). Verified live: a `tenant:b` approver that previously saw and resolved a `tenant:a` approval now sees zero and gets 404 ([#688](https://github.com/mcp-hangar/mcp-hangar/pull/688))

## [2.1.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.0.1...v2.1.0) (2026-08-01)

The human-in-the-loop approval gate becomes reachable for the first time. Until now no configuration could put a tool behind it, the gate service was never constructed, and the REST surface answered 500 — a governance control that was documented, tested in isolation, and unreachable in every shipped build. A minor rather than a patch because it adds config keys; nothing that worked before behaves differently.

### Added

- **core:** the human-in-the-loop approval gate is reachable. It was not — on any shipped path, for as long as it has existed ([#678](https://github.com/mcp-hangar/mcp-hangar/pull/678)). Three independent breaks, each confirmed against a running container. **No config surface:** `approval_list` existed on `ToolAccessPolicy` and in its own unit tests, and in no YAML, REST or CLI input, so nothing could put a tool behind approval in the first place. **No service:** `bootstrap_approvals()` had no call site anywhere in `src/`, and the loader that would have called it returned early whenever auth was absent — the default — so `ServerComponents.approval_service` stayed `None`, the `ctx.approval_gate = ...` assignment guarded by it never fired, and a call the policy said to hold executed immediately with a `approval_gate_not_configured` debug line and a real result. **No route:** `/api/approvals` read `app.state.approval_gate_service`, set at exactly one call site from a field that was never populated, and answered **500** with `AttributeError: 'State' object has no attribute 'approval_gate_service'`. A `tools:` block now accepts `approval_list`, `approval_timeout_seconds` and `approval_channel` everywhere it already accepted `allow_list`/`deny_list` — mcp_server, group, group member, and the per-tenant `tool_access.member` block — through one shared parser, so a key cannot be honoured at one scope and silently dropped at another (it was copy-pasted five times, which is how this diverged). The gate service is built in `load_components` independently of auth, and `create_api_router` publishes it onto `app.state` so the HTTP-serve path, `MCPServerFactory` and any test client are wired identically rather than at one call site; the routes also fall back to the application context — the same object the batch executor reads — so the API and enforcement can never hold different services. An absent gate is an explicit **503**, not a stack trace. Approvals are on by default and inert until a policy gates a tool; `approvals.enabled: false` opts out. The [#673](https://github.com/mcp-hangar/mcp-hangar/issues/673) dispatch-time revalidation shipped in 2.0.1 was the guard that had to be in place first; it now guards a path a deployment can actually enter
- **core:** a startup check that every subsystem the configuration asks for is reachable on the path this process took. This is the sixth instance of one class — the governed task relay ([#592](https://github.com/mcp-hangar/mcp-hangar/pull/592)), the request mutators ([#594](https://github.com/mcp-hangar/mcp-hangar/pull/594)), the SEP-2133 governance descriptors ([#595](https://github.com/mcp-hangar/mcp-hangar/pull/595)), the flat-tool projection ([#596](https://github.com/mcp-hangar/mcp-hangar/pull/596)), the operator's REST prefix (operator#91), and now the approval gate — where a subsystem was wired on one construction path while the shipped process used another, and in every one of them the process started clean and did less than its configuration said. The check runs at the end of `bootstrap()`, the funnel `serve`, `serve --http` and the facade all pass through, and asks one question per subsystem that a configuration can demand: the config demands it, and is the runtime object that serves it present? A configured-but-unreachable subsystem is never silent again. A tool gated behind approval with no gate service **refuses the boot** — a gateway that cannot hold a call is a gateway executing it unapproved, and starting anyway is failing open — and everything else logs at ERROR naming the subsystem and what asked for it. `startup_checks: {enforce: false}` downgrades the refusals to error logs; there is deliberately no switch that makes them silent

### Fixed

- **ci:** stop the post-publish smoke failing on PyPI index propagation. The `Published-artifact smoke (post-publish check)` job went red on the 2.0.1 release with `No matching distribution found for mcp-hangar==2.0.1` while `/pypi/mcp-hangar/2.0.1/json` was already answering 200 — the simple index pip reads lags a publish, and the retry budget (six flat 10-second waits, 53 seconds end to end) expired inside that window. A re-run minutes later passed with nothing changed, which is the actual damage: a gate that fires for reasons unrelated to the artifact teaches its reader to re-run without looking, and that is how a real packaging failure gets waved through. The budget is now ~3.5 minutes with exponential backoff, and when it is spent the script no longer guesses — it asks PyPI's JSON API, served from different infrastructure than the index, whether the version exists at all. The three outcomes now say three different things and only one is tolerated: published-but-unindexed warns (post-publish only, where the wheel is already immutable and a red buys nothing), a version PyPI never received fails, and a wheel that will not install fails immediately without burning the retry budget, because waiting cannot fix it ([#680](https://github.com/mcp-hangar/mcp-hangar/pull/680))
- **ci:** stop release-please proposing a backwards version bump after a hand-cut release. `release-please.yml` runs on push to `main`, so a hand-cut release — which merges its release commit first and pushes the tag second — leaves a window where no tag matches the version the manifest now carries. release-please falls back to an older baseline and derives a version from the whole commit range: twice in one day it proposed lowering `.release-please-manifest.json` (#670 from `2.0.0` to `1.6.1`, #677 from `2.0.1` to `1.6.1`) while rewriting `CHANGELOG.md` with 1.x history under a `v2.0.0...v1.6.1` compare link. Merging either would have corrupted the version state and the changelog together, and both were caught only by a human reading the diff. Two guards now compose. The run is skipped when the pushed commit is the hand-cut release of a version the manifest already carries — deliberately *not* when that commit came from release-please's own release branch, since that run is what creates the tag and skipping it would break bot-driven releases. And whatever version release-please computes, released or merely proposed in a pull request, the run fails loudly if it is lower than the manifest's; versions are compared as PEP 440, where `2.0.1` sorts below `1.6.1` as a string and `2.0.0rc4` sorts above `2.0.0` ([#681](https://github.com/mcp-hangar/mcp-hangar/pull/681))

## [2.0.1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.0.0...v2.0.1) (2026-07-31)

A single security fix. Behaviour changes in one direction only: a call whose world moved while its approval was pending is now refused where it previously executed — verified against a pre-fix build, which executed a tool that had been moved to `deny_list` during the hold.

Read the scope honestly: the approval gate is **not reachable on a stock `serve --http`** ([#678](https://github.com/mcp-hangar/mcp-hangar/issues/678)) — no config key gates a tool, the gate service is never constructed, and the REST routes read a field nothing sets. This fix is the guard that must be in place before that wiring lands, not a patch to a live exposure.

### Security

- **core:** re-establish an approval's validity at dispatch, not only at decision. The gate decided once and then blocked — 300 seconds by default, longer if configured — and every condition the decision rested on was evaluated *before* that pause and none of it after: effective policy, tool withdrawal, and the pinned tool digest were all checked at request time. Live config reload is a supported operation, so withdrawing a tool or tightening a policy while a decision was pending left the held call to dispatch on the superseded decision. Two fields made it worse by looking like they already handled it. `arguments_hash` was computed, persisted, emitted in events and shown to the approver, and compared against nothing — its own docstring says "for integrity checking" — while the request **mutator pipeline runs after the gate**, so a registered mutator could rewrite arguments a human had just agreed to with nothing to notice. `expires_at` was persisted and delivered and read by nothing: the only expiry that ran was the in-process `wait()` timeout, which dies with its waiter, so after a restart the row stayed `PENDING` past its window and `resolve()` still accepted it, minting an `APPROVED` record with a real `decided_by` for a call that never ran. (Measured against a pre-fix build: that resolve already returned 409 via the hold-release-failed branch, so the defect was never the status code — it was the false `APPROVED` record, which this changes along with the body.) `ApprovalGateService.revalidate()` now re-checks state, expiry and the argument hash; the executor calls it after the hold and additionally re-resolves the effective policy and re-runs the digest pin; `resolve()` refuses an expired approval with a new `EXPIRED` outcome mapped to **409**. Failing to re-verify refuses the call. `ApprovalRequest` also gains `requested_by` — the record named who decided and never who asked ([#674](https://github.com/mcp-hangar/mcp-hangar/pull/674))

## [2.0.0](https://github.com/mcp-hangar/mcp-hangar/compare/v2.0.0-rc.4...v2.0.0) (2026-07-31)

The 2.x line goes stable. Four changes decide whether this upgrade needs
planning; everything else is drop-in. The full detail is in the `2.0.0rc1`
through `2.0.0rc4` sections below — this is the short version, and
[the upgrade guide](https://mcp-hangar.io/docs/upgrade) is the operational one.

1. **Slack approval delivery moved out of core.** A config with
   `approvals.channel: slack` degrades to `noop` on 2.0.0 — approvals still
   queue and stay resolvable over REST, but nobody is notified until you run an
   adapter. Deliberate: refusing to boot over a *notification* channel turns a
   degraded path into an outage.
2. **Approval resolution is authorized.** `approval:resolve` was defined,
   granted to a role, and checked nowhere. A caller without it now gets `403`
   where it got `200`, and the client-supplied `x-principal-id` header no
   longer decides who a decision is attributed to.
3. **The gateway speaks MCP 2026-07-28** on the stable `mcp==2.0.0` SDK. Your
   upstreams do not have to: a connection that negotiates 2025-11-25 keeps
   working, and the modern `_meta` envelope is withheld on it.
4. **Tasks are served on the SEP-2663 wire.** `tasks/get` inlines the outcome;
   `tasks/result` and `tasks/list` answer `-32601`; the synchronous mid-flight
   consent prompt is gone, replaced by the governed `tasks/update` loop.

Security fixes land on 2.0.x only. The 1.6.x line is closed, and the approval
authorization fix is **not** backported.

### Added

- **core:** publish the REST surface as `api-routes.json`, generated from the routing table by `scripts/dump_api_routes.py`. Consumers build URLs against this API by hand across repositories, and there was no authoritative list to check them against: the operator called `/api/v1/*` for months after core moved to `/api/*`, leaving every remote `MCPServer` `Degraded` while working, with its own tests green throughout (they assert against a mock, and a mock answers whatever it is asked — operator#91). A unit test fails when the file drifts from the served routes, so a route change either updates it or breaks the build. Method and path only — response shapes are **not** covered, and a renamed field still breaks a consumer silently (ADR-011) ([#664](https://github.com/mcp-hangar/mcp-hangar/pull/664))

## [2.0.0rc4](https://github.com/mcp-hangar/mcp-hangar/compare/v2.0.0-rc.3...v2.0.0-rc.4) (2026-07-29)

### Added

- **core:** typed model for a pending approval, under the `io.mcp-hangar/approval` method namespace. Internal only — nothing is served yet. It serializes to a value that drops into a SEP-2663 `inputRequests` map with no transformation, so if modelcontextprotocol#2919 lands we plug in rather than rebuild. Deliberately carries **no** `requestedSchema`: a value with one looks like an elicitation to a client that does not know the method, and an elicitation is answerable by the caller — which is exactly the party an approval gate exists not to trust. The subject binds the call by `argumentsHash` rather than carrying the arguments, since it travels to whoever is deciding (A-2919 WS-5) ([#662](https://github.com/mcp-hangar/mcp-hangar/pull/662))

### Fixed

- **core:** recover from an upstream restart instead of wedging on it. Streamable HTTP answers a request carrying an unknown `Mcp-Session-Id` with 404, and the resolution is to open a new session — but the id was captured once and never cleared, 404 is not in `retry_status_codes`, and the caller saw an opaque `HTTP error: 404`. So after any upstream pod restart **every** call to that server failed, indefinitely, while `/health/ready` still reported the gateway healthy: nothing restarted it, nothing alerted, and recovery required restarting the *gateway* rather than the upstream. The client now drops the dead session and reports the condition distinguishably (`-32600` + `mcp_session_terminated`, matching what the SDK client reports), and the tool-invoke path re-handshakes once and retries. A **successful** renegotiation records no health failure — an ordinary restart is not evidence of an unhealthy upstream, and marking it so would pull a working pod out of its Service; a **failed** one does. Found on kind ([#651](https://github.com/mcp-hangar/mcp-hangar/pull/651))

### Security

- **core:** **BREAKING** core no longer knows any approval vendor. The `resolve` route dropped its `X-Slack-Signature` branch, `_handle_slack_callback` and `_get_slack_signing_secret` are gone, and `delivery/slack.py` left the tree. Both authentication branches were individually sound — HMAC-SHA256 over `v0:ts:body`, 300s freshness, `compare_digest` — but the shape was not: an unauthenticated caller chose which authentication mechanism ran. Delivery channels now resolve through the `mcp_hangar.approvals.delivery` entry-point group; core ships `dashboard` and `noop`. **Anyone with `approvals.channel: slack` configured must install an adapter**: it terminates the vendor webhook itself, verifies the signature, maps the vendor identity onto a Hangar principal, and calls `POST /approvals/{id}/resolve` with an ordinary token — which also retires `decided_by = f"slack:{id}"`, so provenance now names a Hangar principal rather than a vendor handle. A reference adapter ships in the docs. An unknown channel degrades to `noop` with a warning rather than failing startup: approvals then queue undelivered but stay resolvable over REST, whereas refusing to boot over a notification channel turns a degraded path into an outage (A-2919 WS-3/WS-4, ADR-016) ([#660](https://github.com/mcp-hangar/mcp-hangar/pull/660))
- **core:** tolerate clock drift when validating JWTs. `jwt.decode` was called without `leeway`, so PyJWT's default of 0 demanded that this host and the token issuer agree to the second on `exp`/`iat`/`nbf`. Skew is a property of the pair of hosts, so the failure is total rather than partial — a VM resuming from a snapshot, drifted NTP, or an IdP a few seconds ahead rejects **every** token at once, with valid credentials and a healthy IdP, and nothing in the token explains why. Both verifying paths (JWKS RS256/ES256 and static-secret HS256) now apply a tolerance, configurable per issuer as `clock_skew_leeway_seconds` and defaulting to 60 — the usual bound, and small enough not to meaningfully extend an expired token. Set it to 0 to restore exact agreement ([#630](https://github.com/mcp-hangar/mcp-hangar/pull/630))
- **core:** authorize approval resolution and attribute it to the authenticated caller. `approval:resolve` was defined in `auth/roles.py`, mapped from its string form and granted to a role — and checked nowhere, so any principal holding a valid token could decide any approval given its id. Resolution now goes through a command handler that authorizes before deciding; the check sits in the handler rather than the route so a second transport inherits it by construction. `decided_by` was worse than it looked: `_extract_principal` read `request.state.principal_id` and fell back to the client-supplied `x-principal-id` header, defaulting to `"unknown"` — but the auth middleware attaches `request.state.auth` and nothing ever set `principal_id`, so the header was the only path, including for authenticated requests, and that value landed in the provenance chain. Identity now comes from the platform's `get_principal_from_request`; with auth disabled the decision is attributed to the system principal, never a header and never a sentinel. Resolution remains possible on an auth-off gateway on purpose — refusing there would decide nothing, which is #600's shape of failing closed on the API and open on enforcement (A-2919 WS-0..WS-2) ([#656](https://github.com/mcp-hangar/mcp-hangar/pull/656))
- **ci:** scope every workflow's `GITHUB_TOKEN` to read-only by default. Nine workflows declared no top-level `permissions:`, so each inherited the repository default — write on Contents, Packages, Actions, Deployments, SecurityEvents and more. That was broadest exactly where it should be narrowest: in `release.yml` the `smoke-wheel` and `smoke-published` jobs **download and execute the freshly built artifact** (starting a gateway, spawning subprocess backends, driving a real MCP server) and `test` runs the suite — all with a near-omnipotent token, while the three jobs that genuinely publish had already scoped themselves down. Job-level blocks replace rather than merge with the default, so `publish-pypi`, `publish-docker`, `create-release`, `codeql` and `semgrep` keep exactly the scopes they declare ([#649](https://github.com/mcp-hangar/mcp-hangar/pull/649))

## [2.0.0rc3](https://github.com/mcp-hangar/mcp-hangar/compare/v2.0.0-rc.2...v2.0.0-rc.3) (2026-07-28)

The candidate that makes the published artifact match what the docs describe. It carries the whole SEP-2663 realignment — which `rc2` predates — and moves the SDK pin onto the **stable** `mcp==2.0.0`, released the same day.

### Added

- **core:** forward the caller's Tasks declaration upstream, per request. SEP-2663 leaves task augmentation to the upstream and gates it on the **caller** having declared `io.modelcontextprotocol/tasks` — and on the wire to an upstream, Hangar is that caller. Declaring nothing meant a spec-following upstream would never mint a task and the governed relay would sit idle having never been offered one. Forwarded only when the downstream caller declared it **and** the relay is actually wired: a connection-level claim would mint tasks for clients that never asked, and those same clients are then answered `-32021` on `tasks/get`, holding a handle they cannot use ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **ci:** watch for the conformance suite gaining auth support, which is what now blocks certifying the relay against the spec's own vectors. `@modelcontextprotocol/conformance@alpha` ships seven `tasks-*` extension scenarios — an external audit of exactly the SEP-2663 surface this repo serves — but they require `greet` / `slow_compute` in `tools/list`, and Hangar exposes backend tool names only in `front_door` topology, which projects per tenant and advertises **zero** tools without an identity (verified against a running gateway). `conformance server` has no `--header` / auth option, so it cannot present one. The two requirements are mutually exclusive, so this unblocks on the suite rather than on us ([#550](https://github.com/mcp-hangar/mcp-hangar/pull/550))

- **ci:** run the task-relay smoke drivers against a real gateway on every change to the relay or the example (`task-relay-smoke.yml`). `examples/` was covered by no workflow at all — CI built only `examples/provider_math` — which is why two defects shipped through a green unit suite and were found only by running the drivers by hand: the payload bridge (#638) and the capability advertisement (#639). Neither is reachable without a real client on a real connection, because the unit suite fakes the request context. Runs the upstream's own contract first, so a failure tells an upstream regression apart from a relay one ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **core:** vendor the SEP-2663 Tasks wire models (`mcp_hangar/tasks_wire.py`) instead of serving `mcp_types`' `Task*` types, which are the SEP-1686 generation 2026-07-28 removed from the core spec — flat `CreateTaskResult` with `resultType`, `ttlMs`/`pollIntervalMs`, `tasks/get` inlining its outcome, `tasks/result` and `tasks/list` gone, `tasks/update` present. Field names track [python-sdk#3005](https://github.com/modelcontextprotocol/python-sdk/pull/3005) so the models retire rather than fork when it merges; the one deliberate divergence is `GetTaskResult.inputRequests`, which #3005 drops on parse and Hangar's consent gate needs. No handler is rewired yet ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **tests:** pin what Hangar declares to an upstream at handshake — a hardcoded `"capabilities": {}`. Recorded because it decides whether the ADR-014 relay ever receives a task: SEP-2663 makes augmentation the upstream's decision and gates it on the caller declaring `io.modelcontextprotocol/tasks` (python-sdk#3005 answers a non-declaring client `-32021`), so against a spec-compliant upstream Hangar is a non-declaring client and no task is ever minted for it. Also records why per-downstream-client extension propagation is the wrong model — the upstream connection is one shared, cold-start connection that outlives any client ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

### Changed

- **deps:** pin the SDK to the stable `mcp==2.0.0` / `mcp-types==2.0.0` (from `2.0.0b2`). Verified rather than assumed: the full suite, the relay smoke harness against a live gateway, and the upstream contract all pass unchanged on the stable release. Note what did **not** arrive with it — SEP-2663 Tasks are still absent ([python-sdk#3005](https://github.com/modelcontextprotocol/python-sdk/pull/3005) remains open), and the `Task*` types are field-for-field identical across `b2`, `rc1` and `2.0.0`. A frozen region inside a moving beta could have been a snapshot mid-migration; one that ships unchanged in a major is a decision, so the vendored wire (ADR-015) stays. `pydantic-settings` leaves the dependency tree, which the SDK dropped at `rc1`

- **core:** drop a stale `type: ignore[attr-defined]` in `_sdk_compat`. `mcp.types` does not exist in the betas but the stable release carries it again, so mypy now resolves the import and the suppression became dead weight

- **core:** reactivate the governed task relay — `relay_tasks_enabled` defaults to **true** again on all three construction paths. It was turned off on 2026-07-28 because the surface advertised a wire it did not serve; ADR-015 Decision 5 set the condition for turning it back on as *the SEP-2663 shapes actually being served*, and they now are. Verified against a live gateway on a config that never mentions the flag: the extension is advertised on `server/discover` with the served method set, and the full relay lifecycle passes 22/22 — including the payload bridge, the refusal ladder, the `Mcp-Name` requirement and the governed `tasks/update` consent. The rollback path is unchanged and equally verified: `relay_tasks_enabled: false` advertises nothing and registers nothing ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **tests:** rewrite the task-relay smoke harness onto the SEP-2663 wire. The drivers negotiated `2025-11-25` and called `tasks/result` / `tasks/list`, so after the wire realignment every `tasks/*` answered `-32601` and the harness tested nothing — silently, because `examples/task_upstream` is not covered by any workflow. `drive_relay.py` now speaks through the SDK's `Client` with `mode="2026-07-28"` and typed requests carrying `name_param`, which is the only way to satisfy the mandatory per-request `Mcp-Name` header; `consent_hitl.py` is removed because Hangar no longer issues the `elicitation/create` prompt it drove; the example upstream now emits `inputRequests` so the governed `tasks/update` loop has something to key on. Two live defects were found by running it: the payload bridge and the capability advertisement ([#640](https://github.com/mcp-hangar/mcp-hangar/pull/640))

- **core:** serve the SEP-2663 Tasks wire. `tasks/get` now returns the flat vendored shape with `ttlMs`/`pollIntervalMs`, its outcome **inlined** (SEP-2663 folds the removed `tasks/result` round trip into the poll) and its `inputRequests` carried so the client can answer them; `tasks/cancel` and `tasks/update` return empty acknowledgements, because cancellation is cooperative and claiming a status the upstream never reported is the fabrication the SEP warns about. `tasks/result` and `tasks/list` are no longer registered, which is how they return `-32601`. `tasks/update` is now registered **unconditionally** — it was gated on an SDK probe that could never become true, so the handler was dead code (ADR-015). The advertised capability no longer claims `list` ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **core:** refuse `tasks/*` with the code SEP-2663 specifies: `-32601` on a 2025-11-25 connection (the methods do not exist there), `-32021` with a machine-readable `requiredCapabilities` for a modern client that never declared `io.modelcontextprotocol/tasks`, `-32020` for a missing or contradictory `Mcp-Name` header, `-32602` for an unknown or unowned task. The ladder is ordered version → routing header → capability, and each rung refuses before reaching the upstream ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **core:** enforce SEP-2663's mandatory `Mcp-Name: <taskId>` on `tasks/get|update|cancel` over HTTP. Neither the SDK nor Hangar's front-door middleware covers this — the SDK's `NAME_BEARING_METHODS` omits `tasks/*` and checks agreement rather than presence, and the middleware deliberately disengages on 2026-07-28 — so the handler gate is the only rung that runs. Skipped on stdio, where the SEP does not apply. `NAME_BEARING_TASK_METHODS` is exported for the operator's L7 selector (operator#53) ([#637](https://github.com/mcp-hangar/mcp-hangar/pull/637))

- **core:** correct two claims in the `tasks_wire` module docstring that a reader could disprove in seconds — `resultType` is not "absent entirely" from `mcp_types` (twelve result classes declare it, and `ResultType` accepts any string; the true and sufficient claim is that no `Task*` class does), and b2/rc1 are not "byte-identical" (the module was edited in that window — `SERVER_INFO_META_KEY` arrived, `DiscoverResult` lost `server_info`). The accurate version is the stronger argument: the Tasks surface is unchanged across both releases while the file around it is under active edit, so those types are a deliberately frozen region rather than a neglected one ([#636](https://github.com/mcp-hangar/mcp-hangar/pull/636))

### Removed

- **core:** the synchronous 2025-11-25 mid-flight consent flow, which resolved an `input_required` task by eliciting the downstream client inside `tasks/get`. It existed only for a wire Hangar no longer serves; on the SEP-2663 wire the client resolves its own input by driving `tasks/update`, which is governed and still fail-closed. What went with it: the decline / cancel / no-back-channel / elicit-error denial matrix and the concurrent-reprompt guard, all of which guarded an interactive prompt Hangar no longer issues. The digest re-verification that guarded `tasks/result` did **not** go with it — it moved to `tasks/get`, now the only path by which a payload reaches a caller ([#637](https://github.com/mcp-hangar/mcp-hangar/pull/637))

- **core:** `HAS_LIST_TASKS` / `HAS_TASKS_UPDATE` from `_sdk_compat`. Both probed `mcp_types`, which carries the frozen SEP-1686 generation, so neither could ever flip (ADR-015) ([#637](https://github.com/mcp-hangar/mcp-hangar/pull/637))

### Fixed

- **core:** stop stamping the 2026-07-28 `_meta` envelope on upstreams that negotiated a legacy protocol. From `mcp==2.0.0` the SDK enforces era separation: a connection whose `initialize` settled on 2025-11-25 rejects every later request carrying the modern envelope with `-32600`. Hangar stamped it unconditionally, so against any SDK-built legacy upstream `tools/list` failed, the cold start never completed, and the caller saw a **hang** rather than an error — the batch sat until its global timeout. The beta tolerated it; the stable release does not. The handshake now records the negotiated era and withholds the protocol keys on legacy connections, while still sending them to stateless SEP-2575 upstreams, which have no handshake and learn the protocol only from `_meta`. Caught by the published-artifact smoke (gate D) before the wheel shipped ([#550](https://github.com/mcp-hangar/mcp-hangar/pull/550))
- **core:** read the client's capabilities from the key the spec actually uses. `read_protocol_negotiation` looked for `io.modelcontextprotocol/capabilities`; the spec key is `io.modelcontextprotocol/clientCapabilities` — the SDK's inbound ladder requires it on every modern request, and the short spelling appears nowhere in `mcp_types`. So capabilities came back **empty for every well-formed request**, and nothing noticed because nothing consumed them (#291). The legacy spelling is still accepted; the spec key wins ([#644](https://github.com/mcp-hangar/mcp-hangar/pull/644))

- **core:** fetch a completed task's payload from an upstream that keeps it behind `tasks/result`. SEP-2663 inlines the result on `tasks/get`, so a modern upstream needs nothing extra — but an upstream on the older design answers `tasks/get` with a status only. Serving `tasks/result` downstream was correctly removed; no longer *calling* it upstream went with it by accident, which made the payload of every task relayed from such a server unreachable: the client polled to `completed` and got `result: null` forever. The fetch is best-effort (a modern upstream answers `-32601` there, which is not a reason to fail a good poll) and runs only after the pinned-digest re-verification, so a drifted tool is never asked for output ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **core:** advertise the Tasks surface under `capabilities.extensions`, where SEP-2663 puts it, instead of `capabilities.tasks`. `v2026_07_28.ServerCapabilities` has no `tasks` field — SEP-2663 moved Tasks out of the core capability set — so the SDK's per-version serialization sieve silently dropped it from a modern `server/discover`. The result was exactly inverted: the field survived on the legacy handshake, where Hangar refuses `tasks/*` with `-32601`, and vanished on the modern wire, where Hangar actually serves them. A spec-following 2026-07-28 client could never discover the surface. The advertised settings now name the served method set itself, so the advertisement and the registration cannot drift ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **ci:** retarget the gate E ecosystem watch, which was reporting a false all-clear. It asked whether `@modelcontextprotocol/sdk` had published a 2.x — but the TypeScript SDK v2 shipped under **new package names** (`@modelcontextprotocol/core` / `client` / `server`, all 2.0.0) while `sdk` continues on the v1 line, so the check answered "still on the v1 line" about a superseded package and stayed silent about the event it existed to catch. The Inspector check had the mirror problem: it read a dependency key the Inspector no longer has. The scenario-drift check only compared against `latest`, missing that the 2026-07-28 server vectors and the whole `tasks-*` extension family landed on the `alpha` tag while `latest` sat at 0.1.16 ([#550](https://github.com/mcp-hangar/mcp-hangar/pull/550))

## [2.0.0rc2](https://github.com/mcp-hangar/mcp-hangar/compare/v2.0.0-rc.1...v2.0.0-rc.2) (2026-07-28)

A single-fix candidate cut directly on top of `2.0.0rc1`, which advertises a task capability it cannot serve to a modern client.

### Added

- **core:** run the official MCP conformance suite against a real `serve --http` gateway in CI, with a classified baseline of known failures (gate E of #550). The 2026-07-28 server vectors do not exist upstream yet, so this certifies the back-compat generation; a weekly advisory job watches all three things gate E is blocked on: the modern scenarios, an SDK 2.x on npm, and the Inspector moving off SDK v1 ([#550](https://github.com/mcp-hangar/mcp-hangar/pull/550))

- **core:** smoke the *published artifact* rather than the repo tree before and after every release (gate D of #550) — a clean venv installs the wheel the way a user would, then a real `hangar_call` is driven through the gateway to a cold backend; `publish-pypi` now depends on the pre-publish run, so a wheel broken only by its packaging can still be stopped ([#550](https://github.com/mcp-hangar/mcp-hangar/pull/550))

### Fixed

- **core:** stop advertising the `tasks` capability by default — `relay_tasks_enabled` now defaults to **False** on all three construction paths (`ServerConfig`, the builder, the HTTP-serve bootstrap), which previously disagreed with each other (True / False / True). `2.0.0rc1` shipped the relay on by default, so a client negotiating 2026-07-28 was told the server speaks `tasks` and then served the SEP-1686 shapes `mcp_types` still carries — nested `CreateTaskResult{task}`, `ttl`, `pollInterval`, a `tasks/result` method that SEP-2663 removes, and no `resultType`. The client cannot detect the mismatch before it gets a reply it cannot parse. Those types are a fossil and never evolve in place — SEP-2663 lands as a separate extension with its own models (python-sdk#3005) — so the surface is opt-in until Hangar serves that wire ([#322](https://github.com/mcp-hangar/mcp-hangar/pull/322))

- **core:** cap `httpx` below 1.0 — httpx 1.0 drops `httpx.AsyncClient`, which the proxy path uses throughout, so the documented `pip install --pre mcp-hangar` resolved `httpx==1.0.dev3` and the gateway could not start at all. Found by the new published-artifact smoke on its first run against a real release ([#618](https://github.com/mcp-hangar/mcp-hangar/pull/618))

## [2.0.0rc1](https://github.com/mcp-hangar/mcp-hangar/compare/v2.0.0-alpha.2...v2.0.0-rc.1) (2026-07-27)

First release candidate for 2.0.0 — the SDK v2 / MCP 2026-07-28 line.

This section covers **everything on the 2.x line since it diverged from 1.x**, alphas included: `v2.0.0-alpha.1` and `v2.0.0-alpha.2` were published without changelog sections, and the entries below had accumulated in three separate `## [Unreleased]` blocks left behind by successive reconcile merges from `main`. They are consolidated here rather than split retroactively, since no reader can install an alpha expecting a subset.

### Added

- **cli:** `mcp-hangar auth bootstrap-admin --config PATH --principal PRINCIPAL` grants the one-time initial global admin using the server's own durable auth backend (reuses `bootstrap_auth()`, never an in-memory store). Fails closed when auth is disabled, anonymous access is allowed, or the storage driver is non-durable (`memory`/`event_sourcing`); a second run is refused without mutating storage. No credential is printed -- the grant is a global admin role for an existing external principal ([#451](https://github.com/mcp-hangar/mcp-hangar/pull/451))
- **core:** read the client `protocolVersion`/capabilities from inbound `params._meta` per request (stateless negotiation, no session handshake), exposed via request context (#291) ([#375](https://github.com/mcp-hangar/mcp-hangar/pull/375))
- **security:** projected `tools/list` responses advertise a tenant-scoped `cacheScope` (SEP-2549) so downstream caches cannot serve one tenant's list to another; fail-closed to the narrowest scope when the tenant is unknown (#292) ([#372](https://github.com/mcp-hangar/mcp-hangar/pull/372))
- **core:** add the MCP policy DSL parser/validator (v1 grammar; hooks tcp_connect/sk_alloc/execve/openat) per ADR-006, backend-agnostic and compiler-ready (#329) ([#358](https://github.com/mcp-hangar/mcp-hangar/pull/358))
- **core:** enforcement events (`CapabilityViolationDetected`, `EgressBlocked`) carry optional process-attribution fields (pid/container/pod/node) for the Tetragon backend and forensic chain (#331) ([#363](https://github.com/mcp-hangar/mcp-hangar/pull/363))
- **core:** opt-in interceptor configuration -- register built-in validators (e.g. `payload_size`) via an `interceptors:` config section; off by default, no behavior change (#314) ([#364](https://github.com/mcp-hangar/mcp-hangar/pull/364))
- **core:** propagate W3C `baggage` (SEP-414) with a fail-safe cross-tenant scrub that drops untrusted/cross-tenant baggage on outbound (#294) ([#365](https://github.com/mcp-hangar/mcp-hangar/pull/365))
- **core:** GovernedTaskStore binds each MCP task to its owning tenant/principal and fail-closed-authorizes tasks/* access, wiring the TaskOwnershipRegistry into the (experimental) task lifecycle (#319) ([#366](https://github.com/mcp-hangar/mcp-hangar/pull/366))
- **core:** digest pinning now spans the task lifecycle -- a task inherits its tool's pinned digest and the result is re-verified against the tool's current digest, failing closed on drift (#320) ([#367](https://github.com/mcp-hangar/mcp-hangar/pull/367))
- **core:** advertise Hangar governance (interceptors, digest pinning) as SEP-2133 extensions under `capabilities.experimental` (reverse-DNS, opt-in, off by default) (#316) ([#370](https://github.com/mcp-hangar/mcp-hangar/pull/370))
- **core:** command-bus rate limit (rps/burst) is configurable via a `rate_limit:` `config.yaml` section (config > env > default); previously env-only (#395) ([#396](https://github.com/mcp-hangar/mcp-hangar/pull/396))
- **core:** add a fail-closed `TaskOwnershipRegistry` binding `taskId` to its owning tenant/principal, to authorize `tasks/*` access (#319) ([#352](https://github.com/mcp-hangar/mcp-hangar/pull/352))
- **core:** add a fail-closed `TaskDigestGuard` that pins a tool digest per `taskId` and re-verifies it on task completion, extending digest pinning across the task lifecycle (#320) ([#356](https://github.com/mcp-hangar/mcp-hangar/pull/356))
- **core:** interceptor Validator framework — `IValidator` contract + fail-closed `ValidatorPipeline` + a reference `PayloadSizeValidator`; validators default to `failOpen=false` per PR #2624 (#314) ([#351](https://github.com/mcp-hangar/mcp-hangar/pull/351))
- **core:** add a fail-closed `TaskConsentGate` that gates mid-flight task input (`input_required` / `tasks/update`), rejecting answers with no pending consent (#322) ([#357](https://github.com/mcp-hangar/mcp-hangar/pull/357))
- **security:** atomically bootstrap the first API-key administrator in durable SQLite and PostgreSQL auth stores (#450) ([#456](https://github.com/mcp-hangar/mcp-hangar/pull/456))
- **core:** reconcile the interceptor surface with MCP PR #2624 — add `interceptor/invoke`, hook objects carrying `events` + `phase` (`request`/`response`), and phase-aware hook delivery on the request/response path. Opt-in and behind capability negotiation (header `MCP-Interceptor-Ext: io.modelcontextprotocol/interceptors` or `?ext=io.modelcontextprotocol/interceptors`); the default `interceptors/list` shape is unchanged. Pinned to PR #2624 head `8029c78` (OPEN — wire format may still move) (#317, #401) ([#400](https://github.com/mcp-hangar/mcp-hangar/pull/400))
- **core:** emit task-lifecycle audit events (`TaskCreated`, `TaskInputRequired`, `TaskCompleted`, `TaskFailed`, `TaskCancelled`) carrying `tenant_id` + `task_id` + `correlation_id`; the audit trail records all five and is reconstructable per `task_id` (#321) ([#399](https://github.com/mcp-hangar/mcp-hangar/pull/399))
- **core:** configurable command-bus rate limit via `config.yaml` `rate_limit.rps` / `rate_limit.burst`; config values take precedence over the `MCP_RATE_LIMIT_RPS` / `MCP_RATE_LIMIT_BURST` env vars, which remain as a fallback (#395) ([#398](https://github.com/mcp-hangar/mcp-hangar/pull/398))
- **tests:** schema validation for `interceptors/list` response against local JSON Schema derived from SEP-1763 (pinned @ `99bc7c9`) (#185, #401) ([#191](https://github.com/mcp-hangar/mcp-hangar/pull/191))
- **core:** add a SEP-2575 (Stateless MCP) `server/discover` entry point backed by the existing per-tenant projection read-model (#237). It returns the tenant-scoped tool surface — identical to the tenant's `tools/list` projection — alongside `supportedVersions`, `capabilities`, and `serverInfo`, so a stateless client can discover exactly the tools its tenant may call in one call. Tenant scoping and isolation are inherited from the projection (tenant A never sees tenant B's tools) (#290) ([#407](https://github.com/mcp-hangar/mcp-hangar/pull/407))
- **observability:** add `mcp_hangar_otlp_export_failures_total` counter, incremented via a `SpanExporter` decorator when an OTLP span-export batch fails (collector unreachable/export error), so otherwise-silent background export failures and dropped spans are observable on `/metrics`; document the `MCP_TRACING_ENABLED=false` off-switch for running locally without a collector (#402) ([#419](https://github.com/mcp-hangar/mcp-hangar/pull/419))
- **observability:** add `mcp_hangar_otlp_export_failures_total` counter, incremented via a `SpanExporter` decorator when an OTLP span-export batch fails (collector unreachable/export error), so otherwise-silent background export failures and dropped spans are observable on `/metrics`; document the `MCP_TRACING_ENABLED=false` off-switch for running locally without a collector (#418) ([#419](https://github.com/mcp-hangar/mcp-hangar/pull/419))
- **core:** add the L7 egress policy engine (`domain.policies.egress_l7`): deterministic tool-call matching (glob allow / deny / require-approval with a policy default action) and argument scanning (named secret-pattern groups reusing the output redactor's value-regexes, plus a payload-size limit). Pure and deterministic — no ML. This is the core-side half of `MCPEgressPolicy` ([mcp-hangar-operator#53](https://github.com/mcp-hangar/mcp-hangar-operator/issues/53)) ([#526](https://github.com/mcp-hangar/mcp-hangar/pull/526))
- **core:** receive the compiled L7 egress policy from the operator over the REST API — `POST/PUT /api/mcp_servers/{id}/l7_policy` (set/replace) and `DELETE` (clear), guarded by the `mcp_servers:write` permission. Adds `L7Policy.from_dict` (parses the operator's camelCase wire form) and a `SetL7PolicyCommand`/handler that calls `McpServer.set_l7_policy`, closing the operator→core transport so an `MCPEgressPolicy` drives L7 enforcement end to end ([mcp-hangar-operator#53](https://github.com/mcp-hangar/mcp-hangar-operator/issues/53)) ([#528](https://github.com/mcp-hangar/mcp-hangar/pull/528))
- **core:** enforce the L7 egress policy at the tool-invocation chokepoint. `McpServer` carries an optional L7 policy; `invoke_tool` evaluates every call against it before waking the server or touching the upstream — a denied call raises `EgressPolicyDeniedError`, an approval-gated one raises `EgressPolicyApprovalRequiredError`, and neither reaches the wire. No policy attached means no enforcement (unchanged behavior). Populating the policy from the operator's compiled `MCPEgressPolicy` is the remaining transport step ([mcp-hangar-operator#53](https://github.com/mcp-hangar/mcp-hangar-operator/issues/53)) ([#527](https://github.com/mcp-hangar/mcp-hangar/pull/527))
- **observability:** trace the upstream call boundary. Outgoing MCP RPCs (`tools/call`, `tools/list`, `initialize`) are now `SpanKind.CLIENT` spans named per OTel GenAI/MCP semconv (`execute_tool {tool}`, with `gen_ai.tool.name` / `gen_ai.operation.name` / `mcp.method.name`) so an upstream's server span parents correctly to the gateway. The stdio transport now propagates W3C trace context into the MCP `_meta` field, mirroring the HTTP header injection, so distributed tracing survives stdio upstreams too. `init_tracing` now honors `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG` (`always_on`/`always_off`/`traceidratio`/`parentbased_*`), which the hand-built `TracerProvider` previously ignored despite the documented contract ([#537](https://github.com/mcp-hangar/mcp-hangar/pull/537))
- **observability:** add two telemetry-health Prometheus alerts (`monitoring/prometheus/alerts.yaml`): `MCPHangarTelemetryExportFailing` (fires on `rate(mcp_hangar_otlp_export_failures_total[5m]) > 0` — a silent OTLP export failure means traces are being dropped with no app-level error) and `MCPHangarDiscoveryValidationFailing` (discovered servers being rejected on validation). Closes a coverage gap for two emitted-but-unalerted signals; validated with `promtool check rules` ([#541](https://github.com/mcp-hangar/mcp-hangar/pull/541))

### Changed

- **core:** the stateless front door routes on `Mcp-Method`/`Mcp-Name` headers instead of session affinity (SEP-2243/SEP-2567); per-tenant canary routing and audit correlation are unchanged (#336) ([#377](https://github.com/mcp-hangar/mcp-hangar/pull/377))
- **core:** reject upstream MCP task handles with a clear error instead of passing through an untracked, unusable handle (relay-only; task results are not yet governed) (#302) ([#368](https://github.com/mcp-hangar/mcp-hangar/pull/368))
- **core:** the transport `Mcp-Session-Id` handling is deprecated and guarded per SEP-2567 (stateless); it is only echoed for legacy session-based upstreams that established a session, and a `stateless_upstream` flag disables it outright. The audit `session_id` correlation is unchanged (#337) ([#379](https://github.com/mcp-hangar/mcp-hangar/pull/379))
- **core:** clarify that `mode: docker`/`container` requires a podman or docker CLI on the host; the no-runtime start error and `config.yaml.example` now state that container mode is unsupported inside the stock Hangar container image and advise running in host mode or using a subprocess provider ([#429](https://github.com/mcp-hangar/mcp-hangar/pull/429))
- **core:** the interceptor ValidatorPipeline now runs on the tool-call path; registered validators deny fail-closed before invoke (empty/no-op by default) (#314) ([#359](https://github.com/mcp-hangar/mcp-hangar/pull/359))
- **core:** the interceptor MutatorPipeline now runs on the tool-call path (request/response payload transform; empty/no-op by default) (#314) ([#361](https://github.com/mcp-hangar/mcp-hangar/pull/361))
- **core:** interceptor IDs use reverse-DNS extension identifiers (`io.mcp-hangar.validator`/`io.mcp-hangar.mutator`) per SEP-2133 (#315) ([#346](https://github.com/mcp-hangar/mcp-hangar/pull/346))
- **core:** inbound trace context is read from the request's `params._meta` (SEP-414), falling back to the legacy `metadata` field, so agent traces link end-to-end (#294) ([#344](https://github.com/mcp-hangar/mcp-hangar/pull/344))
- **core:** outbound HTTP requests carry W3C trace context (`traceparent`/`tracestate`) in `params._meta` per SEP-414, in addition to HTTP headers (#294) ([#343](https://github.com/mcp-hangar/mcp-hangar/pull/343))
- **core:** outbound requests to upstream MCP servers carry the protocol version and client info in per-request `_meta`, so stateless upstreams (SEP-2575, no initialize handshake) still receive protocol context (#291) ([#342](https://github.com/mcp-hangar/mcp-hangar/pull/342))
- **core:** outbound handshake to upstream MCP servers targets MCP protocol revision `2026-07-28` and tolerates stateless upstreams (servers without an `initialize` handler) instead of failing startup (#341) ([#342](https://github.com/mcp-hangar/mcp-hangar/pull/342))
- **core:** document the static `tools:` list as a pre-start visibility projection (the provider's dynamic `tools/list` is authoritative and replaces it at start) and log a warning naming any statically pre-configured tool the provider does not return (#415) ([#421](https://github.com/mcp-hangar/mcp-hangar/pull/421))
- **core:** **BREAKING** relicense from BSL 1.1 dual-license to MIT; all enterprise features are now freely available (#198)
- **core:** remove `LicenseTier` enum, `LicenseValidation`, and license-key gating from bootstrap; `load_enterprise_modules` loads unconditionally (#196)
- **core:** `HANGAR_LICENSE_KEY` env var is deprecated and emits `DeprecationWarning` when set (#196)
- **core:** `EnterpriseComponents` no longer carries a `license_tier` field; `ApplicationContext.license_tier` removed (#196)
- **core:** reject tool entries with missing, empty, or non-string `name` field in `compute_tool_digest` (#172) ([#186](https://github.com/mcp-hangar/mcp-hangar/pull/186))
- Public documentation migrated to dedicated [docs repository](https://github.com/mcp-hangar/docs). Internal docs remain in `docs/internal/`.
- **observability:** align tool-invocation spans to OTel GenAI/MCP semantic conventions. The application-layer span is renamed `tool.invoke.{tool}` → `execute_tool {tool}` (matching the transport CLIENT span from the previous change), and the tool-name / token attributes move to semconv: `mcp.tool.name` → `gen_ai.tool.name`, `mcp.cost.input_tokens` / `mcp.cost.output_tokens` → `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens`, with `gen_ai.operation.name` and `mcp.method.name` now also set. **Breaking for consumers that query the old span/OTLP-audit attribute names.** The Hangar-specific governance namespaces (`mcp.enforcement.*`, `mcp.risk.*`, `mcp.audit.*`, `mcp.cost.cents`/`model`/`currency`, `mcp.session.id`, …) are unchanged — they have no semconv equivalent. Also restores OTLP audit-log export, which a botched `Provider`→`McpServer` rename had silently disabled (the `LoggerMcpServer` import always failed, pinning `OTEL_LOGS_AVAILABLE` to false). Found continuing the observability audit ([#539](https://github.com/mcp-hangar/mcp-hangar/pull/539))

### Removed

- **core:** delete `enterprise/auth/license.py` (HMAC license-key validator) (#196)
- **core:** delete `src/mcp_hangar/domain/value_objects/license.py` (`LicenseTier` enum) (#196)
- **core:** delete `enterprise/LICENSE.BSL` and `CLA.md` (#194, #197)
- **core:** remove CLA references from contributing guides (#197)
- **core:** strip BSL prose from `CONTRIBUTING.md`, `ROADMAP.md`, enterprise docstrings, and `PRODUCT_ARCHITECTURE.md` decision log (#195)
- **observability:** remove unused `Metrics.COLD_STARTS_TOTAL`, `Metrics.EGRESS_BLOCKED_TOTAL`, and `Metrics.PROVIDERS_QUARANTINED` constants — they had no backing metric in `metrics.py` ([#270](https://github.com/mcp-hangar/mcp-hangar/pull/270))
- **core:** retire the Hangar Cloud connector (`src/mcp_hangar/cloud/`), the `POST /agent/policy` endpoint, the `--cloud-key`/`--cloud-url` CLI flags, and the `agent` RBAC role, as the hangar-agent / Hangar Cloud product tier is retired. `PolicyPushRejected` is intentionally kept (deprecated, producer-less) so already-persisted events still replay; `policy:write` remains and is granted via the `admin` role. ([#490](https://github.com/mcp-hangar/mcp-hangar/pull/490))

### Fixed

- **security:** `JWTAuthenticator` read the `Authorization` header case-sensitively (`get("Authorization")`), but the HTTP auth middleware lowercases header names (ASGI headers already are), so `supports()` never matched a bearer request -- every valid OIDC/JWT token over `serve --http` was rejected as `auth_method: none` and OIDC bearer auth was non-functional on the HTTP surface. Now reads the header case-insensitively, matching `ApiKeyAuthenticator` ([#471](https://github.com/mcp-hangar/mcp-hangar/pull/471))
- **security:** the SQLite role store seeded built-in roles with `INSERT OR REPLACE`, which deletes the conflicting row; because `role_assignments.role_name` has `ON DELETE CASCADE`, re-initializing the store (every process start / `bootstrap_auth`) silently cascade-wiped every assignment to a built-in role -- dropping the bootstrapped admin on the next restart. The seed (and `add_role`) now upsert in place via `ON CONFLICT(name) DO UPDATE`, matching the PostgreSQL store, so assignments survive ([#451](https://github.com/mcp-hangar/mcp-hangar/pull/451))
- **core:** `EventStoreConfigurationError` now subclasses the domain `ConfigurationError` (was `RuntimeError`), so the event-store fail-fast surfaces as a configuration error at the config boundary; realigned the enterprise-boundary tests that asserted the pre-`#428` exception type/message, unbreaking `CI - Core` on `main` ([#459](https://github.com/mcp-hangar/mcp-hangar/pull/459))
- **core:** `config.yaml.example` used a `providers:` server section, but the loader requires `mcp_servers:` and raises `Invalid configuration: missing 'mcp_servers' section` -- copying the example verbatim failed to start. Renamed to `mcp_servers:` (and the `mcp_servers.*.max_concurrency` doc path) ([#458](https://github.com/mcp-hangar/mcp-hangar/pull/458))
- **auth:** the OIDC/JWT authenticator now matches the `Authorization` header case-insensitively, so a real Bearer token from the HTTP transport (which normalises header keys to lowercase) is authenticated instead of silently falling through to "no authenticator matched" (#311) ([#383](https://github.com/mcp-hangar/mcp-hangar/pull/383))
- **core:** `ProtocolNegotiation.capabilities` uses `default_factory` instead of a bare `mappingproxy` default, which Python 3.11's dataclass rejects as a mutable default -- this was breaking test collection on 3.11 across the whole suite (#291) ([#378](https://github.com/mcp-hangar/mcp-hangar/pull/378))
- **security:** fail-closed `ui://` (MCP Apps) resource guard -- per-tenant allowlist + restrictive CSP + mandatory consent gate; `ui://` denied by default (#328) ([#381](https://github.com/mcp-hangar/mcp-hangar/pull/381))
- **core:** inbound trace context and protocol-version/capability negotiation now reach the executor over streamable-HTTP (`hangar_call` threads the request context in), instead of silently defaulting; identity bridging (#387) unchanged (#294) ([#397](https://github.com/mcp-hangar/mcp-hangar/pull/397))
- **core:** fail fast when the SQLite event store cannot be initialized (path not writable / backend unavailable) instead of silently degrading to a non-durable in-memory store and losing the audit/event-sourcing trail; opt into the non-durable fallback with `event_store.driver: memory` or `event_store.allow_memory_fallback: true`. Also adds an `event_store_durability` readiness check so `/health/ready` returns 503 when the store degraded to in-memory while a durable driver was configured ([#428](https://github.com/mcp-hangar/mcp-hangar/pull/428))
- **core:** treat a backend MCP tool result with `isError: true` as a tool failure instead of a success, so per-call results, batch `succeeded`/`failed` counts, health, and `ToolInvocationFailed` events reflect reality ([#423](https://github.com/mcp-hangar/mcp-hangar/pull/423))
- **core:** run discovery on a dedicated lifecycle event loop so blocking discovery sources cannot block HTTP serving and shutdown awaits cleanup on the same loop (#436) ([#446](https://github.com/mcp-hangar/mcp-hangar/pull/446))
- **core:** expose bootstrapped discovery sources and pending providers through the canonical `/api/discovery` REST endpoint prefix (#434) ([#442](https://github.com/mcp-hangar/mcp-hangar/pull/442))
- **core:** reload configured mcp_servers through their supported shutdown lifecycle API and fail the reload when the old runtime cannot be stopped (#433) ([#441](https://github.com/mcp-hangar/mcp-hangar/pull/441))
- **core:** allow every concurrent cold-start waiter to invoke after the shared startup succeeds instead of timing out while the provider reaches READY (#435) ([#440](https://github.com/mcp-hangar/mcp-hangar/pull/440))
- **core:** fail startup when a configured SQLite event store is unavailable instead of silently falling back to volatile memory storage (#428) ([#438](https://github.com/mcp-hangar/mcp-hangar/pull/438))
- **core:** re-pin the interceptor JSON schema (`5bd7ab4` → `99bc7c9`) and reconcile the capability-negotiation key with the SEP-2133 extensions format adopted upstream in experimental-ext-interceptors #25; the `interceptor/invoke` + negotiated `interceptors/list` gate now keys on `io.modelcontextprotocol/interceptors` (was `sep-2624`), so clients negotiating per current upstream reach the gate. Off-by-default posture preserved (#401) ([#405](https://github.com/mcp-hangar/mcp-hangar/pull/405))
- **core:** group circuit breaker no longer blocks member selection while a healthy member remains in rotation; the group CB now only vetoes selection when no member is in rotation (the group genuinely down), so an evicted primary failing over to a healthy backup is served instead of returning "No available member" (#425) ([#426](https://github.com/mcp-hangar/mcp-hangar/pull/426))
- **cli:** accept `--config`/`-c` on the `serve` subcommand so `mcp-hangar serve --config X` no longer fails with "No such option"; emit the unambiguous global-first arg order (`["--config", path, "serve"]`) in the generated Claude Desktop config so `mcp-hangar init` produces an entry that actually starts (#417) ([#420](https://github.com/mcp-hangar/mcp-hangar/pull/420))
- **metrics:** wire `mcp_hangar_connections_active` (set 1 when a server's client connects, 0 on close/shutdown) so the provider-details "Active Connections" panel has data, and **remove** the never-emitted `mcp_hangar_connections_total` / `mcp_hangar_connection_duration_seconds` — no dashboard or alert referenced them and they duplicated the server-lifecycle signals. Found by the observability audit ([#536](https://github.com/mcp-hangar/mcp-hangar/pull/536))
- **metrics:** wire the transport message metrics — `mcp_hangar_messages_sent` (by `method`), `mcp_hangar_messages_received` (by `type`: response/notification/error), and the `mcp_hangar_message_size_bytes` payload-size histogram (by `direction`) — at the stdio and HTTP transport boundaries, labeled per upstream server. These were defined but never emitted, so the protocol-level and payload-size panels stayed empty. **Removed** three never-emitted metrics that have nothing to populate them: `mcp_hangar_http_connection_pool_size` (httpx pool internals aren't exposed) and `mcp_hangar_http_sse_streams_active` / `mcp_hangar_http_sse_events` (the streaming-SSE reader path is unused — SSE responses are batch-parsed). Repurposed the dead "Active SSE Streams" dashboard panel to a messages-sent rate. Found by the observability audit ([#540](https://github.com/mcp-hangar/mcp-hangar/pull/540))
- **metrics:** emit the cost-attribution metrics (`mcp_hangar_cost_cents_total`, `mcp_hangar_cost_attributions_total`). The cost handler computed per-invocation cost via the `ICostAttributor` port and published a report event, but never fed the Prometheus metrics its docstring promised — so the governance dashboard's cost panels stayed empty even with a real attributor configured. Now wired (a no-op under the default `NullCostAttributor`). Found by the observability audit ([#535](https://github.com/mcp-hangar/mcp-hangar/pull/535))
- **metrics:** consolidate discovery metrics onto the single scraped registry. Discovery registrations, errors, validation failures, and validation durations were recorded only to a second `prometheus_client` registry that the `/metrics` endpoint never serialized — so they were silently dropped, and cycle/quarantine/deregistration were double-recorded. Removed the dead secondary system (`application/discovery/discovery_metrics.py`), added the two missing metrics (`mcp_hangar_discovery_validation_failures_total`, `mcp_hangar_discovery_validation_duration_seconds`) to the primary registry, and rewired the orchestrator through it. Found by the observability audit ([#534](https://github.com/mcp-hangar/mcp-hangar/pull/534))
- **observability:** stop logging expected stdio-server shutdowns as errors. When Hangar closes a subprocess server (idle-TTL expiry / explicit stop), `close()` sets the client closed before terminating, so the reader thread's `stdio_client_process_exited` (+ any drained stderr) was logged at ERROR on every graceful shutdown — inflating the error stream and any log-based alerting. These are now logged at `info` with `expected=true` when we initiated the exit; an unsolicited process death is still an ERROR. Found reviewing live logs in Loki ([#542](https://github.com/mcp-hangar/mcp-hangar/pull/542))
- **observability:** mark a failed tool call's span as ERROR. The batch executor handles failures as data (`CallResult.success=False`), so the `batch.call.{tool}` span never saw an exception and stayed UNSET — a failing tool call looked like a successful trace and couldn't be filtered as an error in Jaeger/Tempo. It now sets ERROR status (with the failure message) when the call fails. Added a NoOp-safe `mark_span_error` helper. Found reviewing the error path on the live stack ([#544](https://github.com/mcp-hangar/mcp-hangar/pull/544))
- **observability:** correlate logs with traces — every log record emitted inside an OpenTelemetry span now carries `trace_id`/`span_id`, so you can pivot from a log line to its trace. A no-op when tracing is off or there is no active span, and it never lets a tracing error break a log call. Found by the observability audit ([#533](https://github.com/mcp-hangar/mcp-hangar/pull/533))
- **metrics:** the tool-call latency histogram (`mcp_hangar_tool_call_duration_seconds`) no longer records a 0-second observation for every failed call — failures carried no real duration and poisoned the p50/p95/p99 percentiles. Duration is observed only for successful calls; failures are still counted via `mcp_hangar_tool_call_errors_total`. Found by the observability audit ([#532](https://github.com/mcp-hangar/mcp-hangar/pull/532))
- **metrics:** drop the unbounded `stream_id` label from `mcp_hangar_events_compacted_total` — stream IDs are per-stream identifiers and were a cardinality bomb. Compaction is now a fleet-wide counter. Found by the observability audit ([#532](https://github.com/mcp-hangar/mcp-hangar/pull/532))
- **core:** discovered `http`/`sse` containers now prefer the published host-port binding over the internal bridge-network IP, so they are reachable from the documented host-mode deployment ([#481](https://github.com/mcp-hangar/mcp-hangar/pull/481))
- **core:** allow a discovery-only `config.yaml` (`discovery.enabled: true`, no top-level `mcp_servers`) to load instead of raising ([#483](https://github.com/mcp-hangar/mcp-hangar/pull/483))
- **core:** log the transient "container has no IP" discovery skip at debug instead of warning ([#484](https://github.com/mcp-hangar/mcp-hangar/pull/484))
- **core:** serve the SEP-2575 `server/discover` entry point over `serve --http` — it 404'd on the shipped CLI because the wiring lived only in the never-called `MCPServerFactory` ([#560](https://github.com/mcp-hangar/mcp-hangar/pull/560))
- **core:** report one `serverInfo` identity to clients — `initialize` announced `mcp-registry` at the mcp SDK's version while `server/discover` announced `mcp-hangar` at Hangar's ([#560](https://github.com/mcp-hangar/mcp-hangar/pull/560))
- **core:** keep the SEP-2243 front-door wrap off 2026-07-28 requests — buffering and replaying a modern-era body makes the SDK read a disconnect and cancel, answering 500 ([#560](https://github.com/mcp-hangar/mcp-hangar/pull/560))
- **core:** let a task owner reach their own task when auth is enabled — the identity bridge read only the SDK v1 `ctx.request_context.request`, so on v2 every `tasks/*` call over `serve --http` was unattributed and the governed relay was dead in the deployment mode that matters ([#598](https://github.com/mcp-hangar/mcp-hangar/pull/598))
- **core:** stop requiring a warm backend for `/health/ready` — lazy start plus `idle_ttl_s` makes "every backend cold" the normal idle state, so readiness flipped to 503, Kubernetes removed the pod from its Service, and no call could arrive to warm a backend again ([#599](https://github.com/mcp-hangar/mcp-hangar/pull/599))
- **core:** allow the REST API when auth is disabled — the permission guard tested only for an authz middleware, which `NullAuthComponents` still ships, so every REST call answered 401 with no credential able to open it and the operator could not deliver L7 egress policy to an auth-off gateway ([#600](https://github.com/mcp-hangar/mcp-hangar/pull/600))
- **core:** enforce a tenant's digest pin on the first call after gateway boot — the tool catalogue is published by the backend's start, which happens after the pin gate ran, so the first call to a pinned tool skipped the check entirely ([#601](https://github.com/mcp-hangar/mcp-hangar/pull/601))
- **core:** report the server's real capabilities from `server/discover` — it returned a hardcoded set, so a stateless client (which has no `initialize` to learn from) was told Tasks, prompts and resources did not exist ([#605](https://github.com/mcp-hangar/mcp-hangar/pull/605))
- **core:** advertise the caller's actual tool surface from `server/discover` — on an egress gateway it returned the flat backend projection, which is empty until some backend happens to start, instead of the `hangar_*` meta-API the caller would get from `tools/list` ([#606](https://github.com/mcp-hangar/mcp-hangar/pull/606))
- **core:** keep stdout clean on the stdio transport — structlog's default factory prints to stdout, so a log emitted before `setup_logging()` (a module-import-time one, for instance) corrupted the JSON-RPC stream and dropped the client's session ([#563](https://github.com/mcp-hangar/mcp-hangar/pull/563))
- **core:** honour `tool_access.mode: front_door` on `serve --http` — the gate lived only in the never-called `MCPServerFactory`, so a gateway configured front_door kept serving the `hangar_*` meta-API, lifecycle control included, to callers the mode exists to fail closed on ([#596](https://github.com/mcp-hangar/mcp-hangar/pull/596))
- **core:** advertise the SEP-2133 governance extensions on `serve --http`, via `get_capabilities` so both the handshake and the stateless `server/discover` surface carry them ([#595](https://github.com/mcp-hangar/mcp-hangar/pull/595))
- **core:** guard the `mcp` SDK pin with a metadata test on this line too — the v2 pin stays exact (`==2.0.0b2`, drift inside the beta series breaks `_sdk_compat` silently), mirroring the `<2` cap `main` needs for the v1 surface ([#561](https://github.com/mcp-hangar/mcp-hangar/pull/561))

### Security

- **security:** enforce per-tenant isolation -- require the token tenant claim in multi-tenant mode and derive the effective tenant solely from the validated token (never client-supplied), failing closed to prevent cross-tenant token use (#312) ([#371](https://github.com/mcp-hangar/mcp-hangar/pull/371))
- **security:** opt-in strict per-tenant audience binding (RFC 8707) -- when enabled, a token's `aud` must match the claimed tenant's resource, rejecting cross-tenant replay at the token layer; off by default (#373) ([#382](https://github.com/mcp-hangar/mcp-hangar/pull/382))
- **security:** wire auth components onto the application context at bootstrap so the API permission guard actually enforces RBAC -- previously `auth_components` was never set on the global context, so `_check_permission` read `None`, found no authz middleware, and fail-OPENed (returned early), letting any authenticated principal pass every check regardless of role ([#386](https://github.com/mcp-hangar/mcp-hangar/pull/386))
- **security:** bridge the authenticated caller identity into the tool-call path over streamable-HTTP (hangar_call now reads the principal from the request context), so per-tenant enforcement (canary routing, per-tenant tool withdrawal) is no longer silently bypassed with a null tenant over HTTP (#384) ([#387](https://github.com/mcp-hangar/mcp-hangar/pull/387))
- **security:** enforce `tool:invoke` authorization on the `hangar_call` tool path -- a principal lacking the permission is denied fail-closed (previously RBAC covered only the REST API, so any caller could invoke tools regardless of role) (#385) ([#389](https://github.com/mcp-hangar/mcp-hangar/pull/389))
- **security:** apply the per-tenant tool-access policy to the `hangar_tools`/`hangar_details` listing path -- the listing helpers filtered on the server-level policy only (no `member_id`), so a tool denied for a tenant was rejected on `hangar_call` yet still advertised in the listing (fail-OPEN on visibility); the listing now bridges the caller identity from the request principal and keys the resolver on the caller tenant, so listing and invocation agree ([#393](https://github.com/mcp-hangar/mcp-hangar/pull/393))
- **core:** Langfuse tracing now scrubs tool-call inputs and outputs by **default** (`scrub_inputs`/`scrub_outputs` default to true) — the exporter previously shipped full argument and result payloads to Langfuse unless explicitly disabled. Set them false to send full content for debugging. Found by the observability audit ([#531](https://github.com/mcp-hangar/mcp-hangar/pull/531))
- **core:** redact secret *values* (AWS/GitHub/Slack/Stripe keys, JWTs, bearer tokens, …) across the logging pipeline and the MCP-server log buffer. The value-level `OutputRedactor` is now a structlog processor (complementing the existing key-name redaction) and is applied to subprocess `stderr` at the source before it enters the buffer — so the `GET /mcp_servers/{id}/logs` API can no longer serve raw secrets that an MCP server printed to stderr. Long-string redaction stays off, so only recognizable token shapes are rewritten. Found by the observability audit ([#530](https://github.com/mcp-hangar/mcp-hangar/pull/530))
- **core:** L7 argument scanning now fails closed on un-serializable tool-call arguments (e.g. a circular reference) instead of raising — an unscannable payload is reported as a violation rather than crashing the evaluation — and skips serialization entirely when no argument rules are configured. Found by adversarial testing ([mcp-hangar-operator#53](https://github.com/mcp-hangar/mcp-hangar-operator/issues/53)) ([#529](https://github.com/mcp-hangar/mcp-hangar/pull/529))
- **security:** require `mcp>=1.28.1` to pull in the fix for CVE-2026-59950 (MCP Python SDK WebSocket server transport missing Host/Origin validation, HIGH). The published constraint was `mcp>=1.0.0`, so installs could still resolve a vulnerable SDK even though the dev lock had moved. ([#497](https://github.com/mcp-hangar/mcp-hangar/pull/497))
- **core:** validate WebSocket handshake `Origin`/`Host` at the Hangar ASGI edge before forwarding non-`/api/` connections to the SDK app (DNS-rebinding / cross-origin defense-in-depth, the CVE-2026-59950 class at our own trust boundary). Loopback is trusted; non-loopback is fail-closed — a present `Origin` must be allow-listed (`MCP_CORS_ORIGINS`), a missing one is allowed (non-browser client, auth still applies), and the `Host` must be in `MCP_TRUSTED_HOSTS` ([#498](https://github.com/mcp-hangar/mcp-hangar/pull/498))

## [1.6.3](https://github.com/mcp-hangar/mcp-hangar/compare/v1.6.2...v1.6.3) (2026-07-27)

### Fixed

- **core:** cap httpx below 1.0 on the v1 line too ([#619](https://github.com/mcp-hangar/mcp-hangar/pull/619)) ([74c1af7](https://github.com/mcp-hangar/mcp-hangar/commit/74c1af77394af5b7820c65e996425640931a0086))

## [1.6.2](https://github.com/mcp-hangar/mcp-hangar/compare/v1.6.1...v1.6.2) (2026-07-27)

### Fixed

- **core:** cap the mcp SDK pin at the v1 line ([#610](https://github.com/mcp-hangar/mcp-hangar/pull/610)) ([b862297](https://github.com/mcp-hangar/mcp-hangar/commit/b8622972e8c695b80535fa463bac0fa2fb3bd2a6)), closes [#561](https://github.com/mcp-hangar/mcp-hangar/issues/561)

## [1.6.1](https://github.com/mcp-hangar/mcp-hangar/compare/v1.6.0...v1.6.1) (2026-07-23)

### Added

- **core:** wire MCPEgressPolicy mode (Audit observes, Enforce blocks) ([#588](https://github.com/mcp-hangar/mcp-hangar/pull/588)) ([969b996](https://github.com/mcp-hangar/mcp-hangar/commit/969b99668c95d23c975f7f3affd02117230fa0bb))

### Changed

- **release:** force patch release 1.6.1 ([#593](https://github.com/mcp-hangar/mcp-hangar/pull/593)) ([44912b0](https://github.com/mcp-hangar/mcp-hangar/commit/44912b0a2eb4b30c4ca8a91b79fbd5efc3aae5ab))

## [1.6.0](https://github.com/mcp-hangar/mcp-hangar/compare/v1.5.1...v1.6.0) (2026-07-19)

### Added

- **core:** add L7 egress policy engine ([#526](https://github.com/mcp-hangar/mcp-hangar/pull/526)) ([575602d](https://github.com/mcp-hangar/mcp-hangar/commit/575602d1fc28b8f784169157470e2d6e3ddd2ec7))
- **core:** enforce L7 egress policy at the tool-invocation chokepoint ([#527](https://github.com/mcp-hangar/mcp-hangar/pull/527)) ([2d22ad9](https://github.com/mcp-hangar/mcp-hangar/commit/2d22ad99b1ad5458ae61d9e715941540916abb9d))
- **core:** receive compiled L7 egress policy over the REST API ([#528](https://github.com/mcp-hangar/mcp-hangar/pull/528)) ([0825a47](https://github.com/mcp-hangar/mcp-hangar/commit/0825a47bbf6888b4f88e126c942a824b060649a8))
- **observability:** add telemetry-health alerts (OTLP export + discovery validation) ([#541](https://github.com/mcp-hangar/mcp-hangar/pull/541)) ([393f492](https://github.com/mcp-hangar/mcp-hangar/commit/393f492229f0a02762153a0b6b3a1482f2bdc138))
- **observability:** trace the upstream call boundary (client spans, stdio propagation, sampler) ([#537](https://github.com/mcp-hangar/mcp-hangar/pull/537)) ([63bad07](https://github.com/mcp-hangar/mcp-hangar/commit/63bad0737305de542881974ca8cd4bd4682d177f))
- **observability:** wire transport message metrics; drop never-emitted pool/SSE gauges ([#540](https://github.com/mcp-hangar/mcp-hangar/pull/540)) ([9d3ed15](https://github.com/mcp-hangar/mcp-hangar/commit/9d3ed15764d0d013b850a59f8e055b426b0b4d0d))

### Changed

- **core:** collapse the vestigial enterprise plugin boundary ([#538](https://github.com/mcp-hangar/mcp-hangar/pull/538)) ([1813dcd](https://github.com/mcp-hangar/mcp-hangar/commit/1813dcdaecf29d4469ee0adb96d5555553a81ecc))
- **observability:** align tool-invocation spans to OTel GenAI/MCP semconv ([#539](https://github.com/mcp-hangar/mcp-hangar/pull/539)) ([d705c8f](https://github.com/mcp-hangar/mcp-hangar/commit/d705c8f20763137fda61bb7b537330c7d3357592))

### Fixed

- **core:** consolidate discovery metrics onto the scraped registry ([#534](https://github.com/mcp-hangar/mcp-hangar/pull/534)) ([d699ff0](https://github.com/mcp-hangar/mcp-hangar/commit/d699ff027d6259dd3751ecfb9f6434b1b3ffdb53))
- **core:** emit the cost-attribution metrics ([#535](https://github.com/mcp-hangar/mcp-hangar/pull/535)) ([275de80](https://github.com/mcp-hangar/mcp-hangar/commit/275de802cf6757b61f580d9252420ff479a6c30d))
- **core:** L7 argument scan fails closed on unserializable arguments ([#529](https://github.com/mcp-hangar/mcp-hangar/pull/529)) ([a14bb2e](https://github.com/mcp-hangar/mcp-hangar/commit/a14bb2ebc6580ab80098ef07fb1bd4242ac42b3a))
- **core:** redact secret values in logs and the log buffer ([#530](https://github.com/mcp-hangar/mcp-hangar/pull/530)) ([1374da8](https://github.com/mcp-hangar/mcp-hangar/commit/1374da8730e3c5af84bf32e0a9c128d863883170))
- **core:** scrub Langfuse tool inputs/outputs by default ([#531](https://github.com/mcp-hangar/mcp-hangar/pull/531)) ([98a2cb9](https://github.com/mcp-hangar/mcp-hangar/commit/98a2cb907692f77547c4a2ab639bc2e9dbf190c5))
- **core:** wire connections_active; delete the redundant connection metrics ([#536](https://github.com/mcp-hangar/mcp-hangar/pull/536)) ([81accc1](https://github.com/mcp-hangar/mcp-hangar/commit/81accc19a0680b2a1d5463b68420f77f5be490c5))
- **metrics:** stop poisoning the latency histogram; drop stream_id label ([#532](https://github.com/mcp-hangar/mcp-hangar/pull/532)) ([55abc52](https://github.com/mcp-hangar/mcp-hangar/commit/55abc5261627ad6101fddc229c271fea87fc1de0))
- **observability:** correlate logs with traces (trace_id/span_id) ([#533](https://github.com/mcp-hangar/mcp-hangar/pull/533)) ([29ea16b](https://github.com/mcp-hangar/mcp-hangar/commit/29ea16b09cf3fe751b0b296b1f0e608034e27c42))
- **observability:** mark a failed tool call's span as ERROR ([#544](https://github.com/mcp-hangar/mcp-hangar/pull/544)) ([43848e9](https://github.com/mcp-hangar/mcp-hangar/commit/43848e9349968219003a6975ea4056dd9098b5f7))
- **observability:** stop logging expected stdio shutdowns as errors ([#542](https://github.com/mcp-hangar/mcp-hangar/pull/542)) ([11ef2c7](https://github.com/mcp-hangar/mcp-hangar/commit/11ef2c7e5049c4951c68e16ca44db2419eb58a78))

### Security

- **core:** validate WebSocket handshake Origin/Host at the edge ([#524](https://github.com/mcp-hangar/mcp-hangar/pull/524)) ([403ec6c](https://github.com/mcp-hangar/mcp-hangar/commit/403ec6c700173faed3cf3da324993b0fc92d267c))

## [1.5.1](https://github.com/mcp-hangar/mcp-hangar/compare/v1.5.0...v1.5.1) (2026-07-16)

### Fixed

- **core:** resolve discovery/config review findings ([#481](https://github.com/mcp-hangar/mcp-hangar/issues/481), [#483](https://github.com/mcp-hangar/mcp-hangar/issues/483), [#484](https://github.com/mcp-hangar/mcp-hangar/issues/484)) ([#493](https://github.com/mcp-hangar/mcp-hangar/pull/493)) ([1600c54](https://github.com/mcp-hangar/mcp-hangar/commit/1600c543ecf6e3fa8d8af1b63f842c1339e46740))
- **repo:** add basic client scope to keycloak example realm so tokens carry sub ([#476](https://github.com/mcp-hangar/mcp-hangar/pull/476)) ([2c1e9f4](https://github.com/mcp-hangar/mcp-hangar/commit/2c1e9f4d3d673fb142cf5d8e217a8d8f89dc2da6))
- **security:** require mcp&gt;=1.28.1 (CVE-2026-59950) ([#497](https://github.com/mcp-hangar/mcp-hangar/pull/497)) ([5ba85d1](https://github.com/mcp-hangar/mcp-hangar/commit/5ba85d18c5c655d47092906e6577597528afa4dc))

## [1.5.0](https://github.com/mcp-hangar/mcp-hangar/compare/v1.4.0...v1.5.0) (2026-07-15)

### Added

- **cli:** add `auth bootstrap-admin` command (durable initial admin) ([#463](https://github.com/mcp-hangar/mcp-hangar/pull/463)) ([57b21fc](https://github.com/mcp-hangar/mcp-hangar/commit/57b21fc5816b8daf980c7272f4bae0fc94b3e9be)), closes [#451](https://github.com/mcp-hangar/mcp-hangar/issues/451) [#452](https://github.com/mcp-hangar/mcp-hangar/issues/452)
- **core:** add interceptor/invoke + phase-aware hooks, pinned to MCP `modelcontextprotocol/modelcontextprotocol#2624` ([#400](https://github.com/mcp-hangar/mcp-hangar/pull/400)) ([3a0e2b5](https://github.com/mcp-hangar/mcp-hangar/commit/3a0e2b5d4df67821aa743fb69ff64ab037b5b28e))
- **core:** add server/discover entry point backed by the per-tenant projection ([#407](https://github.com/mcp-hangar/mcp-hangar/pull/407)) ([6713cbd](https://github.com/mcp-hangar/mcp-hangar/commit/6713cbdef243977d36e3bfc30f24f4c3dc0c758d))
- **core:** configurable command-bus rate limit via config.yaml ([#398](https://github.com/mcp-hangar/mcp-hangar/pull/398)) ([a891496](https://github.com/mcp-hangar/mcp-hangar/commit/a89149610ebbf2337bc97253483840875e3339f8))
- **core:** emit task-lifecycle audit events (created/input_required/completed/failed/cancelled) ([#399](https://github.com/mcp-hangar/mcp-hangar/pull/399)) ([eb399bc](https://github.com/mcp-hangar/mcp-hangar/commit/eb399bcf8d0075721f95ba9a9abb9f3738d914f5))
- **observability:** meter OTLP export failures and document the tracing off-switch ([#419](https://github.com/mcp-hangar/mcp-hangar/pull/419)) ([515c57c](https://github.com/mcp-hangar/mcp-hangar/commit/515c57c7538e0c5959fd1f8fe566572592448637))
- **security:** atomically bootstrap the first API-key admin ([#456](https://github.com/mcp-hangar/mcp-hangar/pull/456)) ([9239705](https://github.com/mcp-hangar/mcp-hangar/commit/92397054a3d181c3ffe713a6c4022de6fad32250))

### Fixed

- **ci:** repair actionlint gate (broken action ref) and the YAML it flags ([#287](https://github.com/mcp-hangar/mcp-hangar/pull/287)) ([ee5de14](https://github.com/mcp-hangar/mcp-hangar/commit/ee5de144eea5c0fc3d8cb3dbefcbb7238c67b152))
- **cli:** accept --config after serve and fix generated Claude Desktop config ([#420](https://github.com/mcp-hangar/mcp-hangar/pull/420)) ([9068161](https://github.com/mcp-hangar/mcp-hangar/commit/9068161b4a6e0c2a72579841550ba081d3f440b5)), closes [#417](https://github.com/mcp-hangar/mcp-hangar/issues/417)
- **core:** clarify that mode:docker requires a host container CLI ([#430](https://github.com/mcp-hangar/mcp-hangar/pull/430)) ([732de25](https://github.com/mcp-hangar/mcp-hangar/commit/732de255652b8a579cac97392230457cf3acb25b)), closes [#429](https://github.com/mcp-hangar/mcp-hangar/issues/429)
- **core:** config.yaml.example uses mcp_servers: (loader requires it, not providers:) ([#458](https://github.com/mcp-hangar/mcp-hangar/pull/458)) ([498b312](https://github.com/mcp-hangar/mcp-hangar/commit/498b312fcf993041abfebd462688cf939faa4a0d)), closes [#457](https://github.com/mcp-hangar/mcp-hangar/issues/457)
- **core:** expose bootstrapped discovery through REST ([#442](https://github.com/mcp-hangar/mcp-hangar/pull/442)) ([1c2280c](https://github.com/mcp-hangar/mcp-hangar/commit/1c2280c2870a1718743b5f80af2090e2468093a4))
- **core:** fail fast when SQLite event store is unavailable ([#438](https://github.com/mcp-hangar/mcp-hangar/pull/438)) ([a1be5db](https://github.com/mcp-hangar/mcp-hangar/commit/a1be5db4a5f965d06adabf97dde0420c2ad2c59b))
- **core:** fail-fast on unwritable SQLite event store and add a durability readiness check ([#448](https://github.com/mcp-hangar/mcp-hangar/pull/448)) ([77f84cc](https://github.com/mcp-hangar/mcp-hangar/commit/77f84ccff9560a7d0eaf93a70f0fda9ce49a8d6a))
- **core:** group circuit breaker no longer blocks a healthy remaining member ([#426](https://github.com/mcp-hangar/mcp-hangar/pull/426)) ([0b9cdc8](https://github.com/mcp-hangar/mcp-hangar/commit/0b9cdc89b9e8b0de8aa1349aecc39ba4e10fa1eb)), closes [#425](https://github.com/mcp-hangar/mcp-hangar/issues/425)
- **core:** make EventStoreConfigurationError a ConfigurationError subclass ([#459](https://github.com/mcp-hangar/mcp-hangar/pull/459)) ([42cce1a](https://github.com/mcp-hangar/mcp-hangar/commit/42cce1ada6a2a70375a7e338405e7de2508defbb))
- **core:** re-pin interceptor schema to 99bc7c9 and reconcile SEP-2133 capability key ([#405](https://github.com/mcp-hangar/mcp-hangar/pull/405)) ([c972adf](https://github.com/mcp-hangar/mcp-hangar/commit/c972adf04aea89afe1fba49665e26f69ea5180b6))
- **core:** run discovery on a dedicated lifecycle loop ([#446](https://github.com/mcp-hangar/mcp-hangar/pull/446)) ([4eee12c](https://github.com/mcp-hangar/mcp-hangar/commit/4eee12c2efe9490e5b41602f07da6301c3df3b95))
- **core:** treat MCP tool result isError as a failure ([#427](https://github.com/mcp-hangar/mcp-hangar/pull/427)) ([8ed7405](https://github.com/mcp-hangar/mcp-hangar/commit/8ed7405abb7b56e4e5744e2d71b199178f73d60f)), closes [#423](https://github.com/mcp-hangar/mcp-hangar/issues/423)
- **core:** unblock concurrent cold-start waiters ([#440](https://github.com/mcp-hangar/mcp-hangar/pull/440)) ([9721349](https://github.com/mcp-hangar/mcp-hangar/commit/972134906eca086bea028c0ff5f77e6d631c7958))
- **core:** use supported lifecycle API during reload ([#441](https://github.com/mcp-hangar/mcp-hangar/pull/441)) ([98f09f1](https://github.com/mcp-hangar/mcp-hangar/commit/98f09f1cc5ec8949ce01cbf8660d809c406e76e1))
- **security:** read the Authorization header case-insensitively in JWTAuthenticator ([#472](https://github.com/mcp-hangar/mcp-hangar/pull/472)) ([7863848](https://github.com/mcp-hangar/mcp-hangar/commit/78638482741b7ca6e5b341a678453d6820ab3519))

## [1.4.0](https://github.com/mcp-hangar/mcp-hangar/compare/v1.3.0...v1.4.0) (2026-06-29)

### Added

- **core:** per-tenant canary and version routing for groups ([#283](https://github.com/mcp-hangar/mcp-hangar/pull/283)) ([3410801](https://github.com/mcp-hangar/mcp-hangar/commit/341080111b2368d95a1c61f097fb3c94159c6c68)), closes [#275](https://github.com/mcp-hangar/mcp-hangar/issues/275) [#226](https://github.com/mcp-hangar/mcp-hangar/issues/226)
- **core:** per-tenant tool digest pinning on the call path ([#276](https://github.com/mcp-hangar/mcp-hangar/pull/276)) ([0d2b2f2](https://github.com/mcp-hangar/mcp-hangar/commit/0d2b2f26161314bbe40e17d1669010f573e9bff2)), closes [#233](https://github.com/mcp-hangar/mcp-hangar/issues/233) [#226](https://github.com/mcp-hangar/mcp-hangar/issues/226)
- **observability:** activate availability and transport alerts ([#269](https://github.com/mcp-hangar/mcp-hangar/pull/269)) ([774cb8f](https://github.com/mcp-hangar/mcp-hangar/commit/774cb8f27b4ebce379ccee69dd462f97c3053770)), closes [#268](https://github.com/mcp-hangar/mcp-hangar/issues/268)
- **observability:** add governance dashboard and alerts for cost, security, and concurrency metrics ([#267](https://github.com/mcp-hangar/mcp-hangar/pull/267)) ([ced19dc](https://github.com/mcp-hangar/mcp-hangar/commit/ced19dc1d0dbe9cdb10636a0417689ee258a83d8)), closes [#261](https://github.com/mcp-hangar/mcp-hangar/issues/261) [#266](https://github.com/mcp-hangar/mcp-hangar/issues/266)
- **security:** bind token audience to resource URI (RFC 8707) ([#274](https://github.com/mcp-hangar/mcp-hangar/pull/274)) ([783b34b](https://github.com/mcp-hangar/mcp-hangar/commit/783b34b2837c379a66e6ae457e75185615ade1f8)), closes [#255](https://github.com/mcp-hangar/mcp-hangar/issues/255) [#253](https://github.com/mcp-hangar/mcp-hangar/issues/253)
- **security:** multi-issuer trust registry for OAuth Resource Server ([#273](https://github.com/mcp-hangar/mcp-hangar/pull/273)) ([2a7bd3e](https://github.com/mcp-hangar/mcp-hangar/commit/2a7bd3e6b02faa92fd7441fabe2a35d54e6c27b3)), closes [#254](https://github.com/mcp-hangar/mcp-hangar/issues/254) [#253](https://github.com/mcp-hangar/mcp-hangar/issues/253)

### Changed

- **observability:** remove dead ObservabilityMetrics registry ([#272](https://github.com/mcp-hangar/mcp-hangar/pull/272)) ([b93382a](https://github.com/mcp-hangar/mcp-hangar/commit/b93382a0ac3835cf102d3ee4595bd0fc974a7372)), closes [#271](https://github.com/mcp-hangar/mcp-hangar/issues/271)

### Fixed

- **core:** cost counters emit a doubled _total suffix ([#266](https://github.com/mcp-hangar/mcp-hangar/pull/266)) ([b05cd5c](https://github.com/mcp-hangar/mcp-hangar/commit/b05cd5c7800d5bd3f9dbbb297d6ec5104fd962d9)), closes [#265](https://github.com/mcp-hangar/mcp-hangar/issues/265)
- **core:** harden per-tenant digest pinning (per-server enforcement, tenant_id, tests) ([#280](https://github.com/mcp-hangar/mcp-hangar/pull/280)) ([066bf97](https://github.com/mcp-hangar/mcp-hangar/commit/066bf97dabdf3fb967d38fe9f8370b485c56e208)), closes [#278](https://github.com/mcp-hangar/mcp-hangar/issues/278) [#226](https://github.com/mcp-hangar/mcp-hangar/issues/226)
- **core:** select a group member on the invoke path ([#282](https://github.com/mcp-hangar/mcp-hangar/pull/282)) ([532afd8](https://github.com/mcp-hangar/mcp-hangar/commit/532afd86d43d771ef33c671cc28c2725bbb711df)), closes [#281](https://github.com/mcp-hangar/mcp-hangar/issues/281) [#275](https://github.com/mcp-hangar/mcp-hangar/issues/275)
- **observability:** align monitoring dashboards and alerts with mcp_server rename ([#263](https://github.com/mcp-hangar/mcp-hangar/pull/263)) ([db3f7a6](https://github.com/mcp-hangar/mcp-hangar/commit/db3f7a6e348b595516b57f94d70a1e557e47eb5e)), closes [#260](https://github.com/mcp-hangar/mcp-hangar/issues/260)
- **security:** reject non-string iss claim instead of raising 500 ([#279](https://github.com/mcp-hangar/mcp-hangar/pull/279)) ([ea1035f](https://github.com/mcp-hangar/mcp-hangar/commit/ea1035f6212e3d35a4f391c962048c7cba8e3bf4)), closes [#277](https://github.com/mcp-hangar/mcp-hangar/issues/277)

## [1.3.0](https://github.com/mcp-hangar/mcp-hangar/compare/v1.2.3...v1.3.0) (2026-06-23)

### Added

- **core:** add front_door fail-closed default for unauthenticated calls ([#242](https://github.com/mcp-hangar/mcp-hangar/pull/242)) ([b4d3200](https://github.com/mcp-hangar/mcp-hangar/commit/b4d32002a12e8fdb82b212dfdb13c5a83910a5bb)), closes [#236](https://github.com/mcp-hangar/mcp-hangar/issues/236)
- **core:** add runtime tool withdraw/restore mutation API ([#246](https://github.com/mcp-hangar/mcp-hangar/pull/246)) ([b72b43e](https://github.com/mcp-hangar/mcp-hangar/commit/b72b43e8f9ab4554245ad9f501c915c0c1243ac6)), closes [#235](https://github.com/mcp-hangar/mcp-hangar/issues/235)
- **core:** add tenant_id to CallerIdentity from JWT claim ([#238](https://github.com/mcp-hangar/mcp-hangar/pull/238)) ([0d85e36](https://github.com/mcp-hangar/mcp-hangar/commit/0d85e3669c50fa20e8e16a56c7bc123d9ec6cd4c)), closes [#228](https://github.com/mcp-hangar/mcp-hangar/issues/228)
- **core:** add ToolProjectionRegistry read-model ([#237](https://github.com/mcp-hangar/mcp-hangar/pull/237)) ([93b00c4](https://github.com/mcp-hangar/mcp-hangar/commit/93b00c4e8a4a45172356dfb7879ceea91cd31930)), closes [#230](https://github.com/mcp-hangar/mcp-hangar/issues/230)
- **core:** enforce tool withdrawal on the call path ([#243](https://github.com/mcp-hangar/mcp-hangar/pull/243)) ([40dcb77](https://github.com/mcp-hangar/mcp-hangar/commit/40dcb77ee37cb0e8bdb870ce8d9a3840c1618da5)), closes [#231](https://github.com/mcp-hangar/mcp-hangar/issues/231)
- **core:** flat per-tenant tool re-export in front_door mode ([#252](https://github.com/mcp-hangar/mcp-hangar/pull/252)) ([a8ecd17](https://github.com/mcp-hangar/mcp-hangar/commit/a8ecd178a0f9cc3c4b62fe6bb0b4fcc8c8093d93)), closes [#232](https://github.com/mcp-hangar/mcp-hangar/issues/232)
- **core:** populate tool withdrawal from config (reload-driven overlay) ([#245](https://github.com/mcp-hangar/mcp-hangar/pull/245)) ([ba1b6af](https://github.com/mcp-hangar/mcp-hangar/commit/ba1b6af4975a017a72c37f23a6bf3891d28599c4)), closes [#244](https://github.com/mcp-hangar/mcp-hangar/issues/244)
- **core:** populate ToolProjectionRegistry from tool discovery ([#250](https://github.com/mcp-hangar/mcp-hangar/pull/250)) ([02adbc5](https://github.com/mcp-hangar/mcp-hangar/commit/02adbc5c9f97beff8308d07bed72562232ce0e13)), closes [#248](https://github.com/mcp-hangar/mcp-hangar/issues/248)
- **core:** resolve member-scope tool policy on the live call path ([#241](https://github.com/mcp-hangar/mcp-hangar/pull/241)) ([152ca0e](https://github.com/mcp-hangar/mcp-hangar/commit/152ca0e123eee67493a5a15d41bb1631af27504e)), closes [#229](https://github.com/mcp-hangar/mcp-hangar/issues/229)
- **security:** advertise OAuth Protected Resource Metadata (RFC 9728) ([#257](https://github.com/mcp-hangar/mcp-hangar/pull/257)) ([d5a6089](https://github.com/mcp-hangar/mcp-hangar/commit/d5a6089f7f9fae1174f772d95f78bbb1e19867a7)), closes [#256](https://github.com/mcp-hangar/mcp-hangar/issues/256)

### Fixed

- **core:** bind caller identity on the MCP request path ([#249](https://github.com/mcp-hangar/mcp-hangar/pull/249)) ([af636cd](https://github.com/mcp-hangar/mcp-hangar/commit/af636cda084eacbcd22666c5f17ffeb3c79be156)), closes [#247](https://github.com/mcp-hangar/mcp-hangar/issues/247)
- **core:** propagate request context into batch worker threads ([#239](https://github.com/mcp-hangar/mcp-hangar/pull/239)) ([bad09d7](https://github.com/mcp-hangar/mcp-hangar/commit/bad09d78a354750be59c19c2324a4eaebe97c343)), closes [#227](https://github.com/mcp-hangar/mcp-hangar/issues/227)
- **core:** satisfy mypy and ruff format CI gates ([#258](https://github.com/mcp-hangar/mcp-hangar/pull/258)) ([d7a2a53](https://github.com/mcp-hangar/mcp-hangar/commit/d7a2a53825df6f86803a2402bf70eaba01ab1eda))

### Highlights

**Per-tenant tool governance for external agents.** Hangar can now act as a front
door: external agents authenticate over OAuth (discoverable per RFC 9728), are
identified per tenant, and see and invoke only the tools their tenant is allowed —
enforced on every call, independent of the client's cached tool list.

- **Front-door mode** (`tool_access.mode: front_door`) — opt-in. Unauthenticated
  callers are denied; the default `egress` behavior is unchanged.
- **Per-tenant tool access** — member-scope allow/deny policy resolved on the live
  call path.
- **Tool withdrawal** — withdraw a tool for a tenant via config (reload) or the
  runtime admin API; rejected at call time. The guarantee is per-process-after-reload
  (fleet-wide synchronous withdrawal is future work).
- **Flat tool re-export** — in front-door mode, external agents see clean backend
  tool names instead of the `hangar_*` meta-API.
- **OAuth Resource Server discovery** (RFC 9728) — Protected Resource Metadata and a
  `WWW-Authenticate` challenge advertise the authorization server. Hangar validates
  tokens; it does not issue them. Multi-issuer trust and audience binding are
  tracked as follow-ups.

## [1.2.3](https://github.com/mcp-hangar/mcp-hangar/compare/v1.2.2...v1.2.3) (2026-06-23)

### Fixed

- **core:** add auth/tls/http config serialization to to_config_dict() ([#209](https://github.com/mcp-hangar/mcp-hangar/pull/209)) ([0df37d6](https://github.com/mcp-hangar/mcp-hangar/commit/0df37d6a8f6ad3b0287a6cd07c1e2e8895d1e6f2))
- **security:** make _sanitize() recursive to strip nested secrets ([#210](https://github.com/mcp-hangar/mcp-hangar/pull/210)) ([cfd2a0f](https://github.com/mcp-hangar/mcp-hangar/commit/cfd2a0f863e5d3c812ea6a4d7e79657e287c91b6)), closes [#206](https://github.com/mcp-hangar/mcp-hangar/issues/206)

## [1.2.2](https://github.com/mcp-hangar/mcp-hangar/compare/v1.2.1...v1.2.2) (2026-05-17)

### Changed

- **core:** absorb enterprise/ into src/mcp_hangar/ ([#201](https://github.com/mcp-hangar/mcp-hangar/pull/201)) ([010f2a0](https://github.com/mcp-hangar/mcp-hangar/commit/010f2a01f55130596a8934f56f5fcf65bff05229))
- **docs:** move adr/AGENTS.md to docs/internal/ADR_AGENTS.md ([4be7c4f](https://github.com/mcp-hangar/mcp-hangar/commit/4be7c4f2172295e5dff87bd47d3c6ee3d9f42c2e))

### Fixed

- **core:** remove CLA nav entry and fix ruff formatting in cef_formatter ([753d485](https://github.com/mcp-hangar/mcp-hangar/commit/753d485617781b3bfcf7c06c3540d3e0dfd071e9))

## [1.2.1](https://github.com/mcp-hangar/mcp-hangar/compare/v1.2.0...v1.2.1) (2026-05-11)

### Changed

- **core:** rename ALLOW_DEGRADED to ALLOW_UNVERIFIED in DigestUnknownPolicy ([#189](https://github.com/mcp-hangar/mcp-hangar/pull/189)) ([00a44b4](https://github.com/mcp-hangar/mcp-hangar/commit/00a44b4fddae32fec1538c6b0517eed6c1311756)), closes [#175](https://github.com/mcp-hangar/mcp-hangar/issues/175)

### Fixed

- **core:** disambiguate interceptors/list instance names ([#190](https://github.com/mcp-hangar/mcp-hangar/pull/190)) ([4e4a86c](https://github.com/mcp-hangar/mcp-hangar/commit/4e4a86cc6a89ce3115b91709f6af534f6ccb2403)), closes [#176](https://github.com/mcp-hangar/mcp-hangar/issues/176)
- **core:** replace json.dumps with RFC 8785 JCS canonicalization in compute_tool_digest ([#186](https://github.com/mcp-hangar/mcp-hangar/pull/186)) ([5626ef8](https://github.com/mcp-hangar/mcp-hangar/commit/5626ef87643714b2fa80af56ebb7f0b2c0270a76))
- **core:** treat empty values as absent in tool digest computation ([#188](https://github.com/mcp-hangar/mcp-hangar/pull/188)) ([fc93d13](https://github.com/mcp-hangar/mcp-hangar/commit/fc93d136887ba3cc86b4a50f47e843384e57fd9b)), closes [#173](https://github.com/mcp-hangar/mcp-hangar/issues/173)

## [1.2.0](https://github.com/mcp-hangar/mcp-hangar/compare/v1.1.0...v1.2.0) (2026-05-11)

### Added

- **ci:** add actionlint workflow to validate workflow YAML ([#115](https://github.com/mcp-hangar/mcp-hangar/pull/115)) ([1c887d1](https://github.com/mcp-hangar/mcp-hangar/commit/1c887d1a2748b1e22eb56765603e4b0ee5d64454)), closes [#111](https://github.com/mcp-hangar/mcp-hangar/issues/111)
- **core:** add ADR-004 digest pinning domain types and standalone validator ([#123](https://github.com/mcp-hangar/mcp-hangar/pull/123)) ([ad1b179](https://github.com/mcp-hangar/mcp-hangar/commit/ad1b1799d47d09d2ba7f8498c198a0415d78ee2f))
- **core:** add hook-based event model and interceptors/list ([#136](https://github.com/mcp-hangar/mcp-hangar/pull/136)) ([aa4f05c](https://github.com/mcp-hangar/mcp-hangar/commit/aa4f05c61cebbf382da79d5779e290837f041964)), closes [#120](https://github.com/mcp-hangar/mcp-hangar/issues/120) [#118](https://github.com/mcp-hangar/mcp-hangar/issues/118)
- **core:** add IMutator, MutatorPipeline, and ResponseTruncator ([#137](https://github.com/mcp-hangar/mcp-hangar/pull/137)) ([750541b](https://github.com/mcp-hangar/mcp-hangar/commit/750541bba2cc7d1b0b5844dd05317748dadb1d88)), closes [#121](https://github.com/mcp-hangar/mcp-hangar/issues/121) [#118](https://github.com/mcp-hangar/mcp-hangar/issues/118)
- **core:** add wildcard event subscription patterns (ADR-005 P1) ([#138](https://github.com/mcp-hangar/mcp-hangar/pull/138)) ([a7ae07d](https://github.com/mcp-hangar/mcp-hangar/commit/a7ae07d49dd22c4df4573331f613044a82ce550d)), closes [#122](https://github.com/mcp-hangar/mcp-hangar/issues/122)

### Fixed

- **ci:** remove PR-only checks from required status checks on main ([#114](https://github.com/mcp-hangar/mcp-hangar/pull/114)) ([3e6ddd4](https://github.com/mcp-hangar/mcp-hangar/commit/3e6ddd4a520b724c2c9ce42b0c94c67ede497aea)), closes [#110](https://github.com/mcp-hangar/mcp-hangar/issues/110)
- **core:** register interceptors/list route on bootstrap FastMCP instance ([#154](https://github.com/mcp-hangar/mcp-hangar/pull/154)) ([069329c](https://github.com/mcp-hangar/mcp-hangar/commit/069329cc9325b4edc1cc7562567c431416622a63)), closes [#151](https://github.com/mcp-hangar/mcp-hangar/issues/151)
- **docs:** add cross-repo operator prerequisites for Kubernetes recipes ([#146](https://github.com/mcp-hangar/mcp-hangar/pull/146)) ([e9b5e69](https://github.com/mcp-hangar/mcp-hangar/commit/e9b5e6926f288b032485524c4196058fae443f18)), closes [#127](https://github.com/mcp-hangar/mcp-hangar/issues/127)
- **docs:** clean up Provider to McpServer artifacts in guides ([#148](https://github.com/mcp-hangar/mcp-hangar/pull/148)) ([f5d12d2](https://github.com/mcp-hangar/mcp-hangar/commit/f5d12d225f8ef5b6e4005bb2788ea4da4253bdbe)), closes [#133](https://github.com/mcp-hangar/mcp-hangar/issues/133)
- **docs:** correct hangar_call format, CLI usage, and endpoints in cookbook ([#143](https://github.com/mcp-hangar/mcp-hangar/pull/143)) ([b24f951](https://github.com/mcp-hangar/mcp-hangar/commit/b24f951b944317c79d57bdd3c7a62add64d125b0)), closes [#125](https://github.com/mcp-hangar/mcp-hangar/issues/125)
- **docs:** correct stale metrics section in OBSERVABILITY.md ([#141](https://github.com/mcp-hangar/mcp-hangar/pull/141)) ([936be63](https://github.com/mcp-hangar/mcp-hangar/commit/936be637ae05c6863ff9b52da63e3ffbc412aba0)), closes [#135](https://github.com/mcp-hangar/mcp-hangar/issues/135)
- **docs:** drop phantom CLI subcommands and fix stale metric names ([#149](https://github.com/mcp-hangar/mcp-hangar/pull/149)) ([edf28f2](https://github.com/mcp-hangar/mcp-hangar/commit/edf28f260a09fd7eb6c3fd13c1372fdafd6a1ace)), closes [#134](https://github.com/mcp-hangar/mcp-hangar/issues/134)
- **docs:** drop phantom config blocks from cookbook recipes ([#144](https://github.com/mcp-hangar/mcp-hangar/pull/144)) ([8df8955](https://github.com/mcp-hangar/mcp-hangar/commit/8df89554acf33d763bcfb060daa3b20acd679502)), closes [#126](https://github.com/mcp-hangar/mcp-hangar/issues/126)
- **docs:** drop phantom endpoints from REST_API, WEBSOCKETS, LOG_STREAMING ([#145](https://github.com/mcp-hangar/mcp-hangar/pull/145)) ([b178ee8](https://github.com/mcp-hangar/mcp-hangar/commit/b178ee87e74284951883d473e7c0408f58e58c12)), closes [#132](https://github.com/mcp-hangar/mcp-hangar/issues/132)
- **docs:** fix leftover drift in cookbook recipes 02/03/04 ([#155](https://github.com/mcp-hangar/mcp-hangar/pull/155)) ([f1826f3](https://github.com/mcp-hangar/mcp-hangar/commit/f1826f35d9d47336f48b04bf99f856c1e0e5ada6)), closes [#152](https://github.com/mcp-hangar/mcp-hangar/issues/152)
- **docs:** provider to mcp_server terminology cleanup in cookbook ([#147](https://github.com/mcp-hangar/mcp-hangar/pull/147)) ([e6d0d1b](https://github.com/mcp-hangar/mcp-hangar/commit/e6d0d1b95601560329f099c878c783bbf97084bc)), closes [#129](https://github.com/mcp-hangar/mcp-hangar/issues/129)
- **docs:** replace broken prerequisites with in-repo provider_math image ([#142](https://github.com/mcp-hangar/mcp-hangar/pull/142)) ([d318671](https://github.com/mcp-hangar/mcp-hangar/commit/d3186714ee3159a8138c2055e2eed57c8da0f15b)), closes [#128](https://github.com/mcp-hangar/mcp-hangar/issues/128)
- **docs:** REST_API.md auth method, empty sections, discovery prereq ([#156](https://github.com/mcp-hangar/mcp-hangar/pull/156)) ([aa34274](https://github.com/mcp-hangar/mcp-hangar/commit/aa3427452c263cc1b53d2a0c91f8c06bf513083d)), closes [#153](https://github.com/mcp-hangar/mcp-hangar/issues/153)
- **observability:** restore set_tracer_provider call broken by global rename ([#150](https://github.com/mcp-hangar/mcp-hangar/pull/150)) ([41b5be9](https://github.com/mcp-hangar/mcp-hangar/commit/41b5be97219eb642f9fa40ceeb3c91ed6d2414c9))

### Security

- **ci:** scope dependabot-automerge pull_request_target to main ([#116](https://github.com/mcp-hangar/mcp-hangar/pull/116)) ([eb4b53b](https://github.com/mcp-hangar/mcp-hangar/commit/eb4b53b47e62b8cde4cd165aa38c4c85ddcdcbc9)), closes [#112](https://github.com/mcp-hangar/mcp-hangar/issues/112)

## [1.1.0](https://github.com/mcp-hangar/mcp-hangar/compare/v1.0.3...v1.1.0) (2026-05-10)

### Added

- **observability:** wire observability and compliance loop end-to-end ([#107](https://github.com/mcp-hangar/mcp-hangar/pull/107)) ([5dbdfc9](https://github.com/mcp-hangar/mcp-hangar/commit/5dbdfc9374283835fffdff05e1d4cd9217a86455)), closes [#106](https://github.com/mcp-hangar/mcp-hangar/issues/106)

### Fixed

- **ci:** bump actions/add-to-project from v1 to v2 ([#100](https://github.com/mcp-hangar/mcp-hangar/pull/100)) ([b248fa1](https://github.com/mcp-hangar/mcp-hangar/commit/b248fa152a09a9686141daa41f9d9dd6059ca699))
- **ci:** fix release notes %0A encoding, duplicate What's Changed, and HTML entities ([#109](https://github.com/mcp-hangar/mcp-hangar/pull/109)) ([7d2e691](https://github.com/mcp-hangar/mcp-hangar/commit/7d2e6915bf6e84265174c852754e01b1be731395))

## [1.0.3](https://github.com/mcp-hangar/mcp-hangar/compare/v1.0.2...v1.0.3) (2026-05-10)

### Changed

- clean up Provider -&gt; McpServer legacy shims in events and commands ([e4aa6db](https://github.com/mcp-hangar/mcp-hangar/commit/e4aa6dbbbd179469b7eb095935226c2a57e9a77e))
- eliminate all static enterprise imports in core (TASK-P0-2, TASK-PRECOMMIT-FIX) ([53c2b73](https://github.com/mcp-hangar/mcp-hangar/commit/53c2b73780dd818263204e8923ef8f518e6be52a))
- reuse thread-local event loop in approval gate instead of creating per call ([a7a4338](https://github.com/mcp-hangar/mcp-hangar/commit/a7a4338e3314e469195e1f0d62a5c17899531f9e))

### Fixed

- add TTL for failover saga states to prevent ghost entries ([3757c3f](https://github.com/mcp-hangar/mcp-hangar/commit/3757c3f15f89caf8806a76281be4439375a7a676))
- **ci:** drop strict flag from pip-audit to allow skip-editable ([#93](https://github.com/mcp-hangar/mcp-hangar/pull/93)) ([2ca2d1c](https://github.com/mcp-hangar/mcp-hangar/commit/2ca2d1c2f67c8f1364cc1379cd1c7cc27d798b97))
- **ci:** fix crlf parsing and relax commitlint subject-case ([#72](https://github.com/mcp-hangar/mcp-hangar/pull/72)) ([664323f](https://github.com/mcp-hangar/mcp-hangar/commit/664323fd8f28caee705d3d4715daa3c6ba19f9c1))
- **ci:** skip editable installs in pip-audit to avoid self-lookup ([#85](https://github.com/mcp-hangar/mcp-hangar/pull/85)) ([e707862](https://github.com/mcp-hangar/mcp-hangar/commit/e707862b025d353c8678444d87f124567b0abc1f))
- **ci:** skip pr-title and commitlint on release-please branches ([#88](https://github.com/mcp-hangar/mcp-hangar/pull/88)) ([9045b50](https://github.com/mcp-hangar/mcp-hangar/commit/9045b50f1704c125e825144eba79da12ef736436))
- consolidate auth context storage to single canonical write path ([bc1d42b](https://github.com/mcp-hangar/mcp-hangar/commit/bc1d42b3a0431ad802b92b0d163b9e2851a12a20))
- **docs:** add blank lines before lists in ADR-004 and ADR-005 (MD032) ([d2f046b](https://github.com/mcp-hangar/mcp-hangar/commit/d2f046b3f1668afe78f8fade1c64cd6b1e497a59))
- **docs:** resolve markdownlint MD032 and mkdocs strict-mode link warnings ([494a4cd](https://github.com/mcp-hangar/mcp-hangar/commit/494a4cd4f8ab261a482b70d10ff81cfb15a7b846))
- **docs:** use glob exclusion for changelog in markdownlint workflow ([#92](https://github.com/mcp-hangar/mcp-hangar/pull/92)) ([56886a6](https://github.com/mcp-hangar/mcp-hangar/commit/56886a63b9c38f8a76ba0e552d0b20edf2fedb3d))
- restore TracerProvider import broken by Provider-to-McpServer rename ([fcb204a](https://github.com/mcp-hangar/mcp-hangar/commit/fcb204a4d5861901b55b64fbf3aef41bcc0e2bb9))
- **tests:** align test assertions with McpServerMode enum and tools.list_names() API ([b67b5c3](https://github.com/mcp-hangar/mcp-hangar/commit/b67b5c3ac0f770497f4e2d45333dcf51fe2c3e3b))

## [1.0.2](https://github.com/mcp-hangar/mcp-hangar/compare/v1.0.1...v1.0.2) (2026-04-24)

### Added

- `tests/integration/test_e2e_mcp_flow.py` -- end-to-end integration tests for full MCP server lifecycle.
- `tests/security/test_identity_network.py` -- security regression tests for identity extraction and network hardening.

### Changed

- **Enterprise Boundary**: server bootstrap and router code now resolve optional enterprise integrations through a single core provider boundary in `server/bootstrap/enterprise.py` instead of scattered direct `enterprise.*` imports. The boundary supports entry-point discovery when available and a monorepo-safe fallback for local development.
- **Unified Auth Enforcement**: HTTP and WebSocket auth now share the same core enforcement path in `server/api/middleware.py`, including trusted proxy resolution, `?token=` WebSocket bearer mapping, auth context propagation, and consistent 401/403/1008 failures.
- **CSRF Scope**: CSRF protection now targets browser-style session suspension requests instead of all mutating API routes. Browser hints (`Origin`, `Referer`, `Cookie`) plus `X-Requested-With` are used to distinguish SPA/browser requests from API clients.

### Security

- Browser-originated `POST /sessions/{id}/suspend` now requires `X-Requested-With`, while API key / bearer / non-browser clients remain unaffected.
- Direct server-layer `from enterprise` imports were removed from the bootstrap/router path, shrinking the core-to-enterprise attack surface and making the boundary auditable in one place.

## [1.0.1](https://github.com/mcp-hangar/mcp-hangar/compare/v1.0.0...v1.0.1) (2026-04-17)

Security hardening release addressing findings from the April 2026 security audit.

### Added

- **SSRF Protection**: Block remote MCP server endpoints resolving to private/link-local addresses (10.0.0.0/8, 127.0.0.0/8, 169.254.0.0/16, etc.)
- **Trusted Proxy Resolver**: `TrustedProxyResolver` with CIDR support, configurable via `MCP_TRUSTED_PROXIES` env var
- **Granular RBAC Permissions**: `policy:write`, `MCP servers:read`, `MCP servers:write`, `MCP servers:lifecycle`, `config:reload` permissions with `agent` role for hangar-agent tokens
- **Command Allow-List**: Default-deny `ALLOWED_COMMANDS` (node, python, docker, uv, etc.) replaces the old blocklist approach; configurable via `MCP_ALLOWED_COMMANDS` env var
- **WebSocket Origin Validation**: Validates `Origin` header against CORS config before accepting WebSocket connections
- **WebSocket Backpressure**: Per-connection bounded queue (maxsize=1024) with subscriber limit (max 100)
- **Domain Contracts**: `IProviderLauncher`, `LaunchResult`, `ILock` protocols for DDD boundary enforcement
- **ADR Documents**: ADR-001 (CQRS), ADR-002 (Event Sourcing), ADR-003 (Sagas)
- **Security Tests**: `tests/security/test_critical.py` and new unit tests for SSRF, trusted proxy, JWT extractor, RBAC, WS auth

### Changed

- **Launcher Architecture**: MCP Server launchers moved from `domain/services/mcp_server_launcher/` to `infrastructure/launchers/`; old paths are deprecation shims
- **Server State**: Eager globals replaced with lazy-initialized `server/bootstrap/composition.py`; `ProviderDict` wrapper removed
- **Enterprise Module Loading**: Uses `importlib.metadata` entry points instead of direct enterprise imports
- **CORS Defaults**: `allow_credentials=False`, explicit methods and headers instead of wildcards
- **Identity Extraction**: `IIdentityExtractor.extract()` now accepts `source_ip` for trusted proxy validation
- **Enterprise HTTP Middleware**: Unified request metadata extraction with core `IdentityMiddleware`
- **CloudConnector**: Replaced `hasattr()` checks with explicit `None` initialization and guards

### Security

- Command execution restricted to allow-list only (default-deny)
- SSRF validation on remote MCP server endpoint URLs
- Trusted proxy CIDR resolution prevents IP spoofing via `X-Forwarded-For`
- JWT algorithm confusion guard for mixed symmetric/asymmetric families
- WebSocket CSWSH protection via Origin validation

## [1.0.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.12.0...v1.0.0) (2026-04-11)

First stable release. All public APIs are now covered by semantic versioning guarantees.

### Added

- **Enterprise Module System** (Phases 47, BSL 1.1): ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
  - `LicenseTier` enum (COMMUNITY, PRO, ENTERPRISE) with `LicenseValidator` HMAC-SHA256 key validation
  - `EnterpriseComponents` dataclass and `load_enterprise_modules()` bootstrap integration
  - License tier gating: enterprise features activate based on license key; all failure modes fall back to COMMUNITY
  - HMAC signing secret configurable via `HANGAR_LICENSE_HMAC_SECRET` environment variable (no longer hardcoded)

- **Capability Declaration and Enforcement** (Phases 38-41): ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
  - `McpServerCapabilities` value object with network, filesystem, environment, tool, and resource declarations
  - `from_dict()` factory and config.yaml integration for capability blocks
  - Kubernetes CRD types for capabilities with reconciler propagation to status
  - `NetworkPolicyBuilder` pure function generating Kubernetes NetworkPolicy from declared egress rules
  - Docker capabilities-aware network mode in `DockerLauncher`
  - `ViolationType` and `ViolationSeverity` enums with Prometheus violations counter
  - `ViolationRecord` CRD type and `ViolationDetected` condition in operator reconciler
  - CEL admission validation and `ExpectedTools` field in MCPServer CRD
  - Wildcard egress override audit warning event

- **Behavioral Profiling** (Phases 42-44): ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
  - `IBehavioralProfiler`, `IBaselineStore`, `IDeviationDetector` contracts with null implementations
  - `BehavioralMode` enum, `NetworkObservation` value object, `BehavioralModeChanged` event
  - SQLite-backed `BaselineStore` for behavioral profiling data
  - `BehavioralProfiler` facade with enterprise bootstrap conditional loading
  - `DeviationDetector` with 3 detection rules (new destination, protocol drift, frequency anomaly)
  - ENFORCING mode support with event handler integration

- **Network Connection Monitoring** (Phase 43): ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
  - `/proc/net/tcp` and `ss` output parsers for connection tracking
  - `DockerNetworkMonitor` with container label injection
  - `K8sNetworkMonitor` with audit events and pod exec fallback
  - `ConnectionLogWorker` with monitor orchestration, bootstrap wiring, and config parsing

- **Tool Schema Drift Detection** (Phase 45): ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
  - MIT domain types for tool schema change tracking
  - `SchemaTracker` BSL class with SQLite storage and bootstrap wiring
  - `ToolSchemaChangeHandler` with event-driven schema diff detection

- **Resource Monitoring** (Phase 46):
  - `ResourceStore` with CRUD, baseline tracking, and pruning
  - `ResourceMonitorWorker` with bootstrap wiring and config integration
  - `BehavioralReportGenerator` with JSON and PDF export (via fpdf2)
  - Behavioral report REST endpoint with enterprise 403 gating

- **OpenTelemetry Governance Telemetry** (Phases 31-34): ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
  - `set_governance_attributes()` helper with MCP semantic convention constants
  - OTEL span integration in `TracedProviderService.invoke_tool`
  - W3C trace context extraction in `BatchExecutor` and injection in `HttpClient`
  - `OTLPAuditExporter` for security-relevant domain events with bootstrap wiring
  - OpenLIT integration recipe and OTEL Collector reference deployment example

- **Authorization Contracts** (Phase 35):
  - `IToolAccessPolicyEnforcer` protocol with `PolicyEvaluationResult`
  - `IDurableEventStore` ABC for persistent event storage
  - `NullAuthenticator`, `NullApiKeyStore` implementations for COMMUNITY tier
  - BSL 1.1 docstrings on all enterprise placeholder modules

- **Cloud Connector** (uplink to hangar-cloud SaaS): ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
  - Event payload redaction: tool arguments, error messages, and identity context stripped before cloud transmission
  - Bounded retry with dormant mode: registration stops after `max_registration_attempts`, then probes periodically
  - `CloudConfig` extended with `max_registration_attempts` and `dormant_probe_interval_s`

- **Approval Gate** (human-in-the-loop):
  - `mcp_tool_wrapper` decorator with optional `check_approval` async callback
  - Approval result with `approved`, `error_code`, `approval_id`, `reason` fields

- **Project Structure**:
  - Migrated from `packages/core/` to standard `src/mcp_hangar/` layout
  - Enterprise features separated into `enterprise/` directory under BSL 1.1
  - Enterprise import boundary enforced by `scripts/check_enterprise_boundary.sh`

### Changed

- **Development Status**: Promoted from Beta to Production/Stable ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
- **HMAC secret**: License key signing secret now read from `HANGAR_LICENSE_HMAC_SECRET` environment variable with dev-only fallback ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
- **Documentation URLs**: Consolidated to `mcp-hangar.io` (removed stale `github.io` references) ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))

### Fixed

- Cloud connector: tool arguments no longer leak to cloud telemetry endpoint ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
- Cloud connector: infinite retry loop on failed registration replaced with bounded retry + dormant mode ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))
- Docker Compose quickstart example: removed deprecated `version` key ([#33](https://github.com/mcp-hangar/mcp-hangar/pull/33))

## [0.12.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.11.0...v0.12.0) (2026-03-23)

### Added

- **REST API Foundation** (Phases 11-12):
  - Full REST API at `/api/` prefix with CORS middleware, JSON serializers, and error handling
  - MCP Server endpoints: list, detail, start, stop, tool invocation history
  - Group and discovery source management endpoints
  - Config and system status endpoints
  - Auth endpoints with API key and role management
  - Observability endpoints (audit log, alerts)
  - WebSocket infrastructure: `ws_events_endpoint`, `ws_state_endpoint`, connection manager with queue and filters
  - `EventBus.unsubscribe_from_all` for WebSocket lifecycle

- **MCP Server Log Streaming** (Phases 21-22):
  - `LogLine` value object, `IProviderLogBuffer` contract, and `ProviderLogBuffer` ring buffer
  - Live stderr-reader threads for subprocess and Docker MCP servers
  - `GET /api/mcp_servers/{id}/logs` REST endpoint with `lines` parameter
  - `LogStreamBroadcaster` and `/ws/MCP servers/{id}/logs` WebSocket endpoint

- **MCP Server/Group CRUD** (Phase 23):
  - MCP Server CRUD events, commands, and handlers (create, update, delete)
  - Group CRUD handlers with `McpServerGroup.update()` and `to_config_dict()`
  - Config serializer module for export/backup
  - MCP Server and group CRUD REST endpoints
  - Config export and backup endpoints
  - Integration tests for CRUD operations and config serializer

- **RBAC and Tool Access Policies** (Phase 27):
  - Domain exceptions, events, and extended authorization contracts
  - `IRoleStore` extensions and `SQLiteToolAccessPolicyStore`
  - CQRS commands and query handlers for RBAC and TAP management
  - 10 REST route handlers for role and policy management
  - `tap_store` and `event_bus` wired through bootstrap and context

- **Catalog API** (Phase 24+):
  - Catalog domain model and repository (memory/SQLite)
  - Catalog REST API endpoints
  - Discovery commands, handlers, and registry
  - Discovery value objects

- **Extracted Port Interfaces**:
  - `AsyncTaskPort`, `BusPort`, `ConfigLoaderPort`, `SagaPort` in `application/ports/`
  - `ICatalogRepository`, `ICommandBus`, `IEventBusPort`, `IRuntimeStore` in `domain/contracts/`

- **Circuit Breaker HALF_OPEN**: State transition support with `CircuitBreakerStateChanged` event and event store compaction

- **Saga Compensation**: `schedule_command` support, `ProviderFailoverSaga` compensation steps, integration tests

- **Metrics History**: `MetricsHistoryStore`, snapshot worker, `/api/metrics/history` endpoint

### Changed

- Rate limit metrics exported to Prometheus (RESL-04)
- BLE001 exception hygiene across codebase (EXCP-02)
- Fuzz tests for input validation (TEST-02)

### Fixed

- Thread-safety regression in `groups.py` rebalance
- Group member weight/priority defaults and strategy passthrough on update
- Group strategy enum, groups dict wiring, `normalizePath` trailing slash
- Missing `strategy` field in `UpdateGroupCommand`

## [0.11.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.10...v0.11.0) (2026-03-08)

### Added

- **Saga Persistence Foundation**: `SagaStateStore` with serialization/deserialization for durable saga state
  - Checkpoint integration in `SagaManager._handle_event` for crash recovery
  - Idempotency filter preventing duplicate event processing in sagas

- **Circuit Breaker Persistence**: Circuit breaker state survives restarts via `ProviderSnapshot` CB fields
  - Bootstrap wiring restores CB state on startup

- **Event Store Snapshots**: `IEventStore`, `SQLiteEventStore`, and `InMemoryEventStore` support snapshots
  - `EventSourcedProviderRepository` integrated with snapshot methods for faster aggregate hydration

- **Health Check Scheduling**: State-aware `BackgroundWorker` with adaptive health check intervals
  - `HealthTracker` jitter on backoff to prevent thundering herd
  - State-dependent check intervals (healthy vs degraded MCP servers)

- **CommandBus Middleware Pipeline**: Extensible middleware support for cross-cutting concerns
  - `RateLimitMiddleware` wired into bootstrap for command-level rate limiting

- **Docker Discovery Resilience**: Reconnection with exponential backoff on Docker daemon failures

- **Property-Based Testing**: Hypothesis-powered state machine tests for MCP Server aggregate

- **PEP 561 Support**: `py.typed` marker for downstream type checking

### Changed

- Discovery pipeline now validates commands before MCP server registration
- `StdioClient` ordering invariant documented with regression tests

### Fixed

- **Concurrency Safety**: `McpServerGroup` lock hierarchy violation (CONC-01) resolved
- **invoke_tool() Refresh**: Split into two-lock-cycle pattern (CONC-03) to avoid holding locks during I/O
- **ensure_ready()/_start()**: Restructured with `threading.Event` coordination for safer startup
- **Exception Hygiene**: All exception catches across domain, application, infrastructure, and server layers
  narrowed and annotated -- no more bare `except Exception` without justification
- **Type Safety**: Fixed mypy errors in `rate_limiter`, `gc`, and `docker_source`

## [0.10.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.9.0...v0.10) (2026-03-01)

### Added

- **Kubernetes Operator Controllers**:
  - `MCPServerGroupReconciler` with label selection and status aggregation
  - `MCPDiscoverySourceReconciler` with 4 discovery modes
  - envtest integration tests for both controllers

- **Helm Chart Maturity**: Test templates and NOTES.txt for both charts, version bump to 0.10.0

- **Documentation Content**:
  - Configuration Reference page
  - MCP Tools Reference page
  - MCP Server Groups Guide
  - Facade API Guide
  - Updated mkdocs.yml navigation

### Changed

- Install URL updated to `mcp-hangar.io/install.sh`

### Removed

- `docs/security/AUTH_SECURITY_AUDIT.md` (superseded by inline security documentation)

## [0.9.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.8.0...v0.9.0) (2026-02-15)

### Added

- **Timing Attack Prevention**: Constant-time API key validation using `hmac.compare_digest` across all auth stores
  - New `constant_time_key_lookup()` utility iterates all entries to prevent timing side-channel attacks
  - Applied to InMemory, SQLite, Postgres, and EventSourced stores
  - Timing verification tests confirm uniform lookup duration

- **Rate Limiter Exponential Backoff**: Lockout duration escalates with consecutive failures
  - Configurable `lockout_escalation_factor` (default: 2.0) and `max_lockout_seconds` (default: 3600)
  - New `RateLimitLockout` domain event emitted on IP lockout with duration and attempt count
  - New `RateLimitUnlock` domain event emitted on expiry, successful auth, or manual clear
  - Hardened cleanup worker for concurrent cleanup and timer drift edge cases

- **JWT Lifetime Enforcement**: Reject tokens with excessive lifetime (`exp - iat > max_token_lifetime`)
  - Configurable `max_token_lifetime` (default: 3600s, 0 to disable)
  - YAML config via `oidc.max_token_lifetime_seconds` or env var `MCP_JWT_MAX_TOKEN_LIFETIME`
  - New `TokenLifetimeExceededError` with clear diagnostic message including actual vs max lifetime
  - Missing `iat` or `exp` claims produce explicit `InvalidCredentialsError`

- **API Key Rotation**: Zero-downtime key rotation with configurable grace period
  - `IApiKeyStore.rotate_key(key_id, grace_period_seconds=86400, rotated_by="system")` contract
  - Old key remains valid during grace period (default: 24h), then raises `ExpiredCredentialsError`
  - New `KeyRotated` domain event with `key_id`, `new_key_id`, `rotated_at`, `grace_until`, `rotated_by`
  - Implemented in all 4 auth stores: InMemory, SQLite, Postgres, EventSourced
  - SQLite and Postgres stores include schema migrations adding `rotated_at`, `grace_until`, `replaced_by_key_id` columns
  - Guards against rotating revoked keys or double-rotating the same key

### Changed

- `AuthRateLimiter` now accepts optional `event_publisher` callback for domain event integration
- `InMemoryApiKeyStore` now accepts optional `event_publisher` callback
- `_AttemptTracker` tracks `lockout_count` for exponential backoff state
- `OIDCConfig` and `OIDCAuthConfig` include `max_token_lifetime` / `max_token_lifetime_seconds` fields
- `auth_bootstrap.py` passes `max_token_lifetime` to `OIDCConfig` during OIDC setup

## [0.8.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.7.0...v0.8.0) (2026-02-15)

### Added

- **Tool Access Filtering**: Config-driven tool visibility control per MCP server, group, or member
  - `ToolAccessPolicy` value object with fnmatch glob pattern support (`*`, `?`, `[seq]`)
  - `ToolsConfig` dataclass for YAML configuration with `allow_list` and `deny_list`
  - `ToolAccessResolver` domain service with 3-level policy merge (MCP server -> group -> member)
  - Caching with automatic invalidation on policy changes
  - `ToolAccessDeniedError` exception for filtered tools (does not leak policy details)
  - Integration with hot-loading (`LoadProviderCommand.allow_tools/deny_tools`)
  - Integration with config reload (policies cleared and re-registered)
  - New Prometheus metrics: `mcp_hangar_tool_access_denied_total`, `mcp_hangar_tool_access_policy_evaluations_total`
  - Example config:

    ```yaml
    mcp_servers:
      grafana:
        tools:
          deny_list:
            - delete_*
            - create_alert_rule
    ```

- **Container Command Override**: Docker/Podman MCP servers can now override container entrypoint
  - `container.command` — list of strings to override container entrypoint
  - `container.args` — additional arguments passed after command
  - Example config:

    ```yaml
    mcp_servers:
      custom:
        mode: docker
        image: my-mcp-server:latest
        container:
          command: ["python", "-m", "custom_entrypoint"]
          args: ["--verbose"]
    ```

### Changed

- `McpServerState` is now exported from `mcp_hangar.domain.model` module

## [0.7.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.6.7...v0.7.0) (2026-02-08)

### Added

- **Facade `max_concurrency` config**: `HangarConfig.max_concurrency(n)` configures maximum parallel
  tool invocations through `Hangar.invoke()`. Default: 20, range: 1-100.
  - Also exposed in `HangarConfigData.max_concurrency` and `to_dict()` output
  - Constants `FACADE_DEFAULT_CONCURRENCY` (20) and `FACADE_MAX_CONCURRENCY` (100) exported from `facade` module
- **Two-level concurrency model**: New `ConcurrencyManager` with global and per-MCP server semaphores
  - Global semaphore limits total in-flight calls across all MCP servers and batches (default: 50)
  - Per-MCP server semaphores limit concurrent calls to each individual MCP server (default: 10)
  - Consistent lock ordering (global-first, then MCP server) prevents deadlocks
  - All calls submitted to thread pool at once — no more sequential chunking into waves
  - Calls start as soon as any slot is free, enabling true parallel execution
- **Concurrency configuration**: New `execution` section in `config.yaml`
  - `execution.max_concurrency` — global limit across all MCP servers
  - `execution.default_mcp_server_concurrency` — default per-MCP server limit
  - Per-MCP server `max_concurrency` override in MCP server config
- **Concurrency observability**: New Prometheus metrics for concurrency control
  - `mcp_hangar_batch_inflight_calls` — global in-flight call gauge
  - `mcp_hangar_batch_inflight_calls_per_mcp_server` — per-MCP server in-flight gauge
  - `mcp_hangar_batch_concurrency_wait_seconds` — histogram of slot acquisition wait time
  - `mcp_hangar_batch_concurrency_queued` — gauge of calls queued due to contention
- **Concurrency test suite**: 40 new unit tests covering limits, isolation, metrics, parallelism, thread safety, and backward compatibility

### Changed

- **Repository migration**: All URLs updated from `github.com/mapyr` to `github.com/mcp-hangar`
  - GitHub repository, container registry (GHCR), Go module paths, documentation links, Helm chart sources
- **BatchExecutor**: Integrated with `ConcurrencyManager` for cross-batch backpressure
- **Ruff/isort alignment**: Added `[tool.ruff.lint.isort]` config to root `pyproject.toml` so ruff I001 and standalone isort produce identical import ordering

### Fixed

- **Facade hardcoded concurrency limit**: `Hangar.invoke()` was hardcoded to 4 concurrent threads
  (`ThreadPoolExecutor(max_workers=4)`), causing parallel calls to execute in sequential waves of 4.
  Default increased to 20 and made configurable via `HangarConfig.max_concurrency()`. This masked the
  true parallelism benefits of the MCP server architecture (e.g., 20 parallel 100ms calls took ~520ms
  instead of ~110ms).
- **Import ordering**: Fixed isort violations in `scripts/validate_config.py` and `examples/discovery/test_container_discovery.py`
- **E402 violations**: Moved mid-file imports to top of file in `examples/auth-keycloak/test_keycloak_integration.py`
- **B007 violation**: Renamed unused loop variable in `examples/auth-keycloak/test_oidc_local.py`

## [0.6.7](https://github.com/mcp-hangar/mcp-hangar/compare/v0.6.6...v0.6.7) (2026-02-06)

### Fixed

- **ConfigReloadWorker tests**: Fixed timing issues in integration tests
  - `test_watchdog_detects_file_modification`: Increased watchdog initialization time and debounce wait
  - `test_multiple_rapid_changes_debounced_in_watchdog`: Added explicit polling interval configuration
  - `test_polling_detects_file_modification`: Ensured sufficient mtime difference for detection
- **CLI add MCP server test**: Fixed assertion to accept both uvx and npx package names
  - Test now correctly validates `mcp-server-fetch` (uvx) or `@modelcontextprotocol/server-fetch` (npx)

## [0.6.6](https://github.com/mcp-hangar/mcp-hangar/releases/tag/v0.6.6) (2026-02-06)

### Added

- **Cookbook Documentation**: Step-by-step production recipes for MCP Hangar
  - Recipe 01 — HTTP Gateway: Single MCP server behind Hangar as control plane
  - Recipe 02 — Health Checks: Automatic health monitoring with state transitions on failure
  - Recipe 03 — Circuit Breaker: MCP Server groups with circuit breaker for fast-fail protection
  - Recipe 04 — Failover: Automatic failover to backup MCP server with priority-based routing
  - All recipes include complete config, step-by-step Try It sections, and technical explanations
  - Recipes build on each other sequentially (01 → 02 → 03 → 04)
  - Each recipe validated with working configs and real Hangar tests
  - Located in `docs/cookbook/` with index and schema documentation

- **Hot-Reload Configuration**: Live configuration reloading without process restart
  - Automatic file watching via watchdog (inotify/fsevents) with polling fallback
  - SIGHUP signal handler for Unix-style reload
  - New MCP tool `hangar_reload_config` for interactive reload from AI assistant
  - Intelligent diff: only restarts MCP servers with changed configuration
  - Unchanged MCP servers preserve their state and active connections
  - Atomic reload: invalid configuration is rejected, current config preserved
  - New domain events: `ConfigurationReloadRequested`, `ConfigurationReloaded`, `ConfigurationReloadFailed`
  - New command: `ReloadConfigurationCommand` with CQRS handler
  - Background worker `ConfigReloadWorker` for automatic file monitoring
  - Configurable via `config_reload` section in config.yaml

- **Init Dependency Detection**: `mcp-hangar init` now detects available runtimes before offering MCP servers
  - Step 0 checks for `npx`, `uvx`, `docker`, `podman` in PATH
  - MCP servers filtered by available dependencies (npx-based MCP servers hidden when Node.js not installed)
  - Clear error message with install instructions when no runtimes found
  - Unavailable MCP servers shown grayed out with "(requires npx)" hint
  - Bundles automatically filtered to only include installable MCP servers
  - New module: `dependency_detector.py` with `DependencyStatus`, `detect_dependencies()`

- **Init Smoke Test**: `mcp-hangar init` now tests MCP servers after configuration
  - Step 5 starts each MCP server and waits for READY state (max 10s total)
  - Shows green checkmark per MCP server on success: `✓ filesystem ready (1234ms)`
  - Shows detailed error with actionable suggestion on failure
  - Summary shows pass/fail count before "Restart Claude Desktop" prompt
  - Skip with `--skip-test` flag if needed
  - New module: `smoke_test.py` with `run_smoke_test()`, `SmokeTestResult`

- **Init Existing Config Handling**: `mcp-hangar init` now handles existing configuration safely
  - Interactive mode prompts with three options: Merge, Backup & Overwrite, Abort
  - Merge: Adds new MCP servers while preserving existing ones (no overwrites)
  - Backup & Overwrite: Creates timestamped backup, then replaces with new config
  - Abort: Cancels init, preserves existing configuration unchanged
  - Non-interactive mode (`-y`): Always creates backup then overwrites
  - `--reset` flag: Overwrites without backup or prompt
  - Never silently overwrites existing configuration
  - New method: `ConfigFileManager.merge_mcp_servers()` for safe merging

- **Init uvx Support (Dual-Stack)**: `mcp-hangar init` now supports uvx as alternative to npx
  - MCP servers with Python equivalents can now run via uvx when Node.js not available
  - Runtime priority: uvx > npx (dogfooding - MCP Hangar is Python-based)
  - Mapping: `npx @modelcontextprotocol/server-fetch` -> `uvx mcp-server-fetch`
  - All starter MCP servers (filesystem, fetch, memory) have uvx packages
  - Config generates appropriate command based on detected runtimes
  - MCP Server unavailable only if NO suitable runtime available
  - puppeteer remains npx-only (no Python equivalent)
  - New fields in `ProviderDefinition`: `uvx_package`, `get_preferred_runtime()`, `get_command_package()`

- **One-Liner Quick Start**: Zero-interaction installation and setup
  - New install script at `scripts/install.sh` (hosted at mcp-hangar.io/install.sh)
  - Full happy path: `curl -sSL https://mcp-hangar.io/install.sh | bash && mcp-hangar init -y && mcp-hangar serve`
  - Auto-detects uv/pip, installs package, verifies installation
  - `init -y` uses starter bundle with detected runtime (uvx preferred)
  - Works on clean Mac/Linux with Python 3.11+ and uvx or npx
  - Updated README with prominent quick start section

### Configuration

New `config_reload` section in config.yaml:

```yaml
config_reload:
  enabled: true       # default: true
  use_watchdog: true  # default: true, falls back to polling
  interval_s: 5       # polling interval when watchdog unavailable
```

### Documentation

- New cookbook documentation: `docs/cookbook/` with 4 production recipes
- New reference documentation: `docs/reference/hot-reload.md`

## 0.6.5 (2026-02-03)

### Added

- **Metrics Population**: Prometheus metrics now emit data from domain events
  - MCP server state metrics: `mcp_hangar_mcp_server_state`, `mcp_hangar_mcp_server_up`, `mcp_hangar_mcp_server_starts_total`, `mcp_hangar_mcp_server_stops_total`
  - Tool call metrics: `mcp_hangar_tool_calls_total`, `mcp_hangar_tool_call_duration_seconds`, `mcp_hangar_tool_call_errors_total`
  - Health check metrics: `mcp_hangar_health_checks_total`, `mcp_hangar_health_check_duration_seconds`, `mcp_hangar_health_check_consecutive_failures`
  - Rate limiter metrics: `mcp_hangar_rate_limit_hits_total`
  - HTTP client metrics: `mcp_hangar_http_requests_total`, `mcp_hangar_http_request_duration_seconds`, `mcp_hangar_http_errors_total`
  - `MetricsEventHandler` bridges domain events to Prometheus
  - HTTP client instrumented with MCP server label support

### Fixed

- Metrics that were defined but never populated now emit data correctly
- Tool descriptions improved for LLM clarity (previous commit in 0.6.4)

## 0.6.4 (2026-02-03)

### Added

- **Observability Bootstrap Integration**: Tracing and Langfuse initialization during application startup
  - New `observability.py` module in bootstrap package
  - OpenTelemetry tracing initialized during bootstrap
  - Langfuse adapter initialization during bootstrap
  - `ObservabilityAdapter` stored in `ApplicationContext`
  - Proper shutdown sequence for tracing and Langfuse

### Changed

- **Alerts**: Reduced from 28 to 19 alerts (removed 9 using non-existent metrics)
  - Added: `MCPHangarCircuitBreakerTripped`, `MCPHangarProviderUnhealthy`, `MCPHangarHealthCheckSlow`
  - Adjusted thresholds: P95 latency 5s->3s, P99 10s->5s, batch slow 60s->30s
  - Removed alerts referencing `mcp_server_state`, `mcp_server_up`, `discovery_*` (not yet populated)

### Documentation

- Complete rewrite of `docs/guides/OBSERVABILITY.md`
  - Documented "Currently Exported Metrics" vs "Metrics Not Yet Implemented"
  - Updated alert tables to match actual `alerts.yaml`
  - Fixed PromQL examples with correct metric names
  - Added production readiness checklist

### Added (Dashboards)

- New `alerts.json` Grafana dashboard for alert monitoring
- New `MCP server-details.json` Grafana dashboard for per-MCP server deep dive

## [0.6.3](https://github.com/mcp-hangar/mcp-hangar/compare/v0.6.2...v0.6.3) (2026-02-01)

### Added

- **Response Truncation System**: Smart truncation for batch responses exceeding context limits
  - Configurable maximum batch response size (default ~900KB, safely under Claude's 1MB limit)
  - Proportional budget allocation across batch results based on original size
  - Smart JSON truncation preserving structure (dicts keep keys, lists truncate from end)
  - Line boundary awareness for text truncation
  - Full response caching with continuation IDs for later retrieval
  - Memory cache (LRU with TTL) and Redis cache backends
  - New MCP tools:
    - `hangar_fetch_continuation` - Retrieve full/remaining content from truncated response
    - `hangar_delete_continuation` - Manually delete cached continuation
  - New value objects: `TruncationConfig`, `ContinuationId`
  - New domain contract: `IResponseCache` with `MemoryResponseCache` and `RedisResponseCache` implementations
  - Opt-in via configuration (disabled by default)

### Configuration

New `truncation` section in config.yaml:

```yaml
truncation:
  enabled: true                      # Opt-in, default false
  max_batch_size_bytes: 950000       # ~950KB (under 1MB limit)
  min_per_response_bytes: 10000      # 10KB minimum per response
  cache_ttl_s: 300                   # 5 minutes
  cache_driver: memory               # memory | redis
  redis_url: redis://localhost:6379  # Required if redis
  max_cache_entries: 10000
  preserve_json_structure: true
  truncate_on_line_boundary: true
```

## [0.6.2](https://github.com/mcp-hangar/mcp-hangar/compare/v0.6.0...v0.6.2) (2026-01-31)

### Changed

- **Unified tool naming**: All MCP tools now use `hangar_*` prefix for consistency
  - `registry_tools` -> `hangar_tools`
  - `registry_details` -> `hangar_details`
  - `registry_warm` -> `hangar_warm`
  - `registry_health` -> `hangar_health`
  - `registry_metrics` -> `hangar_metrics`
  - `registry_discover` -> `hangar_discover`
  - `registry_discovered` -> `hangar_discovered`
  - `registry_quarantine` -> `hangar_quarantine`
  - `registry_approve` -> `hangar_approve`
  - `registry_sources` -> `hangar_sources`
  - `registry_group_list` -> `hangar_group_list`
  - `registry_group_rebalance` -> `hangar_group_rebalance`

- Updated error hints and recovery messages to use new tool names
- Updated docs/guides/DISCOVERY.md with new tool names

### Refactoring

- **Bootstrap modularization**: Split `server/bootstrap.py` (890 LOC) into focused modules
  - `server/bootstrap/__init__.py` - Main bootstrap orchestration
  - `server/bootstrap/cqrs.py` - Command/query handler registration
  - `server/bootstrap/discovery.py` - Discovery source configuration
  - `server/bootstrap/event_handlers.py` - Event handler setup
  - `server/bootstrap/event_store.py` - Event store initialization
  - `server/bootstrap/hot_loading.py` - Hot-loading configuration
  - `server/bootstrap/knowledge_base.py` - Knowledge base setup
  - `server/bootstrap/tools.py` - MCP tool registration
  - `server/bootstrap/workers.py` - Background worker creation

- **Batch tool modularization**: Split `server/tools/batch.py` (952 LOC) into focused modules
  - `server/tools/batch/__init__.py` - Public API (`hangar_call`)
  - `server/tools/batch/executor.py` - Batch execution engine
  - `server/tools/batch/models.py` - Data classes and constants
  - `server/tools/batch/validator.py` - Validation logic

- **MCP Server launcher modularization**: Split `domain/services/mcp_server_launcher.py` into package
  - `domain/services/mcp_server_launcher/__init__.py` - Public API
  - `domain/services/mcp_server_launcher/base.py` - Base launcher interface
  - `domain/services/mcp_server_launcher/subprocess.py` - Subprocess launcher
  - `domain/services/mcp_server_launcher/docker.py` - Docker launcher
  - `domain/services/mcp_server_launcher/container.py` - Container utilities
  - `domain/services/mcp_server_launcher/http.py` - HTTP/SSE launcher
  - `domain/services/mcp_server_launcher/factory.py` - Launcher factory

### Migration

If you have scripts or integrations using the old `registry_*` tool names, update them to use `hangar_*`:

```python
# Before
registry_tools(mcp_server="math")
registry_health()

# After
hangar_tools(mcp_server="math")
hangar_health()
```

## [0.6.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.5.0...v0.6.0) (2026-01-31)

### Added

- **Interactive CLI**: New typer-based CLI for streamlined MCP server management
  - `hangar init` - Initialize new project with guided setup
  - `hangar add <MCP server>` - Add MCP servers interactively with auto-configuration
  - `hangar remove <MCP server>` - Remove MCP servers from configuration
  - `hangar status` - Show current MCP servers and their states
  - `hangar serve` - Start the MCP server (default command)
  - `hangar completion` - Generate shell completion scripts
  - Rich console output with colors and progress indicators
  - JSON output mode for scripting (`--json`)
  - Backward compatible with existing argparse CLI

- **MCP Server Bundles**: Pre-configured MCP server definitions for quick setup
  - Built-in definitions for popular MCP servers (filesystem, memory, sqlite, fetch, github, slack, etc.)
  - `InstallType` enum: NPX, UVX, DOCKER, BINARY
  - `ConfigType` enum: NONE, PATH, SECRET, STRING, URL
  - Bundle resolver for discovering and validating MCP servers

- **Multi-runtime Installers**: Pluggable installer infrastructure
  - `NpmInstaller` - Install MCP servers via npx
  - `PyPIInstaller` - Install MCP servers via uvx
  - `OCIInstaller` - Pull and run Docker/OCI images
  - `BinaryInstaller` - Download and execute pre-built binaries
  - Automatic runtime detection and validation

- **Package Resolver**: Unified package resolution across ecosystems
  - Resolve MCP server packages from npm, PyPI, or container registries
  - Version validation and compatibility checks

- **Secrets Resolver**: Secure configuration management
  - Environment variable interpolation (`${VAR_NAME}`)
  - Support for secret references in MCP server configs
  - Integration with system keychain (future)

- **Output Redactor**: Automatic sensitive data redaction
  - Redact API keys, tokens, and passwords from logs
  - Configurable redaction patterns
  - Safe for production logging

- **Runtime Store**: Persistent storage for installed MCP server runtimes
  - Track installed MCP servers and their versions
  - Cache validation and cleanup

### Changed

- Refactored CLI into modular command structure under `server/cli/`
- Legacy CLI preserved in `cli_legacy.py` for backward compatibility
- MCP Server launcher now supports multiple install types

### Documentation

- Updated quickstart guide with new CLI commands

## [0.5.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.4.0...v0.5.0) (2026-01-29)

### Added

- **Batch Invocations**: New `hangar_batch()` tool for parallel tool execution
  - Execute multiple tool invocations in a single API call
  - Configurable concurrency (1-20 parallel workers)
  - Single-flight pattern for cold starts (one MCP server starts once, not N times)
  - Partial success handling (continue on error by default)
  - Fail-fast mode (abort on first error)
  - Per-call and global timeout support
  - Circuit breaker integration (CB OPEN = instant error)
  - Response truncation for oversized payloads (10MB per call, 50MB total)
  - Eager validation before execution
  - Full observability (batch_id, call_id, Prometheus metrics)

- **SingleFlight Pattern**: New `SingleFlight` class in `infrastructure/single_flight.py`
  - Ensures a function executes only once for a given key
  - Thread-safe implementation with result caching option
  - Used for cold start deduplication in batch operations

- **Domain Events**: New batch-related domain events
  - `BatchInvocationRequested` - When batch starts
  - `BatchInvocationCompleted` - When batch finishes
  - `BatchCallCompleted` - Per-call completion

- **Prometheus Metrics**: New batch metrics
  - `mcp_hangar_batch_calls_total{result}` - Total batch invocations
  - `mcp_hangar_batch_size_histogram` - Calls per batch distribution
  - `mcp_hangar_batch_duration_seconds` - Batch execution time
  - `mcp_hangar_batch_concurrency_gauge` - Current parallel executions
  - `mcp_hangar_batch_truncations_total{reason}` - Response truncations
  - `mcp_hangar_batch_circuit_breaker_rejections_total{MCP server}` - CB rejections
  - `mcp_hangar_batch_cancellations_total{reason}` - Batch cancellations

### Documentation

- New guide: `docs/guides/BATCH_INVOCATIONS.md`

## [0.4.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.3.1...v0.4.0) (2026-01-29)

### Changed

**BREAKING: Full rebrand from "registry" to "hangar" terminology.**

MCP Hangar is a **control plane**, not a registry. The [MCP Registry](https://registry.modelcontextprotocol.io) is the official catalog for discovering MCP servers. MCP Hangar manages runtime lifecycle. This rename eliminates confusion between the two projects.

#### MCP Tool Renames

All MCP tools renamed from `registry_*` to `hangar_*`:

| Old | New |
|-----|-----|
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

#### Python API Renames

Protocol classes and dataclass renamed in `fastmcp_server.py`:

| Old | New |
|-----|-----|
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

Builder method renamed: `with_registry()` -> `with_hangar()`
Property renamed: `factory.registry` -> `factory.hangar`

#### Prometheus Metric Renames

All metrics renamed from `mcp_registry_*` to `mcp_hangar_*`:

| Old | New |
|-----|-----|
| `mcp_registry_tool_calls_total` | `mcp_hangar_tool_calls_total` |
| `mcp_registry_tool_call_duration_seconds` | `mcp_hangar_tool_call_duration_seconds` |
| `mcp_registry_provider_state` | `mcp_hangar_mcp_server_state` |
| `mcp_registry_cold_starts_total` | `mcp_hangar_cold_starts_total` |
| `mcp_registry_health_checks` | `mcp_hangar_health_checks` |
| `mcp_registry_circuit_breaker_state` | `mcp_hangar_circuit_breaker_state` |

**Action required:** Update Grafana dashboards and Prometheus alert rules.

### Removed

- **Backward compatibility layer removed** - no more deprecated aliases:
  - `RegistryFunctions` (use `HangarFunctions`)
  - `registry_list` (use `hangar_list`)
  - `with_registry()` (use `with_hangar()`)
  - `setup_fastmcp_server()` (use `MCPServerFactory`)
  - `create_fastmcp_server()` (use `MCPServerFactory.create_server()`)
  - `run_fastmcp_server()` (use `MCPServerFactory.create_asgi_app()`)

### Fixed

- Removed emoji from status indicators (per coding guidelines)

### Documentation

- Updated all documentation to use "control plane" terminology
- Updated Grafana dashboards with new metric names
- Updated copilot-instructions.md with new metric names

## [0.3.1](https://github.com/mcp-hangar/mcp-hangar/compare/v0.3.0...v0.3.1) (2026-01-24)

### Added

- **Core**: Enhanced `McpServerStartError` with diagnostic information
  - `stderr`: Captured process stderr output
  - `exit_code`: Process exit code for failed starts
  - `suggestion`: Actionable suggestions based on error patterns
  - `get_user_message()`: Human-readable error message method
- **Core**: Automatic error pattern detection with suggestions for common issues:
  - Python errors (ModuleNotFoundError, ImportError, SyntaxError)
  - Permission and file errors
  - Network/connection errors
  - Docker/Podman container issues
  - Memory/resource errors
  - Common exit codes (1, 2, 126, 127, 137, 139)

### Documentation

- Updated troubleshooting guide with MCP server startup error diagnostics
- Added programmatic error handling examples

## [0.3.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.2.3...v0.3.0) (2026-01-21)

### Added

- **Facade API**: New high-level `Hangar` class for simplified MCP server management
  - Async-first API with `await hangar.invoke()`, `await hangar.health()`
  - Sync wrapper `SyncHangar` for simple scripting use cases
  - Context manager support: `async with Hangar.from_config(...) as hangar:`
- **HangarConfig Builder**: Programmatic configuration with fluent API
  - `.add_mcp_server()` for subprocess, docker, and remote MCP servers
  - `.enable_discovery()` for Docker/Kubernetes/filesystem auto-discovery
  - Type-safe validation at build time
- **Quick Install Script**: `curl -sSL https://mcp-hangar.io/install.sh | bash`

### Changed

- **Breaking**: `bootstrap()` now accepts optional `config_dict` parameter for programmatic config
- **Dependencies**: Updated minimum Python version requirement clarified as 3.11+

### Improved

- **Infrastructure**: Thread-safe lock hierarchy with `HierarchicalLockManager`
  - Deadlock prevention via strict acquisition ordering
  - Lock timeout support with configurable defaults
  - Context manager API for safe lock management
- **Test Coverage**: +77 new unit tests
  - Facade tests (49 tests)
  - Knowledge base memory backend tests (28 tests)
  - Auth middleware tests (30 tests)
- **Documentation**: All links updated to `mcp-hangar.io`

## [0.2.3](https://github.com/mcp-hangar/mcp-hangar/releases/tag/v0.2.3) (2026-01-20)

### Fixed

- **Core**: Improved error diagnostics for MCP server startup failures - stderr from container/subprocess is now included in error messages instead of generic "unknown error"
- **Core**: `StdioClient` now captures and propagates stderr to error messages when process dies
- **Core**: `MCP Server._handle_start_failure()` now receives actual exception instead of None

## 0.2.2 (2026-01-19)

### Fixed

- **CI**: Re-enable mypy type checking in CI with gradual adoption configuration
- **Core**: Configure mypy with relaxed settings for gradual type safety improvement
- **Core**: Disable specific mypy error codes during transition period (union-attr, arg-type, override, etc.)

### Technical Debt Notes

The following items are documented technical debt introduced to enable CI:

- **Mypy not in strict mode**: Currently using relaxed settings with many error codes disabled. Plan to gradually enable stricter checking. See `pyproject.toml` for full list of disabled error codes.
- **Docker push disabled**: Requires organization package write permissions in GitHub settings.

## [0.2.1](https://github.com/mcp-hangar/mcp-hangar/compare/v0.2.0...v0.2.1) (2026-01-18)

### Fixed

- **Core**: Add missing `ToolSchema` export in `models.py` for backward compatibility
- **Core**: Fix Python lint errors (E501 line too long, F401 unused imports)
- **Core**: Configure ruff ignore rules for stylistic warnings
- **Core**: Fix `# type:` comment interpreted as type annotation by mypy
- **CI**: Update Go version to 1.23 consistently across Dockerfile and workflows
- **CI**: Fix golangci-lint errcheck warnings in operator tests
- **CI**: Use dynamic repository names instead of hardcoded organization
- **CI**: Temporarily disable mypy (requires strict mode refactoring)
- **CI**: Temporarily disable docker push jobs (requires org package permissions)

## [0.2.0](https://github.com/mcp-hangar/mcp-hangar/compare/v0.1.4...v0.2.0) (2026-01-18)

### Added

#### Authentication & Authorization (TASK-001)

- **API Key Authentication**: Secure API key-based authentication
  - API key generation with `mcp_` prefix for easy identification
  - Key hashing with SHA-256 for secure storage
  - Key expiration and revocation support
  - In-memory and PostgreSQL key stores

- **JWT/OIDC Authentication**: Enterprise SSO integration
  - JWKS-based token validation
  - OIDC discovery support
  - Configurable claim mappings (subject, groups, tenant)
  - Tested with Keycloak integration

- **Role-Based Access Control (RBAC)**: Granular permissions
  - Built-in roles: admin, mcp_server_admin, developer, viewer, auditor
  - Permission-based authorization (MCP server:*, tool:invoke, etc.)
  - Group-based role assignment
  - Tenant/scope isolation support

- **Event-Sourced Auth Storage**: Full audit trail
  - API key lifecycle events (created, used, revoked)
  - Role assignment events
  - PostgreSQL persistence with CQRS pattern

- **CLI Commands**: Key management
  - `mcp-hangar auth create-key` - Create API keys
  - `mcp-hangar auth list-keys` - List keys for principal
  - `mcp-hangar auth revoke-key` - Revoke API key
  - `mcp-hangar auth assign-role` - Assign roles

#### Kubernetes Operator (TASK-002)

- **MCPServer CRD**: Declarative MCP server management
  - Container and remote MCP server modes
  - Configurable health checks and circuit breaker
  - Resource limits and security contexts
  - Environment variables from Secrets/ConfigMaps
  - Volume mounts (Secret, ConfigMap, PVC)

- **MCPServerGroup CRD**: High availability
  - Label selector-based MCP server grouping
  - Load balancing strategies (RoundRobin, LeastConnections, Random, Failover)
  - Configurable failover with retries
  - Health policy enforcement

- **MCPDiscoverySource CRD**: Auto-discovery
  - Namespace-based discovery
  - ConfigMap-based discovery
  - Additive and Authoritative modes
  - MCP Server templates for defaults

- **Operator Features**:
  - State machine reconciliation (Cold → Initializing → Ready → Degraded → Dead)
  - Prometheus metrics for monitoring
  - Leader election for HA
  - Helm chart for deployment

### Changed

- **Domain**: Changed API group from `mcp.hangar.io` to `mcp-hangar.io` for consistency
- **Config**: Volume paths changed from absolute to relative in examples
- **Documentation**: Added comprehensive Kubernetes and Authentication guides

### Security

- All auth features are opt-in (disabled by default)
- Secure defaults for pod security contexts
- No hardcoded credentials in production code
- Testcontainers-based security testing

### Documentation

- New guide: `docs/guides/KUBERNETES.md` - Complete K8s integration guide
- New guide: `docs/guides/AUTHENTICATION.md` - Auth configuration guide
- Security audit: `docs/security/AUTH_SECURITY_AUDIT.md`
- Updated mkdocs navigation

## [0.1.4](https://github.com/mcp-hangar/mcp-hangar/compare/v0.1.3...v0.1.4) (2026-01-16)

### Added

- **Event Store Implementation**: Full Event Sourcing support with persistence
  - `IEventStore` interface with SQLite and In-Memory implementations
  - Optimistic concurrency control for concurrent event appends
  - Event serialization/deserialization with JSON support
  - Integration with EventBus for automatic event persistence
  - `publish_to_stream()` and `publish_aggregate_events()` methods
  - Configurable via `event_store` section in config.yaml
  - Complete test coverage (33 new tests)

## [0.1.3](https://github.com/mcp-hangar/mcp-hangar/compare/v0.1.2...v0.1.3) (2026-01-14)

### Skipped

## [0.1.2](https://github.com/mcp-hangar/mcp-hangar/compare/v0.1.1...v0.1.2) (2026-01-13)

### Added

- **Langfuse Integration**: Optional LLM observability with Langfuse
  - Full trace lifecycle management (start, end, error handling)
  - Span nesting for tool invocations and MCP server operations
  - Automatic score recording for health checks and success rates
  - Graceful degradation when Langfuse is unavailable
  - Configuration via environment variables or config file

- **Testcontainers Support**: Production-grade integration testing
  - PostgreSQL, Redis, Prometheus, Langfuse container fixtures
  - Custom MCP server container fixtures
  - Conditional loading - tests work without testcontainers installed

### Changed

- **Monitoring Stack Simplified**: Cleaner configuration structure
  - Combined critical/warning alerts into single `alerts.yaml`
  - Added Grafana datasource provisioning
  - Removed obsolete `version` attribute from docker-compose

### Fixed

- Fixed testcontainers import error in CI when library not installed
- Fixed Prometheus metrics `info` type (changed to `gauge` for compatibility)
- Fixed import sorting across all modules (ruff isort)
- Fixed documentation links to point to GitHub Pages
- Removed unused imports and variables

## [0.1.1](https://github.com/mcp-hangar/mcp-hangar/releases/tag/v0.1.1) (2026-01-12)

### Added

- **Observability Module**: Comprehensive monitoring and tracing support ([#10](https://github.com/mcp-hangar/mcp-hangar/pull/10))
  - OpenTelemetry distributed tracing with OTLP/Jaeger export
  - Extended Prometheus metrics (circuit breaker, retry, queue depth, SLIs)
  - Kubernetes-compatible health endpoints (`/health/live`, `/health/ready`, `/health/startup`)
  - Pre-built Grafana dashboard for overview metrics
  - Prometheus alert rules (critical and warning)
  - Alertmanager configuration template
  - Documentation at `docs/guides/OBSERVABILITY.md`

- **MCP Server Groups**: Load balancing and high availability for multiple MCP servers
  - Group multiple MCP servers of the same type into a single logical unit
  - Five load balancing strategies: `round_robin`, `weighted_round_robin`, `least_connections`, `random`, `priority`
  - Automatic member health tracking with configurable thresholds
  - Group-level circuit breaker for cascading failure protection
  - Automatic retry on failure with different member selection
  - New tools: `registry_group_list`, `registry_group_rebalance`
  - Transparent API - existing tools work seamlessly with groups
  - Domain events for group lifecycle: `GroupCreated`, `GroupMemberAdded`, `GroupStateChanged`, etc.
  - Comprehensive documentation in `docs/PROVIDER_GROUPS.md`

## 0.1.0 (2025-12-16)

### Added

- Initial open source release
- Hot-loading MCP server management with automatic lifecycle control
- Multiple transport modes: Stdio (default) and HTTP with Streamable HTTP support
- Container support for Docker and Podman with auto-detection
- Pre-built image support for running any Docker/Podman image directly
- Thread-safe operations with proper locking mechanisms
- Health monitoring with active health checks and circuit breaker pattern
- Automatic garbage collection for idle MCP server shutdown
- MCP server state machine: `COLD → INITIALIZING → READY → DEGRADED → DEAD`
- Registry MCP tools: `registry_list`, `registry_start`, `registry_stop`, `registry_invoke`, `registry_tools`, `registry_details`, `registry_health`
- Comprehensive security features:
  - Input validation at API boundaries
  - Command injection prevention
  - Rate limiting with token bucket algorithm
  - Secrets management with automatic masking
  - Security audit logging
- Domain-Driven Design architecture with CQRS pattern
- Event sourcing support for MCP server state management
- Subprocess mode for local MCP server processes
- Container mode with security hardening (dropped capabilities, read-only filesystem, no-new-privileges)
- Volume mount support with blocked sensitive paths
- Resource limits (memory, CPU) for container MCP servers
- Network isolation options (none, bridge, host)
- Example math MCP server for testing
- Comprehensive test suite (unit, integration, feature, performance tests)
- GitHub Actions CI/CD for linting and testing (Python 3.11-3.14) ([#15](https://github.com/mcp-hangar/mcp-hangar/pull/15))
- Pre-commit hooks for code quality (black, isort, ruff)
- Docker and docker-compose support for containerized deployment
- Extensive documentation:
  - API reference
  - Architecture overview
  - Security guide
  - Contributing guide
  - Docker support guide

### Security

- Input validation for all MCP server IDs, tool names, and arguments
- Command sanitization to prevent shell injection attacks
- Environment variable filtering to remove sensitive data
- Rate limiting to prevent denial of service
- Audit logging for security-relevant events
