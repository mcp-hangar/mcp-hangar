"""Pin command -- compute, write and check the digests Hangar enforces (#1191).

Hangar refuses a tool whose schema no longer matches its pin, and has since
2.0.0. Nothing computed a pin for you: `compute_tool_digest` was reachable from
the projection registry and from nowhere a user could type, so adopting the
feature meant reproducing an RFC 8785 canonicalization by hand. This command is
the missing half, and it asks the servers rather than the configuration --
a tool list is what a server answers.

    mcp-hangar pin                 # print each tool's pin, per server
    mcp-hangar pin --write         # merge them into the config
    mcp-hangar pin --check         # exit 1 when the file and the servers disagree
    mcp-hangar pin --upgrade       # convert single-digest pins that still hold

A pin is three digests: structure, description, annotations (ADR-033). `--write`
prints each pin it changes as `changed`, `--quiet` or not, with the class of the
change and its reason, judged against the approved text in the pin ledger (the SQLite event
store the config names). A pin that was a single digest has no class.
`--upgrade` approves nothing new: it converts a single-digest pin of a server, a
group or a tenant only when that pin already says all three digests would, and
prints every other one as `left` with the reason.

A `mode: group` entry is never started: it serves its members' tools. Its
members are asked instead, and `--check` holds the group's own pins against
every member that serves the pinned tool, as the gateway does. `--write` writes
no pins into a group, nor into a member defined inline in one.

Description screen (#1803): a pin vouches for the definition it was taken
from, so a description poisoned from the start would become the baseline. Each
tool that has no pin yet is screened before it is pinned, and the ones whose
description reads like an instruction to the agent are printed as `flagged`
with each cue and the text that matched (`"flagged"` under `--json`). `--write`
pins such a tool and adds it to its server's `tool_projection.withdrawn`, so it
is withheld from every caller until the operator removes it there (#2339), and
prints it as `withheld` (`"withheld"` under `--json`). A tool that has a pin is
not screened, so one the operator released stays released on the next `--write`.
The screen does not change the exit code.

A tool whose definition the gateway cannot serve (#2404) is skipped alone: it
is printed as `skipped` with the error type, never its definition (`"skipped"`
under `--json`), the server's other tools are still digested and pinned, and a
pin it already has is kept (#2405).

Exit codes: 0 agreement (or a successful write), 1 drift, 2 the question could
not be answered -- no such config, unreadable YAML, unknown `--server`, a
server that never came up, or a tool that was skipped.

Streams (#1236): the answer -- digests, the drift report, what `--write` did and
which servers could not be asked -- goes to stdout. Log output and the usage
errors that end in exit 2 go to stderr. So `mcp-hangar pin --check >report
2>/dev/null` keeps the drift report and drops the noise.

Logging is `serve`'s, resolved by the same function (`resolve_logging_settings`):
`--log-level`, else `MCP_LOG_LEVEL`, else the config file's `logging.level`,
else INFO. Before this, `pin` never set up logging at all, so every stdio-client
line printed at every level and no control could turn it down.

`--quiet` (before or after `pin`) means two things. Log output drops to errors
only, whatever level the other controls chose. The lines that only confirm
success are dropped too: "every pinned tool still matches its pin.", "pinned
<server>: N tool(s)" and the backup note. Digests, drift, skipped tools and
unreachable servers always print, because they are the answer; so does
`--json`, which is never trimmed.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from pathlib import Path
from typing import Annotated

import typer
import yaml
from rich.console import Console
from rich.markup import escape

from ....domain.exceptions import ConfigurationError
from ..config_path import DEFAULT_RULE_HELP, resolve_config_path
from ..services.pinning import (
    Flagged,
    Observation,
    approved_from_ledger,
    describe_change,
    describe_cues,
    describe_skipped,
    describe_withheld,
    find_drift,
    find_repins,
    merge_pins,
    observe_digests,
    observed_definitions,
    screen_first_pins,
    skipped_json,
    upgrade_pins,
    write_config_with_pins,
)

console = Console()
err_console = Console(stderr=True)


def pin_command(
    ctx: typer.Context,
    config_path: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Path to config.yaml. " + DEFAULT_RULE_HELP),
    ] = None,
    mcp_server: Annotated[
        list[str] | None,
        typer.Option("--server", "-s", help="Only this server. Repeatable; default is every configured server."),
    ] = None,
    write: Annotated[
        bool,
        typer.Option("--write", help="Merge the observed digests into the config file."),
    ] = False,
    check: Annotated[
        bool,
        typer.Option("--check", help="Exit 1 when a configured pin disagrees with what the server serves."),
    ] = False,
    upgrade: Annotated[
        bool,
        typer.Option("--upgrade", help="Convert single-digest pins that still hold to three digests; approve nothing."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Machine-readable output."),
    ] = False,
    log_level: Annotated[
        str,
        typer.Option(
            "--log-level",
            help="Log level. Overrides the config file's logging.level, as it does for serve.",
            envvar="MCP_LOG_LEVEL",
        ),
    ] = "INFO",
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Log errors only, and print only digests, drift and failures."),
    ] = False,
) -> None:
    """Compute the digest of every tool your servers serve."""
    quiet = quiet or bool(getattr(ctx.obj, "quiet", False))

    if write + check + upgrade > 1:
        err_console.print("[red]--write, --check and --upgrade ask different questions; pass one.[/red]")
        raise typer.Exit(2)

    path = resolve_config_path(config_path, getattr(ctx.obj, "config", None)).path
    if not path.is_file():
        err_console.print(f"[red]No such configuration file:[/red] {path}")
        raise typer.Exit(2)

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        err_console.print(f"[red]{path} is not valid YAML:[/red] {exc}")
        raise typer.Exit(2) from exc
    if not isinstance(document, dict):
        err_console.print(f"[red]{path} does not contain a configuration mapping.[/red]")
        raise typer.Exit(2)

    # Before the first server starts: everything worth silencing is logged from here on.
    _configure_logging(path, log_level, quiet)

    try:
        observations = observe_digests(path, mcp_server_ids=list(mcp_server or []))
    except KeyError as exc:
        err_console.print(f"[red]No such MCP server in {path}:[/red] {exc.args[0]}")
        raise typer.Exit(2) from exc
    except ConfigurationError as exc:
        err_console.print(f"[red]Hangar refuses {path}:[/red] {escape(exc.message)}")
        raise typer.Exit(2) from exc

    if not observations:
        err_console.print(f"[yellow]{path} configures no MCP servers, so there is nothing to pin.[/yellow]")
        raise typer.Exit(2)

    failed = [observation for observation in observations if not observation.ok]

    if check:
        _report_check(document, observations, failed, as_json, quiet)
        return
    if upgrade:
        _report_upgrade(path, document, observations, as_json, quiet)
        return
    # Before the write: what is screened is what has no pin yet in the file as it was (#1803).
    flagged = screen_first_pins(document, observed_definitions(observations))
    if write:
        _report_write(path, document, observations, failed, flagged, as_json, quiet)
        return
    _report_digests(observations, failed, flagged, as_json)


def _configure_logging(path: Path, log_level: str, quiet: bool) -> None:
    """Set up logging the way `serve` does, with `--quiet` as a floor of ERROR."""
    # Imported here, as `serve` does: `lifecycle` pulls in the HTTP stack.
    from ....logging_config import setup_logging
    from ...lifecycle import resolve_logging_settings

    settings = resolve_logging_settings(str(path), log_level=log_level)
    level = settings.level
    if quiet and logging.getLevelNamesMapping().get(level, logging.NOTSET) < logging.ERROR:
        level = "ERROR"
    setup_logging(level=level, json_format=settings.json_format, log_file=settings.log_file)


def _flagged_json(flagged: Flagged) -> dict[str, dict[str, list[dict[str, str]]]]:
    return {
        server: {tool: [{"cue": c.cue, "evidence": c.evidence} for c in cues] for tool, cues in tools.items()}
        for server, tools in flagged.items()
    }


def _print_flagged(flagged: Flagged, *, withheld: bool) -> None:
    """Name each flagged tool (#1803) and what `--write` does with it (#2339). Never trimmed by --quiet."""
    for server, tools in sorted(flagged.items()):
        for tool, cues in tools.items():
            line = f"{server}.{tool} at first pin -- {describe_cues(cues)}"
            console.print(f"[yellow]flagged[/yellow] {escape(line)}")
            if withheld:
                console.print(f"[yellow]withheld[/yellow] {escape(describe_withheld(server, tool))}")
    if flagged and not withheld:
        console.print("[dim]--write also withholds a flagged tool, under tool_projection.withdrawn[/dim]")


def _print_skipped(observations: list[Observation]) -> None:
    """Name each tool skipped because its definition cannot be served (#2405). Never trimmed by --quiet."""
    for observation in observations:
        if observation.ok:
            for line in describe_skipped(observation.mcp_server_id, observation.skipped):
                console.print(f"[red]skipped[/red] {escape(line)}")


def _exit_code(observations: list[Observation], failed: list[Observation]) -> int | None:
    """2 when a server or a tool could not be asked, else None."""
    return 2 if failed or any(o.skipped for o in observations if o.ok) else None


def _report_digests(
    observations: list[Observation], failed: list[Observation], flagged: Flagged, as_json: bool
) -> None:
    digests = {o.mcp_server_id: o.pins for o in observations if o.ok}

    if as_json:
        console.print_json(
            json.dumps(
                {
                    "digests": digests,
                    "flagged": _flagged_json(flagged),
                    "skipped": skipped_json(observations),
                    "unreachable": {o.mcp_server_id: o.error for o in failed},
                }
            )
        )
    else:
        if digests:
            console.print(yaml.safe_dump(digests, default_flow_style=False, sort_keys=True).rstrip(), soft_wrap=True)
        _print_flagged(flagged, withheld=False)
        _print_skipped(observations)
        for observation in failed:
            console.print(f"[red]{observation.mcp_server_id}: {observation.error}[/red]")

    # A digest nobody could compute is not an answer to "what should I pin".
    raise typer.Exit(_exit_code(observations, failed) or 0)


def _report_write(
    path: Path,
    document: dict,
    observations: list[Observation],
    failed: list[Observation],
    flagged: Flagged,
    as_json: bool,
    quiet: bool,
) -> None:
    ledger, unavailable = approved_from_ledger(document)
    repins = find_repins(document, observations, ledger)
    merged = merge_pins(document, observations, flagged)
    backup = write_config_with_pins(path, merged)
    # Only what `merge_pins` wrote: a member defined inline in a group was asked, not pinned.
    declared = document.get("mcp_servers") or {}
    written = {o.mcp_server_id: len(o.digests) for o in observations if o.ok and o.mcp_server_id in declared}
    flagged = {server: tools for server, tools in flagged.items() if server in written}

    if as_json:
        changed = [
            {"mcp_server": r.mcp_server_id, "tool": r.tool, "note": r.note, "change": None}
            | (dataclasses.asdict(r.change) if r.change else {})
            for r in repins
        ]
        console.print_json(
            json.dumps(
                {
                    "written": written,
                    "changed": changed,
                    "approved_text_unavailable": unavailable,
                    "flagged": _flagged_json(flagged),
                    "withheld": {server: list(tools) for server, tools in flagged.items()},
                    "backup": str(backup),
                    "skipped": skipped_json(observations),
                    "unreachable": {o.mcp_server_id: o.error for o in failed},
                }
            )
        )
    else:
        if not quiet:
            for server_id, count in sorted(written.items()):
                console.print(f"[green]pinned[/green] {server_id}: {count} tool(s)")
        for r in repins:
            line = f"{r.mcp_server_id}.{r.tool} -- {describe_change(r.change) if r.change else r.note}"
            console.print(f"[yellow]changed[/yellow] {escape(line)}", soft_wrap=True)
        if unavailable and any(r.change for r in repins):
            console.print(f"[dim]no approved text to compare with: {escape(unavailable)}[/dim]", soft_wrap=True)
        _print_flagged(flagged, withheld=True)
        _print_skipped(observations)
        for observation in failed:
            console.print(f"[red]{observation.mcp_server_id}: {observation.error} -- pins left as they were[/red]")
        if not quiet:
            console.print(f"[dim]previous config kept at {backup}; comments and key order are not preserved[/dim]")

    raise typer.Exit(_exit_code(observations, failed) or 0)


def _report_upgrade(path: Path, document: dict, observations: list[Observation], as_json: bool, quiet: bool) -> None:
    failed = [observation for observation in observations if not observation.ok]
    merged, pins = upgrade_pins(document, observations)
    backup = write_config_with_pins(path, merged) if any(pin.note is None for pin in pins) else None

    if as_json:
        named = [({"mcp_server": p.mcp_server_id, "tenant": p.tenant, "tool": p.tool}, p.note) for p in pins]
        answer = {
            "upgraded": [name for name, why in named if why is None],
            "left": [{**name, "reason": why} for name, why in named if why is not None],
            "backup": str(backup) if backup else None,
            "skipped": skipped_json(observations),
            "unreachable": {o.mcp_server_id: o.error for o in failed},
        }
        console.print_json(json.dumps(answer))
    else:
        for pin in pins:
            name = f"{pin.mcp_server_id}.{pin.tool}" + (f" for tenant {pin.tenant}" if pin.tenant else "")
            if pin.note is not None:
                console.print(f"[yellow]left[/yellow] {escape(f'{name} -- {pin.note}')}", soft_wrap=True)
            elif not quiet:
                console.print(f"[green]upgraded[/green] {escape(name)}")
        if any(pin.note for pin in pins):
            console.print("[dim]approve one after a review: --write for a server's pin, by hand for the others[/dim]")
        _print_skipped(observations)
        for observation in failed:
            console.print(f"[red]{observation.mcp_server_id}: {observation.error} -- pins left as they were[/red]")
        if not quiet and not pins:
            console.print("[green]no single-digest pin to upgrade.[/green]")
        if backup and not quiet:
            console.print(f"[dim]previous config kept at {backup}; comments and key order are not preserved[/dim]")
    raise typer.Exit(_exit_code(observations, failed) or 0)


def _report_check(
    document: dict,
    observations: list[Observation],
    failed: list[Observation],
    as_json: bool,
    quiet: bool,
) -> None:
    drift = find_drift(document, observations)

    if as_json:
        console.print_json(
            json.dumps(
                {
                    "drift": [
                        {
                            "mcp_server": d.mcp_server_id,
                            "tool": d.tool,
                            "expected": d.expected,
                            "observed": d.observed,
                            **({"member": d.member} if d.member is not None else {}),
                            **({"changed": list(d.changed)} if d.changed else {}),
                        }
                        for d in drift
                    ],
                    "skipped": skipped_json(observations),
                    "unreachable": {o.mcp_server_id: o.error for o in failed},
                }
            )
        )
    else:
        for d in drift:
            observed = d.observed or "(no longer served)"
            via = f" (member {d.member})" if d.member is not None else ""
            via += f" -- {', '.join(d.changed)} changed" if d.changed else ""
            console.print(
                f"[red]drift[/red] {d.mcp_server_id}.{d.tool}{via}\n  pinned:   {d.expected}\n  serving:  {observed}"
            )
        _print_skipped(observations)
        for observation in failed:
            console.print(f"[red]{observation.mcp_server_id}: {observation.error}[/red]")
        if not drift and _exit_code(observations, failed) is None and not quiet:
            console.print("[green]every pinned tool still matches its pin.[/green]")

    raise typer.Exit(_exit_code(observations, failed) or (1 if drift else 0))


__all__ = ["pin_command"]
