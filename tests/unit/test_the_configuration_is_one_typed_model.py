"""The typed sections of the document go through one model on every operator path (ADR-032, #2435).

T numbers are ADR-032's acceptance tests, here for `execution`, `resource_links` and `http`.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any
from unittest.mock import Mock

import pytest
import yaml
from pydantic import Field, ValidationError
from structlog.testing import capture_logs
from typer.testing import CliRunner

from mcp_hangar import grpc_fork
from mcp_hangar.application.commands import ReloadConfigurationCommand
from mcp_hangar.application.commands.reload_handler import ReloadConfigurationHandler
from mcp_hangar.application.read_models.tool_projection import get_tool_projection_registry
from mcp_hangar.domain.config_model import ConfigModel, HangarConfigModel, RefusingModel, build_config_model
from mcp_hangar.domain.config_model import build as model_build
from mcp_hangar.domain.config_model.fields import Boolean, Secret, reads_as
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.domain.value_objects import ToolDigest
from mcp_hangar.facade import HangarConfig
from mcp_hangar.server import config as server_config
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.config import ServerConfigLoader, apply_configuration, load_configuration, typed_config
from mcp_hangar.server.config_schema import SECTIONS
from mcp_hangar.server.state import GROUPS, get_runtime
from mcp_hangar.server.tools.batch.concurrency import get_concurrency_manager
from tests._applied_config import undo_applied_configuration

ROOT = Path(__file__).resolve().parents[2]
BUDGET = {"max_concurrency": 2, "rps": 5, "burst": 3}
LIMITS = ("max_concurrency", "default_mcp_server_concurrency")


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("MCP_MAX_RESPONSE_BYTES", raising=False)
    monkeypatch.delenv("HANGAR_CONFIG_STRICT", raising=False)
    yield
    monkeypatch.undo()
    undo_applied_configuration()


def _write(path: Path, sections: dict[Any, Any]) -> str:
    path.write_text(yaml.safe_dump({"mcp_servers": {}, **sections}), encoding="utf-8")
    return str(path)


def _file(tmp_path: Path, sections: dict[Any, Any]) -> HangarConfigModel:
    return typed_config(load_configuration(_write(tmp_path / "config.yaml", sections), load_servers=False))


def _config_dict(tmp_path: Path, sections: dict[Any, Any]) -> HangarConfigModel:
    document = {"mcp_servers": {}, **sections}
    return typed_config(apply_configuration(document, source="config_dict", load_servers=False))


def _reload(tmp_path: Path, sections: dict[Any, Any]) -> HangarConfigModel:
    """Through the handler `POST /config/reload`, SIGHUP and the watcher all reach; what it applied is returned."""
    applied: list[HangarConfigModel] = []

    class Loader(ServerConfigLoader):
        def apply_process_config(self, full_config: dict[str, Any]) -> None:
            super().apply_process_config(full_config)
            applied.append(typed_config(full_config))

    path = _write(tmp_path / "config.yaml", sections)
    handler = ReloadConfigurationHandler(get_runtime().repository, Mock(), path, config_loader=Loader(), groups=GROUPS)
    handler.handle(ReloadConfigurationCommand(requested_by="test"))
    return applied[0]


OPERATOR_PATHS: dict[str, Callable[[Path, dict[Any, Any]], HangarConfigModel]] = {
    "file": _file,
    "config_dict": _config_dict,
    "reload": _reload,
}
on_every_path = pytest.mark.parametrize("load", OPERATOR_PATHS.values(), ids=list(OPERATOR_PATHS))


def _built_by_the_builder(monkeypatch: pytest.MonkeyPatch, sections: dict[Any, Any]) -> None:
    """`HangarConfig` has no method that writes a typed section, so the document it hands on is given one."""
    monkeypatch.setattr(HangarConfig, "to_dict", lambda self: {"mcp_servers": {}, **sections})
    HangarConfig().build()


def _check(tmp_path: Path, sections: dict[Any, Any]) -> Any:
    return CliRunner().invoke(app, ["config", "check", _write(tmp_path / "check.yaml", sections)])


def _said(result: Any) -> str:
    """The output with the console's line wrapping undone."""
    return " ".join(result.output.split())


