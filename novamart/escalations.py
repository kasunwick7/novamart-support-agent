"""Hand a conversation to a human: check the request, then append one line to escalations.log.

The system prompt decides *when* to escalate (PLAN decision 6). This module decides
*what* gets written: the model's arguments are untrusted, so a made-up category or
an empty summary never reaches the log, and emails in the summary are masked.

escalations.log is JSON Lines: one JSON object per line, only ever appended. Earlier
lines are never rewritten, and json.dumps escapes newlines, so one escalation is
always exactly one line.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novamart.config import REPO_ROOT
from novamart.logging_setup import mask_email
from novamart.session import Session

ESCALATIONS_LOG = REPO_ROOT / "escalations.log"

# The only reason categories, most serious first. When several apply, the prompt
# tells the model to pick the first of them that fits.
REASONS = ("legal", "refund_over_500", "angry", "other")

ESCALATED = {"ok": True, "message": "Escalated. A human colleague will follow up with the customer."}
ALREADY_ESCALATED = {
    "ok": True,
    "already_escalated": True,
    "message": "This conversation is already with a human colleague, who will follow up.",
}


def escalate(reason: str, summary: str, session: Session, conversation_id: str, log_path: Path) -> dict[str, Any]:
    """Validate one escalation and append it to log_path. Returns the tool result as a dict."""
    # One escalation per conversation, held in code: a customer who stays angry
    # for several messages still produces exactly one line. Checked first, so an
    # escalated conversation never gets an error (which would send the customer
    # to the Help Centre instead).
    if session.escalation_reason is not None:
        return dict(ALREADY_ESCALATED)
    if reason not in REASONS:
        return {"ok": False, "error": "invalid_reason", "message": f"reason must be one of: {', '.join(REASONS)}."}
    summary = summary.strip()
    if not summary:
        return {"ok": False, "error": "summary_required", "message": "The summary was empty, so nothing was escalated."}

    entry = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "conversation_id": conversation_id,
        "reason": reason,
        "summary": mask_email(summary),
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
    session.escalation_reason = reason  # only after the line is safely written
    return dict(ESCALATED)  # a copy, like orders.py: no caller can change the constant
