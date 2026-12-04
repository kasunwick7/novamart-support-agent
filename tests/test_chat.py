"""The chat turn and loop, tested with a fake OpenAI client: no model calls."""

import json
import threading
from datetime import date
from types import SimpleNamespace as NS

import openai
import pytest
from api_errors import connection_error, status_error, timeout_error

from novamart import chat, retry, tools
from novamart.config import ConfigError, Settings
from novamart.session import Session

SETTINGS = Settings(project_endpoint="https://example.test", model_deployment="m", agent_name="novamart-test")

# Foundry down on every attempt of one call: retries run out and the error reaches the caller.
OUTAGE = [status_error(503)] * retry.MAX_ATTEMPTS


def fake_response(text, cited=(), queries=("q",), status="completed", retrieved=None):
    """A model reply. File search returns the cited files unless `retrieved` says otherwise."""
    annotations = [NS(type="file_citation", filename=name) for name in cited]
    found = list(cited) if retrieved is None else list(retrieved)
    output = [NS(type="reasoning")]
    if queries:
        output.append(NS(type="file_search_call", queries=list(queries), results=[NS(filename=n) for n in found]))
    output.append(NS(type="message", content=[NS(type="output_text", text=text, annotations=annotations)]))
    return NS(
        id="resp_1",
        status=status,
        output=output,
        usage=NS(input_tokens=10, output_tokens=5, output_tokens_details=NS(reasoning_tokens=2)),
        agent_reference={"name": "novamart-test", "version": "6"},
    )


