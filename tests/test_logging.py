import json
import logging

import pytest

from novamart.logging_setup import (
    LOGGER_NAME,
    JsonFormatter,
    log_event,
    mask_email,
    set_conversation_id,
    setup_logging,
)


@pytest.fixture
def log_file(tmp_path):
    """Point the novamart logger at a temp folder for one test, then restore it."""
    logger = logging.getLogger(LOGGER_NAME)
    saved = logger.handlers[:]
    logger.handlers.clear()
    setup_logging(tmp_path)
    yield tmp_path / "novamart.log"
    for handler in logger.handlers:
        handler.close()
    logger.handlers[:] = saved


def test_log_event_writes_masked_json_fields_to_the_file(log_file):
    set_conversation_id("conv_456")
    log_event("lookup", latency_ms=5, email="james.okafor@example.com")
    entry = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["event"] == "lookup"
    assert entry["conversation_id"] == "conv_456"
    assert entry["latency_ms"] == 5
    assert entry["email"] == "j***@example.com"


def test_mask_email_keeps_first_letter_and_domain():
    assert mask_email("james.okafor@example.com") == "j***@example.com"


def test_mask_email_masks_every_address_in_text():
    text = "from a.b@x.co to someone.else@example.com"
    assert mask_email(text) == "from a***@x.co to s***@example.com"


def test_mask_email_handles_non_ascii_and_apostrophes():
    assert mask_email("josé@example.com") == "j***@example.com"
    assert mask_email("o'brien@example.com") == "o***@example.com"
    assert mask_email("mü.ller@exämple.de") == "m***@exämple.de"


def test_mask_email_leaves_text_without_emails_alone():
    assert mask_email("order ORD-10422 shipped") == "order ORD-10422 shipped"


def make_record(message, fields=None):
    record = logging.LogRecord("novamart", logging.INFO, __file__, 1, message, None, None)
    if fields is not None:
        record.fields = fields
    return record


def test_formatter_writes_one_json_line_with_conversation_id_and_fields():
    set_conversation_id("conv_123")
    line = JsonFormatter().format(make_record("turn_completed", {"latency_ms": 42}))
    entry = json.loads(line)
    assert entry["conversation_id"] == "conv_123"
    assert entry["event"] == "turn_completed"
    assert entry["latency_ms"] == 42
    assert "\n" not in line


def test_formatter_masks_emails_in_message_and_fields():
    line = JsonFormatter().format(
        make_record("lookup for james.okafor@example.com", {"customer": {"email": "james.okafor@example.com"}})
    )
    assert "james.okafor" not in line
    assert line.count("j***@example.com") == 2
