### A `tool_projection` withdrawal list that is not a list of names is refused

`withdrawn`, `withdrawn_prompts` and `withdrawn_resources`, in the `tool_projection` block of a server or a group and under its `tenant_overrides.<tenant>`, must be lists of names. A string, a mapping, or a list element that is not a string or is an empty string used to be skipped without a word. It now refuses the configuration at boot, on reload and in `mcp-hangar config check`, with or without `HANGAR_CONFIG_STRICT=1`.

Before upgrading, look at these keys in your configuration. Write a single name as a list, and quote a name that YAML reads as a number or a boolean:

```yaml
tool_projection:
  withdrawn: [legacy_add]      # not: withdrawn: legacy_add
  withdrawn_prompts: ["2024"]  # not: [2024]
```

After upgrading, `mcp-hangar config check` names the first such key by its path. An empty key (`withdrawn:` with nothing under it) and an empty list still withdraw nothing. A name that was skipped before is withdrawn once the list is corrected.
