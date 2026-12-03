"""A log call below the configured level is dropped before secret redaction runs (#2344).

`_redact_secret_values` runs about twenty patterns over every string in a record.
Before the fix it ran for every call, also for the `debug` lines that stdlib
`logging` then discarded, so `MCP_LOG_LEVEL=ERROR` paid nearly the full price
of `INFO` (#2311). The other half of the contract matters as much: every record
that is written is still redacted, on every sink `setup_logging` attaches.

The redaction processor is replaced by a recording wrapper before
`setup_logging` builds the chain, so these tests see which records reached it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import structlog

from mcp_hangar import logging_config
from mcp_hangar.logging_config import get_logger, setup_logging

AWS = "AKIAIOSFODNN7EXAMPLE"
GHP = "ghp_" + "a" * 36
JWT = "eyJ" + "a" * 60 + "." + "b" * 60

LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def _call(logger: Any, method: str, event: str, **fields: Any) -> None:
    """Log ``event`` through one of the bound logger's level methods."""
    if method == "log":
        logger.log(logging.INFO, event, **fields)
    elif method == "exception":
        try:
            raise ValueError("probe failure")
        except ValueError:
            logger.exception(event, **fields)
    else:
        getattr(logger, method)(event, **fields)


#: Each level method and the stdlib level it logs at.
METHODS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "log": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "exception": logging.ERROR,
    "critical": logging.CRITICAL,
    "fatal": logging.CRITICAL,
}


Setup = Callable[..., list[str]]


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch) -> Iterator[Setup]:
    """Run `setup_logging` with a recording redaction processor; return what it saw.

    Restores the process-global logging state afterwards, the way
    `test_structlog.isolated_logging` does, never with `reset_defaults()`.
    """
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    saved_config = structlog.get_config()
    saved_levels = {name: logging.getLogger(name).level for name in ("chatty", "quiet")}
    real = logging_config._redact_secret_values

    def _setup(**kwargs: Any) -> list[str]:
        seen: list[str] = []

        def recording(logger: Any, method_name: str, event_dict: Any) -> Any:
            seen.append(str(event_dict.get("event")))
            return real(logger, method_name, event_dict)

        monkeypatch.setattr(logging_config, "_redact_secret_values", recording)
        setup_logging(**kwargs)
        return seen

    yield _setup
    structlog.configure(**saved_config)
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)
    for name, level in saved_levels.items():
        logging.getLogger(name).setLevel(level)


def _json_lines(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


class TestBelowTheLevel:
    @pytest.mark.parametrize("level", LEVELS)
    @pytest.mark.parametrize("method", list(METHODS))
    def test_only_a_record_at_or_above_the_level_reaches_redaction(
        self, pipeline: Setup, capsys: pytest.CaptureFixture[str], level: str, method: str
    ) -> None:
        seen = pipeline(level=level, json_format=True)
        capsys.readouterr()
        event = f"probe_{method}"

        _call(get_logger("level_probe"), method, event, token_value=GHP)

        err = capsys.readouterr().err
        if METHODS[method] >= logging.getLevelName(level):
            assert seen.count(event) == 1
            assert [line["event"] for line in _json_lines(err)] == [event]
            assert GHP not in err
        else:
            assert event not in seen
            assert event not in err

    def test_a_raised_root_level_takes_effect_at_once(
        self, pipeline: Setup, capsys: pytest.CaptureFixture[str]
    ) -> None:
        seen = pipeline(level="ERROR", json_format=True)
        logger = get_logger("runtime_probe")  # one logger across the changes, cached after its first use

        logger.info("while_error")
        logging.getLogger().setLevel(logging.INFO)
        logger.info("while_info", token_value=GHP)
        logging.getLogger().setLevel(logging.ERROR)
        logger.info("error_again")

        err = capsys.readouterr().err
        assert seen == ["while_info"]
        assert [line["event"] for line in _json_lines(err)] == ["while_info"]
        assert GHP not in err

    def test_a_logger_with_its_own_level_is_filtered_by_that_level(
        self, pipeline: Setup, capsys: pytest.CaptureFixture[str]
    ) -> None:
        seen = pipeline(level="INFO", json_format=True)
        logging.getLogger("chatty").setLevel(logging.DEBUG)
        logging.getLogger("quiet").setLevel(logging.ERROR)

        get_logger("chatty").debug("chatty_debug", token_value=GHP)
        get_logger("quiet").warning("quiet_warning")
        get_logger("uvicorn.error").info("uvicorn_info")  # setup_logging holds uvicorn at WARNING
        get_logger("uvicorn.error").warning("uvicorn_warning", token_value=GHP)

        err = capsys.readouterr().err
        assert seen == ["chatty_debug", "uvicorn_warning"]
        assert [line["event"] for line in _json_lines(err)] == ["chatty_debug", "uvicorn_warning"]
        assert GHP not in err


class TestAnEmittedRecordIsStillRedacted:
    """Pins today's output for written records, on each sink `setup_logging` attaches."""

    @pytest.mark.parametrize("json_format", [True, False], ids=["json", "console"])
    def test_on_stderr_and_in_the_log_file(
        self, pipeline: Setup, capsys: pytest.CaptureFixture[str], tmp_path: Path, json_format: bool
    ) -> None:
        log_file = tmp_path / "hangar.log"
        seen = pipeline(level="INFO", json_format=json_format, log_file=str(log_file))
        capsys.readouterr()

        get_logger("emitted_probe").warning(
            f"upstream rejected {GHP}",
            config={"github": GHP, "note": "safe text"},
            tokens=[JWT, "not-a-secret"],
            aws=AWS,
            password="hunter2",
        )

        err = capsys.readouterr().err
        written = log_file.read_text(encoding="utf-8")
        assert seen == [f"upstream rejected {GHP}"]
        for text in (err, written):
            for secret in (GHP, JWT, AWS, "hunter2"):
                assert secret not in text
        record = _json_lines(written)[-1]  # the file is JSON whatever the console renders
        assert record["event"] == "upstream rejected [REDACTED:github_pat]"
        assert record["config"] == {"github": "[REDACTED:github_pat]", "note": "safe text"}
        assert record["tokens"] == ["[REDACTED:jwt_token]", "not-a-secret"]
        assert record["aws"] == "[REDACTED:aws_access_key]"
        assert record["password"] == "[REDACTED]"
        assert record["level"] == "warning"
        if json_format:
            assert _json_lines(err)[-1] == record

    def test_a_foreign_stdlib_record_is_redacted_through_the_pre_chain(
        self, pipeline: Setup, capsys: pytest.CaptureFixture[str]
    ) -> None:
        seen = pipeline(level="INFO", json_format=True)
        capsys.readouterr()

        logging.getLogger("uvicorn.error").info("suppressed %s", GHP)
        logging.getLogger("uvicorn.error").warning("bad header %s", GHP)

        err = capsys.readouterr().err
        assert seen == ["bad header " + GHP]  # what the pre-chain received, before redaction
        assert [line["event"] for line in _json_lines(err)] == ["bad header [REDACTED:github_pat]"]
        assert GHP not in err
