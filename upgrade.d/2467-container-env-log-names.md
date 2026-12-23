### logs from earlier releases may hold the `env` values of container servers

This concerns you if you run servers in `docker` or `container` mode that declare `env`. Servers in `subprocess` and `remote` mode are not affected.

Every release from 0.1.1 up to and including 2.42.0 wrote the container's whole `run` command to the log each time such a server started, at `INFO`, the default level. The line starts with `Container full command:` and held every variable as `-e NAME=value`, with `${VARIABLE}` references already resolved. Recent releases mask a value the log redaction recognises by format, such as a token with a known prefix or a password in a URL. An ordinary password or key was written in plain text. From this release the line holds `-e NAME` only. The container still gets its variables as before.

The upgrade does not change logs already written. Search them, and any system they are shipped to, for `Container full command:`. If anyone other than the operator could read them, replace the passwords, keys and tokens those servers had in `env`, and remove or restrict the old lines. Nothing in the configuration has to change.
