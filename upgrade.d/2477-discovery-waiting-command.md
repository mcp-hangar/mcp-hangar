### The discovery listings hide `env` values, and show the command to approvers only

This concerns you if discovery is enabled and servers wait for approval (`auto_register: false`) or land in quarantine, and their definitions carry credentials in `command` or `env`.

In every release from 1.0.0 to 2.43.0, `GET /api/discovery/pending` and `GET /api/discovery/quarantined` returned the whole definition of a waiting server, its `command` with all arguments and its `env` values included. Since 2.2.0 both routes need `discovery:read`, which the built-in roles `viewer`, `auditor`, `developer`, `provider-admin` and `admin` hold. Now:

- `env` lists the variable names, and every value reads `[REDACTED]`, for every caller.
- `command` is complete only for a caller with `discovery:approve`: `provider-admin`, `admin`, and custom roles that hold it. For anyone else `command` holds the program alone and `argument_count` says how many arguments follow.

**Rotate credentials that others may have read.** If a waiting or quarantined server had a credential in its `command` or `env`, treat it as seen by everyone who held `discovery:read` while it waited, and replace it.

A script that reads the full command from these routes needs a key with `discovery:approve`. One that reads an `env` value has to take it from the source of the definition. Approving with `definition_digest` works as before.