class TestEveryPathBuildsTheSameModel:
    """T2."""

    SECTIONS = {
        "execution": {
            "max_concurrency": 7,
            "default_mcp_server_concurrency": 0,
            "max_response_bytes": 5000,
            "tenant_limits": {"tenant:a": BUDGET, "*": {**BUDGET, "rps": 0.5}},
        },
        "resource_links": {"max_per_tenant": 9},
        "http": {"graceful_shutdown_timeout_s": 45},
    }

    def test_the_models_are_equal(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = [load(tmp_path, self.SECTIONS) for load in OPERATOR_PATHS.values()]

        assert models[0].model_dump(exclude_unset=True) == self.SECTIONS
        assert models == [models[0]] * len(models)
        _built_by_the_builder(monkeypatch, self.SECTIONS)

    def test_the_part_the_builder_can_express_is_equal(self, tmp_path: Path) -> None:
        config = HangarConfig().add_mcp_server("m", command=["python"])
        config.build()

        assert _config_dict(tmp_path, config.to_dict()) == _file(tmp_path, config.to_dict())

    @on_every_path
    def test_it_is_built_once_per_load(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: Any) -> None:
        build = Mock(side_effect=build_config_model)
        monkeypatch.setattr(server_config, "build_config_model", build)

        load(tmp_path, self.SECTIONS)

        assert build.call_count == 1

    def test_nothing_in_it_can_be_changed(self, tmp_path: Path) -> None:
        execution = _file(tmp_path, self.SECTIONS).execution

        with pytest.raises(ValidationError, match="frozen"):
            execution.max_concurrency = 1  # type: ignore[misc]
        with pytest.raises(TypeError):
            execution.tenant_limits["tenant:b"] = None  # type: ignore[index]


#: Outside `RefusingModel`: where it is, and what 2.41.0 did.
WARNED: dict[str, tuple[dict[Any, Any], str]] = {
    "unknown key": ({"execution": {"max_concurency": 5}}, "execution.max_concurency"),
    "unknown key that is not a string": ({"http": {8: 5}}, "http.8"),
    "quoted number": ({"execution": {"max_concurrency": "5"}}, "execution.max_concurrency"),
    "fraction cut": ({"execution": {"default_mcp_server_concurrency": 5.5}}, LIMITS[1]),
    "boolean read as a number": ({"execution": {"max_concurrency": True}}, "execution.max_concurrency"),
    "section replaced by its default": ({"resource_links": [1]}, "resource_links"),
}


class TestWhatWarnsInTwoPointX:
    """T3 and row 4 and 5 of the §4 table."""

    @on_every_path
    @pytest.mark.parametrize(("sections", "path"), WARNED.values(), ids=list(WARNED))
    def test_it_warns_with_its_path_and_refuses_under_strict(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: Any, sections: dict[Any, Any], path: str
    ) -> None:
        with capture_logs() as logs:
            load(tmp_path, sections)
        (warning,) = [line for line in logs if line["event"] in ("unknown_config_key", "invalid_config_value")]
        assert f"{path}: " in warning["detail"]
        assert (warning["event"] == "unknown_config_key") == ("unknown key" in warning["detail"])

        monkeypatch.setenv("HANGAR_CONFIG_STRICT", "1")
        with pytest.raises(ConfigurationError, match=re.escape(f"{path}: ")):
            load(tmp_path, sections)

    @pytest.mark.parametrize(("sections", "path"), WARNED.values(), ids=list(WARNED))
    def test_config_check_and_the_builder_refuse_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sections: dict[Any, Any], path: str
    ) -> None:
        result = _check(tmp_path, sections)
        assert result.exit_code == 1
        assert f"{path}: " in _said(result)

        with pytest.raises(ConfigurationError, match=re.escape(f"{path}: ")):
            _built_by_the_builder(monkeypatch, sections)

    def test_an_unknown_key_is_left_out_and_the_rest_applies(self, tmp_path: Path) -> None:
        model = _file(tmp_path, {"execution": {"max_concurency": 5, "max_concurrency": 6}})

        assert model.execution.max_concurrency == 6

    def test_an_untyped_section_beside_them_warns_as_before(self, tmp_path: Path) -> None:
        with capture_logs() as logs:
            _file(tmp_path, {"config_reload": {"enabledd": True}})

        (warning,) = [line for line in logs if line["event"] == "unknown_config_key"]
        assert warning["detail"].startswith("config_reload has unknown key(s) ['enabledd']; allowed keys: ")


def _tenant(**values: Any) -> dict[str, Any]:
    return {"execution": {"tenant_limits": {"tenant:a": {**BUDGET, **values}}}}