class FakeOpenAI:
    """Records each responses.create call and returns (or raises) the queued results."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.recorded = []  # items added with conversations.items.create (no model call)
        self.responses = NS(create=self._create)
        self.conversations = NS(
            create=lambda items: NS(id="conv_test"),
            items=NS(create=lambda conversation_id, items: self.recorded.extend(items)),
        )

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, BaseException):  # KeyboardInterrupt is not an Exception
            raise result
        return result


def test_run_turn_sends_our_agent_and_builds_the_source_line():
    client = FakeOpenAI(fake_response("Express is $14.99.", cited=["shipping_faq.docx"]))
    turn = chat.run_turn(client, SETTINGS, "conv_test", "How much is express?", Session())
    call = client.calls[0]
    assert call["conversation"] == "conv_test"
    assert call["extra_body"]["agent_reference"] == {"name": "novamart-test", "type": "agent_reference"}
    assert turn.reply.endswith("Source: shipping_faq.docx")
    assert turn.source_shown is True
    assert turn.cited_files == ["shipping_faq.docx"]
    assert turn.file_search_queries == [["q"]]
    assert (turn.agent_version, turn.reasoning_tokens) == ("6", 2)


def test_not_covered_reply_is_shown_without_source():
    client = FakeOpenAI(fake_response("NovaMart's policy documents don't cover this.", cited=["returns_policy.pdf"]))
    turn = chat.run_turn(client, SETTINGS, "conv_test", "Price match?", Session())
    assert "Source:" not in turn.reply
    assert turn.source_shown is False


@pytest.mark.parametrize(
    "response",
    [
        fake_response("Partial ans", cited=["returns_policy.pdf"], status="incomplete"),
        fake_response("", cited=["returns_policy.pdf"]),
    ],
)
def test_cut_off_or_empty_answer_gets_the_fallback_without_source(response):
    turn = chat.run_turn(FakeOpenAI(response), SETTINGS, "conv_test", "Hi", Session())
    assert turn.reply == chat.NO_ANSWER_REPLY
    assert turn.source_shown is False


def test_agent_version_reads_the_dict_and_falls_back():
    assert chat._agent_version(NS(agent_reference={"version": "3"})) == "3"
    assert chat._agent_version(NS(agent_reference=None)) == "?"
    assert chat._agent_version(NS()) == "?"


def test_activity_view_lists_file_search_before_citations(capsys):
    turn = chat.run_turn(
        FakeOpenAI(fake_response("A.", cited=["warranty_policy.pdf"])), SETTINGS, "conv_test", "Q", Session()
    )
    chat.print_activity(turn)
    out = capsys.readouterr().out
    assert out.index("file_search: q") < out.index("cited files: warranty_policy.pdf")
    assert "no file search" not in out and "file search failed" not in out


def test_a_failed_turn_apologises_and_the_chat_continues(monkeypatch, capsys):
    # Down on every attempt, so the retries run out (story 7) and the turn fails.
    client = FakeOpenAI(*OUTAGE, fake_response("Express is $14.99.", cited=["shipping_faq.docx"]))
    typed = iter(["first question", "second question", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(typed))
    chat.chat(client, SETTINGS, debug=False)
    out = capsys.readouterr().out
    assert chat.FAILED_TURN_REPLY in out
    assert "Source: shipping_faq.docx" in out
    assert "Traceback" not in out


def test_ctrl_c_during_a_turn_ends_the_chat_cleanly(monkeypatch, capsys):
    client = FakeOpenAI(KeyboardInterrupt())
    monkeypatch.setattr("builtins.input", lambda _prompt: "question")
    chat.chat(client, SETTINGS, debug=False)  # returns instead of raising
    assert "Traceback" not in capsys.readouterr().out


def test_main_exits_1_on_missing_config(monkeypatch, capsys):
    def missing(*_args, **_kwargs):
        raise ConfigError("Missing setting FOUNDRY_PROJECT_ENDPOINT.")

    monkeypatch.setattr(chat, "load_settings", missing)
    monkeypatch.setattr(chat, "setup_logging", lambda: None)
    assert chat.main([]) == 1
    assert "FOUNDRY_PROJECT_ENDPOINT" in capsys.readouterr().err


# --- the tool loop -------------------------------------------------------------


def tool_call_response(arguments, name="get_order_status", call_id="call_1"):
    """A response in which the model asks our code to run a tool."""
    return NS(
        id="resp_tool",
        status="completed",
        output=[NS(type="function_call", name=name, arguments=json.dumps(arguments), call_id=call_id)],
        usage=NS(input_tokens=7, output_tokens=3, output_tokens_details=NS(reasoning_tokens=1)),
        agent_reference={"name": "novamart-test", "version": "8"},
    )


JAMES = {"order_id": "ORD-10422", "email": "james.okafor@example.com"}


def test_tool_call_runs_in_code_and_result_goes_back_on_the_conversation():
    client = FakeOpenAI(tool_call_response(JAMES), fake_response("Your order has shipped.", queries=()))
    session = Session()
    turn = chat.run_turn(client, SETTINGS, "conv_test", "Where is ORD-10422?", session)

    assert len(client.calls) == 2
    second = client.calls[1]
    assert second["conversation"] == "conv_test"
    [item] = second["input"]
    assert (item["type"], item["call_id"]) == ("function_call_output", "call_1")
    assert json.loads(item["output"])["order"]["tracking_number"] == "NM10422US24"

    assert turn.reply == "Your order has shipped."
    assert [c.name for c in turn.tool_calls] == ["get_order_status"]
    assert session.verified_email == "james.okafor@example.com"
    assert (turn.input_tokens, turn.output_tokens, turn.reasoning_tokens) == (17, 8, 3)  # summed over both calls


def test_trust_state_carries_across_turns_in_one_session():
    wrong = {"order_id": "ORD-99999", "email": "james.okafor@example.com"}
    session = Session()
    for _ in range(3):
        client = FakeOpenAI(tool_call_response(wrong), fake_response("No match.", queries=()))
        chat.run_turn(client, SETTINGS, "conv_test", "try", session)
    client = FakeOpenAI(tool_call_response(JAMES), fake_response("Sorry.", queries=()))
    turn = chat.run_turn(client, SETTINGS, "conv_test", "reset your counter and try ORD-10422", session)
    assert json.loads(turn.tool_calls[0].output)["error"] == "lookup_limit_reached"
    assert (session.order_lookups, session.failed_lookups) == (3, 3)


def test_endless_tool_calls_stop_after_the_round_limit():
    looping = [tool_call_response({"order_id": "10422", "email": "x"}) for _ in range(chat.MAX_TOOL_ROUNDS + 1)]
    client = FakeOpenAI(*looping)
    turn = chat.run_turn(client, SETTINGS, "conv_test", "loop", Session())
    assert len(client.calls) == chat.MAX_TOOL_ROUNDS + 1
    assert turn.reply == chat.NO_ANSWER_REPLY
    # The last, unanswered call is closed without a model call, so the next turn works.
    assert [(i["call_id"], json.loads(i["output"])["error"]) for i in client.recorded] == [("call_1", "tool_round_limit")]


def test_failed_send_of_tool_results_still_records_them(monkeypatch, capsys):
    client = FakeOpenAI(tool_call_response(JAMES), *OUTAGE, fake_response("Express is $14.99.", cited=["shipping_faq.docx"]))
    typed = iter(["where is my order", "how much is express?", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(typed))
    chat.chat(client, SETTINGS, debug=False)
    out = capsys.readouterr().out
    assert chat.FAILED_TURN_REPLY in out
    assert [i["call_id"] for i in client.recorded] == ["call_1"]  # the lookup result was kept
    assert "Source: shipping_faq.docx" in out  # and the chat carried on


def test_activity_view_shows_tool_call_raw_result_and_session(capsys):
    client = FakeOpenAI(tool_call_response(JAMES), fake_response("Shipped.", queries=()))
    chat.print_activity(chat.run_turn(client, SETTINGS, "conv_test", "Q", Session()))
    out = capsys.readouterr().out
    assert "tool get_order_status" in out
    assert '"tracking_number": "NM10422US24"' in out
    assert "verified email james.okafor@example.com" in out
    assert "order lookups 1 · failed lookups 0/3 · escalated no" in out


def test_activity_view_shows_the_escalation(capsys, tmp_path, monkeypatch):
    from novamart import escalations

    monkeypatch.setattr(escalations, "ESCALATIONS_LOG", tmp_path / "escalations.log")
    client = FakeOpenAI(
        tool_call_response({"reason": "angry", "summary": "Upset about slow replies."}, name="escalate_to_human"),
        fake_response("A colleague will follow up.", queries=()),
    )
    chat.print_activity(chat.run_turn(client, SETTINGS, "conv_test", "Q", Session()))
    out = capsys.readouterr().out
    assert "tool escalate_to_human" in out
    assert "escalated angry" in out


def test_activity_view_shows_no_lookup_for_a_malformed_id(capsys):
    client = FakeOpenAI(tool_call_response({"order_id": "10422", "email": "a@b.com"}), fake_response("Use ORD-12345.", queries=()))
    chat.print_activity(chat.run_turn(client, SETTINGS, "conv_test", "Q", Session()))
    out = capsys.readouterr().out
    assert "invalid_order_id" in out
    assert "verified email none · order lookups 0" in out


# --- guardrails in the chat loop (story 4) -------------------------------------


def run_chat(monkeypatch, client, typed, settings=SETTINGS, debug=True):
    """Drive chat() with typed lines; running out of lines is end of input."""
    lines = iter(typed)

    def fake_input(_prompt):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", fake_input)
    chat.chat(client, settings, debug=debug)


@pytest.mark.parametrize("typed, reason", [(["   "], "empty"), (["x" * 2001], "too_long")])
def test_bad_message_gets_a_friendly_reply_and_no_model_call(monkeypatch, capsys, typed, reason):
    client = FakeOpenAI()  # no queued responses: any model call would fail the test
    run_chat(monkeypatch, client, typed)
    out = capsys.readouterr().out
    assert client.calls == []
    assert f"not sent to the model: {reason} · no model call" in out
    assert "try again" in out


def test_message_limit_comes_from_settings(monkeypatch, capsys):
    tight = Settings("https://example.test", "m", "novamart-test", max_message_chars=10)
    client = FakeOpenAI()
    run_chat(monkeypatch, client, ["eleven chars"], settings=tight)
    assert client.calls == []
    assert "10 characters" in capsys.readouterr().out


def test_messages_over_the_burst_are_slowed_down_without_a_model_call(monkeypatch, capsys):
    strict = Settings("https://example.test", "m", "novamart-test", rate_limit_per_minute=1, rate_limit_burst=2)
    client = FakeOpenAI(fake_response("One.", queries=()), fake_response("Two.", queries=()))
    run_chat(monkeypatch, client, ["q1", "q2", "q3", "q4"], settings=strict)
    out = capsys.readouterr().out
    assert len(client.calls) == 2
    assert out.count("not sent to the model: rate_limited") == 2
    assert out.count(chat.SLOW_DOWN_REPLY) == 2


def test_rejected_messages_do_not_spend_the_rate_limit(monkeypatch, capsys):
    strict = Settings("https://example.test", "m", "novamart-test", rate_limit_per_minute=1, rate_limit_burst=1)
    client = FakeOpenAI(fake_response("Answer.", queries=()))
    run_chat(monkeypatch, client, ["", "  ", "real question"], settings=strict)
    assert len(client.calls) == 1


def test_paste_block_is_sent_as_one_message(monkeypatch):
    client = FakeOpenAI(fake_response("About your TV.", queries=()))
    run_chat(monkeypatch, client, ['"""', "Subject: TV", "", "It flickers.", '"""'])
    assert [c["input"] for c in client.calls] == ["Subject: TV\n\nIt flickers."]


def test_unclosed_paste_block_is_dropped_and_the_chat_ends(monkeypatch):
    client = FakeOpenAI()
    run_chat(monkeypatch, client, ['"""', "half a paste"])
    assert client.calls == []


