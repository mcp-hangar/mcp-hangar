### A pinned task's result follows its scope, and a pin of another upstream withholds the tool

- **Under `warn` and `audit`, the result of a pinned task is handed out after its tool changed, and the mismatch is recorded.** It was refused in every mode. The mode is the one set when the result is read. To keep refusing it, set `block`.
- **Under `block`, a tool whose pin names another upstream is left out of the listings and shown as withheld on REST.** A call was already refused; on a front door it now gets `-32601`, as for a name that does not exist. The result of its task is refused too. Pin the tool again if the move was meant.
- **A pinned task is held to every pin of its call, those of a group included.** It was held to one. A task created through a group with a pin was always refused its result; it is now handed out while the tool matches.
- **An older release does not know `description_changes`.** It ignores the key and refuses a plain description change, or does not start in strict configuration mode. Remove the key before you roll back.
