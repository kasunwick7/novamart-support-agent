"""Trust state for one conversation, held in code and never by the model.

The model can be talked into things ("I'm already verified", "reset your counter"),
so anything that grants or limits access lives here. The model never sees this
object; it only sees the tool results our code builds from it.

One customer per conversation (story 6): verified_email is set by the first
matching lookup and never changes after that. Follow-up questions ("and my other
order?") are answered for that customer only; another customer's email is refused
in orders.py before any data is read. A different customer starts a new conversation.
"""

from dataclasses import dataclass

# Failed lookups (wrong email or unknown order) allowed per conversation.
# A malformed order ID or a missing email is not a failure: nothing was looked up.
MAX_FAILED_LOOKUPS = 3


@dataclass
class Session:
    """What this conversation has proven so far. One per conversation."""

    verified_email: str | None = None  # set once by a matching order ID and email; never changed after
    failed_lookups: int = 0  # wrong email or unknown order; never reset in a conversation
    order_lookups: int = 0  # real reads of the order data, shown in --debug
    escalation_reason: str | None = None  # set once escalations.log has a line; one per conversation
    # cancel_order's confirmation step, held in code: the first call only records
    # the order here; the cancellation runs only on a second call for the same order
    # in the customer's very next message (see cancellations.py).
    customer_turns: int = 0  # customer messages sent to the model; chat.run_turn counts them
    pending_cancellation: str | None = None  # order ID waiting for the customer's "yes"
    pending_cancellation_turn: int = 0  # the customer_turns value when it was asked

    @property
    def locked(self) -> bool:
        """True once the failure limit is reached: no more lookups this conversation."""
        return self.failed_lookups >= MAX_FAILED_LOOKUPS
