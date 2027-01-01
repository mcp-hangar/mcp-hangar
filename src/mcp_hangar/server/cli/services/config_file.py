"""Config file manager - handles MCP Hangar config file operations."""

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .dependency_detector import DependencyStatus, detect_dependencies
from .mcp_server_registry import McpServerDefinition


def default_event_store_path() -> Path:
    """Where the generated config keeps the event store: the user's state directory (#1772).

    ``$XDG_STATE_HOME/mcp-hangar/events.db``, else ``~/.local/state/mcp-hangar/``.
    The event store used to default to ``data/events.db`` relative to the
    working directory, so a client that spawned Hangar from ``/`` or a read-only
    directory had it refuse to start, with the client reporting only that the
    connection closed.
    """
    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home) if state_home and Path(state_home).is_absolute() else Path.home() / ".local" / "state"
    return base / "mcp-hangar" / "events.db"


def write_private(path: Path, text: str) -> None:
    """Write *text* to *path*; a file this creates is readable by its owner only (#1653).

    A configuration can name commands, paths and the environment variables a
    server reads, and it was created 0644 under the user's umask. An existing file
    keeps the mode its owner gave it: tightening a file the user chose to share
    would be a surprise of its own.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(text)


class ConfigFileManager:
    """Manages MCP Hangar configuration files."""

    DEFAULT_CONFIG_DIR = Path.home() / ".config" / "mcp-hangar"
    DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.yaml"

    def __init__(self, config_path: Path | None = None):
        """Initialize with optional custom config path."""
        self.config_path = config_path or self.DEFAULT_CONFIG_PATH

    def exists(self) -> bool:
        """Check if config file exists."""
        return self.config_path.exists()

    def load(self) -> dict:
        """Load configuration from file.

        Returns:
            Configuration dictionary, or empty dict if file doesn't exist.
        """
        if not self.config_path.exists():
            return {}

        with open(self.config_path) as f:
            return yaml.safe_load(f) or {}

    def save(self, config: dict) -> None:
        """Save configuration to file.

        Args:
            config: Configuration dictionary to save.
        """
        write_private(self.config_path, yaml.dump(config, default_flow_style=False, sort_keys=False))

    def backup(self) -> Path | None:
        """Create a timestamped backup of the config file.

        Returns:
            Path to backup file, or None if file doesn't exist.
        """
        if not self.config_path.exists():
            return None

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = self.config_path.with_suffix(f".backup.{timestamp}.yaml")
        shutil.copy2(self.config_path, backup_path)
        return backup_path

    def add_mcp_server(
        self,
        mcp_server: McpServerDefinition,
        config_value: str | None = None,
        use_env: str | None = None,
    ) -> None:
        """Add an MCP server to the configuration.

        Args:
            mcp_server: MCP server definition.
            config_value: Configuration value (path or secret).
            use_env: Environment variable to use instead of value.
        """
        config = self.load()

        if "mcp_servers" not in config:
            config["mcp_servers"] = {}

        mcp_server_entry = self._build_mcp_server_entry(mcp_server, config_value, use_env)
        config["mcp_servers"][mcp_server.name] = mcp_server_entry

        self.save(config)

    def configured_entry(self, name: str) -> dict[str, Any] | None:
        """The entry the file holds for *name*, or None when it holds none."""
        servers = self.load().get("mcp_servers") or {}
        entry = servers.get(name)
        return entry if isinstance(entry, dict) else None

    def build_mcp_server_entry(
        self,
        mcp_server: McpServerDefinition,
        config_value: str | None = None,
        use_env: str | None = None,
    ) -> dict[str, Any]:
        """The entry `add_mcp_server` would write, without writing it (#2042)."""
        return self._build_mcp_server_entry(mcp_server, config_value, use_env)

    def add_provider(
        self,
        provider: McpServerDefinition,
        config_value: str | None = None,
        use_env: str | None = None,
    ) -> None:
        """Legacy alias for add_mcp_server."""
        self.add_mcp_server(provider, config_value, use_env)

    def remove_mcp_server(self, name: str) -> bool:
        """Remove an MCP server from the configuration.

        Args:
            name: MCP server name.

        Returns:
            True if MCP server was removed, False if not found.
        """
        config = self.load()

        if "mcp_servers" not in config or name not in config["mcp_servers"]:
            return False

        del config["mcp_servers"][name]
        self.save(config)
        return True

    def has_mcp_server(self, name: str) -> bool:
        """Check if an MCP server exists in the configuration."""
        config = self.load()
        return name in config.get("mcp_servers", {})

    def list_mcp_servers(self) -> list[str]:
        """List all configured MCP server names."""
        config = self.load()
        return list(config.get("mcp_servers", {}).keys())

    def merge_mcp_servers(
        self,
        new_mcp_servers: list[McpServerDefinition],
        configs: dict[str, dict],
        deps: DependencyStatus | None = None,
    ) -> tuple[list[str], list[str], list[str]]:
        """Merge new mcp_servers with existing configuration.

        Preserves existing mcp_servers, adds new ones.
        Does not overwrite existing mcp_server configurations.

        Args:
            new_mcp_servers: List of new mcp_servers to add.
            configs: Dictionary mapping mcp_server names to their configurations.
            deps: Optional dependency status for runtime selection.

        Returns:
            Tuple of (added, skipped_existing, total) mcp_server names.
        """
        if deps is None:
            deps = detect_dependencies()

        existing_config = self.load()

        if "mcp_servers" not in existing_config:
            existing_config["mcp_servers"] = {}

        existing_names = set(existing_config["mcp_servers"].keys())
        added = []
        skipped = []

        for mcp_server in new_mcp_servers:
            if mcp_server.name in existing_names:
                skipped.append(mcp_server.name)
                continue

            config = configs.get(mcp_server.name, {})
            mcp_server_entry = self._build_mcp_server_entry(
                mcp_server,
                config.get("path") or config.get("value"),
                config.get("use_env"),
                deps,
            )
            if (existing_config.get("tool_access") or {}).get("mode") == "front_door":
                # Until the smoke test succeeds, expose no tools from a new server.
                mcp_server_entry["tool_projection"] = {"flat": []}
            existing_config["mcp_servers"][mcp_server.name] = mcp_server_entry
            added.append(mcp_server.name)

        self.save(existing_config)
        total = list(existing_config["mcp_servers"].keys())
        return added, skipped, total

    def merge_providers(
        self,
        new_providers: list[McpServerDefinition],
        configs: dict[str, dict],
        deps: DependencyStatus | None = None,
    ) -> tuple[list[str], list[str], list[str]]:
        """Legacy alias for merge_mcp_servers."""
        return self.merge_mcp_servers(new_providers, configs, deps)

    def _build_mcp_server_entry(
        self,
        mcp_server: McpServerDefinition,
        config_value: str | None,
        use_env: str | None,
        deps: DependencyStatus | None = None,
    ) -> dict:
        """Build an MCP server configuration entry.

        Uses the preferred runtime (uvx > npx) based on available dependencies.
        """
        if deps is None:
            deps = detect_dependencies()

        entry: dict = {
            "mode": "subprocess",
            "idle_ttl_s": 300,
        }

        # Get preferred runtime and package
        runtime = mcp_server.get_preferred_runtime(deps)
        package = mcp_server.get_command_package(deps)

        # Build command based on runtime
        if runtime == "uvx":
            entry["command"] = ["uvx", package]
        elif runtime == "npx":
            entry["command"] = ["npx", "-y", package]
        elif runtime == "docker":
            entry["command"] = ["docker", "run", "--rm", "-i", package]
        else:
            entry["command"] = [package]

        # Add args for path-based config
        if mcp_server.config_type == "path" and config_value:
            entry["args"] = [config_value]

        # Add environment variables
        if use_env:
            entry["env"] = {use_env: f"${{{use_env}}}"}
        elif config_value and mcp_server.env_var and mcp_server.config_type == "secret":
            # A reference, never the value: the file is committed, copied and backed up,
            # and a prompted secret written into it sat there in plaintext (#1653). The
            # caller tells the user where to set it.
            entry["env"] = {mcp_server.env_var: f"${{{mcp_server.env_var}}}"}

        return entry

    def generate_initial_config(
        self,
        mcp_servers: list[McpServerDefinition],
        configs: dict[str, dict],
        deps: DependencyStatus | None = None,
        pins: dict[str, dict[str, dict[str, str]]] | None = None,
        withdrawn: dict[str, list[str]] | None = None,
    ) -> str:
        """Generate initial config.yaml content.

        The generated file governs. Until #1192 it configured a fleet and
        enforced nothing: no `tool_access`, no pins, no identity, so every call
        through a brand-new Hangar ended in `allow` while the project's own
        pitch is that a call ends in a verdict. What is written now is the
        smallest configuration that produces one on a laptop.

        Args:
            mcp_servers: List of mcp_servers to configure.
            configs: Dictionary mapping mcp_server names to their configurations.
            deps: Optional dependency status for runtime selection.
            pins: `{mcp_server: {tool: three-digest pin}}` observed during the smoke test.
                Absent (or `--skip-test`) means no pins are written -- an
                unverified pin would be worse than none, since it would refuse
                every call to a tool nobody digested.
            withdrawn: `{mcp_server: [tool]}` flagged as they were pinned, to be
                withheld until the operator removes them (#2339).

        Returns:
            YAML configuration string.
        """
        if deps is None:
            deps = detect_dependencies()

        lines = [
            "# MCP Hangar Configuration",
            "# Generated by 'mcp-hangar init'",
            "#",
            "# Documentation: https://mcp-hangar.io/docs/reference/configuration",
            "",
            # An empty mapping when nothing was selected: a bare `mcp_servers:` is
            # a null, which the loader does not take for "none".
            "mcp_servers:" if mcp_servers else "mcp_servers: {}",
        ]

        for mcp_server in mcp_servers:
            config = configs.get(mcp_server.name, {})
            runtime = mcp_server.get_preferred_runtime(deps)
            package = mcp_server.get_command_package(deps)

            lines.append(f"  {mcp_server.name}:")
            lines.append("    mode: subprocess")

            # Generate command based on runtime
            if runtime == "uvx":
                lines.append(f'    command: [uvx, "{package}"]')
            else:
                lines.append(f'    command: [npx, -y, "{package}"]')

            if config.get("path"):
                lines.append(f'    args: ["{config["path"]}"]')

            if config.get("use_env"):
                lines.append("    env:")
                lines.append(f"      {config['use_env']}: ${{{config['use_env']}}}")
            elif config.get("value") and config.get("env_var"):
                lines.append("    env:")
                lines.append(f"      {config['env_var']}: ${{{config['env_var']}}}")

            lines.append("    idle_ttl_s: 300")

            server_pins = (pins or {}).get(mcp_server.name) or {}
            lines.append("    tool_projection:")
            # The front door serves only the tools named here (#1372): the ones
            # the smoke test saw, or none until a tool is named.
            lines.append("      # The tools served under their own names. Remove one to stop serving it.")
            if not server_pins:
                lines.append("      # None yet: `mcp-hangar pin --write` writes each tool it finds under pins.")
            lines.append(f"      flat: {json.dumps(sorted(server_pins))}")
            if server_pins:
                lines.append("      # A tool whose schema, description or annotations change stops being")
                lines.append("      # callable until you re-pin it: `mcp-hangar pin --check`")
                lines.append("      # shows the drift, `--write` adopts it.")
                lines.append("      digest_enforcement: block")
                lines.append("      pins:")
                for tool, pin in sorted(server_pins.items()):
                    lines.append(f"        {tool}:")
                    lines.extend(f"          {member}: {digest}" for member, digest in pin.items())
            if held := (withdrawn or {}).get(mcp_server.name):
                lines.append("      # Withheld: the description reads like an instruction to the agent.")
                lines.append("      # Review it, then remove the name here to serve the tool. Keep its pin.")
                lines.append(f"      withdrawn: {json.dumps(held)}")

            lines.append("")

        lines.extend(
            [
                "# Serve the upstreams' own tool names, not Hangar's meta-API. Your",
                "# client sees the tools it came for; Hangar mediates every call.",
                "tool_access:",
                "  mode: front_door",
                "",
                "# Who the caller is over stdio. Nothing is checked here and nothing",
                "# can be: a stdio server is not listening on anything, so the",
                "# process that spawned it -- you -- is the trust boundary (ADR-026).",
                "# `viewer` is read-only; it cannot start, stop or reconfigure",
                "# anything.",
                "auth:",
                "  stdio:",
                "    principal:",
                "      id: local-user",
                "      tenant_id: local",
                "      roles: [viewer]",
                "",
                "# Where the audit trail is kept. Absolute, because the client starts",
                "# Hangar in whatever directory it likes, possibly one nobody can write.",
                "event_store:",
                "  driver: sqlite",
                f"  path: {json.dumps(str(default_event_store_path()))}",
                "",
                "# Logging",
                "logging:",
                "  level: INFO",
                "  json_format: false",
            ]
        )

        return "\n".join(lines)

    def write_initial_config(
        self,
        mcp_servers: list[McpServerDefinition],
        configs: dict[str, dict],
        deps: DependencyStatus | None = None,
        pins: dict[str, dict[str, dict[str, str]]] | None = None,
        withdrawn: dict[str, list[str]] | None = None,
    ) -> None:
        """Write initial configuration to file.

        Args:
            mcp_servers: List of mcp_servers to configure.
            configs: Dictionary mapping mcp_server names to their configurations.
            deps: Optional dependency status for runtime selection.
            pins: `{mcp_server: {tool: three-digest pin}}` to write under each server's
                `tool_projection`.
            withdrawn: `{mcp_server: [tool]}` to write beside the pins.
        """
        content = self.generate_initial_config(mcp_servers, configs, deps, pins=pins, withdrawn=withdrawn)
        write_private(self.config_path, content)
