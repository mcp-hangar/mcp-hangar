"""A record's traceback is part of the record: redacted, cut and written on every sink (#2353).

Exception info used to reach the renderers untouched. The console renderer
formatted the traceback after both redaction processors had run, so its text
was never scrubbed, and the JSON renderer had nothing to format it from, so a
JSON record carried only ``"exc_info": true``. The shared chain now formats it
into ``exception`` before redaction, for structlog records and for foreign
stdlib records alike.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import structlog

from mcp_hangar.logging_config import LOG_FIELD_LENGTH_LIMIT_ENV, get_logger, setup_logging

GHP = "ghp_" + "a" * 36
REDACTED_LINE = "ValueError: bad token [REDACTED:github_pat]"


def _raise_and_log(how: str) -> None:
    try:
        raise ValueError(f"bad token {GHP}")
    except ValueError:
        if how == "exception":
            get_logger("traceback_probe").exception("probe_failed")
        elif how == "exc_info":
            get_logger("traceback_probe").error("probe_failed", exc_info=True)
        else:  # a stdlib record from another library, through foreign_pre_chain
            logging.getLogger("uvicorn.error").exception("probe_failed")


Sinks = Callable[..., tuple[str, str]]


@pytest.fixture
def sinks(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> Iterator[Sinks]:
    """Set up logging with a log file, run ``how``, and return (stderr, file text)."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    saved_config = structlog.get_config()

    def _run(how: str, *, json_format: bool) -> tuple[str, str]:
        log_file = tmp_path / "hangar.log"
        setup_logging(level="INFO", json_format=json_format, log_file=str(log_file))
        capsys.readouterr()
        _raise_and_log(how)
        return capsys.readouterr().err, log_file.read_text(encoding="utf-8")

    yield _run
    structlog.configure(**saved_config)
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def _last_json(text: str) -> dict[str, Any]:
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")][-1]


HOWS = ["exception", "exc_info", "foreign"]


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("json_format", [True, False], ids=["json", "console"])
def test_a_token_in_the_exception_message_is_redacted_on_every_sink(sinks: Sinks, how: str, json_format: bool) -> None:
    err, written = sinks(how, json_format=json_format)

    assert GHP not in err
    assert GHP not in written
    assert REDACTED_LINE in err
    assert REDACTED_LINE in written


@pytest.mark.parametrize("how", HOWS)
def test_a_json_record_carries_the_formatted_traceback(sinks: Sinks, how: str) -> None:
    err, written = sinks(how, json_format=True)

    for record in (_last_json(err), _last_json(written)):
        assert record["event"] == "probe_failed"
        assert record["exception"].startswith("Traceback (most recent call last):")
        assert record["exception"].rstrip().endswith(REDACTED_LINE)
        assert "exc_info" not in record


@pytest.mark.parametrize("how", HOWS)
def test_the_console_prints_the_traceback_after_the_line(sinks: Sinks, how: str) -> None:
    err, _ = sinks(how, json_format=False)

    head, _, traceback = err.partition("\nTraceback (most recent call last):\n")
    assert "probe_failed" in head
    assert traceback.rstrip().endswith(REDACTED_LINE)


def test_a_long_traceback_is_cut_at_the_field_limit(sinks: Sinks, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(LOG_FIELD_LENGTH_LIMIT_ENV, "120")

    err, written = sinks("exception", json_format=True)

    for record in (_last_json(err), _last_json(written)):
        assert len(record["exception"]) <= 120
        assert "[truncated " in record["exception"]
