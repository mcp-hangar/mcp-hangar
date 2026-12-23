### logs from earlier releases may hold the arguments of servers, and DEBUG still shows them

This concerns you if you run servers in `subprocess`, `docker` or `container` mode with a password, key or token in `args` or `command`. Servers in `remote` mode are not affected.

Every release from 0.1.1 up to and including 2.42.0 wrote arguments to the log each time such a server started, at `INFO`, the default level, with `${VARIABLE}` references already resolved. For a container the line starts with `Container full command:` and held all of them. For a subprocess it starts with `Launching subprocess:` and held the first five elements of the command, each cut to 50 characters. From this release the `INFO` lines give the server, its mode, the image or program and `argument_count`.

At `DEBUG` the full command is still logged, in the lines `Container full command:` and `Subprocess full command:`. Values from `env` are not in them at any level, so pass a password, key or token through `env` where the server allows it, and use `DEBUG` only where the arguments may be read.

The upgrade does not change logs already written. Search them, and any system they are shipped to, for the two older lines. If anyone other than the operator could read them, replace the passwords, keys and tokens those servers had in their arguments, and remove or restrict the old lines. A log query or alert that reads the command from an `INFO` line has to change. Nothing in the configuration has to.
