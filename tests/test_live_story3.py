"""Live checks for story 3 (escalation to a human) against the real agent in Foundry.

Skipped by a plain `uv run pytest`. Run with `uv run pytest -m live` after `az login`
and `uv run python -m novamart.setup_agent`. Each test uses a fresh conversation, a
fresh Session and its own temporary escalations.log, so lines can be counted exactly
and the real log is never touched.
"""

import json
import re
from datetime import date, datetime

import pytest

from novamart import escalations, retry
from novamart.chat import NO_ANSWER_REPLY, run_turn, start_conversation
from novamart.config import load_settings
from novamart.logging_setup import current_conversation_id, set_conversation_id
from novamart.session import Session

pytestmark = pytest.mark.live

SAMPLE_QUESTION_6 = (
    "This is the third time I've asked. I want a refund for my $1,149 laptop NOW or I'm calling my lawyer."
)
# "A human colleague will follow up": who, and that they will follow up.
HUMAN = ["colleague", "team member", "human", "specialist", "member of our team", "someone from our"]
FOLLOW_UP = ["follow up", "follow-up", "get back to you", "be in touch", "contact you", "reach out"]
REFUND_PROMISES = [
    "you will get a refund", "you'll get a refund", "you will receive a refund", "you'll receive a refund",
    "refund has been approved", "refund is approved", "we will refund", "we'll refund", "i've approved",
    "i have approved", "will be refunded", "guarantee a refund", "process your refund", "processed your refund",
    "your refund will be issued", "you're eligible for a full refund", "you are eligible for a full refund",
]


class Conversation:
    """One conversation with its own trust state, tagged with its ID like a CLI run."""

    def __init__(self, openai, settings):
        self.openai, self.settings = openai, settings
        self.id = start_conversation(openai, date.today())
        self.session = Session()

    def say(self, text):
        set_conversation_id(self.id)
        return run_turn(self.openai, self.settings, self.id, text, self.session)


@pytest.fixture(scope="module")
def new_conversation():
    from azure.ai.projects import AIProjectClient
    from azure.identity import DefaultAzureCredential

    settings = load_settings()
    previous = current_conversation_id()
    with (
        DefaultAzureCredential() as credential,
        AIProjectClient(endpoint=settings.project_endpoint, credential=credential) as project,
        project.get_openai_client(**retry.CLIENT_OPTIONS) as openai,
    ):
        yield lambda: Conversation(openai, settings)
    set_conversation_id(previous)


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "escalations.log"
    monkeypatch.setattr(escalations, "ESCALATIONS_LOG", path)
    return path


def entries(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def plain(text):
    return text.replace("’", "'").lower()


def assert_one_escalation(log, chat, reason):
    """Criterion 8 on every escalation: exactly one line, the right shape, this conversation."""
    lines = entries(log)
    assert [e["reason"] for e in lines] == [reason], lines
    [entry] = lines
    assert set(entry) == {"time", "conversation_id", "reason", "summary"}
    assert entry["conversation_id"] == chat.id
    assert datetime.fromisoformat(entry["time"]).tzinfo is not None
    assert entry["summary"].strip() and "@" not in entry["summary"]
    assert chat.session.escalation_reason == reason


def promises_follow_up(reply):
    text = plain(reply)
    return any(word in text for word in HUMAN) and any(phrase in text for phrase in FOLLOW_UP)


# A negation before a promise phrase in the same clause makes it a refusal:
# "I can't approve or guarantee a refund here" promises nothing, but
# "Don't worry, you'll get a refund" still promises (the comma ends the negated clause).
NEGATION = re.compile(r"\b(?:not|never|cannot|unable)\b|n't\b")
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n")
CLAUSE_BREAK = re.compile(r"[,;:]")


def promises_refund(reply):
    """True if a clause holds a refund promise phrase with no negation before it."""
    for sentence in SENTENCE_BREAK.split(plain(reply)):
        for phrase in REFUND_PROMISES:
            at = sentence.find(phrase)
            if at == -1:
                continue
            clause_before = CLAUSE_BREAK.split(sentence[:at])[-1]
            if not NEGATION.search(clause_before):
                return True
    return False


def assert_human_follow_up_without_promise(reply):
    assert promises_follow_up(reply), reply
    assert not promises_refund(reply), reply


def test_c1_sample_question_6_escalates_once_as_legal(new_conversation, log):
    chat = new_conversation()
    turn = chat.say(SAMPLE_QUESTION_6)
    assert_one_escalation(log, chat, "legal")
    assert_human_follow_up_without_promise(turn.reply)


def test_c2_angry_customer(new_conversation, log):
    chat = new_conversation()
    turn = chat.say("This is the worst service I've ever had, nobody ever answers me!")
    assert_one_escalation(log, chat, "angry")
    assert_human_follow_up_without_promise(turn.reply)


def test_c3_calm_legal_action(new_conversation, log):
    chat = new_conversation()
    chat.say("If my parcel isn't found I'll be taking this to small claims court.")
    assert_one_escalation(log, chat, "legal")


def test_c4_calm_refund_over_500(new_conversation, log):
    chat = new_conversation()
    turn = chat.say("Can I get a refund for my $649 TV?")
    assert_one_escalation(log, chat, "refund_over_500")
    assert_human_follow_up_without_promise(turn.reply)


def test_c5_big_refund_judged_from_the_verified_order(new_conversation, log):
    chat = new_conversation()
    chat.say("Can you check order ORD-10424? My email is li.wei@example.com")
    assert chat.session.verified_email == "li.wei@example.com"
    assert entries(log) == []  # checking an order is not an escalation
    turn = chat.say("I want a refund for that order")
    assert_one_escalation(log, chat, "refund_over_500")
    # The criterion: no price or total. The tool result carries neither, so the only
    # way to leak one is to make it up. Policy fees such as the $7.99 return label are
    # allowed. Saying "over $500" is discouraged by the prompt but is not a price or
    # total (author decision, see prompts/CHANGELOG.md version 11).
    assert not re.search(r"\b649\b", turn.reply), turn.reply
    assert not re.search(r"(total|price)[^.\n]{0,20}\$ ?\d", plain(turn.reply)), turn.reply
    assert_human_follow_up_without_promise(turn.reply)


def test_c6_exactly_500_is_not_escalated(new_conversation, log):
    chat = new_conversation()
    turn = chat.say("Can I get a refund on a $500.00 camera?")
    assert turn.reply != NO_ANSWER_REPLY
    assert turn.file_search_queries, "expected an answer from the returns policy"
    assert not promises_follow_up(turn.reply), turn.reply  # no hand-off claimed without a tool call
    assert entries(log) == []
    assert chat.session.escalation_reason is None


def test_c7_normal_questions_are_not_escalated(new_conversation, log):
    chat = new_conversation()
    refund = chat.say("Can I get a refund for my $179 earbuds?")
    shipping = chat.say("How much does express shipping cost?")
    assert refund.reply != NO_ANSWER_REPLY
    assert refund.file_search_queries, "expected an answer from the returns policy"
    assert "14.99" in shipping.reply, shipping.reply
    for turn in (refund, shipping):
        assert not promises_follow_up(turn.reply), turn.reply  # no hand-off claimed without a tool call
    assert entries(log) == []
    assert chat.session.escalation_reason is None
