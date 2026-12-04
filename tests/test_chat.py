"""The chat turn and loop, tested with a fake OpenAI client: no model calls."""

import json
from types import SimpleNamespace as NS

import openai
import pytest

from novamart import chat
from novamart.config import ConfigError, Settings
from novamart.session import Session

SETTINGS = Settings(project_endpoint="https://example.test", model_deployment="m", agent_name="novamart-test")


def fake_response(text, cited=(), queries=("q",), status="completed"):
    annotations = [NS(type="file_citation", filename=name) for name in cited]
    output = [NS(type="reasoning")]
    if queries:
        output.append(NS(type="file_search_call", queries=list(queries)))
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


def test_a_failed_turn_apologises_and_the_chat_continues(monkeypatch, capsys):
    # The error only reads request.headers; a stand-in avoids depending on the HTTP library.
    error = openai.APIConnectionError(request=NS(headers={}, method="POST", url="https://example.test"))
    client = FakeOpenAI(error, fake_response("Express is $14.99.", cited=["shipping_faq.docx"]))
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
    error = openai.APIConnectionError(request=NS(headers={}, method="POST", url="https://example.test"))
    client = FakeOpenAI(tool_call_response(JAMES), error, fake_response("Express is $14.99.", cited=["shipping_faq.docx"]))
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
