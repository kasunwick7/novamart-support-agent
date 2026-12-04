"""Retries for Foundry calls: one visible, logged policy.

The OpenAI client can retry on its own, but silently; chat.main turns that off
(max_retries=0) so every retry goes through call_with_retry and shows in the log.

Transient errors are retried with exponential backoff and jitter:
- 429 RateLimitError: the deployment's token quota for this minute is used up;
- 5xx InternalServerError: a problem on Foundry's side;
- APIConnectionError: the network failed before an answer came back.

Never retried:
- permanent errors (400 including content filter, 401, 403, 404): the same
  request fails the same way again;
- APITimeoutError: we already waited MODEL_TIMEOUT_SECONDS and the model may still
  be working; a retry could add the customer's message to the conversation twice.

When retries run out, the last error is raised again and the caller shows a
fallback reply. Logs hold the error type, HTTP status, attempt and delay only,
never request or response text.
"""

import logging
import random
import time
from collections.abc import Callable
from typing import TypeVar

import openai

from novamart.logging_setup import log_event

MAX_ATTEMPTS = 3  # the first try plus two retries
BASE_DELAY_S = 1.0  # first backoff wait; doubles each retry
MAX_DELAY_S = 10.0  # longest wait we accept, ours or the server's Retry-After
MODEL_TIMEOUT_SECONDS = 60.0  # per Foundry call; replies normally take 5-20 s

# For project.get_openai_client(**CLIENT_OPTIONS): the client's own retries off, so
# they cannot hide in front of ours (or multiply them), and our timeout instead of
# its 600 s. The chat and the live tests use the same options.
CLIENT_OPTIONS = {"max_retries": 0, "timeout": MODEL_TIMEOUT_SECONDS}

RETRYABLE = (openai.RateLimitError, openai.InternalServerError, openai.APIConnectionError)

T = TypeVar("T")

# How call_with_retry waits. Tests replace it (tests/conftest.py) so nothing really sleeps.
sleep: Callable[[float], None] = time.sleep


def backoff_delay(attempt: int, rand: Callable[[], float] = random.random) -> float:
    """Seconds to wait after failed attempt n (1-based): 1 s, 2 s, 4 s ... capped, times 0.5-1.0 jitter."""
    return min(MAX_DELAY_S, BASE_DELAY_S * 2 ** (attempt - 1)) * (0.5 + 0.5 * rand())


def retry_after(exc: openai.APIError) -> float | None:
    """The wait the server asked for, in seconds, or None if it did not say.

    Azure sends "retry-after-ms" and/or "retry-after" (seconds). An HTTP-date
    value, which Azure does not send, is ignored.
    """
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    for name, per_second in (("retry-after-ms", 1000), ("retry-after", 1)):
        raw = headers.get(name)
        if raw is None:
            continue
        try:
            seconds = float(raw) / per_second
        except ValueError:
            continue
        if seconds >= 0:
            return seconds
    return None


def call_with_retry(call: Callable[[], T], what: str) -> T:
    """Run call(); retry transient Foundry errors, then re-raise the last one.

    `what` names the call in the log (e.g. "responses.create").
    """
    attempt = 1
    while True:
        try:
            return call()
        except openai.APIError as exc:
            fields = {
                "call": what,
                "attempt": attempt,
                "error": type(exc).__name__,
                "status_code": getattr(exc, "status_code", None),
                # The wait Foundry asked for (None if it did not say): shows whether the cap fits.
                "retry_after_s": retry_after(exc),
            }
            # Timeout first: APITimeoutError is a kind of APIConnectionError.
            if isinstance(exc, openai.APITimeoutError):
                reason = "timeout"
            elif not isinstance(exc, RETRYABLE):
                raise  # permanent: retrying cannot help; the caller decides what to show
            elif attempt >= MAX_ATTEMPTS:
                reason = "attempts_exhausted"
            else:
                asked = fields["retry_after_s"]
                if asked is not None and asked > MAX_DELAY_S:
                    reason = "retry_after_too_long"
                else:
                    delay = backoff_delay(attempt) if asked is None else asked
                    log_event("model_call_retry", level=logging.WARNING, delay_s=round(delay, 2), **fields)
                    sleep(delay)
                    attempt += 1
                    continue
            log_event("model_call_gave_up", level=logging.WARNING, reason=reason, **fields)
            raise
