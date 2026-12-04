"""Order lookup: the only code that reads data/orders.json.

Who may see which order is decided here, in code, never by the model:
- input is normalised and validated before any data is read;
- the email must match the order's email;
- a wrong email and an unknown order get the very same result (NOT_FOUND), so
  nobody can probe which order IDs exist;
- a match returns only a few agreed fields, never the email, prices or totals;
- after MAX_FAILED_LOOKUPS failures the session is locked and nothing is read.

Pure functions plus a Session: no model or network calls, so tests cover all of it.
"""

import json
import re
from pathlib import Path
from typing import Any

from novamart.config import REPO_ROOT
from novamart.session import Session

ORDERS_FILE = REPO_ROOT / "data" / "orders.json"

# "ORD" + optional hyphen + exactly five digits, checked after uppercasing and
# removing spaces: "ord-10422" and "ORD 10422" pass, "10422" and "ORD-1" do not.
# The hyphen is optional because removing the space from "ORD 10422" drops it.
# [0-9], not \d: \d also matches non-ASCII digits such as full-width ones.
_ORDER_ID = re.compile(r"ORD-?([0-9]{5})")

# Refund requests above this amount go to a human (story 3). The model gets only
# the yes/no flag, never the price.
BIG_ORDER_USD = 500

# Results the model receives. Wrong email and unknown order share NOT_FOUND on
# purpose: one object, so the two cases can never drift apart.
NOT_FOUND = {
    "ok": False,
    "error": "not_found",
    "message": "No order matches that order ID and email. Share no order details.",
}
INVALID_ORDER_ID = {
    "ok": False,
    "error": "invalid_order_id",
    "message": "Order IDs look like ORD-12345. Ask the customer for the order ID in that form.",
}
EMAIL_REQUIRED = {
    "ok": False,
    "error": "email_required",
    "message": "Ask the customer for the email address used on the order.",
}
LOOKUP_LIMIT_REACHED = {
    "ok": False,
    "error": "lookup_limit_reached",
    "message": "Too many unsuccessful lookups in this conversation. Do not try again; "
    "refer the customer to the NovaMart Help Centre.",
}


def load_orders(path: Path = ORDERS_FILE) -> dict[str, dict[str, Any]]:
    """Read the orders file into a dict keyed by order ID."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {order["order_id"]: order for order in data["orders"]}


def normalise_order_id(raw: str) -> str | None:
    """Return the order ID as ORD-12345, or None if it is not one."""
    compact = re.sub(r"\s+", "", str(raw or "")).upper()
    match = _ORDER_ID.fullmatch(compact)
    return f"ORD-{match.group(1)}" if match else None


def normalise_email(raw: str) -> str:
    """Trim and lowercase an email so " James.Okafor@Example.com " matches."""
    return str(raw or "").strip().lower()


def minimal_view(order: dict[str, Any]) -> dict[str, Any]:
    """The only order fields the model may see. Built field by field, never copied."""
    view = {
        "order_id": order["order_id"],
        "status": order["status"],
        "order_date": order["order_date"],
        "items": [item["name"] for item in order.get("items", [])],
        "tracking_number": order.get("tracking_number"),
        "total_over_500": order.get("total_usd", 0) > BIG_ORDER_USD,
    }
    # Delivered orders have a delivery_date, the rest an estimated_delivery. Keep the
    # key's own name so the model can tell "delivered on" from "expected on".
    for key in ("delivery_date", "estimated_delivery"):
        if key in order:
            view[key] = order[key]
    return view


def get_order_status(order_id: str, email: str, session: Session, orders: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Look up one order for the customer who placed it. Returns a result dict for the model."""
    # 1. Locked sessions read nothing, whatever the arguments are.
    if session.locked:
        return dict(LOOKUP_LIMIT_REACHED)

    # 2. Validate before reading. These are not failures: nothing was looked up.
    canonical_id = normalise_order_id(order_id)
    if canonical_id is None:
        return dict(INVALID_ORDER_ID)
    customer_email = normalise_email(email)
    if not customer_email:
        return dict(EMAIL_REQUIRED)

    # 3. The lookup itself, and the access check, in code.
    session.order_lookups += 1
    order = orders.get(canonical_id)
    if order is None or normalise_email(order.get("customer_email", "")) != customer_email:
        session.failed_lookups += 1
        return dict(NOT_FOUND)

    session.verified_email = customer_email
    return {"ok": True, "order": minimal_view(order)}