#: T4: every refusal the 2.41.0 readers of the three sections raise, by reader, and the path named now.
REFUSED_BY_2_41_0: list[tuple[dict[Any, Any], str]] = [
    # config._concurrency_limits: `.get` on what is not a mapping, then int() and the sign
    *[({"execution": value}, "execution") for value in (None, [1], "x", 5, False)],
    *[
        ({"execution": {key: value}}, f"execution.{key}")
        for key in LIMITS
        for value in (-1, "-1", "many", "8.5", " ", [1], {"a": 1}, float("inf"), float("nan"))
    ],
    # response_limit.parse_max_response_bytes
    *[
        ({"execution": {"max_response_bytes": value}}, "execution.max_response_bytes")
        for value in (0, -1, "0", "lots", "", True, False, 1.5, [], {})
    ],
    # tenant_admission.parse_tenant_limits
    *[({"execution": {"tenant_limits": value}}, "execution.tenant_limits") for value in ([], "x", 5, False)],
    ({"execution": {"tenant_limits": {7: BUDGET}}}, "execution.tenant_limits.7"),
    ({"execution": {"tenant_limits": {"": BUDGET}}}, "execution.tenant_limits."),
    ({"execution": {"tenant_limits": {"none": BUDGET}}}, "execution.tenant_limits.none"),
    ({"execution": {"tenant_limits": {"tenant:a": 3}}}, "execution.tenant_limits.tenant:a"),
    ({"execution": {"tenant_limits": {"tenant:a": None}}}, "execution.tenant_limits.tenant:a"),
    ({"execution": {"tenant_limits": {"tenant:a": {}}}}, "execution.tenant_limits.tenant:a.burst"),
    (_tenant(rate=1), "execution.tenant_limits.tenant:a.rate"),
    *[
        (_tenant(**{key: value}), f"execution.tenant_limits.tenant:a.{key}")
        for key in ("max_concurrency", "burst")
        for value in (0, -1, True, 1.5, "2", None, 10**9 + 1, 10**400)
    ],
    *[
        (_tenant(rps=value), "execution.tenant_limits.tenant:a.rps")
        for value in (0, -1, True, "5", None, 1_000_001, 10**400, float("inf"), float("nan"))
    ],
    # config._max_links_per_tenant
    *[
        ({"resource_links": {"max_per_tenant": value}}, "resource_links.max_per_tenant")
        for value in (0, -1, True, False, "4096", "", 2.5, [])
    ],
    # config.http_graceful_shutdown_timeout
    *[({"http": value}, "http") for value in ([1], [], "x", "", 5, False)],
    *[
        ({"http": {"graceful_shutdown_timeout_s": value}}, "http.graceful_shutdown_timeout_s")
        for value in (0, -5, True, False, "90", "", 1.5, [90])
    ],
]


class TestWhatRefused:
    """T4. The list was compared with the 2.41.0 readers, run on the same documents."""

    @pytest.mark.parametrize("strict", ["", "1"], ids=["default", "strict"])
    @pytest.mark.parametrize(("sections", "path"), REFUSED_BY_2_41_0)
    def test_it_still_refuses_and_names_its_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sections: dict[Any, Any], path: str, strict: str
    ) -> None:
        monkeypatch.setenv("HANGAR_CONFIG_STRICT", strict)

        with pytest.raises(ConfigurationError, match=rf"(?m)^  {re.escape(path)}: "):
            _config_dict(tmp_path, sections)

    @pytest.mark.parametrize(
        ("sections", "path"),
        [
            ({"execution": {"max_concurrency": -1}}, "execution.max_concurrency"),
            (_tenant(rate=1), "execution.tenant_limits.tenant:a.rate"),
            ({"resource_links": {"max_per_tenant": 0}}, "resource_links.max_per_tenant"),
            ({"http": 5}, "http"),
        ],
    )
    def test_so_do_the_file_a_reload_the_builder_and_config_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sections: dict[Any, Any], path: str
    ) -> None:
        for load in (_file, _reload):
            with pytest.raises(ConfigurationError, match=re.escape(f"{path}: ")):
                load(tmp_path, sections)
        result = _check(tmp_path, sections)
        assert result.exit_code == 1
        assert f"{path}: " in _said(result)
        with pytest.raises(ConfigurationError, match=re.escape(f"{path}: ")):
            _built_by_the_builder(monkeypatch, sections)

    def test_every_problem_is_named_at_once_and_no_value_is(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError) as refused:
            _file(tmp_path, {"execution": {"max_concurrency": "hunter2"}, "http": {"graceful_shutdown_timeout_s": -5}})

        assert "execution.max_concurrency: " in str(refused.value)
        assert "http.graceful_shutdown_timeout_s: " in str(refused.value)
        assert "hunter2" not in str(refused.value)
        assert refused.value.__cause__ is None

    def test_a_refused_reload_leaves_the_running_configuration(self, tmp_path: Path) -> None:
        """T8."""
        _reload(tmp_path, {"execution": {"max_concurrency": 7}})

        with pytest.raises(ConfigurationError):
            _reload(tmp_path, {"execution": {"max_concurrency": 9}, "http": {"graceful_shutdown_timeout_s": 0}})

        assert get_concurrency_manager().global_limit == 7


