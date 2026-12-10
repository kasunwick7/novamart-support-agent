"""The agent's function tools: what the model is told about them, and the dispatcher that runs them.

The model never runs code. When it wants a tool, its response holds a
"function_call" item with a name and the arguments as a JSON string. Our chat
loop hands that to dispatch(), which:
- runs only tools on the allow-list (HANDLERS);
- parses the arguments itself (they are untrusted model output) and checks them
  against the tool's own schema: exact keys, text only, length limits;
- turns any failure into a JSON error, never a stack trace;
- stops waiting for a handler after TOOL_TIMEOUT_SECONDS (story 7);
- returns JSON with sorted keys, so equal results are byte-identical.

Four tools: get_order_status (story 2), escalate_to_human (story 3),
list_my_orders (story 6) and cancel_order. Adding a tool means one definition in
FUNCTION_TOOLS and one handler in HANDLERS.
"""

import contextvars
import functools
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from azure.ai.projects.models import FunctionTool

from novamart import cancellations, escalations, orders
from novamart.logging_setup import current_conversation_id, log_event
from novamart.session import Session

# What the model sees. With strict=True Foundry enforces the schema: both
# arguments present, both strings, no extra fields.
GET_ORDER_STATUS = FunctionTool(
    name="get_order_status",
    description=(
        "Look up the status of one NovaMart order. Only call this when the customer has given "
        "both the order ID and the email address used on the order; if either is missing, ask "
        "for it instead. Returns only that order's status, dates, item names and tracking number, "
        "or an error code."
    ),
    parameters={
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "The order ID exactly as the customer gave it, e.g. ORD-10422."},
            "email": {"type": "string", "description": "The email address the customer gave for the order."},
        },
        "required": ["order_id", "email"],
        "additionalProperties": False,
    },
    strict=True,
)

ESCALATE_TO_HUMAN = FunctionTool(
    name="escalate_to_human",
    description=(
        "Hand this conversation to a human colleague, who will follow up with the customer. "
        "Call it once, when the system prompt's escalation rules say so. Returns ok, or an error code."
    ),
    parameters={
        "type": "object",
        "properties": {
            # enum: with strict=True, Foundry refuses any other value before our code runs.
            "reason": {
                "type": "string",
                "enum": list(escalations.REASONS),
                "description": "The most serious reason that applies: legal, then refund_over_500, then angry; other only if the customer asks for a human.",
            },
            "summary": {
                "type": "string",
                "description": "One or two sentences on this customer's issue, for the human colleague. No email addresses.",
            },
        },
        "required": ["reason", "summary"],
        "additionalProperties": False,
    },
    strict=True,
)

# Story 6. No arguments on purpose: whose orders to list comes only from the
# Session (the customer verified in this conversation), never from the model.
LIST_MY_ORDERS = FunctionTool(
    name="list_my_orders",
    description=(
        "List all orders of the customer already verified in this conversation by get_order_status, "
        "for questions like 'and my other order?'. Takes no arguments. Returns each order's status, "
        "dates, item names and tracking number, or an error code."
    ),
    parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    strict=True,
)

# Same two arguments and the same owner check as get_order_status. Confirmation is
# enforced in cancellations.py, not by an argument: a "confirmed": true flag would be
# the model's word, and the model can be talked into anything.
CANCEL_ORDER = FunctionTool(
    name="cancel_order",
    description=(
        "Cancel one NovaMart order. Needs the order ID and the email address used on the order. "
        "Only orders with status Processing can be cancelled. The first call never cancels: it returns "
        "confirmation_required, and you must ask the customer to confirm. Call it again for the same order "
        "only after the customer confirms in their next message. Returns the result or an error code."
    ),
    parameters={
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "The order ID exactly as the customer gave it, e.g. ORD-10423."},
            "email": {"type": "string", "description": "The email address the customer gave for the order."},
        },
        "required": ["order_id", "email"],
        "additionalProperties": False,
    },
    strict=True,
)

FUNCTION_TOOLS = [GET_ORDER_STATUS, ESCALATE_TO_HUMAN, LIST_MY_ORDERS, CANCEL_ORDER]

# Longest text accepted per argument. Strict schemas cannot say this, so code does.
# order_id: "ORD-10422" with room for stray spaces; email: the email standard's maximum;
# reason: the longest category; summary: a few sentences for the colleague.
MAX_ARGUMENT_LENGTHS = {"order_id": 20, "email": 254, "reason": 20, "summary": 1000}


def validate_arguments(name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """None if args match the tool's schema, else an invalid_arguments result.

    The expected names come from the same FunctionTool definition the model is given,
    so the contract and the check cannot drift apart. Errors name the field, never its value.
    """
    expected = set(next(tool.parameters["properties"] for tool in FUNCTION_TOOLS if tool.name == name))
    missing, extra = sorted(expected - args.keys()), sorted(args.keys() - expected)
    if missing or extra:
        problems = [f"missing {', '.join(missing)}"] if missing else []
        problems += [f"unexpected {', '.join(map(str, extra))}"] if extra else []
        return {"ok": False, "error": "invalid_arguments", "message": f"Wrong arguments: {'; '.join(problems)}."}
    for field in sorted(expected):
        value, limit = args[field], MAX_ARGUMENT_LENGTHS[field]
        if not isinstance(value, str) or len(value) > limit:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": f"{field} must be text of at most {limit} characters.",
            }
    return None


@functools.cache
def _orders() -> dict[str, dict[str, Any]]:
    """orders.json, read once per process. Never changed: cancellations live in their own log."""
    return orders.load_orders()


def _current_orders() -> dict[str, dict[str, Any]]:
    """The orders as they are now, with logged cancellations, so every tool sees the same status.

    CANCELLATIONS_LOG is read at call time, so tests can point it at a temporary file.
    """
    return cancellations.with_cancellations(_orders(), cancellations.CANCELLATIONS_LOG)


