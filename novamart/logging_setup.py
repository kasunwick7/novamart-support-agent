"""Structured JSON logging with a conversation ID and masked emails.

Each log record becomes one JSON object per line in logs/novamart.log. The current
conversation ID is attached automatically, and every email address in the final
line is masked, so no caller can leak one by accident.
"""

import json
import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from novamart.config import REPO_ROOT

LOGGER_NAME = "novamart"

# The conversation the current code is serving; "-" before a conversation starts.
_conversation_id: ContextVar[str] = ContextVar("conversation_id", default="-")

# First character of the local part is kept, the rest replaced: j***@example.com
# Deny-list on purpose: any character except whitespace and address delimiters
# counts as part of the address, so unusual addresses (josé@, o'brien@) are still
# masked. Over-masking a little is safe; missing an address is not.
# Public: the reply check (novamart/reply_check.py) finds emails with the same pattern.
_LOCAL = r"[^\s@\"<>(),;:\[\]]"
EMAIL_RE = re.compile(rf"({_LOCAL}){_LOCAL}*@([\w-]+(?:\.[\w-]+)+)")


def mask_email(text: str) -> str:
    """Replace every email address in text with a masked form."""
    return EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)


def set_conversation_id(conversation_id: str) -> None:
    _conversation_id.set(conversation_id)


def current_conversation_id() -> str:
    """The conversation being served, as stamped on every log line ("-" before one starts)."""
    return _conversation_id.get()


class JsonFormatter(logging.Formatter):
    """Formats a record as one JSON line: time, level, conversation ID, event, fields."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "conversation_id": _conversation_id.get(),
            "event": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        # Mask the whole serialised line, so nested values are covered too.
        return mask_email(json.dumps(entry, default=str, ensure_ascii=False))


def setup_logging(log_dir: Path = REPO_ROOT / "logs", level: int = logging.INFO) -> logging.Logger:
    """Send the novamart logger to a JSON-lines file. Safe to call more than once."""
    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_dir / "novamart.log", encoding="utf-8")
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False  # keep JSON lines off the console
    return logger


def log_event(event: str, level: int = logging.INFO, **fields: object) -> None:
    """Log a named event with structured fields, e.g. log_event("turn_completed", latency_ms=120)."""
    logging.getLogger(LOGGER_NAME).log(level, event, extra={"fields": fields})
