"""Ending the container a stopped `docker run` or `podman run` left behind (#2526).

Hangar stops the client, not the container. A client killed with SIGKILL cannot
pass that on, and one stopped early can exit between creating its container and
starting it. Either way the container stays, with nobody to end it.
"""

import os
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence

from mcp_hangar.logging_config import get_logger

logger = get_logger(__name__)

#: On each container Hangar has a client run, with a random value for each launch.
LAUNCH_LABEL = "mcp-hangar.launch-id"
#: How long a stop waits for the container runtime, over all the calls to it.
_RUNTIME_WAIT_S = 5.0


class LaunchedContainer:
    """The container one launch runs, found by a label no other container has.

    Args:
        run: The command, up to and including its `run`. The label goes right
            behind it, so nothing after it has to be understood.
        rest: What follows `run`.
        env: The environment the client gets. It can name the runtime to talk to.
        remove: Whether to also remove a container that never started, as for
            Hangar's own launches. A running one is killed either way, and it
            is up to the `--rm` of the command whether that removes it.
    """

    def __init__(self, run: Sequence[str], rest: Sequence[str], env: Mapping[str, str], *, remove: bool) -> None:
        label = f"{LAUNCH_LABEL}={uuid.uuid4().hex}"
        self.command = [*run, "--label", label, *rest]
        self._runtime = run[0]
        self._filter = f"label={label}"
        self._env = dict(env)
        self._remove = remove

    def end(self) -> None:
        """End the container if it is still there. Bounded, and never raises."""
        deadline = time.monotonic() + _RUNTIME_WAIT_S
        try:
            listed = self._call(["ps", "-aq" if self._remove else "-q", "--filter", self._filter], deadline)
            ids = listed.stdout.split()
            if listed.returncode == 0 and not ids:
                return
            ended = self._end(ids, deadline) if ids else listed
        except (OSError, subprocess.SubprocessError) as e:
            logger.warning("container_cleanup_failed", filter=self._filter, error_type=type(e).__name__)
            return
        if ended.returncode == 0:
            logger.info("container_left_by_its_client_ended", container_ids=ids)
        else:
            # The runtime's own text only at DEBUG, as for any other process.
            logger.warning("container_cleanup_failed", filter=self._filter, exit_code=ended.returncode)
            logger.debug("container_cleanup_failed_text", stderr=ended.stderr[-2000:])

    def _end(self, ids: list[str], deadline: float) -> "subprocess.CompletedProcess[str]":
        """Kill what runs, else remove what never ran.

        Not `rm -f` for both: podman's sends SIGTERM and waits 10 seconds first.
        """
        running = self._call(["ps", "-q", "--filter", self._filter], deadline).stdout.split() if self._remove else ids
        return self._call(["kill", *running] if running else ["rm", "-f", *ids], deadline)

    def _call(self, arguments: list[str], deadline: float) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(
            [self._runtime, *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            env=self._env,
            timeout=max(0.1, deadline - time.monotonic()),
            check=False,
        )


def container_run_by(command: Sequence[str], env: Mapping[str, str]) -> LaunchedContainer | None:
    """The container *command* runs, when it is plainly a `docker run` or `podman run`.

    Only with `run` right behind the program, or behind `container`. An option
    before it, or a script or a shell around it, is left alone: finding `run`
    there would be a guess.
    """
    if os.path.basename(command[0]) not in ("docker", "podman"):
        return None
    for run in (["run"], ["container", "run"]):
        end = 1 + len(run)
        if list(command[1:end]) == run:
            return LaunchedContainer(command[:end], command[end:], env, remove=False)
    return None