# Handlers run only after validate_arguments: every argument is present and is text.
def _get_order_status(args: dict[str, Any], session: Session) -> dict[str, Any]:
    return orders.get_order_status(args["order_id"], args["email"], session, _current_orders())


def _list_my_orders(args: dict[str, Any], session: Session) -> dict[str, Any]:
    # args is always {} here: validate_arguments rejects any key for this tool.
    return orders.list_my_orders(session, _current_orders())


def _cancel_order(args: dict[str, Any], session: Session) -> dict[str, Any]:
    # Code supplies the conversation ID and the log file, as for escalations.
    return cancellations.cancel_order(
        args["order_id"],
        args["email"],
        session,
        _current_orders(),
        current_conversation_id(),
        cancellations.CANCELLATIONS_LOG,
    )


def _escalate_to_human(args: dict[str, Any], session: Session) -> dict[str, Any]:
    # Code supplies what the model must not choose: the conversation ID and the log file.
    # ESCALATIONS_LOG is read at call time, so tests can point it at a temporary file.
    return escalations.escalate(
        args["reason"], args["summary"], session, current_conversation_id(), escalations.ESCALATIONS_LOG
    )


Handler = Callable[[dict[str, Any], Session], dict[str, Any]]

# The allow-list: tool name -> handler(arguments, session). Nothing else can run.
HANDLERS: dict[str, Handler] = {
    "get_order_status": _get_order_status,
    "escalate_to_human": _escalate_to_human,
    "list_my_orders": _list_my_orders,
    "cancel_order": _cancel_order,
}


# Every tool reads or appends a local file in milliseconds; 5 s means something is stuck.
TOOL_TIMEOUT_SECONDS = 5.0
TOOL_TIMEOUT = {
    "ok": False,
    "error": "tool_timeout",
    "message": "The tool took too long to answer. Apologise and suggest the Help Centre.",
}
TOOL_FAILED = {"ok": False, "error": "tool_failed", "message": "The tool failed. Apologise and suggest the Help Centre."}


class ToolTimedOut(Exception):
    """The handler was still running when the time limit ran out."""


def run_with_timeout(handler: Handler, args: dict[str, Any], session: Session) -> dict[str, Any]:
    """Run a handler, waiting at most TOOL_TIMEOUT_SECONDS for it.

    The handler runs in its own thread so the chat can stop waiting. Python cannot
    stop a thread, so a stuck handler keeps running in the background (daemon=True:
    it never keeps the program from exiting) and may still change the Session or
    write an escalation after the model was told it timed out. Every tool finishes in
    milliseconds, so this is a backstop for responsiveness, not cancellation (README,
    Reliability). A handler's own exception is raised here as if it had been called directly.

    A new thread starts with empty context variables, which would lose the
    conversation ID that log lines and escalations carry; so the handler runs in a
    copy of the caller's context.
    """
    outcome: dict[str, Any] = {}
    context = contextvars.copy_context()

    def work() -> None:
        try:
            outcome["result"] = handler(args, session)
        except Exception as exc:  # handed to the waiting thread below
            outcome["error"] = exc

    worker = threading.Thread(target=context.run, args=(work,), name="tool-handler", daemon=True)
    worker.start()
    worker.join(TOOL_TIMEOUT_SECONDS)
    if worker.is_alive():
        raise ToolTimedOut
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def to_json(result: dict[str, Any]) -> str:
    """Serialise a tool result. Sorted keys: the same result always gives the same bytes."""
    return json.dumps(result, sort_keys=True, ensure_ascii=False)


def dispatch(name: str, arguments_json: str, session: Session) -> str:
    """Run one tool call from the model and return the JSON text to send back to it."""
    handler = HANDLERS.get(name)
    args: Any = None
    checked_args: dict[str, Any] = {}  # set only once the arguments pass validate_arguments
    if handler is None:
        result = {"ok": False, "error": "unknown_tool", "message": f"There is no tool named {name!r}."}
    else:
        try:
            args = json.loads(arguments_json or "{}")
        # ValueError covers JSONDecodeError and numbers too long to parse;
        # RecursionError covers absurdly deep nesting.
        except (ValueError, RecursionError):
            args = None
        if not isinstance(args, dict):
            result = {"ok": False, "error": "invalid_arguments", "message": "Arguments must be a JSON object."}
        elif (invalid := validate_arguments(name, args)) is not None:
            result = invalid
        else:
            checked_args = args
            # Tools are not retried (author decision): a timeout or crash goes back to
            # the model as JSON, and the model apologises and suggests the Help Centre.
            try:
                result = run_with_timeout(handler, args, session)
            except ToolTimedOut:
                result = TOOL_TIMEOUT
            except Exception as exc:  # a tool must never crash the chat or show a stack trace
                log_event("tool_failed", level=logging.ERROR, tool=name, error=type(exc).__name__)
                result = TOOL_FAILED

    # Logged only after validation (short text): the order ID, the escalation reason,
    # and the email, which JsonFormatter masks on the finished line (j***@example.com),
    # so a lookup can be matched to a customer without storing the address. The
    # escalation summary (free customer text) is never logged here.
    log_event(
        "tool_called",
        tool=name,
        result="ok" if result.get("ok") else result.get("error"),
        order_id=checked_args.get("order_id"),
        email=checked_args.get("email"),
        # Only a valid category: anything else is untrusted model text.
        reason=checked_args.get("reason") if checked_args.get("reason") in escalations.REASONS else None,
        order_lookups=session.order_lookups,
        failed_lookups=session.failed_lookups,
        pending_cancellation=session.pending_cancellation,
    )
    return to_json(result)
