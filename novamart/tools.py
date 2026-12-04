"""The agent's function tools: what the model is told about them, and the dispatcher that runs them.

The model never runs code. When it wants a tool, its response holds a
"function_call" item with a name and the arguments as a JSON string. Our chat
loop hands that to dispatch(), which:
- runs only tools on the allow-list (HANDLERS);
- parses the arguments itself (they are untrusted model output);
- turns any failure into a JSON error, never a stack trace;
- returns JSON with sorted keys, so equal results are byte-identical.

Two tools: get_order_status (story 2) and escalate_to_human (story 3). Adding a
tool means one definition in FUNCTION_TOOLS and one handler in HANDLERS.
"""

import functools
import json
import logging
from collections.abc import Callable
from typing import Any

from azure.ai.projects.models import FunctionTool

from novamart import escalations, orders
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

FUNCTION_TOOLS = [GET_ORDER_STATUS, ESCALATE_TO_HUMAN]


@functools.cache
def _orders() -> dict[str, dict[str, Any]]:
    """orders.json, read once per process."""
    return orders.load_orders()


def _get_order_status(args: dict[str, Any], session: Session) -> dict[str, Any]:
    order_id, email = args.get("order_id"), args.get("email")
    if not isinstance(order_id, str) or not isinstance(email, (str, type(None))):
        return {"ok": False, "error": "invalid_arguments", "message": "order_id and email must be text."}
    return orders.get_order_status(order_id, email or "", session, _orders())


def _escalate_to_human(args: dict[str, Any], session: Session) -> dict[str, Any]:
    reason, summary = args.get("reason"), args.get("summary")
    if not isinstance(reason, str) or not isinstance(summary, str):
        return {"ok": False, "error": "invalid_arguments", "message": "reason and summary must be text."}
    # Code supplies what the model must not choose: the conversation ID and the log file.
    # ESCALATIONS_LOG is read at call time, so tests can point it at a temporary file.
    return escalations.escalate(reason, summary, session, current_conversation_id(), escalations.ESCALATIONS_LOG)


# The allow-list: tool name -> handler(arguments, session). Nothing else can run.
HANDLERS: dict[str, Callable[[dict[str, Any], Session], dict[str, Any]]] = {
    "get_order_status": _get_order_status,
    "escalate_to_human": _escalate_to_human,
}


def to_json(result: dict[str, Any]) -> str:
    """Serialise a tool result. Sorted keys: the same result always gives the same bytes."""
    return json.dumps(result, sort_keys=True, ensure_ascii=False)


def dispatch(name: str, arguments_json: str, session: Session) -> str:
    """Run one tool call from the model and return the JSON text to send back to it."""
    handler = HANDLERS.get(name)
    args: Any = None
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
        else:
            try:
                result = handler(args, session)
            except Exception as exc:  # a tool must never crash the chat or show a stack trace
                log_event("tool_failed", level=logging.ERROR, tool=name, error=type(exc).__name__)
                result = {"ok": False, "error": "tool_failed", "message": "The tool failed. Apologise and suggest the Help Centre."}

    # The order ID and escalation reason are safe to log. The email and the escalation
    # summary (customer text) are not logged here at all; masking is a second guard.
    known_args = args if isinstance(args, dict) else {}
    log_event(
        "tool_called",
        tool=name,
        result="ok" if result.get("ok") else result.get("error"),
        order_id=known_args.get("order_id"),
        # Only a valid category: anything else is untrusted model text.
        reason=known_args.get("reason") if known_args.get("reason") in escalations.REASONS else None,
        order_lookups=session.order_lookups,
        failed_lookups=session.failed_lookups,
    )
    return to_json(result)
