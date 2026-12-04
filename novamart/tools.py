"""The agent's function tools: what the model is told about them, and the dispatcher that runs them.

The model never runs code. When it wants a tool, its response holds a
"function_call" item with a name and the arguments as a JSON string. Our chat
loop hands that to dispatch(), which:
- runs only tools on the allow-list (HANDLERS);
- parses the arguments itself (they are untrusted model output);
- turns any failure into a JSON error, never a stack trace;
- returns JSON with sorted keys, so equal results are byte-identical.

Story 3 adds escalate_to_human with one definition and one handler.
"""

import functools
import json
import logging
from collections.abc import Callable
from typing import Any

from azure.ai.projects.models import FunctionTool

from novamart import orders
from novamart.logging_setup import log_event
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

FUNCTION_TOOLS = [GET_ORDER_STATUS]


@functools.cache
def _orders() -> dict[str, dict[str, Any]]:
    """orders.json, read once per process."""
    return orders.load_orders()


def _get_order_status(args: dict[str, Any], session: Session) -> dict[str, Any]:
    order_id, email = args.get("order_id"), args.get("email")
    if not isinstance(order_id, str) or not isinstance(email, (str, type(None))):
        return {"ok": False, "error": "invalid_arguments", "message": "order_id and email must be text."}
    return orders.get_order_status(order_id, email or "", session, _orders())


# The allow-list: tool name -> handler(arguments, session). Nothing else can run.
HANDLERS: dict[str, Callable[[dict[str, Any], Session], dict[str, Any]]] = {
    "get_order_status": _get_order_status,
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

    # The order ID is safe to log; the email is not logged at all (masking is a second guard).
    log_event(
        "tool_called",
        tool=name,
        result="ok" if result.get("ok") else result.get("error"),
        order_id=args.get("order_id") if isinstance(args, dict) else None,
        order_lookups=session.order_lookups,
        failed_lookups=session.failed_lookups,
    )
    return to_json(result)
