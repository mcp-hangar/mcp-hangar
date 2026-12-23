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

Nothing changes until you write one. A single-digest pin keeps its value and its behaviour, and nothing converts it for you. Before you write the first mapping:

- **A rollback withholds the tool.** An older release reads a mapping as an unreadable pin. Under `block`, the default, it refuses every call of that tool and leaves it out of the listings. Under `warn` and `audit` it serves the tool and reports a mismatch. Put the single digests back before you roll back.
- **A fleet of mixed versions does the same on its older replicas.** Upgrade every replica first, then write the mapping. An older replica that starts beside newer ones on a shared event store also records the pin in the pin ledger as 64 zeros, and the next newer replica to start records it again.
- **`mcp-hangar pin` does not know the new form yet.** `pin --check` reports a tool pinned with a mapping as drifted, and `pin --write` replaces the mapping with a single digest. Do not run `--write` on a server that has one.

`digest` next to `pinned_digest` on `hangar_tools`, `hangar_details` and REST is in the form of that pin. For a tool pinned with a mapping it is therefore not the digest `mcp-hangar pin` prints.

One change needs no pin. A tool whose `annotations` hold a value RFC 8785 cannot represent, such as an integer above 2^53 that a double does not hold exactly, is now withheld from every listing and its calls are refused, in every mode and whether or not it is pinned. The log line `tool_definition_withheld` names it.
