### a stdio server sees the end of its input before SIGTERM

Hangar stops a stdio server by closing its stdin, as the MCP specification describes. A server that has not exited 0.5 seconds later gets SIGTERM, and SIGKILL 5 seconds after that. Before, SIGTERM came first.

- **A server that cleans up in a SIGTERM handler** may now exit at the end of its input, and the handler then does not run. Do the same cleanup when stdin ends. Keep the handler: a gateway that stops many servers spends at most 2 seconds on these waits in all, and the servers it stops after that get both at once.
- **A server that ignores the end of its input** still gets SIGTERM. Stopping it takes 0.5 seconds longer.
- **A gateway may take up to 2 seconds longer to stop.** Check that `terminationGracePeriodSeconds`, or the stop timeout of your service manager, leaves room for that.

No configuration changes.
