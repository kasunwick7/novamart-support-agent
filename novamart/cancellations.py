"""Cancel an order: the same owner check as an order lookup, a status rule, and a confirmation step held in code.

Rules, all decided here and never by the model:
- who may cancel is orders.check_owner, exactly as for get_order_status (lock,
  validation, one customer per conversation, one NOT_FOUND for wrong email or unknown order);
- only an order whose status is "Processing" can be cancelled;
- the customer must confirm. The first call never cancels: it records the order in
  the Session and returns "confirmation_required", so the model must ask. The
  cancellation runs only when cancel_order is called again for the same order in the
  customer's very next message. A model that skips the question (or is told "just
  do it") still cannot cancel anything in the same turn, and an old, unanswered
  question does not count as a "yes" later.

orders.json is never rewritten. Each cancellation is one appended JSON line in
cancellations.log, and with_cancellations() shows those orders as "Cancelled" to
every tool, so a later status check agrees. Deleting the file undoes the demo.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novamart import orders
from novamart.config import REPO_ROOT
from novamart.session import Session

CANCELLATIONS_LOG = REPO_ROOT / "cancellations.log"

CANCELLABLE_STATUS = "Processing"
CANCELLED_STATUS = "Cancelled"


def cancelled_ids(log_path: Path) -> set[str]:
    """Order IDs cancelled so far, read from the log. A missing log means none."""
    if not log_path.exists():
        return set()
    ids = set()
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            ids.add(json.loads(line)["order_id"])
    return ids


def with_cancellations(all_orders: dict[str, dict[str, Any]], log_path: Path) -> dict[str, dict[str, Any]]:
    """The orders as they are now: logged cancellations shown as "Cancelled". The input is not changed."""
    cancelled = cancelled_ids(log_path)
    return {
        order_id: {**order, "status": CANCELLED_STATUS} if order_id in cancelled else order
        for order_id, order in all_orders.items()
    }


def cancel_order(
    order_id: str,
    email: str,
    session: Session,
    all_orders: dict[str, dict[str, Any]],
    conversation_id: str,
    log_path: Path,
) -> dict[str, Any]:
    """Check, ask for confirmation, or cancel. Returns the tool result as a dict."""
    # 1. The same access check as get_order_status, including its counters and lock.
    order, error = orders.check_owner(order_id, email, session, all_orders)
    if error is not None:
        return error
    canonical_id = order["order_id"]

    # 2. Status rule: checked before asking, so the customer is never asked to
    #    confirm something that cannot happen. The customer owns the order, so the
    #    status may be shown.
    if order["status"] != CANCELLABLE_STATUS:
        return {
            "ok": False,
            "error": "not_cancellable",
            "status": order["status"],
            "message": f"Only orders with status {CANCELLABLE_STATUS} can be cancelled. Nothing was changed. "
            "Tell the customer this order can't be cancelled and give its status.",
        }

    # 3. Confirmation: cancel only if this exact order was put to the customer in
    #    their previous message's turn, and this is the turn right after it.
    confirmed = (
        session.pending_cancellation == canonical_id
        and session.customer_turns == session.pending_cancellation_turn + 1
    )
    if not confirmed:
        session.pending_cancellation = canonical_id
        session.pending_cancellation_turn = session.customer_turns
        return {
            "ok": False,
            "error": "confirmation_required",
            "order": orders.minimal_view(order),
            "message": "Nothing has been cancelled yet. Tell the customer the order ID and items, ask them to "
            "confirm that they want to cancel this order, and wait for their reply. Call cancel_order again "
            "only if their next message clearly confirms.",
        }

    # 4. Cancel: one line appended, then the session forgets the pending question.
    entry = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "conversation_id": conversation_id,
        "order_id": canonical_id,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
    session.pending_cancellation = None  # only after the line is safely written
    return {
        "ok": True,
        "cancelled": True,
        "order": orders.minimal_view({**order, "status": CANCELLED_STATUS}),
        "message": "The order is cancelled.",
    }
