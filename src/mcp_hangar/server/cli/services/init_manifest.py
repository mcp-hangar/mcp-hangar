"""What `init` changed in the client configs, so `init --undo` can put it back (#1771).

`init` used to leave a `<name>.backup.<timestamp>.json` beside every client file
it rewrote, a new one on every run. After two runs the newest backup was no
longer the file the user had before Hangar, and a project-level
`.mcp.backup.*.json` accumulated inside the user's repository.

Now the first run copies the pre-Hangar bytes of each client file into the
Hangar state directory and records the file in a manifest there, with the hash
of what `init` wrote and the server entries it changed. A later run finds the
file in the manifest and keeps that first backup.

`restore()` puts a file nobody touched since back byte-for-byte. A client writes
to its own config, though: Claude Code rewrites `~/.claude.json` on every run. In
a file that changed, only the entries `init` changed are put back and the rest is
kept (#2518). A file where one of those entries was edited is refused, unless
forced, and stays in the manifest; the other files are restored all the same.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config_file import default_event_store_path, write_private

_MANIFEST_NAME = "init-manifest.json"
_BACKUP_DIR = "init-backups"
_VERSION = 1


def state_dir() -> Path:
    """The Hangar state directory: where the event store lives (`$XDG_STATE_HOME/mcp-hangar`)."""
    return default_event_store_path().parent


def _manifest_path() -> Path:
    return state_dir() / _MANIFEST_NAME


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load() -> dict[str, dict]:
    path = _manifest_path()
    if not path.is_file():
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    return dict(document.get("files") or {})


def _save(files: dict[str, dict]) -> None:
    path = _manifest_path()
    if not files:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    # Owner-only: the recorded entries hold their `env` and `headers`.
    tmp.unlink(missing_ok=True)
    write_private(tmp, json.dumps({"version": _VERSION, "files": files}, indent=2) + "\n")
    os.replace(tmp, path)


def remember_original(path: Path) -> Path | None:
    """Record *path* in the manifest before `init` writes it; keep only the first backup.

    Returns the backup path when this call made one, and None when the file was
    already in the manifest (a re-run keeps the pristine original) or did not
    exist (nothing to back up; undo then removes the file `init` created).
    """
    files = _load()
    key = str(path.absolute())
    if key in files:
        return None

    backup: Path | None = None
    entry: dict[str, object] = {"existed": path.is_file(), "backup": None, "written_sha256": None}
    if path.is_file():
        data = path.read_bytes()
        backup = state_dir() / _BACKUP_DIR / f"{_sha256(key.encode())[:12]}-{path.name}"
        # Owner-only directory, and a copy that keeps the original's mode: a client
        # config often holds other servers' tokens, and its backup was 0644 (#2048).
        backup.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        entry["backup"] = str(backup)
        entry["original_sha256"] = _sha256(data)
    files[key] = entry
    _save(files)
    return backup


def record_written(path: Path, before: bytes | None) -> None:
    """Record what `init` just changed in *path*: the server entries, and the hash of the whole file.

    *before* is what the file held just before this write (None: it did not
    exist). The hash stands for "nobody but `init` wrote here since the backup",
    so it is dropped for good once *before* is not what `init` last wrote.
    """
    files = _load()
    key = str(path.absolute())
    entry = files.get(key)
    if entry is None:
        return
    previous = entry.get("written_sha256")
    changes = entry.get("servers")
    first_write = changes is None and previous is None
    if first_write:
        changes = {}
    elif changes is None:
        changes = _changes_of_an_older_init(entry, before or b"{}")
        if changes is None:
            return  # nothing says which entries were init's, so undo keeps refusing this file

    after = path.read_bytes()
    old, new = _servers(json.loads(before or b"{}")), _servers(json.loads(after))
    for name in old.keys() | new.keys():
        if old.get(name) == new.get(name):
            continue
        # An entry `init` wrote keeps its first `before`. One it moved out and the
        # user added again is the user's, so the newer value is the one to return.
        known = changes.get(name)
        original = known["before"] if known and known["after"] is not None else old.get(name)
        changes[name] = {"before": original, "after": new.get(name)}
    entry["servers"] = changes
    unbroken = first_write or (before is not None and _sha256(before) == previous)
    entry["written_sha256"] = _sha256(after) if unbroken else None
    _save(files)


@dataclass(frozen=True)
class Changed:
    """A client file that was not restored, and why."""

    path: Path
    summary: str


@dataclass(frozen=True)
class RestoreResult:
    restored: list[Path]
    removed: list[Path]
    refused: list[Changed]


class _NotRestorableError(Exception):
    """This file cannot be put back without losing something the user did."""


def restore(*, force: bool = False) -> RestoreResult | None:
    """Undo what `init` did to each file in the manifest. None when there is no manifest.

    Each file stands alone: one that is refused is left as it is and stays in the
    manifest, the others are restored. *force* puts every whole file back as it
    was before `init`, dropping whatever was written to it since.
    """
    files = _load()
    if not files:
        return None

    result = RestoreResult([], [], [])
    for key, entry in list(files.items()):
        path = Path(key)
        backup = Path(str(entry["backup"])) if entry.get("existed") and entry.get("backup") else None
        try:
            original = backup.read_bytes() if backup else None
            current = path.read_bytes() if path.is_file() else None
            content = original if force or current is None else _undone(entry, current, original)
            if content is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                result.restored.append(path)
            elif current is not None:
                path.unlink()
                result.removed.append(path)
        except _NotRestorableError as exc:
            result.refused.append(Changed(path, str(exc)))
            continue
        except OSError as exc:
            result.refused.append(Changed(path, f"cannot be restored ({exc})"))
            continue
        del files[key]
        _save(files)
        if backup:
            backup.unlink(missing_ok=True)
    return result


def _undone(entry: dict[str, Any], current: bytes, original: bytes | None) -> bytes | None:
    """*current* without what `init` did to it; None when nothing but `init` made the file."""
    if _sha256(current) in (entry.get("written_sha256"), entry.get("original_sha256")):
        return original

    try:
        document = json.loads(current) or {}
        servers = dict(_servers(document))
    except ValueError as exc:
        raise _NotRestorableError("changed since init wrote it, and its server list cannot be read") from exc
    changes = entry.get("servers")
    if changes is None:
        changes = _changes_of_an_older_init(entry, current)
    if changes is None:
        raise _NotRestorableError(
            "changed since init wrote it, and the older init that wrote it did not record its entries"
        )
    edited = [name for name, change in changes.items() if servers.get(name) not in (change["before"], change["after"])]
    if edited:
        raise _NotRestorableError(f"changed since init wrote it: {', '.join(sorted(edited))} in mcpServers")

    for name, change in changes.items():
        if change["before"] is None:
            servers.pop(name, None)
        else:
            servers[name] = change["before"]
    if servers or "mcpServers" in (json.loads(original or b"{}") or {}):
        document["mcpServers"] = servers
    else:
        document.pop("mcpServers", None)
    if original is None and not document:
        return None
    return (json.dumps(document, indent=2) + "\n").encode()


def _servers(document: Any) -> dict[str, Any]:
    """The `mcpServers` map of a client file; empty when it has none. ValueError when it is not a map."""
    if not document:
        return {}
    servers = (document.get("mcpServers") or {}) if isinstance(document, dict) else None
    if not isinstance(servers, dict):
        raise ValueError("no server list here")
    return servers


def _changes_of_an_older_init(entry: dict[str, Any], current: bytes) -> dict[str, dict[str, Any]] | None:
    """The entries changed by an `init` that recorded only a hash (up to 2.44.0), or None.

    What it wrote is rebuilt from the backup: the original without the servers now
    missing from *current*, plus the Hangar entry. The recorded hash says whether
    that is right; when it is not, one of those entries was edited since.
    """
    from .mcp_clients import HANGAR_ENTRY_NAME  # it imports this module

    try:
        document = json.loads(Path(str(entry["backup"])).read_bytes() if entry.get("backup") else b"{}") or {}
        original, now = _servers(document), _servers(json.loads(current))
    except (OSError, ValueError):
        return None
    written = {name: value for name, value in original.items() if name in now}
    written[HANGAR_ENTRY_NAME] = now.get(HANGAR_ENTRY_NAME)
    rebuilt = json.dumps({**document, "mcpServers": written}, indent=2) + "\n"
    if _sha256(rebuilt.encode()) != entry.get("written_sha256"):
        return None
    return {
        name: {"before": original.get(name), "after": written.get(name)}
        for name in original.keys() | written.keys()
        if original.get(name) != written.get(name)
    }
