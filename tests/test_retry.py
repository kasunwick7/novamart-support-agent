"""The retry policy for Foundry calls. No network and no real waiting: the
retry_waits fixture (tests/conftest.py) records each wait instead of sleeping."""

import pytest
from api_errors import connection_error, status_error, timeout_error

from novamart import retry


class Calls:
    """A call that raises the queued errors in order, then returns "ok". Counts attempts."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.count = 0

    def __call__(self):
        self.count += 1
        if self.errors:
            raise self.errors.pop(0)
        return "ok"


def run(call):
    return retry.call_with_retry(call, "responses.create")


@pytest.mark.parametrize("error", [status_error(429), status_error(500), status_error(503), connection_error()])
def test_transient_error_is_retried_then_succeeds(error, retry_waits):
    call = Calls(error)
    assert run(call) == "ok"
    assert (call.count, len(retry_waits)) == (2, 1)


def test_backoff_doubles_with_jitter_between_half_and_full():
    assert retry.backoff_delay(1, rand=lambda: 0.0) == 0.5
    assert retry.backoff_delay(1, rand=lambda: 1.0) == 1.0
    assert retry.backoff_delay(2, rand=lambda: 1.0) == 2.0
    assert retry.backoff_delay(10, rand=lambda: 1.0) == retry.MAX_DELAY_S  # capped


def test_gives_up_after_max_attempts_and_raises_the_last_error():
    last = status_error(502)
    call = Calls(status_error(500), status_error(503), last)
    with pytest.raises(type(last)) as raised:
        run(call)
    assert raised.value is last
    assert call.count == retry.MAX_ATTEMPTS


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_permanent_errors_are_not_retried(status, retry_waits):
    call = Calls(status_error(status))
    with pytest.raises(type(status_error(status))):
        run(call)
    assert (call.count, retry_waits) == (1, [])


def test_a_timeout_is_not_retried(retry_waits):
    call = Calls(timeout_error())
    with pytest.raises(type(timeout_error())):
        run(call)
    assert (call.count, retry_waits) == (1, [])


@pytest.mark.parametrize(("headers", "expected"), [({"retry-after": "2"}, 2.0), ({"retry-after-ms": "1500"}, 1.5)])
def test_server_retry_after_replaces_the_backoff(headers, expected, retry_waits):
    run(Calls(status_error(429, headers)))
    assert retry_waits == [expected]


def test_retry_after_longer_than_the_cap_gives_up_without_waiting(retry_waits):
    call = Calls(status_error(429, {"retry-after": "60"}))
    with pytest.raises(type(status_error(429))):
        run(call)
    assert (call.count, retry_waits) == (1, [])


def test_unreadable_retry_after_falls_back_to_backoff(retry_waits):
    run(Calls(status_error(429, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"})))
    assert 0.5 <= retry_waits[0] <= 1.0


def test_retries_and_give_ups_are_logged_without_text(logged):
    with pytest.raises(type(status_error(500))):
        run(Calls(status_error(429), status_error(500, body={"message": "secret customer text"}), status_error(500)))
    events, text = logged()
    retries = [e for e in events if e["event"] == "model_call_retry"]
    assert [(e["attempt"], e["status_code"], e["error"]) for e in retries] == [
        (1, 429, "RateLimitError"),
        (2, 500, "InternalServerError"),
    ]
    assert all(e["call"] == "responses.create" and "delay_s" in e for e in retries)
    [gave_up] = [e for e in events if e["event"] == "model_call_gave_up"]
    assert (gave_up["reason"], gave_up["attempt"]) == ("attempts_exhausted", 3)
    assert "secret customer text" not in text


def test_timeout_and_long_retry_after_log_their_reason(logged):
    for error in (timeout_error(), status_error(429, {"retry-after": "60"})):
        with pytest.raises(type(error)):
            run(Calls(error))
    events, _ = logged()
    gave_up = [(e["reason"], e["retry_after_s"]) for e in events if e["event"] == "model_call_gave_up"]
    assert gave_up == [("timeout", None), ("retry_after_too_long", 60.0)]


def test_permanent_errors_are_left_to_the_caller_to_log(logged):
    with pytest.raises(type(status_error(400))):
        run(Calls(status_error(400)))
    events, _ = logged()
    assert events == []
