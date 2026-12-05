"""The live-test token pacer, with a fake clock: no waiting, no model calls."""

import logging

from evals.pacing import WINDOW_S, TokenPacer


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def spend(pacer, tokens, event="turn_completed"):
    record = logging.LogRecord("novamart", logging.INFO, __file__, 1, event, None, None)
    record.fields = {"input_tokens": tokens - 100, "output_tokens": 100}
    pacer.handle(record)


def test_no_wait_while_under_the_limit():
    pacer = TokenPacer(clock=Clock())
    spend(pacer, 5000)
    assert pacer.seconds_until_under(8000) == 0


def test_waits_until_enough_old_turns_leave_the_window():
    clock = Clock()
    pacer = TokenPacer(clock=clock)
    spend(pacer, 6000)  # at t=1000
    clock.now += 10
    spend(pacer, 6000)  # at t=1010
    clock.now += 5  # t=1015: 12,000 in the window
    # Dropping the first turn (leaves at t=1060) brings it to 6,000.
    assert pacer.seconds_until_under(8000) == 1000 + WINDOW_S - 1015


def test_old_turns_outside_the_window_do_not_count():
    clock = Clock()
    pacer = TokenPacer(clock=clock)
    spend(pacer, 15000)
    clock.now += WINDOW_S
    assert pacer.seconds_until_under(8000) == 0
    assert pacer.spent == []


def test_log_lines_without_tokens_are_ignored():
    pacer = TokenPacer(clock=Clock())
    record = logging.LogRecord("novamart", logging.INFO, __file__, 1, "tool_called", None, None)
    record.fields = {"tool": "get_order_status"}
    pacer.handle(record)
    pacer.handle(logging.LogRecord("novamart", logging.INFO, __file__, 1, "plain", None, None))
    assert pacer.spent == []


def test_filtered_turns_count_too():
    pacer = TokenPacer(clock=Clock())
    spend(pacer, 9000, event="message_filtered")
    assert pacer.seconds_until_under(8000) == WINDOW_S
