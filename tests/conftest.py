"""Shared pytest options.

--runs N repeats every live test N times, so a claim such as "passes 3 of 3 runs"
in prompts/CHANGELOG.md is one command: uv run pytest -m live --runs 3
"""


def pytest_addoption(parser):
    parser.addoption("--runs", type=int, default=1, help="run each live test N times (default 1)")


def pytest_generate_tests(metafunc):
    runs = metafunc.config.getoption("runs")
    if runs > 1 and metafunc.definition.get_closest_marker("live"):
        metafunc.fixturenames.append("run")
        metafunc.parametrize("run", range(1, runs + 1), ids=lambda n: f"run{n}")
