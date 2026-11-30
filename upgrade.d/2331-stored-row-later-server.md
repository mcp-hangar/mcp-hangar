### a tool-access policy stored before this release only narrows the file's policy

A policy set over `POST /api/auth/policies/provider/{id}` is now stamped with the server it was set for, and applies only to that server. Rows stored by an earlier release carry no stamp. On a server whose configuration file declares a `tools` policy, such a row is now merged into the file's policy as a narrowing: the allow lists are intersected and the deny and approval lists combined. Before, it replaced the file's lists.

If you used the REST endpoint to widen a policy the file declares for a server (to allow a tool the file denies, or to lift an approval gate), set that policy again over REST after the upgrade. The new row is stamped with the server and goes over the file's policy as before. The startup log names each affected id with `tap_stored_policy_unstamped_narrowed`.

A row also stops applying when the server it was set for changes its upstream: a remote endpoint's origin or peer key, a container's image, or a subprocess's command line. The file's policy applies, and the log names the id with `tap_stored_policy_skipped_for_another_server`. Set the policy again for the server as it is now.
