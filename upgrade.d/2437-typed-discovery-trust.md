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
