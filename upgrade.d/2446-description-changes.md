### A pinned task's result follows its scope, and a pin of another upstream withholds the tool

- **The result of a pinned task follows `digest_enforcement` at the time it is read.** It was refused after any change to the tool. Now `warn` and `audit` hand it out and record the mismatch, as they do for a call. To keep refusing it, set `block`.
- **Under `block`, a tool whose pin names another upstream is left out of the listings and shown as withheld on REST.** Calls of it were already refused. Pin the tool again if the move was meant.
- **An older release does not know `description_changes`.** It ignores the key and refuses a plain description change, or does not start in strict configuration mode. Remove the key before you roll back.
