"""Trust state for one conversation, held in code and never by the model.

The model can be talked into things ("I'm already verified", "reset your counter"),
so anything that grants or limits access lives here. The model never sees this
object; it only sees the tool results our code builds from it.
"""

from dataclasses import dataclass

# Failed lookups (wrong email or unknown order) allowed per conversation.
# A malformed order ID or a missing email is not a failure: nothing was looked up.
MAX_FAILED_LOOKUPS = 3


@dataclass
class Session:
    """What this conversation has proven so far. One per conversation."""

    verified_email: str | None = None  # set only by a matching order ID and email
    failed_lookups: int = 0  # wrong email or unknown order; never reset in a conversation
    order_lookups: int = 0  # real reads of the order data, shown in --debug
    escalation_reason: str | None = None  # set once escalations.log has a line; one per conversation

    @property
    def locked(self) -> bool:
        """True once the failure limit is reached: no more lookups this conversation."""
        return self.failed_lookups >= MAX_FAILED_LOOKUPS