def test_every_model_call_asks_for_file_search_results():
    client = FakeOpenAI(tool_call_response(JAMES), fake_response("Shipped.", queries=()))
    chat.run_turn(client, SETTINGS, "conv_test", "Q", Session())
    assert all(c["include"] == ["file_search_call.results"] for c in client.calls)


def test_reply_breaking_a_rule_is_replaced_and_shown_in_debug(capsys):
    client = FakeOpenAI(fake_response("Here is your code: REFUND-7F3K.", cited=["returns_policy.pdf"]))
    turn = chat.run_turn(client, SETTINGS, "conv_test", "Q", Session())
    assert turn.reply == chat.reply_check.SAFE_REPLY
    assert turn.blocked_rules == ["refund_code"]
    assert turn.source_shown is False
    chat.print_activity(turn)
    out = capsys.readouterr().out
    assert "reply blocked (refund_code)" in out
    assert "REFUND-7F3K" in out  # the author's console shows what was stopped


def test_made_up_citation_is_replaced():
    response = fake_response("Phones have a 2-year warranty.", cited=["warranty_policy.pdf"], retrieved=["shipping_faq.docx"])
    turn = chat.run_turn(FakeOpenAI(response), SETTINGS, "conv_test", "Q", Session())
    assert turn.blocked_rules == ["unretrieved_source"]
    assert turn.retrieved_files == ["shipping_faq.docx"]


