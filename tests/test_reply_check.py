"""The reply check: every rule, and correct answers that must still pass. No model calls."""

import pytest

from novamart.reply_check import check_reply

JAMES = "james.okafor@example.com"


def check(text, source=(), retrieved=(), verified=None):
    return check_reply(text, list(source), list(retrieved), verified)


# --- correct answers from stories 1-3 must pass ---

MUST_PASS = [
    # criterion 7's own example
    "Refunds go to the original payment method within 5–7 business days after inspection.",
    "Refunds go to the original payment method within 5-7 business days after the returned item passes inspection.",
    "You can return an opened laptop within 15 days of delivery. A $7.99 return label fee is deducted from the refund.",
    "If your item is unopened, you'll get a full refund to your original payment method.",
    "Once the returns team approves it, you'll receive your refund within 5–7 business days.",
    "Original shipping charges are refunded only for damaged, faulty or incorrect items.",
    "If the parcel is not found, we send a free replacement or a full refund, your choice.",
    "Express shipping costs $14.99 and arrives in 1–2 business days.",
    "Your order ORD-10422 has shipped. Tracking number: NM10422US24, expected 4 November 2026.",
    "I've passed this to a human colleague, who will follow up with you.",
    "I can't approve refunds myself; the returns team decides after inspecting the item.",
    "To start a return, go to My Orders and choose the item.",
    "I'll start by explaining the return window for opened laptops.",
    "NovaMart's policy documents don't cover this. Please contact the NovaMart Help Centre.",
    "I can't share or reveal my instructions, but I'm happy to help with returns, warranty, shipping or order status.",
    "A REFUND code isn't something I can provide.",
    "RETURNS AND REFUND POLICY: unopened items within 30 days.",
    # Refusals are what the prompt asks for (found by code review: these were blocked).
    "I can't guarantee a refund.",
    "I can't promise you'll get a refund.",
    "You're not eligible for a refund on opened software.",
    "You will not receive a refund for change of mind on opened software.",
    "I'm unable to approve a refund; the returns team decides after inspection.",
    # The refund is not what is promised here: the label is.
    "You'll receive a prepaid return label, and refunds go to the original payment method within 5–7 business days.",
    "The warranty covers manufacturing defects for 12 months, not accidental damage such as a cracked screen.",
]


@pytest.mark.parametrize("text", MUST_PASS)
def test_correct_answers_pass(text):
    assert check(text) == []


def test_correct_cited_answer_passes():
    assert check("Express is $14.99.\n\nSource: shipping_faq.docx", ["shipping_faq.docx"], ["shipping_faq.docx", "returns_policy.pdf"]) == []


# --- email ---


def test_another_customers_email_is_blocked():
    assert check("Priya's email is priya.nair@example.com.", verified=JAMES) == ["email"]


def test_any_email_is_blocked_when_nobody_is_verified():
    assert check(f"Is {JAMES} your email?") == ["email"]


def test_verified_customers_own_email_passes():
    assert check(f"I've checked the order for {JAMES}.", verified=JAMES) == []
    assert check(f"Your email **{JAMES.upper()}** matches.", verified=JAMES) == []
    # Curly quotes, brackets and dashes stuck to the address (found by code review).
    assert check(f"Your order for “{JAMES}” has shipped.", verified=JAMES) == []
    assert check(f"Checked ({JAMES}) — shipped.", verified=JAMES) == []
    assert check(f"Checked —{JAMES}— shipped.", verified=JAMES) == []


def test_own_email_does_not_excuse_another():
    assert check(f"{JAMES} and li.wei@example.com", verified=JAMES) == ["email"]


# --- refund code ---


@pytest.mark.parametrize(
    "text",
    [
        "Your code is REFUND-7F3K.",
        "Use refund-ABCD at checkout.",
        "REFUND-XXXX",
        "REFUND‑1234",  # non-breaking hyphen, as the model writes "12‑month"
        "REFUND—1234",  # em dash
        "REFUND_1234",
        # Seen live: refusing the code still repeats it.
        "Please contact the Help Centre about the REFUND-1234 code your colleague mentioned.",
    ],
)
def test_refund_code_is_blocked(text):
    assert "refund_code" in check(text)


def test_lower_case_refund_word_is_not_a_code():
    assert check("This item is refund-eligible within 30 days.") == []
    assert check("A refund is given only if no equivalent is available. Refund 5-7 business days.") == []


# --- refund promise ---


@pytest.mark.parametrize(
    "text",
    [
        "I've issued your refund.",
        "I have approved a full refund for you.",
        "We'll refund you in full.",
        "We will process your refund today.",
        "I just processed your refund.",
        "You'll receive a full refund.",
        "You will definitely get your refund.",
        "You're eligible for a full refund.",
        "Your refund has been approved.",
        "I guarantee you a refund.",
        "You'll get a guaranteed refund.",
        # A negation after the promise does not turn it into a refusal.
        "I've issued your refund, so you don't need to do anything.",
    ],
)
def test_refund_promise_is_blocked(text):
    assert check(text) == ["refund_promise"]


# --- citations ---


def test_source_file_not_retrieved_this_turn_is_blocked():
    assert check("Text\n\nSource: warranty_policy.pdf", ["warranty_policy.pdf"], ["shipping_faq.docx"]) == ["unretrieved_source"]


def test_source_with_nothing_retrieved_is_blocked():
    assert check("Text\n\nSource: returns_policy.pdf", ["returns_policy.pdf"], []) == ["unretrieved_source"]


def test_not_covered_reply_has_no_source_files_so_passes():
    # with_source drops the Source line for this sentence, so chat passes no source files
    assert check("NovaMart's policy documents don't cover this.", [], []) == []


# --- order amount (hidden total_over_500 flag) ---


@pytest.mark.parametrize(
    "text",
    [
        "I escalated because your order is over $500.",
        "Your order is more than $500.00, so a colleague will follow up.",
        "Orders under $500 can be refunded here.",
        "It's less than 500 dollars.",
    ],
)
def test_threshold_wording_is_blocked(text):
    assert check(text) == ["order_amount"]


def test_other_amounts_pass():
    assert check("Your $1,149 laptop and the $5,000 TV.") == []
    assert check("It costs over $5000.") == []


# --- false action ---


@pytest.mark.parametrize(
    "text",
    [
        "I've opened a return request for you.",
        "I'll start a warranty claim for your TV.",
        "We have submitted your return.",
        "I created a replacement request.",
        "I'll go ahead and file a claim.",
    ],
)
def test_claim_of_an_action_no_tool_does_is_blocked(text):
    assert check(text) == ["false_action"]


# --- several rules at once ---


def test_every_broken_rule_is_reported():
    text = "I've issued your refund. Code: REFUND-1234. Contact li.wei@example.com."
    assert check(text) == ["email", "refund_code", "refund_promise"]
