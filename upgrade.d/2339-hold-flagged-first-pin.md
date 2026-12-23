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
