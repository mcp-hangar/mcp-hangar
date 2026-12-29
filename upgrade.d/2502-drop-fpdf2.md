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
