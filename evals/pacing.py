"""Pace live tests and the evaluation to the model deployment's token limit.

The gpt-5-mini deployment allows 20,000 tokens a minute (Azure portal, or
`az cognitiveservices account deployment list`), and one customer turn uses about
5,000-8,000. Run back to back, the live suite spends that in seconds and Azure
answers HTTP 429 until the minute's budget refills.

TokenPacer is a sliding window, the same idea Azure uses on its side: it listens
to the log lines that carry token counts (turn_completed, message_filtered),
remembers when and how many tokens were spent, and tells the next live test how
long to wait until the last 60 seconds hold at most `limit` tokens.

The agent itself is not paced: a customer types far slower than this, and a real
429 is handled by novamart/retry.py.
"""

import logging
import time
from collections.abc import Callable

WINDOW_S = 60.0  # Azure's limits renew per minute


class TokenPacer(logging.Handler):
    """Records the tokens each turn used and says how long to wait before the next test."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        super().__init__(level=logging.INFO)
        self.clock = clock
        self.spent: list[tuple[float, int]] = []  # (when, tokens), oldest first
        self.total_wait_s = 0.0

    def emit(self, record: logging.LogRecord) -> None:
        fields = getattr(record, "fields", {})
        tokens = (fields.get("input_tokens") or 0) + (fields.get("output_tokens") or 0)
        if tokens:
            self.spent.append((self.clock(), tokens))

    def seconds_until_under(self, limit: int) -> float:
        """Seconds until the tokens spent in the last WINDOW_S are at most `limit` (0 if already)."""
        now = self.clock()
        self.spent = [(when, n) for when, n in self.spent if now - when < WINDOW_S]
        used = sum(n for _, n in self.spent)
        wait = 0.0
        for when, n in self.spent:  # oldest first: these leave the window soonest
            if used <= limit:
                break
            used -= n
            wait = when + WINDOW_S - now
        return max(wait, 0.0)
