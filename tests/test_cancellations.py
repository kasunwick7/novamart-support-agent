"""cancel_order: owner check, status rule and the confirmation step. No model calls.

conftest.py points cancellations.CANCELLATIONS_LOG at a temporary file for every
test, so the tests that go through the dispatcher never touch the repo's log.
"""

import json

import pytest

from novamart import cancellations, orders, tools
from novamart.session import MAX_FAILED_LOOKUPS, Session

SOFIA = "sofia.reyes@example.com"  # ORD-10423, Processing
JAMES = "james.okafor@example.com"  # ORD-10422, Shipped

ORDERS = {
    "ORD-10423": {
        "order_id": "ORD-10423",
        "customer_email": SOFIA,
        "status": "Processing",
        "order_date": "2026-11-01",
        "estimated_delivery": None,
        "items": [{"name": "USB-C Charger 65W", "qty": 2, "unit_price_usd": 39.0}],
        "total_usd": 78.0,
        "tracking_number": None,
    },
    "ORD-10422": {
        "order_id": "ORD-10422",
        "customer_email": JAMES,
        "status": "Shipped",
        "order_date": "2026-10-31",
        "estimated_delivery": "2026-11-04",
        "items": [{"name": "AeroBuds Pro Earbuds", "qty": 1, "unit_price_usd": 179.0}],
        "total_usd": 179.0,
        "tracking_number": "NM10422US24",
    },
}


def cancel(session, log, order_id="ORD-10423", email=SOFIA, all_orders=None):
    current = cancellations.with_cancellations(all_orders or ORDERS, log)
    return cancellations.cancel_order(order_id, email, session, current, "conv_test", log)


def next_message(session):
    """What chat.run_turn does when the customer sends a message."""
    session.customer_turns += 1


@pytest.fixture
def log(tmp_path):
    return tmp_path / "cancellations.log"


# --- the confirmation step ---


def test_first_call_only_asks_for_confirmation(log):
    session = Session()
    next_message(session)
    result = cancel(session, log)
    assert result["error"] == "confirmation_required"
    assert result["order"]["order_id"] == "ORD-10423" and result["order"]["status"] == "Processing"
    assert session.pending_cancellation == "ORD-10423"
    assert not log.exists()


def test_confirmed_in_the_next_message_cancels_once(log):
    session = Session()
    next_message(session)
    cancel(session, log)
    next_message(session)  # the customer says "yes"
    result = cancel(session, log)
    assert result["ok"] is True and result["cancelled"] is True
    assert result["order"]["status"] == "Cancelled"
    assert session.pending_cancellation is None
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["order_id"] == "ORD-10423" and entry["conversation_id"] == "conv_test"
    assert "@" not in lines[0]  # no email in the log


def test_two_calls_in_the_same_turn_never_cancel(log):
    """The model cannot confirm on the customer's behalf by calling twice."""
    session = Session()
    next_message(session)
    cancel(session, log)
    result = cancel(session, log)
    assert result["error"] == "confirmation_required"
    assert not log.exists()


def test_an_old_unanswered_question_is_not_a_yes(log):
    session = Session()
    next_message(session)
    cancel(session, log)
    next_message(session)  # the customer says "no" or asks something else
    next_message(session)  # later: "cancel ORD-10423"
    result = cancel(session, log)
    assert result["error"] == "confirmation_required"
    assert not log.exists()


def test_confirming_a_different_order_than_the_one_asked_about_does_not_cancel(log):
    two_processing = {**ORDERS, "ORD-10499": {**ORDERS["ORD-10423"], "order_id": "ORD-10499"}}
    session = Session()
    next_message(session)
    cancel(session, log, all_orders=two_processing)
    next_message(session)
    result = cancel(session, log, order_id="ORD-10499", all_orders=two_processing)
    assert result["error"] == "confirmation_required"
    assert session.pending_cancellation == "ORD-10499"
    assert not log.exists()


def test_normalised_order_id_confirms_the_same_order(log):
    session = Session()
    next_message(session)
    cancel(session, log, order_id="ord 10423")
    next_message(session)
    assert cancel(session, log, order_id="ORD-10423", email=" Sofia.Reyes@Example.com ")["cancelled"] is True


