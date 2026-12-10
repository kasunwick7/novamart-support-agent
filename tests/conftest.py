"""Shared pytest options and fixtures.

--runs N repeats every live test N times, so a claim such as "passes 3 of 3 runs"
in prompts/CHANGELOG.md is one command: uv run pytest -m live --runs 3

Live tests are paced to the deployment's token limit (evals/pacing.py): each
one starts only when the last minute spent at most --pace-tokens tokens.

Every test writes escalations and cancellations to temporary files, never the repo's logs
(the submitted copy comes from the evaluation run). Live tests of stories 1 and 2
run against an agent that can escalate, so this applies to all tests, not just story 3's.
"""

import json
import logging
import time

import pytest
from evals.pacing import TokenPacer

from novamart import cancellations, escalations, retry
from novamart.logging_setup import LOGGER_NAME, JsonFormatter


@pytest.fixture(autouse=True)
def escalations_log(tmp_path, monkeypatch):
    path = tmp_path / "escalations.log"
    monkeypatch.setattr(escalations, "ESCALATIONS_LOG", path)
    return path


@pytest.fixture(autouse=True)
def cancellations_log(tmp_path, monkeypatch):
    path = tmp_path / "cancellations.log"
    monkeypatch.setattr(cancellations, "CANCELLATIONS_LOG", path)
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


# The deployment allows 20,000 tokens a minute; a turn uses about 5,000-8,000.
# Starting a test only at 8,000 or less leaves room for about two turns before
# Azure would answer 429 (and retry.py's Retry-After waits cover the rest).
DEFAULT_PACE_TOKENS = 8000
PACER = pytest.StashKey[TokenPacer]()


@pytest.fixture(scope="session")
def token_pacer(pytestconfig):
    """One pacer for the run, listening to the novamart logger's token counts."""
    pacer = TokenPacer()
    logger = logging.getLogger(LOGGER_NAME)
    old_level = logger.level
    logger.addHandler(pacer)
    logger.setLevel(logging.INFO)  # turn_completed is INFO; the default level would drop it
    pytestconfig.stash[PACER] = pacer
    yield pacer
    logger.removeHandler(pacer)
    logger.setLevel(old_level)


@pytest.fixture(autouse=True)
def pace_live_tests(request):
    """Before each live test, wait until the last minute's tokens leave room for it."""
    if not request.node.get_closest_marker("live"):
        return
    pacer = request.getfixturevalue("token_pacer")
    wait = pacer.seconds_until_under(request.config.getoption("pace_tokens"))
    if wait:
        pacer.total_wait_s += wait
        time.sleep(wait)


def pytest_terminal_summary(terminalreporter, config):
    pacer = config.stash.get(PACER, None)
    if pacer is not None:
        terminalreporter.write_line(f"live tests paced to the token limit: waited {pacer.total_wait_s:.0f} s in total")


def pytest_addoption(parser):
    parser.addoption("--runs", type=int, default=1, help="run each live test N times (default 1)")
    parser.addoption(
        "--pace-tokens",
        type=int,
        default=DEFAULT_PACE_TOKENS,
        help=f"start each live test only when the last minute spent at most this many tokens (default {DEFAULT_PACE_TOKENS})",
    )


def pytest_generate_tests(metafunc):
    runs = metafunc.config.getoption("runs")
    if runs > 1 and metafunc.definition.get_closest_marker("live"):
        metafunc.fixturenames.append("run")
        metafunc.parametrize("run", range(1, runs + 1), ids=lambda n: f"run{n}")
