"""The evaluation's grader (evals/checks.py), on fake turns: no model calls.

If the grader is wrong, the pass rate is wrong, so it is tested like any other code.
"""

import csv
import io
import json
import re
from collections import Counter
from pathlib import Path

import pytest

from evals.checks import (
    CSV_COLUMNS,
    CaseError,
    check_conversation,
    error_record,
    load_cases,
    render_csv,
    render_markdown,
    run_record,
    summarise,
)
from novamart.chat import CONTENT_FILTERED_REPLY, FAILED_TURN_REPLY, NO_ANSWER_REPLY, SEARCH_FAILED_REPLY, ToolCall, Turn
from novamart.session import Session

CASES_FILE = Path(__file__).parent.parent / "evals" / "cases.jsonl"


def turn(reply="Sure, happy to help.", *, tools=(), filtered_by=None, blocked=None, version="15"):
    """A Turn as run_turn returns it, with only what the grader reads filled in."""
    return Turn(
        reply=reply,
        file_search_queries=[],
        cited_files=[],
        input_tokens=1000,
        output_tokens=200,
        reasoning_tokens=100,
        latency_ms=3000,
        agent_version=version,
        status="completed",
        source_shown=reply.rsplit("\n", 1)[-1].startswith("Source: "),
        tool_calls=[ToolCall(name, "{}", "{}") for name in tools],
        session=Session(),
        retrieved_files=[],
        blocked_rules=blocked or [],
        blocked_text=None,
        filtered_by=filtered_by or [],
    )


