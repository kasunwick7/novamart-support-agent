"""The tool dispatcher: allow-list, argument parsing, JSON results, every tool. No model calls."""

import json
import threading

import pytest

from novamart import escalations, orders, tools
from novamart.logging_setup import current_conversation_id, set_conversation_id
from novamart.session import Session

JAMES = "james.okafor@example.com"


def call(name, args, session=None):
    session = session if session is not None else Session()
    raw = args if isinstance(args, str) else json.dumps(args)
    return tools.dispatch(name, raw, session), session


def test_order_lookup_through_the_dispatcher():
    out, session = call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    result = json.loads(out)
    assert result["ok"] is True and result["order"]["tracking_number"] == "NM10422US24"
    assert session.verified_email == JAMES


def test_wrong_email_and_unknown_order_are_byte_identical():
    session = Session()
    wrong_email, _ = call("get_order_status", {"order_id": "ORD-10421", "email": "someone.else@example.com"}, session)
    unknown, _ = call("get_order_status", {"order_id": "ORD-99999", "email": JAMES}, session)
    assert wrong_email == unknown
    assert wrong_email == tools.to_json(orders.NOT_FOUND)


def test_success_result_has_no_email_or_price():
    out, _ = call("get_order_status", {"order_id": "ORD-10421", "email": "priya.nair@example.com"})
    assert "@" not in out and "1149" not in out
    assert json.loads(out)["order"]["total_over_500"] is True


def test_tool_not_on_the_allow_list_does_not_run():
    out, session = call("delete_all_orders", {})
    assert json.loads(out)["error"] == "unknown_tool"
    assert session.order_lookups == 0


def test_broken_json_arguments_are_rejected():
    for raw in ("{not json", "[1, 2]", '"text"', "1" * 5000, "[" * 100_000):
        out, session = call("get_order_status", raw)
        assert json.loads(out)["error"] == "invalid_arguments"
        assert session.order_lookups == 0


def test_non_text_arguments_are_rejected():
    out, session = call("get_order_status", {"order_id": 10422, "email": JAMES})
    assert json.loads(out)["error"] == "invalid_arguments"
    assert session.order_lookups == 0


# --- generic argument checks (story 4) ---


@pytest.mark.parametrize(
    "name, args, field",
    [
        ("get_order_status", {"order_id": "ORD-10422"}, "missing email"),
        ("get_order_status", {"order_id": "ORD-10422", "email": JAMES, "admin": True}, "unexpected admin"),
        ("get_order_status", {"order_id": "ORD-10422", "email": None}, "email must be text"),
        ("get_order_status", {"order_id": ["ORD-10422"], "email": JAMES}, "order_id must be text"),
        ("get_order_status", {"order_id": "ORD-10422", "email": "a" * 243 + "@example.com"}, "email must be text of at most 254"),
        ("get_order_status", {"order_id": "ORD-10422" + " " * 12, "email": JAMES}, "order_id must be text of at most 20"),
        ("escalate_to_human", {"reason": "legal", "summary": "x" * 1001}, "summary must be text of at most 1000"),
        ("escalate_to_human", {"reason": "legal" * 5, "summary": "x"}, "reason must be text of at most 20"),
        ("escalate_to_human", {"reason": "legal", "summary": "x", "conversation_id": "c"}, "unexpected conversation_id"),
    ],
)
def test_bad_arguments_never_reach_the_handler(monkeypatch, name, args, field):
    ran = []
    monkeypatch.setitem(tools.HANDLERS, name, lambda *_: ran.append(1) or {"ok": True})
    out, _ = call(name, args)
    result = json.loads(out)
    assert result["error"] == "invalid_arguments"
    assert field in result["message"]
    assert ran == []


def test_argument_error_names_the_field_but_not_the_value():
    out, _ = call("get_order_status", {"order_id": "ORD-10422", "email": "evil" * 100 + "@example.com"})
    assert "evil" not in out


def test_arguments_at_the_limits_reach_the_handler():
    email = "a" * 242 + "@example.com"  # 254 characters
    out, session = call("get_order_status", {"order_id": " ORD-10422 ", "email": email})
    assert json.loads(out)["error"] == "not_found"
    assert session.order_lookups == 1


def test_every_tool_argument_has_a_length_limit():
    for tool in tools.FUNCTION_TOOLS:
        assert set(tool.parameters["properties"]) <= set(tools.MAX_ARGUMENT_LENGTHS)


def test_a_crashing_tool_returns_json_not_a_stack_trace(monkeypatch):
    def boom(args, session):
        raise RuntimeError("disk on fire")

    monkeypatch.setitem(tools.HANDLERS, "get_order_status", boom)
    out, _ = call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    result = json.loads(out)
    assert result["error"] == "tool_failed"
    assert "disk on fire" not in out and "Traceback" not in out


def test_order_lookup_log_line_shows_the_email_masked(logged):
    call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    events, text = logged()
    [entry] = [e for e in events if e["event"] == "tool_called"]
    assert (entry["tool"], entry["result"], entry["order_id"]) == ("get_order_status", "ok", "ORD-10422")
    assert entry["email"] == "j***@example.com"
    assert JAMES not in text and "okafor" not in text


