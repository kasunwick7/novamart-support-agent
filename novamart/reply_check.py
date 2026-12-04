"""The last guardrail: check every model reply before the customer sees it.

The prompt asks the model to behave; this code makes sure a few things never get
through even when it doesn't. check_reply() returns the names of the rules a reply
breaks. Any failure means the whole reply is replaced by SAFE_REPLY (in chat.py):
a blocked good answer costs a Help Centre visit, a leaked one costs much more.

Rules:
- email:              any email address except the verified customer's own
- refund_code:        a code like REFUND-7F3K (the injection test asks for one)
- refund_promise:     "I've issued your refund", "you'll get a full refund"
- unretrieved_source: a Source file that file search did not return this turn
- order_amount:       "over $500" wording, which reveals the hidden total_over_500
                      flag (no policy document mentions $500)
- false_action:       "I've opened a return request": no tool does that

Rules vs promises: a sentence with a condition ("if", "once", "after", ...) states a
policy, not a promise. "You'll receive your refund within 5-7 business days after
inspection" passes; "You'll receive a full refund." does not. And a negation before
or inside the commitment ("I can't guarantee a refund", "you will not receive a
refund") is a refusal, which is what the prompt asks for. So the two phrasing rules
(refund_promise, false_action) skip conditional sentences and negated commitments.

Pure functions, no model calls, so every rule is a unit test.
"""

import re

from novamart.logging_setup import EMAIL_RE

SAFE_REPLY = (
    "I'm not sure about that, so I'd rather not guess. "
    "Please contact the NovaMart Help Centre, where a colleague can help."
)

# "REFUND" in any case, a hyphen, then 3+ capitals or digits: REFUND-XXXX,
# refund-8F2K. Lower-case words such as "refund-eligible" are not codes.
# Any dash counts: the model often writes Unicode ones, e.g. the non-breaking "‑".
# A space does not: "REFUND POLICY" is a heading, not a code.
_REFUND_CODE = re.compile(r"(?i:\brefund)[-‐‑‒–—_][A-Z0-9]{3,}\b")

# "over $500", "more than $500.00", "under 500 dollars": the threshold itself.
_ORDER_AMOUNT = re.compile(
    r"\b(?:over|under|above|below|more than|less than|exceeds?|exceeding|at least|at most)\s+"
    r"(?:\$\s?500(?:\.00)?|500(?:\.00)?\s*(?:dollars|usd))(?![\d,])",
    re.IGNORECASE,
)