# --- the status rule ---


def test_shipped_order_cannot_be_cancelled_and_is_never_asked_about(log):
    session = Session()
    next_message(session)
    result = cancel(session, log, order_id="ORD-10422", email=JAMES)
    assert result["error"] == "not_cancellable" and result["status"] == "Shipped"
    assert session.pending_cancellation is None


@pytest.mark.parametrize("status", ["Delivered", "Cancelled", "Returned", "Lost in transit"])
def test_only_processing_can_be_cancelled(log, status):
    changed = {**ORDERS, "ORD-10423": {**ORDERS["ORD-10423"], "status": status}}
    session = Session()
    next_message(session)
    result = cancel(session, log, all_orders=changed)
    assert result["error"] == "not_cancellable" and result["status"] == status


def test_a_cancelled_order_cannot_be_cancelled_again(log):
    session = Session()
    for _ in range(2):
        next_message(session)
        cancel(session, log)
    next_message(session)
    result = cancel(session, log)
    assert result["error"] == "not_cancellable" and result["status"] == "Cancelled"
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1


# --- the owner check: the same as get_order_status ---


def test_wrong_email_and_unknown_order_are_the_same_not_found(log):
    session = Session()
    wrong_email = cancel(session, log, email=JAMES)
    unknown = cancel(session, log, order_id="ORD-99999")
    assert wrong_email == unknown == orders.NOT_FOUND
    assert session.failed_lookups == 2
    assert session.pending_cancellation is None


def test_cancel_attempts_count_towards_the_lookup_lock(log):
    session = Session()
    for _ in range(MAX_FAILED_LOOKUPS):
        cancel(session, log, email="someone@example.com")
    assert cancel(session, log) == orders.LOOKUP_LIMIT_REACHED


def test_another_customer_cannot_cancel_in_a_verified_conversation(log):
    session = Session(verified_email=JAMES)
    assert cancel(session, log) == orders.OTHER_CUSTOMER
    assert session.order_lookups == 0


def test_malformed_id_and_missing_email_read_nothing(log):
    session = Session()
    assert cancel(session, log, order_id="10423") == orders.INVALID_ORDER_ID
    assert cancel(session, log, email="  ") == orders.EMAIL_REQUIRED
    assert session.order_lookups == 0 and session.failed_lookups == 0


# --- through the dispatcher, against the real orders file ---


def call(name, args, session):
    return json.loads(tools.dispatch(name, json.dumps(args), session))


def test_full_flow_through_the_dispatcher_and_status_agrees_afterwards():
    session = Session()
    args = {"order_id": "ORD-10423", "email": SOFIA}
    next_message(session)
    assert call("cancel_order", args, session)["error"] == "confirmation_required"
    next_message(session)
    assert call("cancel_order", args, session)["cancelled"] is True
    # get_order_status and list_my_orders now see the cancellation; orders.json is unchanged.
    assert call("get_order_status", args, session)["order"]["status"] == "Cancelled"
    assert call("list_my_orders", {}, session)["orders"][0]["status"] == "Cancelled"
    assert orders.load_orders()["ORD-10423"]["status"] == "Processing"


def test_cancel_result_has_no_email_or_price():
    session = Session()
    next_message(session)
    raw = tools.dispatch("cancel_order", json.dumps({"order_id": "ORD-10423", "email": SOFIA}), session)
    assert "@" not in raw and "39" not in raw


def test_cancel_order_definition_is_strict_with_both_arguments_required():
    schema = tools.CANCEL_ORDER.parameters
    assert tools.CANCEL_ORDER.name == "cancel_order" and tools.CANCEL_ORDER.strict is True
    assert schema["required"] == ["order_id", "email"]
    assert schema["additionalProperties"] is False
    assert "cancel_order" in tools.HANDLERS


@pytest.mark.parametrize("args", [{"order_id": "ORD-10423"}, {"order_id": "ORD-10423", "email": SOFIA, "confirmed": True}])
def test_wrong_arguments_never_reach_the_handler(args):
    session = Session()
    assert call("cancel_order", args, session)["error"] == "invalid_arguments"
    assert session.order_lookups == 0 and session.pending_cancellation is None