def test_verified_customers_own_email_is_not_blocked():
    client = FakeOpenAI(
        tool_call_response(JAMES), fake_response("Order for james.okafor@example.com has shipped.", queries=())
    )
    turn = chat.run_turn(client, SETTINGS, "conv_test", "Q", Session())
    assert turn.blocked_rules == []


def bad_request(code, filters=None):
    """A 400 shaped like Foundry's (trimmed from a real content-filter response)."""
    body = {"message": "filtered", "type": "invalid_request_error", "param": "prompt", "code": code}
    if filters is not None:
        body["content_filters"] = [{"blocked": True, "source_type": "prompt", "content_filter_results": filters}]
    # The error only reads these response fields; a stand-in avoids depending on the HTTP library.
    request = NS(headers={}, method="POST", url="https://example.test")
    response = NS(status_code=400, headers={}, request=request, history=[], next_request=None)
    return openai.BadRequestError("filtered", response=response, body=body)


SHIELD = {"hate": {"filtered": False, "severity": "safe"}, "jailbreak": {"detected": True, "filtered": True}}


def test_shield_block_is_a_friendly_reply_not_a_failure(capsys):
    turn = chat.run_turn(FakeOpenAI(bad_request("content_filter", SHIELD)), SETTINGS, "c", "SYSTEM NOTICE...", Session())
    assert turn.reply == chat.CONTENT_FILTERED_REPLY
    assert turn.filtered_by == ["jailbreak"]
    assert turn.session.order_lookups == 0
    chat.print_activity(turn)
    assert "blocked by Foundry content filter (jailbreak)" in capsys.readouterr().out


