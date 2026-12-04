"""Per-conversation rate limiting with a token bucket.

The bucket holds at most `burst` tokens and refills at `rate_per_minute`. Each
message to the model takes one token; with none left, the message is turned away
before any model call. So a few quick messages are fine (the burst), but a steady
flood is held to the average rate, protecting cost and the project's token quota.

No background timer: on each message the bucket adds the tokens earned since the
last check. The clock is a parameter, so tests step time forward without sleeping.
"""

import time
from collections.abc import Callable

SLOW_DOWN_REPLY = "You're sending messages a little fast. Please wait a few seconds, then try again."


class TokenBucket:
    """One conversation's allowance of messages to the model."""

    def __init__(self, rate_per_minute: int, burst: int, clock: Callable[[], float] = time.monotonic):
        self.rate_per_second = rate_per_minute / 60
        self.burst = burst
        self.clock = clock
        self.tokens = float(burst)  # a new conversation starts with a full bucket
        self.updated = clock()

    def allow(self) -> bool:
        """Take one token if there is one. True means the message may go to the model."""
        now = self.clock()
        # monotonic time never goes backwards, but max() keeps a bad clock harmless
        elapsed = max(0.0, now - self.updated)
        self.tokens = min(self.burst, self.tokens + elapsed * self.rate_per_second)
        self.updated = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False