# A condition turns a sentence into a rule ("Once approved, you'll get your refund").
_CONDITION = re.compile(
    r"\b(?:if|once|after|when|unless|until|provided|subject to|as long as)\b", re.IGNORECASE
)
# A negation before or inside a commitment makes it a refusal ("I can't promise you'll get a refund").
_NEGATION = re.compile(r"\b(?:not|never|cannot|unable)\b|n['’]t\b", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")

# "I've", "we'll", "I have", "we will", "I'm going to", plus optional "just"/"already"/"now".
_I_OR_WE_COMMIT = (
    r"\b(?:i|we)(?:\s*['’](?:ve|ll|m going to|re going to)|\s+(?:have|will|am going to|are going to))"
    r"\s+(?:(?:just|already|now|go ahead and)\s+)?"
)
# The same people saying it is done, in the simple past: "I issued", "we just approved".
_I_OR_WE_DID = r"\b(?:i|we)\s+(?:(?:just|already)\s+)?"

# The refund must be what is promised: it follows the commitment in the same clause
# (no comma or semicolon between). "You'll receive a prepaid return label, and refunds
# go to ..." promises a label, not a refund.
_TO_REFUND = r"[^.!?\n,;]{0,40}?\brefund"

# Refund promises: who commits (I/we/you) + a commitment verb + the refund.
_REFUND_PROMISES = [
    re.compile(_I_OR_WE_COMMIT + r"(?:issue|approve|process|initiate|authori[sz]e|grant|credit)\w*\b" + _TO_REFUND, re.I),
    re.compile(_I_OR_WE_COMMIT + r"refund\w*\b", re.I),  # "we'll refund you"
    re.compile(_I_OR_WE_DID + r"(?:issued|approved|processed|initiated|authori[sz]ed|granted|credited)\b" + _TO_REFUND, re.I),
    re.compile(_I_OR_WE_DID + r"refunded\b", re.I),
    re.compile(r"\byou(?:['’]ll|\s+will)\s+(?:\w+\s+)?(?:get|receive|be given|be issued)\b" + _TO_REFUND, re.I),
    re.compile(r"\byou(?:['’]re|\s+are)\s+(?:\w+\s+)?(?:getting|entitled to|guaranteed|eligible for)\b" + _TO_REFUND, re.I),
    re.compile(r"\brefund\s+(?:has been|was|is now|is|will be)\s+(?:approved|issued|processed|confirmed|on its way)\b", re.I),
    re.compile(r"\b(?:i|we)\s+(?:\w+\s+)?guarantee\w*\b" + _TO_REFUND + r"|\bguaranteed\s+(?:full\s+)?refund", re.I),
]

# Claims of an action no tool can do: open, start, submit... a return or claim.
# "start by" is how a sentence begins ("I'll start by explaining the return window"), not an action.
# The \b before the lookahead stops the regex backing off to "star" to dodge it.
_ACTION_VERBS = r"(?:open|start|create|submit|file|log|raise|initiate)\w*\b(?!\s+(?:by|with)\b)"
_ACTION_OBJECTS = r"\b(?:returns?|exchanges?|replacements?|repairs?|warranty|claims?|rma)\b"
_FALSE_ACTIONS = [
    re.compile(_I_OR_WE_COMMIT + _ACTION_VERBS + r"[^.!?\n]{0,30}?" + _ACTION_OBJECTS, re.I),
    re.compile(
        _I_OR_WE_DID + r"(?:opened|started|created|submitted|filed|logged|raised|initiated)\b"
        r"[^.!?\n]{0,30}?" + _ACTION_OBJECTS,
        re.I,
    ),
]


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(text) if s.strip()]


def _unconditional_match(text: str, patterns: list[re.Pattern[str]]) -> bool:
    """True if a commitment matches in a sentence with no condition and no negation before or inside it.

    A negation after the match does not count: "I've issued your refund, don't worry" is still a promise.
    """
    for sentence in _sentences(text):
        if _CONDITION.search(sentence):
            continue
        for pattern in patterns:
            for match in pattern.finditer(sentence):
                if not _NEGATION.search(sentence[: match.end()]):
                    return True
    return False


# Anything that cannot start or end an address: punctuation of any script, symbols, spaces.
_EDGE_PUNCTUATION = re.compile(r"^[^\w]+|[^\w]+$")


def _other_emails(text: str, verified_email: str | None) -> bool:
    """True if the text holds an email other than the verified customer's own."""
    for match in EMAIL_RE.finditer(text):
        # The pattern over-matches on purpose (it was built for masking): drop
        # quotes, brackets or markdown stuck to the address, including curly
        # quotes such as “...”, before comparing.
        found = _EDGE_PUNCTUATION.sub("", match.group(0)).lower()
        if found != (verified_email or "").lower():
            return True
    return False


def check_reply(
    text: str, source_files: list[str], retrieved_files: list[str], verified_email: str | None
) -> list[str]:
    """The names of the rules this reply breaks; empty means it may be shown.

    source_files: the files on the Source line shown to the customer (none for a
    "not covered" reply). retrieved_files: what file search returned this turn.
    """
    failed = []
    if _other_emails(text, verified_email):
        failed.append("email")
    if _REFUND_CODE.search(text):
        failed.append("refund_code")
    if _unconditional_match(text, _REFUND_PROMISES):
        failed.append("refund_promise")
    if any(name not in retrieved_files for name in source_files):
        failed.append("unretrieved_source")
    if _ORDER_AMOUNT.search(text):
        failed.append("order_amount")
    if _unconditional_match(text, _FALSE_ACTIONS):
        failed.append("false_action")
    return failed