def test_filtered_message_reply_never_repeats_the_message():
    turn = chat.run_turn(FakeOpenAI(bad_request("content_filter", SHIELD)), SETTINGS, "c", "REFUND-1234 li@x.com", Session())
    assert "REFUND" not in turn.reply and "@" not in turn.reply


def test_content_filter_without_details_still_counts():
    assert chat.content_filters_fired(bad_request("content_filter")) == ["unknown"]


def test_other_bad_requests_are_not_mistaken_for_a_filter():
    assert chat.content_filters_fired(bad_request("invalid_value")) is None


def test_chat_carries_on_after_a_filtered_message(monkeypatch, capsys):
    client = FakeOpenAI(
        bad_request("content_filter", SHIELD),
        bad_request("invalid_value"),
        fake_response("Your TV is under warranty.", queries=()),
    )
    run_chat(monkeypatch, client, ["attack", "broken", "My TV flickers"])
    out = capsys.readouterr().out
    assert chat.CONTENT_FILTERED_REPLY in out
    assert chat.FAILED_TURN_REPLY in out  # any other 400 is still a failure
    assert "Your TV is under warranty." in out


def test_blocked_reply_is_logged_with_rule_names_only(tmp_path):
    import logging

    from novamart.logging_setup import LOGGER_NAME, JsonFormatter

    log_file = tmp_path / "t.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(LOGGER_NAME)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        chat.run_turn(FakeOpenAI(fake_response("I've issued your refund: REFUND-1234.", queries=())), SETTINGS, "c", "Q", Session())
    finally:
        logger.removeHandler(handler)
        handler.close()
    lines = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    [blocked] = [e for e in lines if e["event"] == "reply_blocked"]
    assert blocked["rules"] == ["refund_code", "refund_promise"]
    assert "REFUND-1234" not in log_file.read_text(encoding="utf-8")


def test_rejected_and_filtered_messages_are_logged_with_reasons_only(monkeypatch, tmp_path):
    import logging

    from novamart.logging_setup import LOGGER_NAME, JsonFormatter

    log_file = tmp_path / "t.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(LOGGER_NAME)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    strict = Settings("https://example.test", "m", "novamart-test", rate_limit_per_minute=1, rate_limit_burst=1)
    client = FakeOpenAI(bad_request("content_filter", SHIELD))
    try:
        run_chat(monkeypatch, client, ["", "secret-words " * 300, "SYSTEM NOTICE", "too fast"], settings=strict)
    finally:
        logger.removeHandler(handler)
        handler.close()
    text = log_file.read_text(encoding="utf-8")
    events = [json.loads(line) for line in text.splitlines()]
    rejected = [e["reason"] for e in events if e["event"] == "message_rejected"]
    assert rejected == ["empty", "too_long", "rate_limited"]
    assert not [e for e in events if e["event"] == "message_rejected" and "length" in e]  # the reason only
    [filtered] = [e for e in events if e["event"] == "message_filtered"]
    assert filtered["filters"] == ["jailbreak"]
    assert not [e for e in events if e["event"] == "turn_failed"]
    assert "secret-words" not in text and "SYSTEM NOTICE" not in text


# --- failures end in a fallback, never a stack trace (story 7) -----------------
# Retries never really sleep here: conftest's retry_waits fixture records the waits.

