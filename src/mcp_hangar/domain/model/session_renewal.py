"""One renewal of a lost upstream session at a time, shared by every call that lost it (#2528)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future


class SessionRenewal:
    """Runs one renewal for all the callers that ask while it runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: Future[bool] | None = None

    def run(self, renew: Callable[[], bool], wait_s: float) -> bool:
        """Call *renew*, or wait for the one another thread is running and share its outcome.

        Not to be called with the server's lock held: *renew* talks to the upstream.

        Returns:
            What *renew* returned; False when another thread's took longer than *wait_s*.

        Raises:
            Whatever *renew* raised, in every caller that shared it.
        """
        with self._lock:
            running = self._running
            mine: Future[bool] = Future()
            if running is None:
                self._running = mine
        if running is not None:
            try:
                return running.result(timeout=wait_s)
            except TimeoutError:
                return False
        try:
            renewed = renew()
        except BaseException as exc:
            self._finish()
            mine.set_exception(exc)
            raise
        self._finish()
        mine.set_result(renewed)
        return renewed

    def _finish(self) -> None:
        with self._lock:
            self._running = None
