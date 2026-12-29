"""gRPC's fork support is off in a gateway, and its servers are not told so (#2488).

What gRPC reads at its first import is checked in a fresh interpreter: in this
one gRPC may be loaded already.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_hangar import grpc_fork
from mcp_hangar.application.services.secrets_resolver import SecretsResolver
from mcp_hangar.domain.security.secrets import SecureEnvironment, create_secure_env_for_provider
from mcp_hangar.infrastructure.launchers import container, docker
from mcp_hangar.infrastructure.launchers.subprocess import SubprocessLauncher
from mcp_hangar.server.config import _interpolate_env_vars

NAME = "GRPC_ENABLE_FORK_SUPPORT"

# Records the variable at the moment `grpc` is first looked up, then starts a
# server through the launcher and has it report the value it received.
_PROBE = """
import importlib, json, os, sys

seen = []

class Watch:
    def find_spec(self, name, path=None, target=None):
        if name == "grpc" and not seen:
            seen.append(os.environ.get("GRPC_ENABLE_FORK_SUPPORT"))

sys.meta_path.insert(0, Watch())
importlib.import_module(sys.argv[1])

from mcp_hangar.infrastructure.launchers.subprocess import SubprocessLauncher

client = SubprocessLauncher().launch([sys.executable, sys.argv[2], sys.argv[3]])
client.process.wait(timeout=30)
# The reader thread logs the server's exit to stderr. It is a daemon, and one
# frozen inside that write makes the interpreter abort when it flushes stderr
# at shutdown, so it has to end first.
client.close()
client.reader_thread.join(timeout=10)
assert not client.reader_thread.is_alive()
print(json.dumps({"at_import": seen, "server": open(sys.argv[3]).read()}))
"""

_SERVER = """
import os, sys
with open(sys.argv[1], "w") as out:
    out.write(repr(os.environ.get("GRPC_ENABLE_FORK_SUPPORT")))
"""


def _probe(module: str, tmp_path: Path, value: str | None) -> dict:
    env = {key: val for key, val in os.environ.items() if key != NAME}
    if value is not None:
        env[NAME] = value
    server = tmp_path / "server.py"
    server.write_text(_SERVER)
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, module, str(server), str(tmp_path / "server_env")],
        env=env,
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize(
    "module",
    [
        "mcp_hangar",
        "mcp_hangar.observability.tracing",
        "mcp_hangar.infrastructure.observability.otlp_audit_exporter",
        "mcp_hangar.server.cli.main",
    ],
)
def test_fork_support_is_off_when_grpc_loads_and_the_server_is_not_told(module, tmp_path):
    pytest.importorskip("opentelemetry.exporter.otlp.proto.grpc")
    assert _probe(module, tmp_path, None) == {"at_import": ["0"], "server": "None"}


@pytest.mark.parametrize("value", ["1", "0"])
def test_the_operators_value_wins_and_reaches_the_server(value, tmp_path):
    pytest.importorskip("opentelemetry.exporter.otlp.proto.grpc")
    assert _probe("mcp_hangar.server.cli.main", tmp_path, value) == {"at_import": [value], "server": repr(value)}


@pytest.fixture
def set_by_hangar(monkeypatch):
    monkeypatch.delenv(NAME, raising=False)
    monkeypatch.setattr(grpc_fork, "_set_by_hangar", False)
    grpc_fork.disable_grpc_fork_support()
    assert os.environ[NAME] == "0"


def test_a_second_call_does_not_take_hangars_value_for_the_operators(set_by_hangar):
    grpc_fork.disable_grpc_fork_support()
    assert NAME not in grpc_fork.operator_environ()


def test_a_value_changed_after_hangar_set_it_is_kept(set_by_hangar, monkeypatch):
    monkeypatch.setenv(NAME, "1")
    assert grpc_fork.operator_environ()[NAME] == "1"


def test_a_hot_loaded_server_does_not_receive_it(set_by_hangar):
    env = SubprocessLauncher()._prepare_env(None, frozenset({NAME, "PATH"}))
    assert NAME not in env and "PATH" in env


@pytest.mark.parametrize("module, launcher", [(docker, "DockerLauncher"), (container, "ContainerLauncher")])
def test_the_container_runtime_does_not_receive_it(module, launcher, set_by_hangar, monkeypatch):
    seen = {}

    def popen(*_args, **kwargs):
        seen.update(kwargs)
        raise OSError("not started")

    monkeypatch.setattr(module.subprocess, "Popen", popen)
    monkeypatch.setattr(module.shutil, "which", lambda name, **_kwargs: f"/usr/bin/{name}")
    with pytest.raises(module.McpServerStartError):
        getattr(module, launcher)(runtime="podman").launch("example/server:1")
    assert NAME not in seen["env"] and seen["env"]["PATH"] == os.environ["PATH"]


def test_a_config_reference_does_not_read_it(set_by_hangar):
    assert _interpolate_env_vars({"env": {NAME: f"${{{NAME}:-1}}"}}) == {"env": {NAME: "1"}}


def test_a_secret_of_that_name_does_not_read_it(set_by_hangar, tmp_path):
    assert SecretsResolver(tmp_path).resolve([NAME], "server", allowed={NAME}).missing == [NAME]


def test_the_secure_environment_helpers_do_not_copy_it(set_by_hangar):
    assert NAME not in SecureEnvironment().to_subprocess_env()
    assert NAME not in SecureEnvironment({}).to_subprocess_env()
    assert NAME not in create_secure_env_for_provider({}).to_subprocess_env(include_parent=False)
