"""Configuration endpoint handlers for the REST API.

Implements GET /config (current configuration), POST /config/reload
(hot-reload configuration from file), POST /config/export (serialize
current state to YAML), POST /config/backup (create rotating backup),
and GET /config/diff (diff on-disk vs in-memory state).

Sensitive fields are stripped from GET responses so secrets are never leaked.
"""

import difflib
import json
import os
from typing import Any

import yaml
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.routing import Route

from ...application.commands.commands import ReloadConfigurationCommand
from ...domain.exceptions import ConfigurationUnavailableError, ValidationError
from ...domain.security.argument_redaction import command_summary, redact_arguments, redact_http_headers
from ..bootstrap.composition import get_running_config_path
from ..config_serializer import serialize_full_config, write_config_backup
from .actor import request_actor
from .middleware import dispatch_command, get_context
from .serializers import HangarJSONResponse

# Field name fragments that indicate a sensitive value.
_SENSITIVE_FRAGMENTS = frozenset({"secret", "key", "token", "password"})


def _requested_by(request: Request) -> str:
    """Attribute a mutation to the calling principal, not to the transport.

    Reload was recorded as ``requested_by="api"`` regardless of who triggered
    it, which makes the audit trail useless for the one operation that
    re-applies every governance input. With auth disabled there is no
    principal to name and the actor is ``anonymous``, as on the auth routes.
    """
    return request_actor(request)


def _sanitize(config: dict) -> dict:
    """The served form of a configuration document: no secret, at any depth.

    A top-level key whose name marks it sensitive is dropped, as before. Every
    other section has its *contents* redacted the way `serialize_full_config`
    redacts what export serves (`redact_arguments`: sensitive key names at every
    level, and credential-shaped values). Top-level only used to be the whole
    rule, and the only top-level key of `GET /config` is `mcp_servers`, so every
    `env` value under it was served verbatim; the on-disk side of `GET
    /config/diff` was served the same way after `${VAR}` interpolation (#2029).
    The contents, not the pair, so a section such as `auth` keeps its harmless
    settings, as on export.

    Args:
        config: Raw configuration dictionary.

    Returns:
        A redacted copy; the input is not changed.
    """
    served: dict = {}
    for key, value in config.items():
        if any(frag in key.lower() for frag in _SENSITIVE_FRAGMENTS):
            continue
        served[key] = redact_arguments({key: value})[key] if not isinstance(value, dict) else redact_arguments(value)
    # Header values by type, as `to_config_dict` serves the in-memory side, so the
    # file's side of the diff matches it (#2393). Every `http` block under
    # `mcp_servers`, a group's inline member included.
    _redact_upstream_headers(served.get("mcp_servers"))
    return served


