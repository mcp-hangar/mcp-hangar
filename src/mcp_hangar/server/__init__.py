"""MCP Hangar Server.

The MCP gateway that refuses pinned tools when they change, holds the calls you choose for approval,
and controls server egress on Kubernetes.

Usage:
    # CLI
    mcp-hangar --config config.yaml
    mcp-hangar --config config.yaml --http --port 8000

    # Programmatic
    from mcp_hangar.server import main
    main()

    # Or with more control
    from mcp_hangar.server import parse_args, run_server
    cli_config = parse_args(["--http", "--port", "9000"])
    run_server(cli_config)
"""

import sys
from pathlib import Path

from mcp_hangar._sdk_compat import FastMCP

# Public API imports
from .bootstrap import (
    GC_WORKER_INTERVAL_SECONDS,
    HEALTH_CHECK_INTERVAL_SECONDS,
    ApplicationContext,
    _auto_add_volumes,
    _create_background_workers,
    _ensure_data_dir,
    _init_cqrs,
    _init_event_handlers,
    _init_retry_config,
    _init_saga,
    _register_all_tools,
    bootstrap,
)
from .cli.cli_compat import CLIConfig, parse_args
from .cli.config_path import ConfigPathSource, MissingConfigFileError, ResolvedConfigPath, require_config_file
from .config import load_config, load_config_from_file, load_configuration
from .lifecycle import ServerLifecycle, run_server
from .state import GROUPS, get_runtime
from .tools import hangar_list

if False:
    COMMAND_BUS = None
    EVENT_BUS = None
    PROVIDER_REPOSITORY = None
    PROVIDERS = None
    QUERY_BUS = None


def main():
    """CLI entry point for the registry server.

    This is the legacy entry point that uses argparse.
    The new recommended entry point is cli_main() which uses typer
    and provides subcommands (init, status, add, remove, serve).

    For backward compatibility, this function still works and defaults
    to server mode.
    """
    cli_config = parse_args()
    if cli_config.config_path is not None:
        # The check `serve` makes, for `python -m mcp_hangar.server`: a missing
        # file is fatal, never a demo config (#1650). Stderr, as stdout is the
        # MCP channel in stdio mode.
        try:
            require_config_file(
                ResolvedConfigPath(Path(cli_config.config_path), cli_config.config_source or ConfigPathSource.ARGUMENT)
            )
        except MissingConfigFileError as e:
            print(f"Error: {e.message}", file=sys.stderr)
            sys.exit(1)
    run_server(cli_config)


def cli_main():
    """New CLI entry point with subcommands.

    This is the recommended entry point that provides:
    - mcp-hangar init: Interactive setup wizard
    - mcp-hangar status: McpServer health dashboard
    - mcp-hangar add: Add mcp_servers from registry
    - mcp-hangar remove: Remove mcp_servers
    - mcp-hangar serve: Start the MCP server (default)
    """
    from .cli import cli_main as _cli_main

    _cli_main()


# FastMCP server instance for backward compatibility
# Note: This is lazily created by bootstrap() now
mcp = FastMCP("mcp-hangar")

_STATE_EXPORTS = {
    "PROVIDERS",
    "PROVIDER_REPOSITORY",
    "COMMAND_BUS",
    "QUERY_BUS",
    "EVENT_BUS",
}


def __getattr__(name: str):
    """Lazily re-export deprecated state symbols."""
    if name in _STATE_EXPORTS:
        from . import state as _state

        return getattr(_state, name)
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


__all__ = [
    # Entry points
    "main",
    "cli_main",
    "run_server",
    # Bootstrap
    "bootstrap",
    "ApplicationContext",
    # CLI
    "parse_args",
    "CLIConfig",
    # Config
    "load_config",
    "load_config_from_file",
    "load_configuration",
    # Lifecycle
    "ServerLifecycle",
    # State
    "PROVIDERS",
    "GROUPS",
    "PROVIDER_REPOSITORY",
    "COMMAND_BUS",
    "QUERY_BUS",
    "EVENT_BUS",
    "get_runtime",
    # Tools
    "hangar_list",
    # MCP server instance
    "mcp",
    # Constants
    "GC_WORKER_INTERVAL_SECONDS",
    "HEALTH_CHECK_INTERVAL_SECONDS",
    # Internal functions (testing)
    "_ensure_data_dir",
    "_init_event_handlers",
    "_init_cqrs",
    "_init_saga",
    "_init_retry_config",
    "_auto_add_volumes",
    "_create_background_workers",
    "_register_all_tools",
]
