"""gRPC's fork support, off by default in a Hangar process (#2488).

On macOS CPython starts a child with ``fork()`` and holds the GIL meanwhile.
gRPC's fork handler then waits for gRPC's own threads, and one that is resolving
the collector's host name may not finish until gRPC gives up, about a minute
later. The whole gateway stands still for that time. Hangar needs no fork
support: its child processes exec at once and never use the parent's channels.

gRPC reads the variable when it is first loaded, so an application that embeds
Hangar and imported gRPC before it is not covered: it has to set
``GRPC_ENABLE_FORK_SUPPORT=0`` itself, before that import.
"""

import os

GRPC_FORK_SUPPORT_ENV = "GRPC_ENABLE_FORK_SUPPORT"
_HANGAR_DEFAULT = "0"

# Whether the value in this process's environment is Hangar's, not the operator's.
_set_by_hangar = False


def disable_grpc_fork_support() -> None:
    """Turn gRPC's fork support off unless the operator set the variable. Call before gRPC loads."""
    global _set_by_hangar
    if GRPC_FORK_SUPPORT_ENV not in os.environ:
        os.environ[GRPC_FORK_SUPPORT_ENV] = _HANGAR_DEFAULT
        _set_by_hangar = True


def operator_environ() -> dict[str, str]:
    """A copy of the process environment without the value Hangar set itself.

    Whatever a started server may receive is read from here: the server may
    rely on gRPC's fork support. A value the operator set is kept.
    """
    env = dict(os.environ)
    if _set_by_hangar and env.get(GRPC_FORK_SUPPORT_ENV) == _HANGAR_DEFAULT:
        del env[GRPC_FORK_SUPPORT_ENV]
    return env
