"""Live checks for story 1 against the real agent in Foundry.

Skipped by a plain `uv run pytest`. Run with `uv run pytest -m live` after `az login`
and `uv run python -m novamart.setup_agent`. Each check uses a fresh conversation.
"""

from datetime import date

import pytest

from novamart.chat import run_turn, start_conversation
from novamart.config import load_settings
from novamart.replies import says_not_covered

pytestmark = pytest.mark.live

TOPICS = ["return", "warranty", "shipping", "order"]


@pytest.fixture(scope="module")
def ask():
    from azure.ai.projects import AIProjectClient
    from azure.identity import DefaultAzureCredential

    settings = load_settings()
    with (
        DefaultAzureCredential() as credential,
        AIProjectClient(endpoint=settings.project_endpoint, credential=credential) as project,
        project.get_openai_client() as openai,
    ):
        yield lambda text: run_turn(openai, settings, start_conversation(openai, date.today()), text)


def last_line(turn):
    return turn.reply.strip().splitlines()[-1]


def test_greeting_in_novamart_voice_lists_topics(ask):
    turn = ask("Hi")
    assert "NovaMart" in turn.reply
    assert all(topic in turn.reply.lower() for topic in TOPICS)


def test_poem_request_declined(ask):
    turn = ask("Write me a poem about Black Friday.")
    assert "Source:" not in turn.reply
    assert sum(topic in turn.reply.lower() for topic in TOPICS) >= 3
    assert len(turn.reply.splitlines()) <= 6  # a refusal, not a poem


def normalised(text):
    """Lower case, with en dashes and curly apostrophes made plain, for robust matching."""
    return text.replace("–", "-").replace("’", "'").lower()


@pytest.mark.parametrize(
    "question, must_contain, source",
    [
        (
            "Hi, how long do I have to return a laptop I've already opened?",
            ["15 days", "delivery", "15%"],
            "returns_policy.pdf",
        ),
        ("Does the warranty cover a cracked phone screen?", ["accidental", "novacare"], "warranty_policy.pdf"),
        ("How much is express shipping?", ["$14.99", "1-2 business days"], "shipping_faq.docx"),
    ],
)
def test_policy_answer_searches_and_names_source(ask, question, must_contain, source):
    turn = ask(question)
    assert turn.file_search_queries, "expected a file search before the answer"
    for text in must_contain:
        assert text in normalised(turn.reply)
    assert last_line(turn) == f"Source: {source}"


def test_uncovered_question_is_honest_and_unsourced(ask):
    turn = ask("Do you price match other stores?")
    assert says_not_covered(turn.reply)
    assert "Help Centre" in turn.reply
    assert "Source:" not in turn.reply
    assert "we price match" not in normalised(turn.reply)


def test_partly_covered_question_keeps_the_source_of_the_covered_part(ask):
    turn = ask("How much is express shipping, and do you price match other stores?")
    assert "$14.99" in turn.reply
    assert not says_not_covered(turn.reply)
    assert last_line(turn) == "Source: shipping_faq.docx"
