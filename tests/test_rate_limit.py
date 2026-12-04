"""The token bucket, driven by a fake clock: no sleeping, no model calls."""

from novamart.rate_limit import TokenBucket


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def bucket(rate=6, burst=3):
    clock = FakeClock()
    return TokenBucket(rate_per_minute=rate, burst=burst, clock=clock), clock


def test_burst_is_allowed_then_extra_messages_are_refused():
    limiter, _ = bucket(burst=3)
    assert [limiter.allow() for _ in range(5)] == [True, True, True, False, False]


def test_service_resumes_once_the_rate_allows():
    limiter, clock = bucket(rate=6, burst=3)  # one new token every 10 s
    for _ in range(3):
        limiter.allow()
    assert limiter.allow() is False
    clock.advance(9.9)
    assert limiter.allow() is False
    clock.advance(0.2)
    assert limiter.allow() is True
    assert limiter.allow() is False


def test_refused_messages_do_not_use_up_tokens():
    limiter, clock = bucket(rate=6, burst=1)
    limiter.allow()
    for _ in range(10):
        limiter.allow()  # refused, so nothing is taken
    clock.advance(10)
    assert limiter.allow() is True


def test_bucket_never_holds_more_than_the_burst():
    limiter, clock = bucket(rate=6, burst=3)
    clock.advance(3600)  # an hour idle earns 360 tokens, but the bucket caps at 3
    assert [limiter.allow() for _ in range(4)] == [True, True, True, False]


def test_steady_messages_at_the_rate_are_never_refused():
    limiter, clock = bucket(rate=6, burst=1)
    for _ in range(20):
        assert limiter.allow() is True
        clock.advance(10)
