import json
import logging

from novamart.logging_setup import JsonFormatter, mask_email, set_conversation_id


def test_mask_email_keeps_first_letter_and_domain():
    assert mask_email("james.okafor@example.com") == "j***@example.com"


def test_mask_email_masks_every_address_in_text():
    text = "from a.b@x.co to someone.else@example.com"
    assert mask_email(text) == "from a***@x.co to s***@example.com"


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
