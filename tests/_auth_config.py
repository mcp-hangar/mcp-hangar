"""Read an `auth` section the way the gateway does: through the typed model, then its reader."""

from typing import Any

from mcp_hangar.auth.config import AuthConfig, parse_auth_config
from mcp_hangar.server.config import typed_config


def read_auth_section(section: dict[str, Any] | None) -> AuthConfig:
    return parse_auth_config(typed_config({"auth": section}).auth)
