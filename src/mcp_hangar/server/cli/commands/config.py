"""Config command - answer "is this config valid" without starting a gateway.

Before this, the only way to find out whether `config.yaml` was right was to
start Hangar and watch what happened -- and for a misspelled key, what happened
was that it started fine and the setting did not apply. An operator could not
check a change before rolling it out, and CI could not check a config example at
all.

`config check` is always strict. The loader warns rather than refuses until
3.0.0 (see `server/config_schema.py`), but this command exists to be asked the
question directly, so it answers it.
"""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Annotated, NamedTuple

import typer
import yaml
from rich.console import Console

from ....domain.config_model import HangarConfigModel, build_config_model
from ....domain.exceptions import ConfigurationError
from ....pin_recheck import pin_recheck_interval_s
from ....server.config import (
    LoadedConfig,
    _interpolate_env_vars,
    _max_consecutive_failures,
    build_config,
    check_process_config,
)
from ....server.config_schema import strict_mode, validate_config
from ..config_path import DEFAULT_RULE_HELP, resolve_config_path


def _value_problems(config: dict, model: HangarConfigModel | None) -> list[str]:
    """Values the boot refuses, found without booting (#1733).

    `validate_config` reads key names only, so `pin_recheck_interval_s: 2` or
    `max_consecutive_failures: 500` passed `config check` and then refused the
    gateway. These run the checks the boot and a reload run: the process-wide
    sections, then the `mcp_servers` section built the way a reload builds it,
    which stages everything and puts nothing in force. A value in an untyped
    section that the loader only warns about and defaults is not reported here.

    Without a *model*, because a typed section is refused, the process-wide check is
    left out: on defaults it would report what the file does not say.
    """
    problems: list[str] = []

    def collect(check: Callable[[], object], *errors: type[Exception]) -> None:
        try:
            check()
        except errors as exc:
            if str(exc) not in problems:
                problems.append(str(exc))

    collect(lambda: pin_recheck_interval_s(config), ValueError)
    if model is not None:
        collect(lambda: check_process_config(LoadedConfig(config, model)), ConfigurationError, ValueError)
    servers = config.get("mcp_servers")
    if isinstance(servers, dict):
        for server_id, spec in servers.items():
            if isinstance(spec, dict) and spec.get("mode") != "group" and "max_consecutive_failures" in spec:
                collect(partial(_max_consecutive_failures, str(server_id), spec), ConfigurationError)
        collect(lambda: build_config(servers), ConfigurationError)
    return problems


class _Problems(NamedTuple):
    """What is wrong with one document."""

    unknown: list[str]  # keys nothing reads
    unset: dict[str, str]  # by path, the values whose `${VAR}` has no value here
    refused: list[str]  # every other value the boot refuses
    kept: list[str]  # values 2.x only warns about


def _find_problems(raw: dict) -> _Problems:
    """What is wrong with *raw*.

    `${VAR}` is resolved first, as the boot does, and every unset one is reported.
    While one is unset only key names and the typed sections are checked: the other
    readers would take the placeholder for the value.
    """
    interpolated: set = set()
    unresolved: dict = {}
    config = _interpolate_env_vars(raw, interpolated=interpolated, unresolved=unresolved)
    placeholders = {".".join(map(str, path)): message for path, message in unresolved.items()}

    built = build_config_model(config, interpolated=interpolated)
    found = [problem for problem in built.problems if problem.path not in placeholders]
    unknown = validate_config(config) + [str(p) for p in found if p.unknown_key and not p.refuses]
    refused = [str(p) for p in found if p.refuses]
    if not unresolved:
        refused += _value_problems(config, built.model)
    return _Problems(unknown, placeholders, refused, [str(p) for p in found if not p.unknown_key and not p.refuses])


def _problems(raw: dict) -> tuple[list[str], list[str], list[str]]:
    """What `config check` reports: keys nothing reads, values the boot refuses, values 2.x only warns about."""
    unknown, unset, refused, kept = _find_problems(raw)
    return unknown, [f"{path}: {message}" for path, message in unset.items()] + refused, kept


def startup_problems(raw: dict) -> tuple[list[str], list[str]]:
    """Why a gateway would not start on *raw*, and the paths whose `${VAR}` is not set here.

    The two are apart because the second is about this process's environment, which need
    not be the gateway's. While it is not empty, the first leaves out what `mcp_servers`
    and the other untyped sections would be refused for.
    """
    unknown, unset, refused, kept = _find_problems(raw)
    return refused + (unknown + kept if strict_mode() else []), list(unset)


app = typer.Typer(name="config", help="Inspect and validate configuration")

console = Console(emoji=False)  # the path of `tenant:a` is not an emoji


@app.command(name="check")
def check_command(
    ctx: typer.Context,
    config_path: Annotated[
        Path,
        typer.Argument(help="Path to config.yaml. " + DEFAULT_RULE_HELP),
    ] = None,  # type: ignore[assignment]
) -> None:
    """Report configuration keys that nothing reads and values the boot refuses or warns about.

    Resolves ${VAR} as the boot does, so run it with the gateway's environment.

    Exit code 0 = every key is known and every checked value is accepted, 1 = not, 2 = the file is
    missing or is not YAML.
    """
    # The positional path, then the global --config (#1682), then the shared default.
    path = resolve_config_path(config_path, getattr(ctx.obj, "config", None)).path

    if not path.is_file():
        console.print(f"[red]No such configuration file:[/red] {path}")
        raise typer.Exit(2)

    try:
        config = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        console.print(f"[red]{path} is not valid YAML:[/red] {exc}")
        raise typer.Exit(2) from exc

    if not isinstance(config, dict):
        console.print(f"[red]{path} does not contain a configuration mapping.[/red]")
        raise typer.Exit(2)

    problems, value_problems, kept = _problems(config)

    if not problems and not value_problems and not kept:
        console.print(f"[green]OK[/green] {path}: every key is one Hangar reads and every checked value is accepted.")
        return

    if problems:
        console.print(f"[red]FAIL[/red] {path}: {len(problems)} key(s) nothing reads:\n")
        for problem in problems:
            console.print(f"  {problem}")
        console.print(
            "\nA key Hangar does not read is kept and ignored, so the setting simply "
            "does not apply. Check the spelling against the allowed set above."
        )
    if value_problems:
        console.print(f"[red]FAIL[/red] {path}: {len(value_problems)} value(s) the gateway refuses at boot:\n")
        for problem in value_problems:
            console.print(f"  {problem}")
    if kept:
        console.print(f"[red]FAIL[/red] {path}: {len(kept)} value(s) 2.x reads as before and 3.0.0 refuses:\n")
        for problem in kept:
            console.print(f"  {problem}")
    raise typer.Exit(1)
