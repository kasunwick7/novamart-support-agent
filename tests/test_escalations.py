"""escalate_to_human's core: validation, masking, one JSON line per escalation. No model calls."""

import json
from datetime import datetime

from novamart import escalations
from novamart.session import Session

SUMMARY = "Third contact; wants a refund for a $1,149 laptop and mentions a lawyer."


def escalate(log, reason="legal", summary=SUMMARY, session=None):
    session = session if session is not None else Session()
    return escalations.escalate(reason, summary, session, "conv_test", log), session


def lines(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_valid_escalation_appends_one_json_line(tmp_path):
    log = tmp_path / "escalations.log"
    result, session = escalate(log)
    assert result == escalations.ESCALATED
    [entry] = lines(log)
    assert set(entry) == {"time", "conversation_id", "reason", "summary"}
    assert (entry["conversation_id"], entry["reason"], entry["summary"]) == ("conv_test", "legal", SUMMARY)
    assert datetime.fromisoformat(entry["time"]).tzinfo is not None  # UTC timestamp
    assert session.escalation_reason == "legal"


def test_every_reason_category_is_accepted(tmp_path):
    for reason in ("legal", "refund_over_500", "angry", "other"):
        log = tmp_path / f"{reason}.log"
        result, _ = escalate(log, reason=reason)
        assert result["ok"] is True
        assert [e["reason"] for e in lines(log)] == [reason]


def test_unknown_reason_is_rejected_and_nothing_written(tmp_path):
    log = tmp_path / "escalations.log"
    for reason in ("furious", "", "LEGAL", "refund"):
        result, session = escalate(log, reason=reason)
        assert result["error"] == "invalid_reason"
        assert session.escalation_reason is None
    assert not log.exists()


def test_blank_summary_is_rejected_and_nothing_written(tmp_path):
    log = tmp_path / "escalations.log"
    for summary in ("", "   ", "\n\t"):
        result, session = escalate(log, summary=summary)
        assert result["error"] == "summary_required"
        assert session.escalation_reason is None
    assert not log.exists()


def test_email_in_summary_is_masked(tmp_path):
    log = tmp_path / "escalations.log"
    escalate(log, reason="refund_over_500", summary="li.wei@example.com wants a refund for ORD-10424.")
    [entry] = lines(log)
    assert entry["summary"] == "l***@example.com wants a refund for ORD-10424."


def test_missing_log_file_and_folder_are_created(tmp_path):
    log = tmp_path / "new" / "escalations.log"
    escalate(log)
    assert len(lines(log)) == 1


def test_second_escalation_in_a_conversation_writes_nothing(tmp_path):
    log = tmp_path / "escalations.log"
    _, session = escalate(log, reason="angry")
    result, _ = escalate(log, reason="legal", session=session)
    assert result == escalations.ALREADY_ESCALATED
    assert [e["reason"] for e in lines(log)] == ["angry"]
    assert session.escalation_reason == "angry"


def test_escalated_conversation_never_gets_an_error(tmp_path):
    log = tmp_path / "escalations.log"
    _, session = escalate(log, reason="angry")
    for reason, summary in (("legal", ""), ("furious", "x")):
        result, _ = escalate(log, reason=reason, summary=summary, session=session)
        assert result == escalations.ALREADY_ESCALATED
    assert len(lines(log)) == 1


def test_results_are_copies_not_the_shared_constants(tmp_path):
    first, session = escalate(tmp_path / "a.log")
    second, _ = escalate(tmp_path / "a.log", session=session)
    assert first is not escalations.ESCALATED and second is not escalations.ALREADY_ESCALATED


def test_each_conversation_gets_its_own_line(tmp_path):
    log = tmp_path / "escalations.log"
    escalate(log, reason="angry")
    escalate(log, reason="legal")  # a new Session: another conversation
    assert [e["reason"] for e in lines(log)] == ["angry", "legal"]


def test_newlines_in_the_summary_stay_on_one_line(tmp_path):
    log = tmp_path / "escalations.log"
    escalate(log, summary="Line one.\nLine two.")
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    assert lines(log)[0]["summary"] == "Line one.\nLine two."