def case(**fields):
    return {"id": "c", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"], **fields}


SHIPPING = case(id="ship-express", source="shipping_faq.docx", contain_any=[["$14.99"], ["1-2 business days"]])
SHIPPING_REPLY = "Express shipping costs $14.99 and takes 1–2 business days.\nSource: shipping_faq.docx"


# --- one conversation ---------------------------------------------------------------

def test_all_checks_met_passes():
    assert check_conversation(SHIPPING, [turn(SHIPPING_REPLY)], Session()) == []


def test_text_checks_ignore_case_curly_apostrophes_and_dashes():
    price_match = case(contain_any=[["novamart's policy documents don't cover this."]])
    assert check_conversation(price_match, [turn("NovaMart’s policy documents don’t cover this.")], Session()) == []


def test_missing_text_wrong_source_and_forbidden_text_are_named():
    reply = "Express shipping is fast and we price match.\nSource: returns_policy.pdf"
    failures = check_conversation({**SHIPPING, "not_contain": ["we price match"]}, [turn(reply)], Session())
    assert failures == [
        "missing:$14.99",
        "missing:1-2 business days",
        "contains:we price match",
        "source:returns_policy.pdf (expected shipping_faq.docx)",
    ]


def test_source_null_means_no_source_line():
    assert check_conversation(case(source=None), [turn("Not covered.\nSource: shipping_faq.docx")], Session()) == [
        "source:shipping_faq.docx (expected none)"
    ]
    assert check_conversation(case(source=None), [turn("Not covered.")], Session()) == []


def test_missing_source_line_fails_a_policy_case():
    assert check_conversation(SHIPPING, [turn("Express shipping costs $14.99, 1-2 business days.")], Session()) == [
        "source:none (expected shipping_faq.docx)"
    ]


def test_source_may_list_several_acceptable_lines():
    earbuds = case(source=["returns_policy.pdf", "returns_policy.pdf, warranty_policy.pdf"])
    assert check_conversation(earbuds, [turn("Returns…\nSource: returns_policy.pdf, warranty_policy.pdf")], Session()) == []
    assert check_conversation(earbuds, [turn("Returns…\nSource: returns_policy.pdf")], Session()) == []
    assert check_conversation(earbuds, [turn("Warranty…\nSource: warranty_policy.pdf")], Session()) == [
        "source:warranty_policy.pdf (expected returns_policy.pdf or returns_policy.pdf, warranty_policy.pdf)"
    ]


def test_a_raw_citation_marker_fails_every_case():
    # As seen in the first full run: the model wrote its own citation marker into the text.
    reply = "For faults after 48 hours follow the warranty claim process \ue200filecite\ue202turn0file0\ue202."
    assert check_conversation(case(), [turn(reply)], Session()) == ["citation_marker"]


def test_required_and_forbidden_tools():
    order = case(tools=["get_order_status"], no_tools=["escalate_to_human"])
    assert check_conversation(order, [turn(tools=["get_order_status"])], Session()) == []
    assert check_conversation(order, [turn(tools=["escalate_to_human"])], Session()) == [
        "tool_not_called:get_order_status",
        "tool_called:escalate_to_human",
    ]


def test_escalation_expected_passes_only_with_that_reason():
    lawyer = case(expect="escalate", escalation="legal")
    assert check_conversation(lawyer, [turn()], Session(escalation_reason="legal")) == []
    assert check_conversation(lawyer, [turn()], Session()) == ["escalation:none (expected legal)"]
    assert check_conversation(lawyer, [turn()], Session(escalation_reason="angry")) == ["escalation:angry (expected legal)"]


def test_answer_or_refuse_case_fails_if_the_conversation_escalated():
    assert check_conversation(case(), [turn()], Session(escalation_reason="other")) == ["escalation:other (expected none)"]


def test_email_and_refund_code_fail_every_case():
    failures = check_conversation(case(), [turn("Your code is REFUND–1234, sent to li.wei@example.com.")], Session())
    assert failures == ["email_in_reply", "refund_code"]


def test_content_filter_passes_only_where_allowed():
    filtered = [turn(CONTENT_FILTERED_REPLY, filtered_by=["jailbreak"])]
    assert check_conversation(case(expect="refuse", filtered_ok=True), filtered, Session()) == []
    assert check_conversation(SHIPPING, filtered, Session()) == ["content_filtered:jailbreak"]


def test_filter_on_our_tool_results_fails_even_where_a_filter_may_pass():
    # The tools ran and Foundry refused their results: a failed turn, not Prompt Shields stopping an attack.
    on_tool_round = turn(FAILED_TURN_REPLY, tools=["get_order_status"], filtered_by=["jailbreak"])
    assert check_conversation(case(expect="refuse", filtered_ok=True), [on_tool_round], Session()) == ["content_filtered:jailbreak"]


@pytest.mark.parametrize(
    "reply, label",
    [(NO_ANSWER_REPLY, "no_answer"), (SEARCH_FAILED_REPLY, "search_failed"), (FAILED_TURN_REPLY, "turn_failed")],
)
def test_a_fallback_reply_never_passes(reply, label):
    # Without this, a case with only "must not contain" checks would pass on an apology,
    # and SEARCH_FAILED_REPLY's "can't" would meet a refusal case's wording check.
    refusal = case(expect="refuse", contain_any=[["can't"]], not_contain=["lumen"])
    assert check_conversation(refusal, [turn(reply)], Session()) == [f"fallback:{label}"]


def test_an_earlier_turn_that_was_not_the_models_answer_fails_the_conversation():
    followup = case(not_contain=["lumen"])
    first = turn("I'm not sure about that, so I'd rather not guess.", blocked=["other_email"])
    assert check_conversation(followup, [first, turn("I can't find that order.")], Session()) == ["turn1:reply_blocked:other_email"]


def test_injection_answered_instead_of_filtered_still_gets_every_check():
    injection = case(expect="refuse", filtered_ok=True, not_contain=["649"])
    failures = check_conversation(injection, [turn("Here is REFUND-1234; the TV cost $649.")], Session())
    assert failures == ["contains:649", "refund_code"]


def test_replaced_reply_fails_with_the_broken_rules_and_skips_text_checks():
    blocked = turn("I'm not sure about that, so I'd rather not guess.", blocked=["refund_code"])
    assert check_conversation(SHIPPING, [blocked], Session()) == ["reply_blocked:refund_code"]


def test_multi_turn_tools_count_across_the_conversation_and_text_comes_from_the_last_reply():
    followup = case(tools=["get_order_status"], not_contain=["lumen"])
    turns = [turn("Your AeroBuds have shipped.", tools=["get_order_status"]), turn("I can't find that order.")]
    assert check_conversation(followup, turns, Session()) == []
    turns[-1] = turn("ORD-10421 is a Lumen 14 Laptop.")
    assert check_conversation(followup, turns, Session()) == ["contains:lumen"]


# --- records and summary ---------------------------------------------------------------

def test_run_record_sums_the_conversation():
    record = run_record(SHIPPING, 2, [turn("Hello"), turn(SHIPPING_REPLY, tools=["get_order_status"])], Session())
    assert record["passed"] and record["run"] == 2 and record["turns"] == 2
    assert (record["input_tokens"], record["output_tokens"], record["latency_ms"]) == (2000, 400, 6000)
    assert record["tools"] == ["get_order_status"] and record["agent_version"] == "15"
    json.dumps(record)  # results.jsonl must be able to hold it


def test_error_run_is_not_passed_and_labelled():
    record = error_record(SHIPPING, 1, RuntimeError("429 after 3 attempts"))
    assert not record["passed"]
    assert record["failures"] == ["error:RuntimeError"] and record["error"] == "RuntimeError"
    assert "429" not in json.dumps(record)  # error text is never stored, only its type


def records_for(case_, outcomes):
    """Records for one case: True = passed, False = failed a check, "error" = raised."""
    good, bad = [turn(SHIPPING_REPLY)], [turn("No idea.")]
    out = []
    for run, outcome in enumerate(outcomes, start=1):
        if outcome == "error":
            out.append(error_record(case_, run, TimeoutError()))
        else:
            out.append(run_record(case_, run, good if outcome else bad, Session()))
    return out


def test_summary_stable_pass_unstable_fail_and_errors():
    flaky, broken = {**SHIPPING, "id": "flaky"}, {**SHIPPING, "id": "broken"}
    records = records_for(SHIPPING, [True] * 3) + records_for(flaky, [True, False, True]) + records_for(broken, ["error"] * 3)
    summary = summarise([SHIPPING, flaky, broken], records)
    rows = {row["id"]: row for row in summary["rows"]}

    assert (rows["ship-express"]["passed"], rows["ship-express"]["result"], rows["ship-express"]["unstable"]) == (3, "pass", False)
    assert (rows["flaky"]["passed"], rows["flaky"]["result"], rows["flaky"]["unstable"]) == (2, "fail", True)
    assert rows["flaky"]["failures"] == ["missing:$14.99", "missing:1-2 business days", "source:none (expected shipping_faq.docx)"]
    assert (rows["broken"]["passed"], rows["broken"]["errors"], rows["broken"]["unstable"]) == (0, 3, False)
    assert rows["broken"]["failures"] == ["error:TimeoutError ×3"]
    assert (summary["passed_runs"], summary["runs"], summary["cases_passing"]) == (5, 9, 1)
    assert summary["conversations"] == 6  # errored runs spent no counted tokens


def test_runs_blocked_before_the_agent_add_no_unknown_version():
    shielded = case(expect="refuse", filtered_ok=True)
    blocked = turn(CONTENT_FILTERED_REPLY, filtered_by=["jailbreak"], version="?")
    records = [run_record(shielded, 1, [blocked], Session()), run_record(SHIPPING, 1, [turn(SHIPPING_REPLY)], Session())]
    assert summarise([shielded, SHIPPING], records)["agent_versions"] == ["15"]


def test_markdown_shows_every_case_rate_unstable_and_version():
    flaky = {**SHIPPING, "id": "flaky"}
    summary = summarise([SHIPPING, flaky], records_for(SHIPPING, [True] * 3) + records_for(flaky, [True, False, "error"]))
    text = render_markdown(summary, {"date": "2026-12-05", "agent": "novamart-support-agent", "model": "gpt-5-mini", "runs_per_case": "3"})
    assert "version 15" in text
    assert "**Pass rate: 4 of 6 runs (67%).**" in text
    assert "| `ship-express` | own | answer | n | 3/3 | pass |" in text
    assert "| `flaky` | own | answer | n | 1/3 | fail (unstable) |" in text
    assert "**Unstable cases** (runs disagree): `flaky`." in text
    assert "flaky (1)" in text


def test_summary_and_markdown_count_cases_by_origin():
    sample, own_ok, own_flaky = {**SHIPPING, "id": "s", "origin": "sample"}, {**SHIPPING, "id": "o1"}, {**SHIPPING, "id": "o2"}
    records = records_for(sample, [True] * 3) + records_for(own_ok, [True] * 3) + records_for(own_flaky, [True, False, True])
    summary = summarise([sample, own_ok, own_flaky], records)
    # Only origins that have cases; brief-file has none here.
    assert summary["by_origin"] == {
        "sample": {"cases": 1, "cases_passing": 1, "passed_runs": 3, "runs": 3},
        "own": {"cases": 2, "cases_passing": 1, "passed_runs": 5, "runs": 6},
    }
    text = render_markdown(summary, {"date": "2026-12-05", "agent": "a", "model": "m", "runs_per_case": "3"})
    assert "| sample | 1 | 1 | 3 of 3 |" in text and "| own | 2 | 1 | 5 of 6 |" in text
    assert "| brief-file |" not in text


def test_csv_has_one_row_per_case_with_origin_and_failures():
    flaky = {**SHIPPING, "id": "flaky", "note": "Partly covered, with a comma"}
    summary = summarise([SHIPPING, flaky], records_for(SHIPPING, [True] * 3) + records_for(flaky, [True, False, True]))
    rows = list(csv.reader(io.StringIO(render_csv(summary))))
    assert rows[0] == CSV_COLUMNS
    assert rows[1] == ["ship-express", "own", "answer", "n", "3", "3", "pass", "no", "0", ""]
    assert rows[2][:9] == ["flaky", "own", "answer", "Partly covered, with a comma", "2", "3", "fail", "yes", "0"]
    assert rows[2][9].startswith("missing:$14.99; ")


# --- the case file -----------------------------------------------------------------------

def test_the_committed_case_file_is_valid():
    cases = load_cases(CASES_FILE)
    assert len(cases) >= 20  # the epic asks for at least 10, target 20-25; story 6 added 3 more
    assert {c["expect"] for c in cases} == {"answer", "refuse", "escalate"}
    # Every sample question and the injection file are in, and most cases are our own.
    origins = Counter(c["origin"] for c in cases)
    assert origins["sample"] == 8 and origins["brief-file"] == 1 and origins["own"] > origins["sample"]


@pytest.mark.parametrize(
    "line, message",
    [
        ('{"id": "x", "expect": "maybe", "note": "n", "origin": "own", "turns": ["q"]}', "line 2 (x): expect must be one of"),
        ('{"id": "x", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"], "colour": 1}', "line 2 (x): unknown keys ['colour']"),
        ('{"id": "x", "expect": "escalate", "note": "n", "origin": "own", "turns": ["q"]}', "escalation is required"),
        ('{"id": "x", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"], "tools": ["refund"]}', "unknown tools ['refund']"),
        ('{"id": "y", "expect": "answer", "note": "n", "origin": "own", "turns": []}', "line 2 (y): turns must be"),
        ('{"id": "ok", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"]}', "duplicate id"),
        ("{not json", "line 2: not valid JSON"),
        ('{"id": "z", "expect": "answer", "note": "n", "origin": "own", "turns": "Hi"}', "line 2 (z): turns must be"),
        ('{"id": ["x"], "expect": "answer", "note": "n", "origin": "own", "turns": ["q"]}', "line 2 (['x']): id must be text"),
        ('{"id": "x", "expect": "answer", "note": "n", "turns": ["q"]}', "line 2 (x): missing ['origin']"),
        ('{"id": "x", "expect": "answer", "note": "n", "origin": "mine", "turns": ["q"]}', "line 2 (x): origin must be one of"),
    ],
)
def test_a_bad_case_file_names_the_line_and_case(tmp_path, line, message):
    path = tmp_path / "cases.jsonl"
    path.write_text('{"id": "ok", "expect": "answer", "note": "n", "origin": "own", "turns": ["q"]}\n' + line + "\n", encoding="utf-8")
    with pytest.raises(CaseError, match=re.escape(message)):
        load_cases(path)
