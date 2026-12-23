### The configuration routes show a command as program and argument count

This concerns you if you read `GET /api/config`, `GET /api/config/diff` or `POST /api/config/export`, or give someone else a key with `config:read`. Of the built-in roles only `admin` holds it; a custom role can hold it too.

In releases up to and including 2.43.0 these routes returned the whole `command` of every server, arguments included, while the `env` values beside it were redacted. Now `command` holds the program alone and `argument_count` says how many arguments follow.

**An export no longer restores a command.** If you use `POST /api/config/export` to rebuild `config.yaml`, take the commands from your own configuration file, or use `POST /api/config/backup`: the file it writes beside the configuration still holds the whole command. `GET /api/config/diff` still reports `has_diff: true` when only the text of an argument changed, with an empty `diff`, because the changed text is not shown.

Since 2.28.0 a configuration whose `args` was not a list of strings was also refused with a message that repeated the value of `args`, in the answer to the reload, in the log, and in the `ConfigurationReloadFailed` event on `/api/ws/events`. It now names the type only.

**Rotate credentials that others may have read.** If a server takes a credential in `command` or `args`, treat it as seen by everyone who held `config:read`, and replace it. If a reload was refused for its `args`, do the same for whoever could read the log or the events at the time.