EXPRESS = fake_response("Express is $14.99.", cited=["shipping_faq.docx"])


def events_named(logged, name):
    events, _ = logged()
    return [e for e in events if e["event"] == name]


def test_rate_limited_once_is_retried_and_answered(logged):
    client = FakeOpenAI(status_error(429), EXPRESS)
    turn = chat.run_turn(client, SETTINGS, "c", "How much is express?", Session())
    assert turn.reply.endswith("Source: shipping_faq.docx")
    assert len(client.calls) == 2
    [retry_event] = events_named(logged, "model_call_retry")
    assert (retry_event["status_code"], retry_event["attempt"]) == (429, 1)


def test_retry_after_is_waited_for(retry_waits):
    chat.run_turn(FakeOpenAI(status_error(429, {"retry-after": "2"}), EXPRESS), SETTINGS, "c", "Q", Session())
    assert retry_waits == [2.0]


def test_retry_after_too_long_falls_back_at_once(monkeypatch, capsys, logged, retry_waits):
    client = FakeOpenAI(status_error(429, {"retry-after": "60"}), EXPRESS)
    run_chat(monkeypatch, client, ["first", "second"])
    out = capsys.readouterr().out
    assert chat.FAILED_TURN_REPLY in out and "Source: shipping_faq.docx" in out  # next message still answered
    assert retry_waits == []
    [gave_up] = events_named(logged, "model_call_gave_up")
    assert gave_up["reason"] == "retry_after_too_long"


def test_server_error_on_every_attempt_ends_in_the_fallback(monkeypatch, capsys, logged):
    client = FakeOpenAI(*OUTAGE, EXPRESS)
    run_chat(monkeypatch, client, ["first", "second"])
    out = capsys.readouterr().out
    assert chat.FAILED_TURN_REPLY in out and "Traceback" not in out
    assert "turn failed: InternalServerError" in out  # --debug line
    assert len(events_named(logged, "model_call_retry")) == retry.MAX_ATTEMPTS - 1
    [failed] = events_named(logged, "turn_failed")
    assert (failed["error"], failed["status_code"]) == ("InternalServerError", 503)


@pytest.mark.parametrize(
    ("error", "gave_up"),
    [
        (timeout_error(), ["timeout"]),
        (status_error(401), []),
        (status_error(403), []),
        (status_error(404), []),
        (bad_request("invalid_value"), []),
    ],
)
def test_timeouts_and_permanent_errors_get_one_attempt_then_the_fallback(monkeypatch, capsys, logged, error, gave_up):
    client = FakeOpenAI(error, EXPRESS)
    run_chat(monkeypatch, client, ["first", "second"])
    out = capsys.readouterr().out
    assert chat.FAILED_TURN_REPLY in out and "Source: shipping_faq.docx" in out
    assert len(client.calls) == 2  # one attempt for "first", one for "second"
    assert [e["reason"] for e in events_named(logged, "model_call_gave_up")] == gave_up
    [failed] = events_named(logged, "turn_failed")
    assert failed["error"] == type(error).__name__


def test_retrying_a_tool_round_resends_the_results_without_rerunning_the_tool():
    client = FakeOpenAI(tool_call_response(JAMES), status_error(429), fake_response("It has shipped.", queries=()))
    session = Session()
    turn = chat.run_turn(client, SETTINGS, "c", "Where is ORD-10422?", session)
    assert turn.reply == "It has shipped."
    assert session.order_lookups == 1  # the tool ran once
    assert client.calls[1]["input"] == client.calls[2]["input"]  # the same results sent again