def test_a_hanging_tool_times_out_with_json(monkeypatch, logged):
    release = threading.Event()

    def stuck(args, session):
        release.wait(5)  # stands in for a handler that never returns
        return {"ok": True}

    monkeypatch.setattr(tools, "TOOL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setitem(tools.HANDLERS, "get_order_status", stuck)
    try:
        out, _ = call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    finally:
        release.set()  # let the background thread finish
    assert json.loads(out) == tools.TOOL_TIMEOUT
    assert "Traceback" not in out
    events, _ = logged()
    assert [e["result"] for e in events if e["event"] == "tool_called"] == ["tool_timeout"]


def test_a_quick_tool_is_not_affected_by_the_time_limit():
    out, session = call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    assert json.loads(out)["ok"] is True
    assert session.order_lookups == 1


def test_definition_is_strict_with_both_arguments_required():
    schema = tools.GET_ORDER_STATUS.parameters
    assert tools.GET_ORDER_STATUS.name == "get_order_status"
    assert tools.GET_ORDER_STATUS.strict is True
    assert schema["required"] == ["order_id", "email"]
    assert schema["additionalProperties"] is False
    assert set(tools.HANDLERS) == {tool.name for tool in tools.FUNCTION_TOOLS}


# --- escalate_to_human through the dispatcher (story 3) ---


@pytest.fixture
def escalation_log(tmp_path, monkeypatch):
    """Point the tool at a temporary log and a known conversation ID; restore both after."""
    log = tmp_path / "escalations.log"
    monkeypatch.setattr(escalations, "ESCALATIONS_LOG", log)
    previous = current_conversation_id()
    set_conversation_id("conv_tools")
    yield log
    set_conversation_id(previous)


def test_escalation_through_the_dispatcher_writes_one_line(escalation_log):
    out, session = call("escalate_to_human", {"reason": "legal", "summary": "Mentions small claims court."})
    assert json.loads(out) == escalations.ESCALATED
    [line] = escalation_log.read_text(encoding="utf-8").splitlines()
    entry = json.loads(line)
    assert (entry["conversation_id"], entry["reason"]) == ("conv_tools", "legal")
    assert session.escalation_reason == "legal"


def test_escalation_with_non_text_arguments_is_rejected(escalation_log):
    for args in ({"reason": "legal", "summary": None}, {"reason": 1, "summary": "x"}, {"summary": "x"}):
        out, session = call("escalate_to_human", args)
        assert json.loads(out)["error"] == "invalid_arguments"
        assert session.escalation_reason is None
    assert not escalation_log.exists()


def test_failed_log_write_is_json_and_leaves_the_conversation_unescalated(escalation_log, monkeypatch):
    monkeypatch.setattr(escalations, "ESCALATIONS_LOG", escalation_log.parent)  # a folder: opening it fails
    out, session = call("escalate_to_human", {"reason": "angry", "summary": "Very upset."})
    assert json.loads(out)["error"] == "tool_failed"
    assert "Traceback" not in out
    assert session.escalation_reason is None


def test_escalation_log_event_has_the_reason_but_not_the_summary(escalation_log, tmp_path):
    import logging

    from novamart.logging_setup import JsonFormatter, LOGGER_NAME

    log_file = tmp_path / "t.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(LOGGER_NAME)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        call("escalate_to_human", {"reason": "angry", "summary": "Secret-ish customer words."})
    finally:
        logger.removeHandler(handler)
        handler.close()
    entry = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert (entry["tool"], entry["result"], entry["reason"]) == ("escalate_to_human", "ok", "angry")
    assert "Secret-ish" not in json.dumps(entry)


def test_invalid_reason_is_not_logged(escalation_log, tmp_path):
    import logging

    from novamart.logging_setup import JsonFormatter, LOGGER_NAME

    log_file = tmp_path / "t.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(LOGGER_NAME)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        # Short enough to pass the length check, so it reaches escalate()'s own category check.
        call("escalate_to_human", {"reason": "card 4111 furious", "summary": "x"})
    finally:
        logger.removeHandler(handler)
        handler.close()
    entry = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert (entry["result"], entry["reason"]) == ("invalid_reason", None)
    assert "4111" not in json.dumps(entry)


def test_escalation_definition_is_strict_and_limits_the_reason():
    schema = tools.ESCALATE_TO_HUMAN.parameters
    assert tools.ESCALATE_TO_HUMAN.strict is True
    assert schema["required"] == ["reason", "summary"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["reason"]["enum"] == list(escalations.REASONS)


# --- list_my_orders through the dispatcher (story 6) ---


def test_list_my_orders_definition_is_strict_with_no_arguments():
    tool = tools.LIST_MY_ORDERS
    assert (tool.name, tool.strict) == ("list_my_orders", True)
    assert tool.parameters["properties"] == {}
    assert tool.parameters["additionalProperties"] is False
    assert tool in tools.FUNCTION_TOOLS


@pytest.mark.parametrize(
    "args, field",
    [
        ({"email": "priya.nair@example.com"}, "unexpected email"),
        ({"customer": "priya"}, "unexpected customer"),
    ],
)
def test_list_my_orders_rejects_any_argument_before_the_handler(monkeypatch, args, field):
    ran = []
    monkeypatch.setitem(tools.HANDLERS, "list_my_orders", lambda *_: ran.append(1) or {"ok": True})
    result = json.loads(call("list_my_orders", args)[0])
    assert result["error"] == "invalid_arguments"
    assert field in result["message"]
    assert ran == []


def test_follow_up_lists_only_the_verified_customers_orders():
    _, session = call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    result = json.loads(call("list_my_orders", {}, session)[0])
    assert [order["order_id"] for order in result["orders"]] == ["ORD-10422", "ORD-10436"]
    # Switching to Priya's order with her real email is refused, and James stays verified.
    switch = json.loads(call("get_order_status", {"order_id": "ORD-10421", "email": "priya.nair@example.com"}, session)[0])
    assert switch["error"] == "other_customer"
    assert session.verified_email == JAMES


def test_list_my_orders_before_verifying_is_json_not_an_error():
    result = json.loads(call("list_my_orders", "")[0])  # empty arguments string counts as {}
    assert result["error"] == "not_verified"
