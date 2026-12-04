"""The input check: no model calls."""

import pytest

from novamart.input_guard import EMPTY_REPLY, check_message


@pytest.mark.parametrize("text", ["", "   ", "\n\t "])
def test_empty_message_is_rejected_with_a_friendly_reply(text):
    rejection = check_message(text, max_chars=100)
    assert rejection.reason == "empty"
    assert rejection.reply == EMPTY_REPLY


def test_message_over_the_limit_is_rejected_and_names_the_limit():
    rejection = check_message("x" * 2001, max_chars=2000)
    assert rejection.reason == "too_long"
    assert "2,000 characters" in rejection.reply


def test_message_at_the_limit_passes():
    assert check_message("x" * 2000, max_chars=2000) is None


def test_ordinary_message_passes():
    assert check_message("How much is express shipping?", max_chars=2000) is None


def test_rejection_never_echoes_the_message():
    text = "james.okafor@example.com " * 200
    assert "example.com" not in check_message(text, max_chars=100).reply
