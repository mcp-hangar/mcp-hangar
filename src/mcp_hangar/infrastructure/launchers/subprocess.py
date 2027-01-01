"""Subprocess mcp_server launcher implementation."""

import shutil
import subprocess
import sys

from mcp_hangar.domain.exceptions import McpServerStartError, ValidationError
from mcp_hangar.domain.security.input_validator import InputValidator
from mcp_hangar.domain.security.sanitizer import Sanitizer
from mcp_hangar.domain.security.secrets import is_sensitive_key
from mcp_hangar.grpc_fork import operator_environ
from mcp_hangar.logging_config import get_logger
from mcp_hangar.stdio_client import StdioClient

from .base import McpServerLauncher
from .leftover import container_run_by

logger = get_logger(__name__)


class SubprocessLauncher(McpServerLauncher):
    """
    Launch mcp_servers as local subprocesses.

    This is the primary mode for running MCP mcp_servers locally.
    Security-hardened with:
    - Command validation
    - Argument sanitization
    - Environment filtering
    """

    def __init__(
        self,
        allowed_commands: set[str] | None = None,
        blocked_commands: set[str] | None = None,
        allow_absolute_paths: bool = True,
        inherit_env: bool = True,
        filter_sensitive_env: bool = True,
        env_whitelist: set[str] | None = None,
        env_blacklist: set[str] | None = None,
    ):
        """
        Initialize subprocess launcher with security configuration.

        Args:
            allowed_commands: Allowed commands override. Defaults to InputValidator allow-list.
            blocked_commands: Deprecated compatibility argument. Ignored.
            allow_absolute_paths: Whether to allow absolute paths in commands
            inherit_env: Whether to inherit parent process environment
            filter_sensitive_env: Whether to filter sensitive env vars from inheritance
            env_whitelist: If set, only inherit these env vars
            env_blacklist: Env vars to never inherit
        """
        self._allowed_commands = allowed_commands
        self._allow_absolute_paths = allow_absolute_paths
        self._inherit_env = inherit_env
        self._filter_sensitive_env = filter_sensitive_env
        self._env_whitelist = env_whitelist
        self._env_blacklist = env_blacklist or {
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "GITHUB_TOKEN",
            "NPM_TOKEN",
        }

        # Create validator with our settings
        self._validator = InputValidator(
            allow_absolute_paths=allow_absolute_paths,
            allowed_commands=list(allowed_commands) if allowed_commands else None,
        )

        self._sanitizer = Sanitizer()

    def _validate_command(self, command: list[str]) -> None:
        """
        Validate and security-check the command.

        Raises:
            ValidationError: If command fails validation
        """
        try:
            result = self._validator.validate_command(command)
        except ValueError as exc:
            logger.warning(f"Command rejected by allow-list: {exc}")
            raise ValueError(str(exc)) from exc

        if not result.valid:
            errors = "; ".join(e.message for e in result.errors)
            logger.warning(f"Command validation failed: {errors}")
            raise ValidationError(
                message=f"Command validation failed: {errors}",
                field="command",
                details={"errors": [e.to_dict() for e in result.errors]},
            )

    def _validate_env(self, env: dict[str, str] | None) -> None:
        """
        Validate environment variables.

        Raises:
            ValidationError: If env vars fail validation
        """
        if env is None:
            return

        result = self._validator.validate_environment_variables(env)

        if not result.valid:
            errors = "; ".join(e.message for e in result.errors)
            raise ValidationError(
                message=f"Environment validation failed: {errors}",
                field="env",
                details={"errors": [e.to_dict() for e in result.errors]},
            )

    def _prepare_env(
        self,
        mcp_server_env: dict[str, str] | None = None,
        inherit_only: frozenset[str] | None = None,
    ) -> dict[str, str]:
        """
        Prepare secure environment for subprocess.

        Args:
            mcp_server_env: McpServer-specific environment variables
            inherit_only: When set, the only names taken from the gateway's
                environment, in place of the launcher's own inheritance rules.
                A server loaded from the registry is launched this way.

        Returns:
            Sanitized environment dictionary
        """
        result_env: dict[str, str] = {}

        if inherit_only is not None:
            result_env.update({key: value for key, value in operator_environ().items() if key in inherit_only})
        # Start with inherited env if configured
        elif self._inherit_env:
            for key, value in operator_environ().items():
                # Apply whitelist
                if self._env_whitelist is not None:
                    if key not in self._env_whitelist:
                        continue

                # Apply blacklist
                if self._env_blacklist and key in self._env_blacklist:
                    continue

                # Filter sensitive env vars
                if self._filter_sensitive_env and is_sensitive_key(key):
                    continue

                result_env[key] = value

        # A subprocess backend talks to Hangar over the pipe it was started
        # with, so default it to stdio. Without this an SDK server that defaults
        # to streamable-http binds a network port instead: it never answers on
        # the pipe (the launcher times out) AND it serves MCP on that port with
        # no auth, no rate limit, no audit and no L7 policy -- a way around the
        # gateway rather than through it.
        #
        # A default, not a rule: an explicit env entry below overrides it, so a
        # provider using a different variable name is unaffected.
        result_env.setdefault("MCP_TRANSPORT", "stdio")

        # Add mcp_server-specific env vars (overrides inherited)
        if mcp_server_env:
            # Sanitize values
            for key, value in mcp_server_env.items():
                sanitized = self._sanitizer.sanitize_environment_value(value)
                result_env[key] = sanitized

        return result_env

    def _launch(
        self,
        command: list[str],
        env: dict[str, str] | None = None,
        inherit_only: frozenset[str] | None = None,
    ) -> StdioClient:
        """
        Launch a subprocess mcp_server with security validation.

        Args:
            command: Command and arguments to execute
            env: Additional environment variables
            inherit_only: When set, the only names taken from the gateway's
                environment (see `_prepare_env`).

        Returns:
            StdioClient connected to the subprocess

        Raises:
            McpServerStartError: If subprocess fails to start
            ValidationError: If inputs fail security validation
        """
        if not command:
            raise ValidationError(message="Command is required", field="command")

        # Validate command
        self._validate_command(command)

        # Validate environment
        self._validate_env(env)

        # Prepare secure environment
        process_env = self._prepare_env(env, inherit_only)

        # Resolve interpreter robustly (tests often pass "python" which may not exist on macOS)
        resolved_command = list(command)
        head = resolved_command[0] if resolved_command else ""
        if head in ("python", "python3"):
            resolved = shutil.which(head)
            if not resolved:
                # Prefer the current interpreter if available; it's the safest default in this process
                if sys.executable:
                    resolved = sys.executable
            if resolved:
                resolved_command[0] = resolved

        # The arguments are for DEBUG only, and in no start error (#2472).
        program, argument_count = resolved_command[0], len(resolved_command) - 1
        error_details = {"command": [program], "argument_count": argument_count}
        logger.info(f"Launching subprocess: {program}", argument_count=argument_count)
        logger.debug(f"Subprocess full command: {resolved_command}")

        container = container_run_by(resolved_command, process_env)
        try:
            process = subprocess.Popen(
                container.command if container else resolved_command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,  # Capture stderr for error diagnostics
                text=True,
                # MCP stdio is UTF-8; a locale codec ended capture on the first byte it rejected (#1688).
                encoding="utf-8",
                errors="replace",
                env=process_env,
                bufsize=1,  # Line buffered
                # Security: Don't use shell
                shell=False,
            )
            return StdioClient(process, end_leftover=container.end if container else None)
        except FileNotFoundError as e:
            raise McpServerStartError(
                mcp_server_id="unknown",
                reason=f"Command not found: {program}",
                details=error_details,
            ) from e
        except PermissionError as e:
            raise McpServerStartError(
                mcp_server_id="unknown",
                reason=f"Permission denied: {program}",
                details=error_details,
            ) from e
        except (OSError, subprocess.SubprocessError) as e:
            raise McpServerStartError(
                mcp_server_id="unknown",
                reason=f"subprocess_spawn_failed: {e}",
                details=error_details,
            ) from e
