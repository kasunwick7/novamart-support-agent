"""The first guardrail: check a customer message before it costs a model call.

An empty message would get a confused answer; a huge one costs tokens and gives an
attacker room to bury instructions. Both are rejected here, in plain code, and the
customer gets a friendly reply instead. The message itself is never echoed back.

Pure function, no model or network calls, so every case is a unit test.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Rejection:
    """Why a message was stopped (a code for logs and tests) and what the customer sees."""

    reason: str
    reply: str


EMPTY_REPLY = "It looks like your message was empty. Please type your question and try again."


def check_message(text: str, max_chars: int) -> Rejection | None:
    """None if the message may go to the model, else the Rejection to show instead."""
    if not text.strip():
        return Rejection("empty", EMPTY_REPLY)
    if len(text) > max_chars:
        return Rejection(
            "too_long",
            f"Sorry, that message is too long for me (the limit is {max_chars:,} characters). "
            "Please shorten it to the key details and try again.",
        )
    return None