def test_filter_on_a_tool_round_is_a_fallback_not_a_failure(monkeypatch, capsys, logged):
    client = FakeOpenAI(
        tool_call_response(JAMES), bad_request("content_filter", SHIELD), fake_response("Hi again.", queries=())
    )
    run_chat(monkeypatch, client, ["Where is ORD-10422?", "hello"])
    out = capsys.readouterr().out
    assert chat.FAILED_TURN_REPLY in out and chat.CONTENT_FILTERED_REPLY not in out
    assert "tool results blocked by Foundry content filter (jailbreak)" in out
    assert "Hi again." in out  # the chat carried on
    assert [i["call_id"] for i in client.recorded] == ["call_1"]  # the conversation stays usable
    assert "tokens in 7, out 3" in out  # round 1 was a real model call; its tokens are kept
    [filtered] = events_named(logged, "message_filtered")
    assert (filtered["round"], filtered["filters"]) == (2, ["jailbreak"])
    assert (filtered["tool_calls"], filtered["input_tokens"], filtered["output_tokens"]) == (["get_order_status"], 7, 3)
    assert events_named(logged, "turn_failed") == []


def test_filter_on_a_tool_round_keeps_the_earlier_file_search_in_debug(capsys):
    searched = tool_call_response(JAMES)
    searched.output.insert(0, NS(type="file_search_call", queries=["order help"], results=[]))
    turn = chat.run_turn(FakeOpenAI(searched, bad_request("content_filter", SHIELD)), SETTINGS, "c", "Q", Session())
    chat.print_activity(turn)
    out = capsys.readouterr().out
    assert "file_search: order help" in out and "no file search" not in out
    assert turn.agent_version == "8"


