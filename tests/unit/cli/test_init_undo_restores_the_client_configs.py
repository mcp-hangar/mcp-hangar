"""`init --undo` puts the client configs back: byte-for-byte (#1771), or entry by entry in a file
the client has written to since (#2518).

`init` wrote a new `<name>.backup.<ts>.json` beside every client file on every
run, so after two runs the newest backup was not the file the user had before
Hangar, and a project-level backup piled up inside the user's repository. There
was no command to undo any of it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mcp_hangar.server.cli.commands.init import app as init_app
from mcp_hangar.server.cli.services.init_manifest import restore, state_dir
from mcp_hangar.server.cli.services.mcp_clients import client_by_key, write_hangar_entry

HANGAR_CONFIG = Path("/home/u/.config/mcp-hangar/config.yaml")

#: Odd on purpose: key order, indentation and a missing trailing newline must all survive.
USER_FILE = b'{\n    "mcpServers": {"mine": {"command": "my-server"}},\n  "theme":"dark"}'


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    return tmp_path


def _clients(home: Path):
    return [client_by_key(key, cwd=home / "project") for key in ("cursor", "claude-code", "claude-code-project")]


def _seed(home: Path) -> dict[Path, bytes | None]:
    (home / "project").mkdir()
    originals: dict[Path, bytes | None] = {}
    for client in _clients(home):
        if client.key == "claude-code":  # this one does not exist before init
            originals[client.path] = None
            continue
        client.path.parent.mkdir(parents=True, exist_ok=True)
        client.path.write_bytes(USER_FILE)
        originals[client.path] = USER_FILE
    return originals


def _init(home: Path) -> None:
    for client in _clients(home):
        write_hangar_entry(client, HANGAR_CONFIG)


def _edit(path: Path, change) -> None:
    """Rewrite *path* as Claude Code does: parsed, changed, and with no newline at the end."""
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False))


def _own_servers(path: Path) -> dict:
    return json.loads(path.read_text())["mcpServers"]


def _forget_the_entries() -> None:
    """Make the manifest what core 2.44.0 wrote: hashes only."""
    manifest = state_dir() / "init-manifest.json"
    document = json.loads(manifest.read_text())
    for entry in document["files"].values():
        del entry["servers"]
    manifest.write_text(json.dumps(document))


def _state(paths) -> dict[Path, bytes | None]:
    return {p: (p.read_bytes() if p.exists() else None) for p in paths}


def test_init_twice_then_undo_leaves_every_file_as_it_was(home):
    originals = _seed(home)

    _init(home)
    _init(home)
    assert json.loads(next(iter(_clients(home))).path.read_text())["mcpServers"]["mcp-hangar"]

    result = restore()

    assert result is not None and not result.refused
    assert _state(originals) == originals
    assert not (state_dir() / "init-manifest.json").exists()


def test_no_backup_is_written_inside_the_project_or_beside_the_user_files(home):
    originals = _seed(home)

    _init(home)
    _init(home)

    for path in originals:
        assert not list(path.parent.glob("*.backup.*")), path
    assert not list((home / "project").rglob("*.backup.*"))
    assert list((state_dir() / "init-backups").iterdir()), "the originals are kept in the state directory"


def test_the_second_run_keeps_the_first_backup(home):
    _seed(home)
    first = [write_hangar_entry(client, HANGAR_CONFIG) for client in _clients(home)]
    second = [write_hangar_entry(client, HANGAR_CONFIG) for client in _clients(home)]

    assert [b is not None for b in first] == [True, False, True]  # the file that did not exist has no backup
    assert second == [None, None, None]


@pytest.mark.parametrize("older_init", [False, True])
def test_what_the_client_wrote_since_is_kept(home, older_init):
    """Claude Code rewrites ~/.claude.json on every run, so undo used to refuse from then on (#2518)."""
    path = home / ".claude.json"
    path.write_text(json.dumps({"theme": "dark", "mcpServers": {"mine": {"command": "a"}, "left": {"command": "b"}}}))
    project = home / ".mcp.json"
    project.write_bytes(USER_FILE)
    for client in (client_by_key("claude-code"), client_by_key("claude-code-project", cwd=home)):
        write_hangar_entry(client, HANGAR_CONFIG, remove=["mine"])
    if older_init:
        _forget_the_entries()

    def client_run(document):
        document["pluginUsage"] = {"x": 1}
        document["mcpServers"]["added"] = {"command": "c"}

    _edit(path, client_run)
    result = restore()

    assert result is not None and not result.refused and set(result.restored) == {path, project}
    assert json.loads(path.read_text()) == {
        "theme": "dark",
        "pluginUsage": {"x": 1},
        "mcpServers": {"mine": {"command": "a"}, "left": {"command": "b"}, "added": {"command": "c"}},
    }
    assert project.read_bytes() == USER_FILE
    assert restore() is None


@pytest.mark.parametrize("older_init", [False, True])
@pytest.mark.parametrize(
    "edit",
    [
        lambda servers: servers["mcp-hangar"].update(env={"X": "1"}),
        lambda servers: servers.update(mine={"command": "another"}),
    ],
)
def test_an_edited_entry_keeps_its_file_and_only_its_file(home, edit, older_init):
    originals = _seed(home)
    for client in _clients(home):
        write_hangar_entry(client, HANGAR_CONFIG, remove=["mine"])
    if older_init:
        _forget_the_entries()
    edited = _clients(home)[0].path
    _edit(edited, lambda document: edit(document["mcpServers"]))
    before = edited.read_bytes()

    for _ in range(2):  # the refused file stays in the manifest
        result = restore()
        assert result is not None and [c.path for c in result.refused] == [edited]
        assert "changed since init wrote it" in result.refused[0].summary
        assert edited.read_bytes() == before
    others = {path: content for path, content in originals.items() if path != edited}
    assert _state(others) == others

    forced = restore(force=True)
    assert forced is not None and not forced.refused
    assert _state(originals) == originals
    assert not (state_dir() / "init-manifest.json").exists()


def test_the_refusal_names_the_entry(home):
    _seed(home)
    _init(home)
    path = _clients(home)[0].path
    _edit(path, lambda document: document["mcpServers"]["mcp-hangar"].update(env={"TOKEN": "s3cret"}))

    result = restore()

    assert result is not None and "mcp-hangar in mcpServers" in result.refused[0].summary
    assert "s3cret" not in result.refused[0].summary


@pytest.mark.parametrize("content", ["{not json", "[]", "[1]", '{"mcpServers": []}', '{"mcpServers": [1]}', "null", ""])
def test_a_client_file_of_any_shape_does_not_stop_the_others(home, content):
    originals = _seed(home)
    _init(home)
    broken, _, other = (client.path for client in _clients(home))
    broken.write_text(content)

    result = restore()

    assert result is not None and other in result.restored
    assert other.read_bytes() == originals[other]
    if result.refused:
        assert broken.read_text() == content


def test_a_server_moved_by_a_later_init_comes_back_too(home):
    client = _clients(home)[0]
    client.path.parent.mkdir()
    client.path.write_text('{"mcpServers": {"alpha": {"command": "a"}}}')
    write_hangar_entry(client, HANGAR_CONFIG, remove=["alpha"])
    _edit(client.path, lambda document: document["mcpServers"].update(beta={"command": "b", "env": {"T": "t"}}))
    write_hangar_entry(client, Path("/elsewhere.yaml"), remove=["beta"])

    result = restore()

    assert result is not None and not result.refused
    assert _own_servers(client.path) == {"alpha": {"command": "a"}, "beta": {"command": "b", "env": {"T": "t"}}}


def test_an_edit_before_a_second_init_is_kept(home):
    _seed(home)
    _init(home)
    path = _clients(home)[0].path
    _edit(path, lambda document: document.update(mine_too=True))
    _init(home)

    result = restore()

    assert result is not None and not result.refused
    assert json.loads(path.read_text()) == {**json.loads(USER_FILE), "mine_too": True}


def test_a_file_init_created_stays_when_the_client_has_used_it(home):
    _seed(home)
    _init(home)
    created = home / ".claude.json"
    _edit(created, lambda document: document.update(userID="u"))

    result = restore()

    assert result is not None and created in result.restored
    assert json.loads(created.read_text()) == {"userID": "u"}


@pytest.mark.security
def test_the_manifest_is_readable_by_its_owner_only(home):
    """It records the entries init moved, and `env` is where people keep tokens."""
    _seed(home)
    _init(home)

    assert (state_dir() / "init-manifest.json").stat().st_mode & 0o777 == 0o600


def test_undo_with_nothing_recorded_says_so(home):
    assert restore() is None


def test_the_command_restores_and_reports(home):
    originals = _seed(home)
    _init(home)

    result = CliRunner().invoke(init_app, ["--undo"])

    assert result.exit_code == 0, result.output
    assert "Restored:" in result.output and "Removed:" in result.output
    assert _state(originals) == originals


def test_the_command_refuses_with_a_summary_and_exit_one(home):
    _seed(home)
    _init(home)
    edited = _clients(home)[0].path
    _edit(edited, lambda document: document["mcpServers"]["mcp-hangar"].update(command="mine"))

    result = CliRunner().invoke(init_app, ["--undo"])

    output = " ".join(result.output.split())  # the console wraps long lines
    assert result.exit_code == 1
    assert "Not restored" in output and "changed since init wrote" in output
    assert "--undo --force" in output


def test_the_command_with_nothing_to_undo_exits_zero(home):
    result = CliRunner().invoke(init_app, ["--undo"])

    assert result.exit_code == 0
    assert "Nothing to undo" in result.output


def test_force_without_undo_is_refused():
    result = CliRunner().invoke(init_app, ["--force"])

    assert result.exit_code == 2
