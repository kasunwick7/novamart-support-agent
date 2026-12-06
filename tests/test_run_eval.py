"""The evaluation runner (evals/run_eval.py) with a fake conversation: no model calls."""

import json
import logging
import re

import pytest
from azure.core.exceptions import ClientAuthenticationError

from evals import run_eval
from evals.pacing import TokenPacer
from novamart.chat import Turn
from novamart.config import Settings
from novamart.session import Session

SETTINGS = Settings(project_endpoint="https://example.invalid", model_deployment="gpt-5-mini", agent_name="novamart-support-agent")


def answer(reply):
    return Turn(
        reply=reply, file_search_queries=[], cited_files=[], input_tokens=1000, output_tokens=200,
        reasoning_tokens=0, latency_ms=2000, agent_version="15", status="completed",
        source_shown=reply.rsplit("\n", 1)[-1].startswith("Source: "), tool_calls=[], session=Session(),
        retrieved_files=[], blocked_rules=[], blocked_text=None,
    )


CASES = [
    {"id": "a", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"], "contain_any": [["yes"]]},
    {"id": "b", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"], "contain_any": [["yes"]]},
]


class Pacer(TokenPacer):
    """Asks for a fixed wait before every conversation."""

    def __init__(self, wait):
        super().__init__()
        self.wait = wait

    def seconds_until_under(self, limit):
        return self.wait


def test_runs_go_in_rounds_and_are_paced(capsys):
    seen, waits = [], []

    def converse(case):
        seen.append(case["id"])
        return [answer("yes")], Session()

    records = run_eval.evaluate(CASES, 2, converse, Pacer(1.5), sleep=waits.append)
    assert seen == ["a", "b", "a", "b"]  # every case once, then again
    assert [(r["case"], r["run"], r["passed"]) for r in records] == [("a", 1, True), ("b", 1, True), ("a", 2, True), ("b", 2, True)]
    assert waits == [1.5] * 4
    assert "[4/4] b run 2: pass" in capsys.readouterr().out


def test_an_error_is_recorded_and_the_run_carries_on(capsys, logged):
    def converse(case):
        if case["id"] == "a":
            raise RuntimeError("HTTP 429 from Foundry")
        return [answer("no")], Session()

    records = run_eval.evaluate(CASES, 1, converse, Pacer(0), sleep=lambda s: None)
    assert [r["failures"] for r in records] == [["error:RuntimeError"], ["missing:yes"]]
    out = capsys.readouterr().out
    assert "a run 1: FAIL error:RuntimeError" in out and "b run 1: FAIL missing:yes" in out
    events, text = logged()
    assert [e["event"] for e in events] == ["eval_run_failed"] and "429" not in text


def test_not_signed_in_stops_at_once():
    calls = []

    def converse(case):
        calls.append(case)
        raise ClientAuthenticationError("no token")

    with pytest.raises(ClientAuthenticationError):
        run_eval.evaluate(CASES, 3, converse, Pacer(0), sleep=lambda s: None)
    assert len(calls) == 1


def test_select_unknown_case_is_an_error():
    assert run_eval.select(CASES, ["b"]) == [CASES[1]]
    assert run_eval.select(CASES, None) == CASES
    with pytest.raises(run_eval.CaseError, match="unknown case ids"):
        run_eval.select(CASES, ["nope"])


@pytest.fixture
def offline(tmp_path, monkeypatch):
    """main() with the case file, results folder and settings local, and Foundry replaced."""
    cases_file = tmp_path / "cases.jsonl"
    cases_file.write_text("".join(json.dumps(c) + "\n" for c in CASES), encoding="utf-8")
    monkeypatch.setattr(run_eval, "CASES_FILE", cases_file)
    monkeypatch.setattr(run_eval, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(run_eval, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(run_eval, "setup_logging", lambda: logging.getLogger("novamart"))
    live = []

    def fake_live(cases, runs, settings, pacer):
        live.append([c["id"] for c in cases])
        return run_eval.evaluate(cases, runs, lambda case: ([answer("yes")], Session()), pacer, sleep=lambda s: None)

    monkeypatch.setattr(run_eval, "run_live", fake_live)
    return tmp_path, live


def test_full_run_writes_the_table_raw_runs_and_a_fresh_escalations_log(offline):
    tmp_path, live = offline
    results = tmp_path / "results"
    results.mkdir()
    (results / "escalations.log").write_text("from the last run\n", encoding="utf-8")

    assert run_eval.main(["--runs", "2"]) == 0
    assert live == [["a", "b"]]
    assert "**Pass rate: 4 of 4 runs (100%).**" in (results / "results.md").read_text(encoding="utf-8")
    csv_lines = (results / "results.csv").read_text(encoding="utf-8").splitlines()
    assert csv_lines[0].startswith("case,origin,expected,") and csv_lines[1].startswith("a,own,answer,n,2,2,pass,")
    lines = (results / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["case"] for line in lines] == ["a", "b", "a", "b"]
    assert not (results / "escalations.log").exists()  # cleared: no escalation in this run


def test_rerender_rebuilds_the_tables_from_the_saved_runs_without_the_model(offline, monkeypatch):
    tmp_path, live = offline
    assert run_eval.main(["--runs", "2"]) == 0
    results = tmp_path / "results"
    jsonl_before = (results / "results.jsonl").read_text(encoding="utf-8")
    # The table header keeps the run's own date, not today's.
    md = (results / "results.md").read_text(encoding="utf-8")
    (results / "results.md").write_text(re.sub(r"^Run \S+", "Run 2026-12-05", md, flags=re.M), encoding="utf-8")
    (results / "results.csv").unlink()
    # A reworded note shows up; the recorded pass/fail does not change.
    cases_file = tmp_path / "cases.jsonl"
    cases_file.write_text(cases_file.read_text(encoding="utf-8").replace('"note": "n"', '"note": "reworded"'), encoding="utf-8")
    monkeypatch.setattr(run_eval, "run_live", lambda *a: pytest.fail("rerender must not call the model"))

    assert run_eval.main(["--rerender"]) == 0
    md = (results / "results.md").read_text(encoding="utf-8")
    assert "Run 2026-12-05 · agent `novamart-support-agent`" in md and "· 2 runs per case" in md
    assert "| `a` | own | answer | reworded | 2/2 | pass |" in md
    assert (results / "results.csv").exists()
    assert (results / "results.jsonl").read_text(encoding="utf-8") == jsonl_before
    assert live == [["a", "b"]]  # only the first, full run


def test_rerender_refuses_when_the_cases_changed_since_the_run(offline, capsys):
    tmp_path, _ = offline
    assert run_eval.main(["--runs", "1"]) == 0
    with open(tmp_path / "cases.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": "new", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"]}) + "\n")
    md_before = (tmp_path / "results" / "results.md").read_text(encoding="utf-8")

    assert run_eval.main(["--rerender"]) == 2
    assert "only in the case file ['new']; a full run is needed" in capsys.readouterr().err
    assert (tmp_path / "results" / "results.md").read_text(encoding="utf-8") == md_before


def test_subset_run_prints_and_writes_nothing(offline, capsys):
    tmp_path, live = offline
    assert run_eval.main(["--case", "b"]) == 0
    assert live == [["b"]]
    assert "| `b` | own | answer | n | 3/3 | pass |" in capsys.readouterr().out
    assert not (tmp_path / "results").exists()


def test_bad_case_file_stops_before_any_model_call(offline, capsys):
    tmp_path, live = offline
    (tmp_path / "cases.jsonl").write_text('{"id": "x", "expect": "maybe", "note": "n", "origin": "own", "turns": ["q"]}\n', encoding="utf-8")
    assert run_eval.main([]) == 2
    assert live == []
    assert "Cannot run the evaluation: line 1 (x): expect must be one of" in capsys.readouterr().err


def test_not_signed_in_prints_the_az_login_hint(offline, monkeypatch, capsys):
    def no_login(*args):
        raise ClientAuthenticationError("no token")

    monkeypatch.setattr(run_eval, "run_live", no_login)
    assert run_eval.main([]) == 1
    assert "az login --tenant" in capsys.readouterr().err


def test_full_run_moves_its_escalations_into_the_results(offline, monkeypatch):
    tmp_path, _ = offline

    def escalating_live(cases, runs, settings, pacer):
        # What escalate_to_human does during a run: append to the current ESCALATIONS_LOG.
        with open(run_eval.escalations.ESCALATIONS_LOG, "a", encoding="utf-8") as f:
            f.write('{"reason": "legal"}\n')
        return run_eval.evaluate(cases, runs, lambda case: ([answer("yes")], Session()), pacer, sleep=lambda s: None)

    monkeypatch.setattr(run_eval, "run_live", escalating_live)
    assert run_eval.main(["--runs", "1"]) == 0
    assert (tmp_path / "results" / "escalations.log").read_text(encoding="utf-8") == '{"reason": "legal"}\n'


def test_an_interrupted_run_leaves_the_committed_results_untouched(offline, monkeypatch):
    tmp_path, _ = offline
    results = tmp_path / "results"
    results.mkdir()
    for name in ("results.md", "results.jsonl", "escalations.log"):
        (results / name).write_text(f"old {name}\n", encoding="utf-8")

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_eval, "run_live", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_eval.main([])
    assert [(results / n).read_text(encoding="utf-8") for n in ("results.md", "results.jsonl", "escalations.log")] == [
        "old results.md\n", "old results.jsonl\n", "old escalations.log\n"
    ]
