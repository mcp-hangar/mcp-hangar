"""Port for the REST endpoint's stored tool-access policies of a removed server (#2298).

A command handler may not reach the policy store or the lease keeper, both
above `application`. `hangar_unload` and the REST delete say *when* a server's
stored rows go; the adapter in `server/config.py` decides *whether*: only where
no peer reads the store, as a reload does since #2224. They also say when a new
server takes an id, so a row that stayed does not govern it (#2237).
"""

from __future__ import annotations

from typing import Protocol


class IStoredToolAccessPolicies(Protocol):
    """Keeps the stored tool-access policies of a removed server off a later one under its id."""

    def forget(self, mcp_server_id: str) -> None:
        """Delete the server's own stored rows, unless a peer may read them.

        The id is free for a later server, which must not inherit them at the
        next restart (#1028). Does not fail: a row left behind only narrows.
        """

    def created(self, mcp_server_id: str) -> None:
        """A new server was recorded over REST: the row under its id is an earlier server's (#2237).

        Called once the create went through and before the server joins the
        fleet. Does not fail: a row not marked still applies, and only narrows.
        """

    def hot_loaded(self, mcp_server_id: str) -> None:
        """A server was hot-loaded: the row under its id is not its own, and may be a peer's (#2237)."""

    def registered_by_peer(self, mcp_server_id: str) -> None:
        """A peer registered a server: drop the policy held here if its row is an earlier server's (#2237)."""
