"""The pricing review, version 2: its steps, operations and the table that judges its cases.

Same type ID as version 1, ``pricing-review``, at version 2. Version 2 reserves no workflow
ID. Both versions exist until lane 9F removes version 1. Version 2 is not yet in the shipped
type list, because the type-pack loader accepts one version for each type ID; that change is
the lead's (see the lane report).
"""

from dataclasses import dataclass
from typing import Literal

from ..contracts import digest
from . import guideline

TYPE_ID = "pricing-review"
# The divisions of the synthetic source, as scope values (lane 7C's scope grants).
DIVISIONS = ("SYN-MERCURY", "SYN-NEPTUNE")
# In hosted header sign-in nobody grants scope, and everyone holds this one (06-SPECS 3.6).
HEADER_MODE_DIVISION = "SYN-MERCURY"
VERSION = 2
# Version 3 is version 2 with its extraction made by the broker service (lane 9I's prompt,
# fields and shape at ``attachment_operations.EXTRACT_REF``) instead of in process. Its type
# pins that operation's digest, so a release of it is certified on its own: a version 2
# certification never counts for it (06-SPECS 15 item 5).
SERVICE_EXTRACTION_VERSION = 3
VERSIONS = (VERSION, SERVICE_EXTRACTION_VERSION)
LABEL = "Pricing change review"
RESERVED_WORKFLOW_IDS: tuple[str, ...] = ()

StepKind = Literal["form", "source", "condition", "model", "rules", "summary", "review", "save"]


@dataclass(frozen=True)
class Step:
    id: str
    kind: StepKind
    label: str
    optional: bool = False


STEPS = (
    Step("request", "form", "Request"),
    Step("read-request", "source", "Read the request"),
    Step("read-context", "source", "Read the context"),
    Step("in-flight", "condition", "Change in flight?"),
    Step("extract", "model", "Extract from documents", optional=True),
    Step("check", "rules", "Check"),
    Step("summarise", "summary", "Summarise", optional=True),
    Step("review", "review", "Review"),
    Step("save", "save", "Save"),
)

EXTRACT = "extract-from-attachments"
SUMMARY = "pricing-summary-v2"
SCRIPTED_MODEL = "scripted-model@2"
EXTRACT_PROMPT = "pricing-extract@1"
SUMMARY_PROMPT = "pricing-summary@1"
OPERATION_EFFECTS = {EXTRACT: "generate", SUMMARY: "generate"}
OPERATION_DIGESTS = {
    EXTRACT: digest({"id": EXTRACT, "prompt": EXTRACT_PROMPT, "shape": "pricing-extraction@1"}),
    SUMMARY: digest({"id": SUMMARY, "prompt": SUMMARY_PROMPT, "shape": "pricing-summary@1"}),
}

GUIDELINE_TABLE_ID = "pricing-v2-guidelines"


def operation_digests(version: int = VERSION) -> dict[str, str]:
    """The model operations a type version approves, by ID and digest. Version 2's extraction
    is the in-process one; version 3's is the broker service's ``EXTRACT_REF``."""
    if version == VERSION:
        return dict(OPERATION_DIGESTS)
    if version == SERVICE_EXTRACTION_VERSION:
        from ..broker.attachment_operations import EXTRACT_REF

        return {EXTRACT: EXTRACT_REF.digest, SUMMARY: OPERATION_DIGESTS[SUMMARY]}
    raise KeyError(f"{TYPE_ID}@{version}")


def document(version: int = VERSION) -> dict[str, object]:
    """A version's definition as a type version, with the operations it approves."""
    return {
        "id": TYPE_ID,
        "version": version,
        "label": LABEL,
        "reserved_workflow_ids": list(RESERVED_WORKFLOW_IDS),
        "steps": [
            {"id": s.id, "kind": s.kind, "label": s.label, "optional": s.optional} for s in STEPS
        ],
        "operations": operation_digests(version),
        "guideline_table": GUIDELINE_TABLE_ID,
        "outcome_routes": dict(OUTCOME_ROUTES),
        "scope": {"kind": "division", "values": list(DIVISIONS)},
    }


# The answer key's five outcomes, and the route each takes in version 2. Every admitted run
# goes to a reviewer, so the two the key gives no route take "return to the preparer".
OUTCOME_ROUTES = {
    "eligible": "standard-review",
    "additional_review": "senior-review",
    "open_change": "return-to-preparer",
    "insufficient": "return-to-preparer",
    "outside_scope": "return-to-preparer",
}
# The key's own route names, as version 2 reads them. The key itself is not changed.
KEY_ROUTES = {
    "fixture-standard-review": "standard-review",
    "fixture-senior-review": "senior-review",
    "fixture-return-to-preparer": "return-to-preparer",
    None: None,
}


@dataclass(frozen=True)
class Expected:
    outcome: str
    route: str


def expected_from_key(disposition: str, route: str | None) -> Expected:
    """The route and outcome a key answer asks of version 2, by the table above."""
    mapped = OUTCOME_ROUTES[disposition]
    named = KEY_ROUTES[route]
    if named is not None and named != mapped:
        raise ValueError(f"The key gives {route} for {disposition}, which the table does not.")
    if mapped not in guideline.ROUTE_ORDER:
        raise ValueError(mapped)
    return Expected(disposition, mapped)