class TestAnInterpolatedNumber:
    """In 2.x it is read as 2.41.0 read it, whichever path it comes by."""

    @on_every_path
    @pytest.mark.parametrize("key", LIMITS)
    @pytest.mark.parametrize(("value", "read"), [("8", 8), (" 8 ", 8), ("0", 0), ("1_000", 1000)])
    def test_int_reads_it_and_nothing_warns_even_under_strict(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: Any, key: str, value: str, read: int
    ) -> None:
        monkeypatch.setenv("A_NUMBER", value)
        monkeypatch.setenv("HANGAR_CONFIG_STRICT", "1")

        assert getattr(load(tmp_path, {"execution": {key: "${A_NUMBER}"}}).execution, key) == read
        assert _check(tmp_path, {"execution": {key: "${A_NUMBER}"}}).exit_code == 0

    @on_every_path
    def test_the_other_reading_of_max_response_bytes_holds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: Any
    ) -> None:
        monkeypatch.setenv("A_NUMBER", "5000")
        assert load(tmp_path, {"execution": {"max_response_bytes": "${A_NUMBER}"}}).execution.max_response_bytes == 5000

        monkeypatch.setenv("A_NUMBER", "1_000")  # int() reads it, this reader never did
        with pytest.raises(ConfigurationError, match=r"execution\.max_response_bytes: "):
            load(tmp_path, {"execution": {"max_response_bytes": "${A_NUMBER}"}})

    @on_every_path
    @pytest.mark.parametrize(
        "sections",
        [
            _tenant(burst="${A_NUMBER}"),
            {"resource_links": {"max_per_tenant": "${A_NUMBER}"}},
            {"http": {"graceful_shutdown_timeout_s": "${A_NUMBER}"}},
        ],
        ids=["tenant_limits", "resource_links", "http"],
    )
    def test_a_reader_that_refused_it_still_does(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: Any, sections: dict[str, Any]
    ) -> None:
        monkeypatch.setenv("A_NUMBER", "8")

        with pytest.raises(ConfigurationError, match="got str"):
            load(tmp_path, sections)

    def test_an_empty_one_is_still_no_limit_and_warns(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        with capture_logs() as logs:
            model = _file(tmp_path, {"execution": {"max_concurrency": "${NOT_SET_ANYWHERE:-}"}})

        assert model.execution.max_concurrency == 0
        assert [line["event"] for line in logs if line["log_level"] == "warning"] == ["invalid_config_value"]

    def test_config_check_names_every_variable_that_is_not_set(self, tmp_path: Path) -> None:
        sections = {
            "execution": {"max_concurrency": "${NOT_SET_A}", "typo": 1},
            "logging": {"file": "${NOT_SET_B}"},
        }

        result = _check(tmp_path, sections)

        assert result.exit_code == 1
        said = _said(result)
        assert "execution.max_concurrency: Required environment variable '${NOT_SET_A}'" in said
        assert "logging.file: Required environment variable '${NOT_SET_B}'" in said
        assert "execution.typo: unknown key" in said
        assert "valid integer" not in said, "the placeholder is not the value"


class TestWhatTheOtherSectionsReadStillWorksBesideTheModel:
    """The document a typed section travels with is the one the untyped readers had."""

    @on_every_path
    def test_a_variable_hangar_set_itself_is_not_the_operators(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: Any
    ) -> None:
        """`${VAR}` reads `operator_environ()`: Hangar's own gRPC default is no value the operator gave (#2488)."""
        name = grpc_fork.GRPC_FORK_SUPPORT_ENV
        monkeypatch.setenv(name, "0")
        monkeypatch.setattr(grpc_fork, "_set_by_hangar", True)
        with_default = {"execution": {"max_concurrency": f"${{{name}:-6}}"}}
        without = {"execution": {"max_concurrency": f"${{{name}}}"}}

        assert load(tmp_path, with_default).execution.max_concurrency == 6
        with pytest.raises(ConfigurationError, match=f"'\\${{{name}}}' is not set"):
            load(tmp_path, without)
        result = _check(tmp_path, without)
        assert result.exit_code == 1
        assert f"execution.max_concurrency: Required environment variable '${{{name}}}'" in _said(result)

        monkeypatch.setattr(grpc_fork, "_set_by_hangar", False)  # the operator's own 0
        assert load(tmp_path, without).execution.max_concurrency == 0

    PIN = {"structure": "a" * 64, "description": "b" * 64, "annotations": "c" * 64}

    def _servers(self, **projection: Any) -> dict[str, Any]:
        block = {"pins": {"add": self.PIN}, "tenant_overrides": {"tenant:a": {"description_changes": "refuse"}}}
        server = {"mode": "subprocess", "command": ["python"], "tool_projection": {**block, **projection}}
        return {"mcp_servers": {"m": server}, "execution": {"max_concurrency": 6}}

    @pytest.mark.parametrize("strict", ["", "1"], ids=["default", "strict"])
    def test_description_changes_and_three_digest_pins_are_applied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: str
    ) -> None:
        monkeypatch.setenv("HANGAR_CONFIG_STRICT", strict)
        monkeypatch.setenv("CHOICE", "record")
        document = self._servers(description_changes="${CHOICE}")

        assert _check(tmp_path, document).exit_code == 0
        for load in (
            lambda: load_configuration(_write(tmp_path / "c.yaml", document)),
            lambda: _reload(tmp_path, document),
        ):
            undo_applied_configuration()
            load()
            registry, pin = get_tool_projection_registry(), ToolDigest(tool_name="add", sha256="d" * 64)
            assert registry.pin_policy("m", pin, None).description_changes == "record"
            assert registry.pin_policy("m", pin, "tenant:a").description_changes == "refuse"
            assert get_concurrency_manager().global_limit == 6

    def test_a_wrong_description_changes_refuses_every_path(self, tmp_path: Path) -> None:
        document = self._servers(description_changes="recrod")

        assert "description_changes" in _said(_check(tmp_path, document))
        for load in (
            lambda: load_configuration(_write(tmp_path / "c.yaml", document)),
            lambda: _reload(tmp_path, document),
        ):
            with pytest.raises(ConfigurationError, match="description_changes"):
                load()