def _redact_upstream_headers(node: object) -> None:
    """Redact, in place, the `headers` values of every `http` block at any depth of *node*."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "http" and isinstance(value, dict):
                node[key] = redact_http_headers(value)
            else:
                _redact_upstream_headers(value)
    elif isinstance(node, list):
        for item in node:
            _redact_upstream_headers(item)


def _summarise_commands(config: dict) -> dict:
    """A copy of *config* with each server's command as program and argument count (#2481).

    An argument has no name to tell a credential by, so the served form holds
    none. A server's `args` are counted with its `command`, as they are run
    together. Every record under `mcp_servers`, a group's inline member included;
    the backup file does not pass here and keeps the command.
    """

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        # `env` is a map of the operator's own names, which may be `command` too.
        record = {key: value if key == "env" else walk(value) for key, value in node.items()}
        parts = [
            part
            for key in ("command", "args")
            if isinstance(value := node.get(key), str | list)
            for part in ([value] if isinstance(value, str) else value)
        ]
        if parts:
            summary = command_summary(parts)
            if isinstance(node.get("command"), str | list):
                record["command"] = summary["command"]
            else:  # `args` alone: the program is the image's own
                summary["argument_count"] = len(parts)
            if isinstance(node.get("args"), str | list):
                del record["args"]
            record["argument_count"] = summary["argument_count"]
        return record

    return {key: walk(value) if key == "mcp_servers" else value for key, value in config.items()}


def _as_yaml(config: dict) -> str:
    text: str = yaml.safe_dump(config, default_flow_style=False, sort_keys=True, allow_unicode=True)
    return text


async def get_config(request: Request) -> HangarJSONResponse:
    """Return sanitized current server configuration.

    Reads from the config repository if available, or falls back to a
    minimal dict derived from the mcp_server registry.

    Sensitive fields (containing 'secret', 'key', 'token', 'password') are
    stripped before the response is returned, and a command is its program and
    ``argument_count``.

    Returns:
        JSON with {"config": {...}} containing sanitized configuration.
    """
    ctx = get_context()
    config_repository = ctx.runtime.config_repository if ctx.runtime else None

    if config_repository is not None:
        raw = await config_repository.get_all()
        # Plain dicts, so the redaction can walk into each record's `env`.
        config_dict = {"mcp_servers": [snapshot.to_dict() for snapshot in raw]} if raw else {}
    else:
        # Fallback: minimal operational config
        config_dict = {"mcp_servers": []}

    return HangarJSONResponse({"config": _summarise_commands(_sanitize(config_dict))})


async def reload_config(request: Request) -> HangarJSONResponse:
    """Trigger a hot-reload of server configuration.

    Optional JSON body:
        graceful: Whether to perform a graceful reload (default: True).

    ``config_path`` is deliberately NOT accepted. This handler used to pass a
    caller-supplied path straight into ``ReloadConfigurationCommand``, and
    ``ReloadConfigurationHandler`` loads whatever it names. Because an
    ``mcp_servers`` entry carries ``command`` and ``args``, that turned "reload
    my config" into "load an arbitrary file from the server's filesystem and
    start the processes it describes". The reload now always targets the path
    the server was started with.

    A request that still sends ``config_path`` is rejected rather than silently
    ignored: a caller depending on the old behaviour fails loudly instead of
    getting a reload of a different file than it asked for, and an attempt to
    exploit it is visible in the response and the audit log.

    Returns:
        JSON with {"status": "reloaded", "result": ...} on success.
    """
    graceful = True
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):  # empty body or non-JSON content
        body = {}

    if isinstance(body, dict):
        if "config_path" in body:
            raise ValidationError(
                "config_path is not accepted; reload always targets the server's own configuration file",
                field="config_path",
            )
        graceful = body.get("graceful", True)

    result = await dispatch_command(
        ReloadConfigurationCommand(
            config_path=None,
            graceful=graceful,
            requested_by=_requested_by(request),
        )
    )
    return HangarJSONResponse({"status": "reloaded", "result": result})


async def export_config(request: Request) -> HangarJSONResponse:
    """Serialize current in-memory state to a YAML string.

    Calls serialize_full_config() to capture the current mcp_server and group
    configuration, then serialises it to YAML. A command is exported as its
    program and ``argument_count``, so the export does not restore it.

    Returns:
        JSON with {"yaml": "<full config as YAML string>"} and HTTP 200.
    """
    config_dict = _summarise_commands(await run_in_threadpool(serialize_full_config))
    yaml_str = _as_yaml(config_dict)
    return HangarJSONResponse({"yaml": yaml_str})


def _running_config_file() -> str:
    """The configuration file this gateway runs on.

    A gateway built from a dict (``Hangar`` as a library) has none; the routes
    then fall back to what they always did, ``MCP_CONFIG`` or ``./config.yaml``.
    """
    return get_running_config_path() or os.environ.get("MCP_CONFIG", "config.yaml")


async def backup_config(request: Request) -> HangarJSONResponse:
    """Write a rotating backup of the current config file (bak1..bak5).

    The file is the one this gateway was started with. ``config_path`` is not
    accepted, for the reason ``/config/reload`` refuses it: a caller-supplied
    path copied any file the process could read to ``<path>.bak1``, and without
    one the route backed up ``MCP_CONFIG`` or ``./config.yaml`` instead of the
    file ``--config`` named (#1652).

    Returns:
        JSON with {"path": "<backup file path>"} and HTTP 200.
    """
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):  # empty body or non-JSON content
        body = {}
    if isinstance(body, dict) and "config_path" in body:
        raise ValidationError(
            "config_path is not accepted; the backup is of the server's own configuration file",
            field="config_path",
        )
    config_path = _running_config_file()
    try:
        backup_path = await run_in_threadpool(write_config_backup, config_path)
    except OSError as error:
        # The backup is written beside the configuration file, so this fails
        # whenever that directory is not writable by the process -- which is
        # every deployment using the published image, where `/app` belongs to
        # root and the gateway runs as `hangar`. It surfaced as a bare 500 and
        # `An internal server error occurred.`, with the real reason
        # (`PermissionError: [Errno 13] ... 'config.yaml.bak1'`) only in the
        # log. That tells the caller the gateway is broken when the gateway is
        # working and the filesystem said no.
        raise ConfigurationUnavailableError(
            f"could not write the backup beside {config_path!r}: {error.strerror or error}. "
            "The backup is written into the configuration file's own directory, which has to be "
            "writable by the gateway process.",
            details={"config_path": config_path, "errno": error.errno},
        ) from error
    return HangarJSONResponse({"path": backup_path})


async def diff_config(request: Request) -> HangarJSONResponse:
    """Diff on-disk config file vs current in-memory state.

    Computes a unified diff between the YAML representation of the config file
    as it exists on disk and the serialised current in-memory mcp_server/group
    state.  The diff is returned as a unified-diff string along with the raw
    dicts for both sides.

    The file is the one this gateway was started with; a ``config_path`` query
    parameter is refused (#1652), as on ``/config/reload``.

    Returns:
        JSON with:
          - ``has_diff``: True if the on-disk and in-memory configs differ.
          - ``diff``: Unified diff string (empty when ``has_diff`` is False, and
            when only the text of an argument differs, which is not shown).
          - ``on_disk``: Sanitized on-disk config dict (``{}`` if file missing).
          - ``in_memory``: Current in-memory config dict.
    """
    if "config_path" in request.query_params:
        raise ValidationError(
            "config_path is not accepted; the diff is against the server's own configuration file",
            field="config_path",
        )
    config_path = _running_config_file()

    def _compute_diff() -> dict:
        from ...server.config import load_config_from_file

        # Load on-disk config (best effort -- return empty dict if missing/invalid)
        try:
            on_disk_raw = load_config_from_file(config_path)
        except (FileNotFoundError, ValueError):
            on_disk_raw = {}

        # Both sides are redacted BEFORE the diff is computed: the diff string
        # carries every changed line of the file, so redacting only the dicts
        # served beside it left the secrets in the diff (#2029). The same rule
        # on both sides keeps them comparable, so an unchanged file still
        # reports no diff.
        on_disk_raw = _sanitize(on_disk_raw)
        in_memory = _sanitize(serialize_full_config())
        # Compared with the arguments still there: a changed one is a difference,
        # though only their number is served.
        has_diff = _as_yaml(on_disk_raw) != _as_yaml(in_memory)
        on_disk_raw = _summarise_commands(on_disk_raw)
        in_memory = _summarise_commands(in_memory)

        on_disk_yaml = _as_yaml(on_disk_raw)
        in_memory_yaml = _as_yaml(in_memory)

        diff_lines = list(
            difflib.unified_diff(
                on_disk_yaml.splitlines(keepends=True),
                in_memory_yaml.splitlines(keepends=True),
                fromfile="on-disk",
                tofile="in-memory",
            )
        )
        diff_str = "".join(diff_lines)

        return {
            "has_diff": has_diff,
            "diff": diff_str,
            "on_disk": on_disk_raw,
            "in_memory": in_memory,
        }

    result = await run_in_threadpool(_compute_diff)
    return HangarJSONResponse(result)


# Route definitions for mounting in the API router
config_routes = [
    Route("/", get_config, methods=["GET"]),
    Route("/diff", diff_config, methods=["GET"]),
    Route("/export", export_config, methods=["POST"]),
    Route("/backup", backup_config, methods=["POST"]),
    Route("/reload", reload_config, methods=["POST"]),
]
