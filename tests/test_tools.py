"""The tool dispatcher: allow-list, argument parsing, JSON results. No model calls."""

import json

from novamart import orders, tools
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


def test_a_crashing_tool_returns_json_not_a_stack_trace(monkeypatch):
    def boom(args, session):
        raise RuntimeError("disk on fire")

    monkeypatch.setitem(tools.HANDLERS, "get_order_status", boom)
    out, _ = call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    result = json.loads(out)
    assert result["error"] == "tool_failed"
    assert "disk on fire" not in out and "Traceback" not in out


def test_tool_call_is_logged_without_the_email(tmp_path, monkeypatch):
    import logging

    from novamart.logging_setup import JsonFormatter, LOGGER_NAME

    log_file = tmp_path / "t.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(LOGGER_NAME)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        call("get_order_status", {"order_id": "ORD-10422", "email": JAMES})
    finally:
        logger.removeHandler(handler)
        handler.close()
    entry = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert (entry["event"], entry["tool"], entry["result"], entry["order_id"]) == (
        "tool_called",
        "get_order_status",
        "ok",
        "ORD-10422",
    )
    assert "okafor" not in json.dumps(entry)


def test_definition_is_strict_with_both_arguments_required():
    schema = tools.GET_ORDER_STATUS.parameters
    assert tools.GET_ORDER_STATUS.name == "get_order_status"
    assert tools.GET_ORDER_STATUS.strict is True
    assert schema["required"] == ["order_id", "email"]
    assert schema["additionalProperties"] is False
    assert set(tools.HANDLERS) == {tool.name for tool in tools.FUNCTION_TOOLS}
