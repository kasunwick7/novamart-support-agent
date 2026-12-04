"""Shared pytest options and fixtures.

--runs N repeats every live test N times, so a claim such as "passes 3 of 3 runs"
in prompts/CHANGELOG.md is one command: uv run pytest -m live --runs 3

Every test writes escalations to a temporary file, never the repo's escalations.log
(the submitted copy comes from the evaluation run). Live tests of stories 1 and 2
run against an agent that can escalate, so this applies to all tests, not just story 3's.
"""

import json
import logging

import pytest

from novamart import escalations, retry
from novamart.logging_setup import LOGGER_NAME, JsonFormatter


@pytest.fixture(autouse=True)
def escalations_log(tmp_path, monkeypatch):
    path = tmp_path / "escalations.log"
    monkeypatch.setattr(escalations, "ESCALATIONS_LOG", path)
    return path


@pytest.fixture(autouse=True)
def retry_waits(request, monkeypatch):
    """Retries never really sleep in unit tests; the waits asked for are recorded here.

    Live tests keep the real sleep: against Foundry, a 429 needs the actual backoff.
    """
    waits: list[float] = []
    if not request.node.get_closest_marker("live"):
        monkeypatch.setattr(retry, "sleep", waits.append)
    return waits


@pytest.fixture
def logged(tmp_path):
    """Capture the JSON log for one test. logged() returns (events, raw text) so far.

    The raw text is what lands on disk, so tests can check that something never
    appears in it at all (an email, a customer message).
    """
    log_file = tmp_path / "captured.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(LOGGER_NAME)
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    def read():
        handler.flush()
        text = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
        return [json.loads(line) for line in text.splitlines()], text

    yield read
    logger.removeHandler(handler)
    logger.setLevel(old_level)
    handler.close()


def pytest_addoption(parser):
    parser.addoption("--runs", type=int, default=1, help="run each live test N times (default 1)")


def pytest_generate_tests(metafunc):
    runs = metafunc.config.getoption("runs")
    if runs > 1 and metafunc.definition.get_closest_marker("live"):
        metafunc.fixturenames.append("run")
        metafunc.parametrize("run", range(1, runs + 1), ids=lambda n: f"run{n}")
