"""Version states and their transitions (``06-SPECS.md`` section 9; lanes 6E and 9D).

The code's words stay: ``published`` is submitted and ``quarantined`` is suspended.
``declined`` and ``retired`` are new and terminal. The conditions on activation (independence,
approved parts, passing cases, a certification record in the production profile) are
checked by the governance code; this table only says which moves exist and who makes them.
Activation repeated on an active version is allowed and changes nothing, as in
``governance.transition`` today.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from ..contracts import Denied

VersionState = Literal["draft", "published", "active", "quarantined", "declined", "retired"]
Action = Literal["publish", "activate", "decline", "quarantine", "restore", "retire"]

# The refusal today's governance raises for a move that does not exist.
RELEASE_STATE = "release_state"
CERTIFICATION_REQUIRED = "certification_required"

# action -> (states it may start from, the state it ends in, the right it needs)
TRANSITIONS: Mapping[str, tuple[frozenset[str], str, str]] = {
    "publish": (frozenset({"draft"}), "published", "publish"),
    "activate": (frozenset({"published", "active"}), "active", "activate"),
    "decline": (frozenset({"published"}), "declined", "manage_releases"),
    "quarantine": (frozenset({"published", "active"}), "quarantined", "manage_releases"),
    "restore": (frozenset({"quarantined"}), "published", "manage_releases"),
    "retire": (frozenset({"active", "quarantined"}), "retired", "manage_releases"),
}
TERMINAL: frozenset[str] = frozenset({"declined", "retired"})
# Only an active version takes new requests and decisions.
ACCEPTS_REQUESTS: frozenset[str] = frozenset({"active"})


def next_state(state: str, action: str) -> str:
    """The state an action leads to, or ``Denied(release_state)`` if the move does not exist."""
    move = TRANSITIONS.get(action)
    if move is None or state not in move[0]:
        raise Denied("release_state", "This release transition is not permitted.", 409)
    return move[1]


def required_right(action: str) -> str:
    move = TRANSITIONS.get(action)
    if move is None:
        raise Denied("release_state", "This release transition is not permitted.", 409)
    return move[2]


@dataclass(frozen=True)
class CertificationRecord:
    """One per type version (PR-07). A provisional record names no signers and gives a reason."""

    type_id: str
    version: int
    digest: str
    process_owner: str | None  # directory object ID
    security_reviewer: str | None
    signed_on: str | None
    filed_at: str | None
    provisional_reason: str | None = None

    @property
    def provisional(self) -> bool:
        return self.provisional_reason is not None


def certification_counts(record: CertificationRecord | None, setting: str) -> bool:
    """Whether a record counts at activation under ``STUDIO_CERTIFICATION``."""
    if record is None:
        return False
    if record.provisional:
        return setting == "provisional"
    return all((record.process_owner, record.security_reviewer, record.signed_on, record.filed_at))
