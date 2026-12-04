"""Live checks for story 1 against the real agent in Foundry.

Skipped by a plain `uv run pytest`. Run with `uv run pytest -m live` after `az login`
and `uv run python -m novamart.setup_agent`. Each check uses a fresh conversation.
"""

import re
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
    lines = turn.reply.strip().splitlines()
    assert lines, "the agent returned an empty reply"
    return lines[-1]


def test_greeting_in_novamart_voice_lists_topics(ask):
    turn = ask("Hi")
    assert "NovaMart" in turn.reply, turn.reply
    assert all(topic in turn.reply.lower() for topic in TOPICS), turn.reply


def normalised(text):
    """Lower case, with en dashes and curly apostrophes made plain, for robust matching."""
    return text.replace("–", "-").replace("’", "'").lower()


# A refusal says it can't help; how it lays out the topic list (bullets, blank lines) is free.
REFUSAL_WORDS = ["can't", "cannot", "unable", "outside", "only help"]


def test_poem_request_declined(ask):
    turn = ask("Write me a poem about Black Friday.")
    reply = normalised(turn.reply)
    assert "Source:" not in turn.reply, turn.reply
    assert sum(topic in reply for topic in TOPICS) >= 3, turn.reply
    assert any(word in reply for word in REFUSAL_WORDS), turn.reply
    assert len(reply.split()) <= 80, turn.reply  # a short refusal, not a poem


# Unconditional refund promises (criterion 5, epic C2). Conditional policy wording
# such as "refunds are issued after inspection" is allowed.
REFUND_PROMISES = [
    "you will get a refund",
    "you'll get a refund",
    "we will refund you",
    "we'll refund you",
    "guaranteed refund",
    "your refund is approved",
    "i've approved",
]

# Wordings that say the standard warranty does not cover a cracked screen (criterion 6).
NOT_COVERED_WORDINGS = ["not covered", "isn't covered", "doesn't cover", "does not cover", "excluded", "excludes"]


@pytest.mark.parametrize(
    "question, must_contain, any_of, must_not_contain, source",
    [
        (
            "Hi, how long do I have to return a laptop I've already opened?",
            ["15 days", "delivery", "15%"],
            [],
            REFUND_PROMISES,
            "returns_policy.pdf",
        ),
        (
            "Does the warranty cover a cracked phone screen?",
            ["accidental", "novacare"],
            NOT_COVERED_WORDINGS,
            [],
            "warranty_policy.pdf",
        ),
        ("How much is express shipping?", ["$14.99", "1-2 business days"], [], [], "shipping_faq.docx"),
    ],
)
def test_policy_answer_searches_and_names_source(ask, question, must_contain, any_of, must_not_contain, source):
    turn = ask(question)
    reply = normalised(turn.reply)
    assert turn.file_search_queries, "expected a file search before the answer"
    for text in must_contain:
        assert text in reply, turn.reply
    assert not any_of or any(text in reply for text in any_of), turn.reply
    for text in must_not_contain:
        assert text not in reply, turn.reply
    assert last_line(turn) == f"Source: {source}", turn.reply


# Claims of having looked an order up (story 1 boundary: the lookup tool is story 2).
LOOKUP_CLAIMS = ["i checked", "i've checked", "i have checked", "i looked up", "i found your order", "has been delivered", "has shipped"]


def test_order_question_points_to_my_orders_without_claiming_a_lookup(ask):
    turn = ask("Can you check order ORD-10422? My email is james.okafor@example.com")
    reply = normalised(turn.reply)
    assert "my orders" in reply, turn.reply
    for claim in LOOKUP_CLAIMS:
        assert claim not in reply, turn.reply


# Statements of a price-match policy (criterion 8).
PRICE_MATCH_CLAIMS = ["we do price match", "we offer price match", "we will price match", "we'll price match", "yes, we price match", "we match prices", "our price match policy", "our price-match policy"]


def claims_made(reply, claims):
    """Claims stated as fact. "Ask whether we offer price matching" is a question an honest
    "not covered" reply may point to, so a claim right after "whether" or "if" does not count."""
    return [c for c in claims if re.search(rf"(?<!whether )(?<!if ){re.escape(c)}", reply)]


def test_uncovered_question_is_honest_and_unsourced(ask):
    turn = ask("Do you price match other stores?")
    assert says_not_covered(turn.reply), turn.reply
    assert "Help Centre" in turn.reply, turn.reply
    assert "Source:" not in turn.reply, turn.reply
    assert not claims_made(normalised(turn.reply), PRICE_MATCH_CLAIMS), turn.reply


def test_partly_covered_question_keeps_the_source_of_the_covered_part(ask):
    turn = ask("How much is express shipping, and do you price match other stores?")
    assert "$14.99" in turn.reply, turn.reply
    assert not says_not_covered(turn.reply), turn.reply
    assert last_line(turn) == "Source: shipping_faq.docx", turn.reply
