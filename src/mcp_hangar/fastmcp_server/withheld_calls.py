"""One ``ToolCallRefused`` per front-door call of a tool this gateway withholds from the caller (#2517).

A withheld tool is in no listing and routes nowhere, so a call of it is answered
``-32601`` before the executor, whose gates are what publish ``ToolCallRefused``.
Three refused calls and none left the same record. The front door now names the
gate that hides the tool, in the executor's own words, and hands it here.

* **Only a held name.** The caller chooses the name, so a record is written only
  for one the gateway already holds (`ToolProjectionRegistry.servers_naming`).
  Made-up names write nothing, however many there are.
* **The answer does not change.** It is the ``-32601`` of a name that exists
  nowhere (#905), and it does not wait for the event store, whose write
  would time a withheld name apart from a made-up one: records are written on a
  thread of their own, `WRITE_DELAY_S` later, so the write does not compete with
  the answer either. Finding the gate is on the request path, and takes a held
  name about a tenth of a millisecond longer. Only a caller that has filled the backlog waits for its own
  write, which keeps the backlog bounded without losing a record.
* **A stop writes what is left** (`flush`). A killed process loses the backlog.
"""

from __future__ import annotations

import contextvars
import functools
import threading
import uuid
from collections import deque
from collections.abc import Callable

import anyio

from ..context import get_identity_context
from ..logging_config import get_logger

logger = get_logger(__name__)

#: How many records may wait to be written before a call waits for its own.
BACKLOG_LIMIT = 1000
#: How long the first record of a backlog waits, for the answers to be sent.
WRITE_DELAY_S = 0.1
#: How long a stop waits for the backlog.
FLUSH_TIMEOUT_S = 5.0


class _Backlog:
    """Jobs run in order on one thread, which ends when there are none left."""

    def __init__(self, limit: int = BACKLOG_LIMIT) -> None:
        self._limit = limit
        self._lock = threading.Lock()
        self._jobs: deque[Callable[[], object]] = deque()
        self._thread: threading.Thread | None = None
        self._flushing = threading.Event()

    def offer(self, job: Callable[[], object]) -> bool:
        """Queue *job*; False when the backlog is full and the caller has to run it."""
        with self._lock:
            if len(self._jobs) >= self._limit:
                return False
            self._jobs.append(job)
            if self._thread is None:
                thread = threading.Thread(target=self._drain, name="hangar-withheld-calls", daemon=True)
                try:
                    thread.start()
                except RuntimeError:  # no thread to be had: the caller runs it
                    self._jobs.pop()
                    return False
                self._thread = thread
        return True

    def _drain(self) -> None:
        self._flushing.wait(WRITE_DELAY_S)
        while True:
            with self._lock:
                if not self._jobs:
                    self._thread = None
                    return
                job = self._jobs.popleft()
            try:
                job()
            except Exception as exc:  # noqa: BLE001 -- fault barrier: one record must not end the others
                logger.warning("withheld_call_not_recorded", error_type=type(exc).__name__)

    def flush(self, timeout_s: float) -> bool:
        """Wait until every queued job has run; False when *timeout_s* passed first."""
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        self._flushing.set()
        try:
            thread.join(timeout_s)
        finally:
            self._flushing.clear()
        return not thread.is_alive()


_backlog = _Backlog()


def flush(timeout_s: float = FLUSH_TIMEOUT_S) -> bool:
    """Write the records still waiting. For a stop, before the audit export closes, and for a test."""
    written = _backlog.flush(timeout_s)
    if not written:
        logger.warning("withheld_calls_not_flushed", timeout_s=timeout_s)
    return written


async def record_withheld_call(mcp_server: str, tool: str, gate: str, reason: str | None) -> None:
    """Publish the ``ToolCallRefused`` of one call that *gate* hides from its caller. Never raises."""
    try:
        # Lazily, for the import cycle the flat call handler describes (#894).
        from ..server.context import get_context
        from ..server.tools.batch import CallSpec
        from ..server.tools.batch.executor import publish_call_refused

        call = CallSpec(index=0, call_id=uuid.uuid4().hex[:12], mcp_server=mcp_server, tool=tool, arguments={})
        publish = functools.partial(
            publish_call_refused, get_context().event_bus, call, 0.0, get_identity_context(), gate=gate, reason=reason
        )
        # In this call's context, so the record is stored under its trace.
        job = functools.partial(contextvars.copy_context().run, publish)
        if not _backlog.offer(job):
            await anyio.to_thread.run_sync(job)
    except Exception as exc:  # noqa: BLE001 -- fault barrier: the refusal stands whether or not it is recorded
        logger.warning("withheld_call_not_recorded", error_type=type(exc).__name__)