def test_a_file_limit_the_environment_overrides_is_not_a_reason_to_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.41.0 never looked at the file's value while `MCP_MAX_RESPONSE_BYTES` was set, so it started."""
    monkeypatch.setenv("MCP_MAX_RESPONSE_BYTES", "7000")

    with capture_logs() as logs:
        assert _file(tmp_path, {"execution": {"max_response_bytes": 0}}).execution.max_response_bytes is None

    assert [line["event"] for line in logs if line["log_level"] == "warning"] == ["invalid_config_value"]


class _Block(RefusingModel):
    on: Boolean | None = None
    limit: Annotated[int, Field(ge=0), reads_as(int)] | None = None
    credential: Secret | None = None


class _Document(ConfigModel):
    block: _Block | None = None
    on: Boolean = False


class TestTheSharedTypes:
    """What the next sections use, on a document of their own."""

    @pytest.fixture(autouse=True)
    def _document(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(model_build, "HangarConfigModel", _Document)

    @pytest.mark.parametrize("value", ["false", "False", "no", "off", "0", "true", "", 0, 1, None, []])
    def test_a_boolean_refuses_everything_else(self, value: Any) -> None:
        """T7."""
        built = build_config_model({"on": value})

        assert built.model is None
        assert [(p.path, p.refuses) for p in built.problems] == [("on", True)]

    def test_an_interpolated_boolean_is_refused(self) -> None:
        assert build_config_model({"on": "false"}, interpolated={("on",)}).model is None

    @pytest.mark.parametrize("value", [True, False])
    def test_a_yaml_boolean_is_read(self, value: bool) -> None:
        built = build_config_model({"on": value})

        assert built.model is not None
        assert built.model.on is value  # type: ignore[attr-defined]

    @pytest.mark.parametrize(
        ("block", "path"), [({"typo": 1}, "block.typo"), ({"limit": "5"}, "block.limit"), ({"on": "no"}, "block.on")]
    )
    def test_a_refusing_block_refuses_what_warns_elsewhere(self, block: dict[str, Any], path: str) -> None:
        built = build_config_model({"block": block})

        assert built.model is None
        assert [(p.path, p.refuses) for p in built.problems] == [(path, True)]

    def test_but_reads_an_interpolated_number_its_reader_read(self) -> None:
        built = build_config_model({"block": {"limit": "5"}}, interpolated={("block", "limit")})

        assert built.problems == ()
        assert built.model.block.limit == 5  # type: ignore[union-attr]

    def test_a_secret_is_in_no_repr_dump_or_problem(self) -> None:
        built = build_config_model({"block": {"credential": "hunter2"}})
        assert built.model.block.credential.get_secret_value() == "hunter2"  # type: ignore[union-attr]
        assert "hunter2" not in repr(built) + built.model.model_dump_json()  # type: ignore[union-attr]

        assert "12345" not in repr(build_config_model({"block": {"credential": 12345}}))


class TestTheNextSection:
    def test_a_typed_section_has_no_key_list_and_no_reader_of_the_dict(self) -> None:
        """No fallback: outside the model, a typed section is never looked up by name in the document."""
        typed = set(HangarConfigModel.model_fields)

        assert {name for name in typed if SECTIONS.get(name, "absent") is not None} == set()
        lookup = re.compile(r"config\w*(?:\.get\(|\[)[\"'](" + "|".join(sorted(typed)) + r")[\"']")
        package = ROOT / "src" / "mcp_hangar"
        readers = {
            str(path.relative_to(package)): lookup.findall(path.read_text(encoding="utf-8"))
            for path in package.rglob("*.py")
        }
        assert {name for name, found in readers.items() if found} == {
            "server/config_serializer.py",  # the exporter writes `execution` from the limits in force; it reads nothing
            "server/cli/services/client_import.py",  # reads and writes the operator's file as text, before any load
            "server/cli/services/smoke_test.py",
            "approvals/bootstrap.py",  # finds the plugins whose sub-models the model is built with
            # A server's own `http.headers`, not the section.
            "domain/value_objects/config.py",
            "infrastructure/launchers/http.py",
        }

    def test_a_copy_keeps_the_model(self, tmp_path: Path) -> None:
        loaded = load_configuration(_write(tmp_path / "c.yaml", {"http": {}}), load_servers=False)

        assert typed_config(copy.deepcopy(loaded)) == typed_config(loaded)


def _example_documents() -> dict[str, dict[str, Any]]:
    """Every Hangar configuration under `examples/`: whole files, and those a manifest carries as a string."""
    found: dict[str, dict[str, Any]] = {}

    def look(where: str, node: Any) -> None:
        if isinstance(node, dict) and "mcp_servers" in node:
            found[where] = node
        elif isinstance(node, dict):
            for key, value in node.items():
                look(f"{where}:{key}", value)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                look(f"{where}:{index}", value)
        elif isinstance(node, str) and "mcp_servers:" in node:
            look(where, yaml.safe_load(node))

    files = [ROOT / "config.yaml.example", *(ROOT / "examples").rglob("*.y*ml")]
    for path in files:
        for index, document in enumerate(yaml.safe_load_all(path.read_text(encoding="utf-8"))):
            look(f"{path.relative_to(ROOT)}#{index}", document)
    for path in (ROOT / "examples").rglob("*.md"):
        for index, block in enumerate(re.findall(r"```ya?ml\n(.*?)```", path.read_text(encoding="utf-8"), re.S)):
            if "mcp_servers:" in block:
                look(f"{path.relative_to(ROOT)}#{index}", yaml.safe_load(block))
    return found


EXAMPLES = _example_documents()


def test_the_examples_are_found() -> None:
    assert {
        "config.yaml.example#0",
        "examples/quickstart/config.yaml#0",
        "examples/otel-collector/config.yaml#0",
    } <= set(EXAMPLES)


@pytest.mark.parametrize("name", EXAMPLES)
def test_every_example_loads_and_the_model_has_nothing_to_say(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """T1, and under strict mode: what loads in 2.41.0 loads now, with no new warning."""
    for variable in re.findall(r"\$\{(\w+)", yaml.safe_dump(EXAMPLES[name])):
        monkeypatch.setenv(variable, "set-by-the-test")
    monkeypatch.setenv("HANGAR_CONFIG_STRICT", "1")

    with capture_logs() as logs:
        loaded = server_config.prepare_config(EXAMPLES[name], source=name)

    assert [line for line in logs if line["log_level"] == "warning"] == []
    typed = {key: EXAMPLES[name][key] for key in HangarConfigModel.model_fields if key in EXAMPLES[name]}
    assert typed_config(loaded).model_dump(mode="json", exclude_unset=True) == typed
