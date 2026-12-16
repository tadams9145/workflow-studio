"""The synthetic pricing guideline that version 2 checks requests against (BU-18).

This is data. Lane 9C's rule tables replace the values below with a version that a rule owner
imports and a second person approves; the rule IDs, classes and routes stay. Every value here
is synthetic and provisional, and none is Finance policy.
"""

from dataclasses import dataclass, field
from typing import Literal

RuleClass = Literal["source", "ai-assisted"]
Origin = Literal["source", "request", "guideline", "ai-proposed"]

GUIDELINE_ID = "pricing-guideline"
GUIDELINE_VERSION = 1
PROVENANCE = "synthetic-provisional"

# Least to most strict (BU-18).
ROUTE_ORDER = ("standard-review", "senior-review", "return-to-preparer")
ROUTE_LABELS = {
    "standard-review": "Standard review",
    "senior-review": "Senior review",
    "return-to-preparer": "Return to the preparer",
}
# The approval level each route asks for, as read 13 names them.
APPROVAL_LEVELS = {
    "standard-review": "standard",
    "senior-review": "senior",
    "return-to-preparer": "standard",
}
# When findings ask for different outcomes, the first in this order names the run's outcome.
OUTCOME_ORDER = ("outside_scope", "open_change", "insufficient", "additional_review", "eligible")

DIVISIONS = frozenset({"SYN-MERCURY"})
CHANGE_TYPES = frozenset({"supply", "machine", "documented"})
SENIOR_CHANGE_TYPES = frozenset({"machine"})
# Document types the guideline requires for a line of a change type (read 4).
REQUIRED_DOCUMENTS = {"documented": frozenset({"reference"})}
RESTRICTED_DOCUMENTS = frozenset({"restricted"})
SENIOR_APPROVAL_FROM = "400.00"


def rank(route: str) -> int:
    return ROUTE_ORDER.index(route)


@dataclass(frozen=True)
class Rule:
    id: str
    label: str
    outcome: str
    route: str
    # Each input names the origins it accepts. A rule that accepts an AI-proposed value is
    # AI-assisted. No rule takes another rule's findings as an input.
    inputs: dict[str, tuple[Origin, ...]] = field(default_factory=dict)
    version: int = 1

    @property
    def rule_class(self) -> RuleClass:
        accepted = {origin for origins in self.inputs.values() for origin in origins}
        return "ai-assisted" if "ai-proposed" in accepted else "source"

    @property
    def version_id(self) -> str:
        return f"{GUIDELINE_ID}/{self.id}@{self.version}"


_RETURN = "return-to-preparer"
_SENIOR = "senior-review"

RULES: tuple[Rule, ...] = (
    Rule(
        "scope.division",
        "The agreement's division is outside this guideline",
        "outside_scope",
        _RETURN,
        {"agreement": ("source",), "divisions": ("guideline",)},
    ),
    Rule(
        "flight.open-change",
        "Another change is open on the agreement",
        "open_change",
        _RETURN,
        {"open_changes": ("source",)},
    ),
    Rule(
        "request.no-lines",
        "The request has no lines",
        "insufficient",
        _RETURN,
        {"lines": ("source",)},
    ),
    Rule(
        "line.change-type",
        "A line's change type is not covered by this guideline",
        "insufficient",
        _RETURN,
        {"lines": ("source",), "change_types": ("guideline",)},
    ),
    Rule(
        "line.no-current-price",
        "A line has no current price on file",
        "insufficient",
        _RETURN,
        {"lines": ("source",), "prices": ("source",)},
    ),
    Rule(
        "document.missing",
        "A document the guideline requires is missing",
        "insufficient",
        _RETURN,
        {"lines": ("source",), "attachments": ("source",), "required": ("guideline",)},
    ),
    Rule(
        "document.restricted",
        "A document is restricted, so the reviewer cannot see it",
        "insufficient",
        _RETURN,
        {"attachments": ("source",)},
    ),
    Rule(
        "raiser.not-authorised",
        "Raised by someone not authorised for this division",
        "insufficient",
        _RETURN,
        {"raiser": ("source",), "agreement": ("source",)},
    ),
    Rule("price.zero", "A zero price", "additional_review", _SENIOR, {"lines": ("source",)}),
    Rule(
        "price.below-floor",
        "Below the floor price",
        "additional_review",
        _SENIOR,
        {"lines": ("source",), "prices": ("source",)},
    ),
    Rule(
        "price.decrease",
        "A price decrease",
        "additional_review",
        _SENIOR,
        {"lines": ("source",), "prices": ("source",)},
    ),
    Rule(
        "machine.below-rate",
        "A machine below its rate",
        "additional_review",
        _SENIOR,
        {"lines": ("source",), "rates": ("source",)},
    ),
    Rule(
        "line.senior-change-type",
        "A change type that always needs senior review",
        "additional_review",
        _SENIOR,
        {"lines": ("source",), "senior_change_types": ("guideline",)},
    ),
    Rule(
        "line.end-date", "An end-date change", "additional_review", _SENIOR, {"lines": ("source",)}
    ),
    Rule(
        "price.approval-limit",
        "At or above the senior approval limit",
        "additional_review",
        _SENIOR,
        {"lines": ("source",), "limit": ("guideline",)},
    ),
    Rule(
        "document.price-differs",
        "A price in a document differs from the requested price",
        "insufficient",
        _RETURN,
        {"lines": ("source",), "extracted": ("ai-proposed",)},
    ),
)
BY_ID = {rule.id: rule for rule in RULES}
