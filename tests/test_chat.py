"""The chat turn and loop, tested with a fake OpenAI client: no model calls."""

from types import SimpleNamespace as NS

import openai
import pytest

from novamart import chat
from novamart.config import ConfigError, Settings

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
        self.responses = NS(create=self._create)
        self.conversations = NS(create=lambda items: NS(id="conv_test"))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, BaseException):  # KeyboardInterrupt is not an Exception
            raise result
        return result


def test_run_turn_sends_our_agent_and_builds_the_source_line():
    client = FakeOpenAI(fake_response("Express is $14.99.", cited=["shipping_faq.docx"]))
    turn = chat.run_turn(client, SETTINGS, "conv_test", "How much is express?")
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
    turn = chat.run_turn(client, SETTINGS, "conv_test", "Price match?")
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
    turn = chat.run_turn(FakeOpenAI(response), SETTINGS, "conv_test", "Hi")
    assert turn.reply == chat.NO_ANSWER_REPLY
    assert turn.source_shown is False


def test_agent_version_reads_the_dict_and_falls_back():
    assert chat._agent_version(NS(agent_reference={"version": "3"})) == "3"
    assert chat._agent_version(NS(agent_reference=None)) == "?"
    assert chat._agent_version(NS()) == "?"


def test_activity_view_lists_file_search_before_citations(capsys):
    turn = chat.run_turn(
        FakeOpenAI(fake_response("A.", cited=["warranty_policy.pdf"])), SETTINGS, "conv_test", "Q"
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
