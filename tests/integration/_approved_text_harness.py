"""Boot Hangar over a config, start one server, and stop (#2445).

Run as a script, in its own interpreter, by ``test_replicas_share_what_a_pin_approved.py``:
``python _approved_text_harness.py <config.yaml> <server>``. Not collected by pytest.

The real ``bootstrap()`` and a real upstream: what the start records in the event
store is recorded by the wiring a gateway has.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main(config: Path, server: str) -> None:
    os.chdir(config.parent)

    from mcp_hangar.server.bootstrap import bootstrap

    context = bootstrap(config_path=str(config))
    repository = context.runtime.repository
    repository.get(server).ensure_ready()
    for mcp_server in repository.get_all().values():
        mcp_server.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
