### Repeated non-interactive setup keeps your configuration

`mcp-hangar init -y` now merges new servers into an existing configuration.
If it already has servers, the starter bundle is only added when explicitly
requested with `--bundle starter`.

If your script relies on replacing the configuration, use
`mcp-hangar init -y --reset`. Back up the Hangar config yourself first.
`--reset` replaces it without making a backup.

If the gateway would refuse the existing configuration, `init -y` stops with exit code 1
before it changes anything and names each refused key. Correct them, or use `--reset`.
