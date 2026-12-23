### A server's log redacts the arguments and `env` values the server was given

This concerns you if a server takes a credential in `args`, `command` or `env`, and callers other than you can read its log. `GET /api/mcp_servers/{id}/logs` needs a permission to read the server, which the built-in roles `viewer`, `developer`, `kubernetes-operator`, `provider-admin` and `admin` hold.

In releases up to and including 2.43.0 the log redacted only what looks like a credential. A plain value that the server printed, for example in `unknown option --token=<value>`, was served as it was. Now each argument value and each `env` value of four characters or more reads `[REDACTED:<name>]`, for example `unknown option --token=[REDACTED:token]`. The name of the option or variable stays.

This holds for every value, not only for secrets: a path or a mode passed as an argument is replaced in the log as well. A value under eight characters is replaced only where it stands as a word of its own. Variables the server inherits from the gateway's own environment are redacted by shape only, as before.

**Rotate credentials that others may have read.** If a server prints its arguments or its environment, treat the credentials among them as seen by everyone who could read that server's log, and replace them. The log is kept in memory, so a restart of the gateway clears it.
