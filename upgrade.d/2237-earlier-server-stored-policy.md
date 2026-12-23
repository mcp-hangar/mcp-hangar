### A server created over REST starts without an earlier server's stored tool-access policy

On shared storage, a server created with `POST /api/mcp_servers` under an id an earlier server had used was governed by the tool-access policy stored for that earlier server, after a restart or a reload. It now starts without it. If you delete a server and create it again under the same id, set its policy again with `POST /api/auth/policies/provider/<id>`; on a local SQLite store without a lease keeper this was already so since 2.40.0. A replica whose configuration file declares the id is not affected, and neither is a server that discovery registers again.

`GET /api/auth/policies/provider/<id>` reads the stored row, so it can still show the earlier server's policy while the new server runs without it. Setting or clearing the policy settles both.

A row that names no server still applies to a server created under the id, and only narrows it: one stored before the server existed, or by a release before 2.41. Remove a leftover one with `DELETE /api/auth/policies/provider/<id>`.

The start adds a nullable `superseded_at` column to `tool_access_policies`, on SQLite and PostgreSQL. A replica on an older release can run next to this one: a policy it stores applies on every replica, but until it is upgraded it still applies the earlier server's row itself, and a server created through it is not kept clear of that row.
