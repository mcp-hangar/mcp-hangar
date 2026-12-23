### A failed start no longer returns what the server printed

This concerns you if you run servers as a process or a container (`mode: subprocess`, `docker` or `container`), and callers other than you can call their tools or start them. For the answers a server gives to `initialize` and `tools/list` it also concerns remote servers.

In every release from 1.0.0 to 2.43.0, a caller whose call or start failed could be sent text from the server: the first line of its stderr in the error message, up to 2000 characters of it in `details.stderr`, and the message of an error the server answered with. A failed image build (`build.dockerfile`) returned the first 500 characters of the build output. A program that rejects its command line often prints the argument it rejects, so a credential passed in `args` could be part of it. The same message was stored in `ToolInvocationFailed` and similar events, in the event store and on `/api/ws/events`. Now:

- The caller and the events get a fixed text, the exit code and a suggestion, for example `MCP initialization failed: the server closed its output before it answered (exit code 2)`.
- `details.stderr` is no longer returned. `details.exit_code` and `details.suggestion` are.
- What the server printed is in its log: `GET /api/mcp_servers/{id}/logs`, redacted as before. `mcp-hangar init` still shows the last line to the operator who runs it.

**Rotate credentials that others may have read.** If a server that takes a credential in `args` or `env` has failed to start, or has died during a call, look at its error messages and at the events you store. Treat a credential you find there as seen by the callers of that server and by everyone who reads the events, and replace it. Events already stored are not rewritten.

A client that parses the stderr out of the error has to read the server's log instead. That needs a key that may read the server.