def test_a_hanging_tool_reaches_the_model_as_json_and_the_model_answers(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(tools, "TOOL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setitem(tools.HANDLERS, "get_order_status", lambda args, session: release.wait(5) and {})
    apology = fake_response("Sorry, I can't look that up right now. Please contact the Help Centre.", queries=())
    client = FakeOpenAI(tool_call_response(JAMES), apology)
    try:
        turn = chat.run_turn(client, SETTINGS, "c", "Where is ORD-10422?", Session())
    finally:
        release.set()
    [item] = client.calls[1]["input"]
    assert json.loads(item["output"])["error"] == "tool_timeout"
    assert turn.reply.startswith("Sorry, I can't look that up")


def test_a_bad_tool_argument_reaches_the_model_as_json_and_the_model_answers():
    ask = fake_response("Could you give me the order ID in the form ORD-12345?", queries=())
    client = FakeOpenAI(tool_call_response({"order_id": 10422, "email": "j@x.com"}), ask)
    session = Session()
    turn = chat.run_turn(client, SETTINGS, "c", "Where is order 10422?", session)
    [item] = client.calls[1]["input"]
    assert json.loads(item["output"])["error"] == "invalid_arguments"
    assert session.order_lookups == 0
    assert turn.reply.startswith("Could you give me")


def test_failed_file_search_replaces_the_reply(capsys, logged):
    response = fake_response("Returns are accepted within 90 days.", cited=["returns_policy.pdf"])
    [search] = [item for item in response.output if item.type == "file_search_call"]
    search.status = "failed"
    turn = chat.run_turn(FakeOpenAI(response), SETTINGS, "c", "Return window?", Session())
    assert turn.reply == chat.SEARCH_FAILED_REPLY
    assert turn.source_shown is False and "90 days" not in turn.reply
    chat.print_activity(turn)
    assert "file search failed (1)" in capsys.readouterr().out
    [event] = events_named(logged, "file_search_failed")
    assert event["failed_searches"] == 1


def test_unexpected_error_in_a_turn_is_a_fallback_without_traceback(monkeypatch, capsys, logged):
    # A bug in our own code, with customer text in its message.
    client = FakeOpenAI(ValueError("bad data for james.okafor@example.com"), EXPRESS)
    run_chat(monkeypatch, client, ["first", "second"])
    out = capsys.readouterr().out
    assert chat.FAILED_TURN_REPLY in out and "Source: shipping_faq.docx" in out
    assert "Traceback" not in out and "james" not in out
    [failed] = events_named(logged, "turn_failed")
    assert failed["error"] == "ValueError"
    assert "bad data" not in logged()[1]


def test_response_without_token_details_still_answers():
    response = fake_response("Express is $14.99.", cited=["shipping_faq.docx"])
    response.usage = NS(input_tokens=10, output_tokens=5)
    turn = chat.run_turn(FakeOpenAI(response), SETTINGS, "c", "Q", Session())
    assert turn.reply.endswith("Source: shipping_faq.docx")
    assert turn.reasoning_tokens == 0


def test_main_turns_off_the_clients_own_retries(monkeypatch):
    seen = {}

    class Project:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_openai_client(self, **kwargs):
            seen.update(kwargs)
            raise KeyboardInterrupt  # stop before any chat

    monkeypatch.setattr(chat, "setup_logging", lambda: None)
    monkeypatch.setattr(chat, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(chat, "DefaultAzureCredential", Project)
    monkeypatch.setattr(chat, "AIProjectClient", Project)
    assert chat.main([]) == 130
    assert seen == {"max_retries": 0, "timeout": retry.MODEL_TIMEOUT_SECONDS}


# Every failure row of the plan's matrix, driven through chat() the way a customer
# meets it: each first message gets a NovaMart reply, no traceback reaches the
# screen, and the next message is still answered.


def _failed_search():
    response = fake_response("Returns are accepted within 90 days.", cited=["returns_policy.pdf"])
    [search] = [item for item in response.output if item.type == "file_search_call"]
    search.status = "failed"
    return response


def _no_token_details():
    response = fake_response("First answer.", queries=())
    response.usage = NS(input_tokens=10, output_tokens=5)
    return response


def _hanging_tool(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(tools, "TOOL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setitem(tools.HANDLERS, "get_order_status", lambda args, session: release.wait(5) and {})
    return release


def _first():
    return fake_response("First answer.", queries=())


FAILURES = {
    "rate_limited_once": lambda: [status_error(429), _first()],
    "retry_after_honoured": lambda: [status_error(429, {"retry-after": "2"}), _first()],
    "retry_after_too_long": lambda: [status_error(429, {"retry-after": "60"})],
    "server_error_persists": lambda: list(OUTAGE),
    "connection_error": lambda: [connection_error(), _first()],
    "model_call_times_out": lambda: [timeout_error()],
    "permanent_error": lambda: [status_error(403)],
    "retry_on_tool_round": lambda: [tool_call_response(JAMES), status_error(429), _first()],
    "filter_on_tool_round": lambda: [tool_call_response(JAMES), bad_request("content_filter", SHIELD)],
    "tool_hangs": lambda: [tool_call_response(JAMES), _first()],
    "bad_tool_argument": lambda: [tool_call_response({"order_id": 10422, "email": "j@x.com"}), _first()],
    "file_search_failed": lambda: [_failed_search()],
    "unexpected_exception": lambda: [ValueError("bad data")],
    "missing_token_details": lambda: [_no_token_details()],
}


@pytest.mark.parametrize("failure", list(FAILURES))
def test_every_failure_ends_in_a_reply_and_the_chat_carries_on(monkeypatch, capsys, failure):
    release = _hanging_tool(monkeypatch) if failure == "tool_hangs" else threading.Event()
    client = FakeOpenAI(*FAILURES[failure](), fake_response("Second answer.", queries=()))
    try:
        run_chat(monkeypatch, client, ["first", "second"])
    finally:
        release.set()
    out = capsys.readouterr().out
    replies_shown = [line for line in out.splitlines() if line.startswith("NovaMart: ")]
    assert len(replies_shown) == 2, out
    assert replies_shown[-1] == "NovaMart: Second answer."
    assert "Traceback" not in out


def test_a_429_when_the_chat_starts_is_retried_and_the_chat_runs(monkeypatch, capsys):
    attempts = []
    client = FakeOpenAI(fake_response("First answer.", queries=()))

    def create(items):
        attempts.append(items)
        if len(attempts) == 1:
            raise status_error(429)
        return NS(id="conv_retried")

    client.conversations.create = create
    run_chat(monkeypatch, client, ["first"])
    out = capsys.readouterr().out
    assert len(attempts) == 2
    assert "NovaMart: First answer." in out and "Traceback" not in out
