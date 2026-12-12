### a group's REST tool-access policy only narrows the policy the file declares for the group

A policy set over `POST /api/auth/policies/group/{id}` on a group whose configuration file declares a `tools` policy is now merged into the file's policy as a narrowing: the allow lists are intersected and the deny and approval lists combined. Before, it replaced the file's lists. This holds for rows stored by an earlier release and for new ones, on the replica that takes the write and after a restart or a reload. The log names each group whose row would have lifted or widened the file's policy with `tap_stored_group_policy_narrowed`, and the patterns the file kept.

If you used the REST endpoint to widen a group's policy the file declares (to allow a tool the file denies, or to lift an approval gate), make that change in the configuration file instead. A group made over REST, or one whose file entry declares no `tools` policy, keeps its REST policy as before.

A policy set over `POST /api/auth/policies/member/{group_id}:{member_id}` is now stamped with the member's server and applies only to that server, as a server's policy already is. A member row stored by an earlier release only narrows the member policy the file declares; to widen it, set the policy again over REST after the upgrade.
