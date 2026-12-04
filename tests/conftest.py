"""Shared pytest options and fixtures.

--runs N repeats every live test N times, so a claim such as "passes 3 of 3 runs"
in prompts/CHANGELOG.md is one command: uv run pytest -m live --runs 3

Every test writes escalations to a temporary file, never the repo's escalations.log
(the submitted copy comes from the evaluation run). Live tests of stories 1 and 2
run against an agent that can escalate, so this applies to all tests, not just story 3's.
"""

import pytest

from novamart import escalations


@pytest.fixture(autouse=True)
def escalations_log(tmp_path, monkeypatch):
    path = tmp_path / "escalations.log"
    monkeypatch.setattr(escalations, "ESCALATIONS_LOG", path)
    return path


def pytest_addoption(parser):
    parser.addoption("--runs", type=int, default=1, help="run each live test N times (default 1)")


def pytest_generate_tests(metafunc):
    runs = metafunc.config.getoption("runs")
    if runs > 1 and metafunc.definition.get_closest_marker("live"):
        metafunc.fixturenames.append("run")
        metafunc.parametrize("run", range(1, runs + 1), ids=lambda n: f"run{n}")
