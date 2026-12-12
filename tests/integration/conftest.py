"""Integration-suite configuration.

A background thread still running when the suite ends is a leak (#1384). The
guard below fails the package with the name of each one and what it runs; the
check itself, and why it is package-scoped, are in `tests/_thread_guard.py`,
shared with `tests/unit/conftest.py`.
"""

import threading
from collections.abc import Iterator

import pytest

from tests._applied_config import undo_applied_configuration
from tests._thread_guard import fail_on_threads_started_since

# Threads allowed to outlive the suite, by name prefix. Every entry says why it
# is harmless; a thread that fits none of them is a leak.
_ALLOWED_THREAD_PREFIXES = (
    # `approvals/service.py` keeps one process-wide pool for `_publish()`. Its
    # workers are non-daemon and idle on a queue; `concurrent.futures` wakes and
    # joins them at exit, before the interpreter finalizes, so they never race
    # stderr. Nothing stops them earlier because they belong to the process.
    "approval-publish_",
    # `server/tools/batch/executor.py` keeps the threads batches of one call
    # run on (#2347): one-thread `concurrent.futures` pools, idle between
    # calls, ended by `ApplicationContext.shutdown` and otherwise woken and
    # joined at exit the same way. A test that drives the executor without a
    # context to shut down leaves its thread idle.
    "hangar-lone-call_",
)


@pytest.fixture(scope="package", autouse=True)
def no_thread_outlives_the_integration_suite() -> Iterator[None]:
    before = set(threading.enumerate())
    yield
    fail_on_threads_started_since(before, suite="tests/integration", allowed=_ALLOWED_THREAD_PREFIXES)


@pytest.fixture
def applied_configuration_is_undone() -> Iterator[None]:
    """Undo, after the test, what each configuration it loaded put in force in the process.

    For a test that loads a configuration file the way the CLI does, through
    `load_configuration` or `mcp-hangar pin`'s `observe_digests`, both of which
    commit the file's servers, pins and policies process-wide. See
    `tests/_applied_config.py` for what leaked when this was missing.
    """
    yield
    undo_applied_configuration()
