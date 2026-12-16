"""Typed answers of the version 2 routes, for the API reference and its audit.

Each model names every field a route returns. Nested packet parts stay as plain objects: their
shape is the packet's (``packet.build``), documented in the route notes.
"""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, RootModel, model_validator
from workflow_studio_sdk.pricing_result import SavedFinding as SavedFinding
from workflow_studio_sdk.pricing_result import SavedResult as SavedResult


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RouteLabel(Answer):
    id: str
    label: str


class GuidelineTable(Answer):
    id: str
    version: int | None
    approved: bool


class GuidelineView(Answer):
    id: str
    version: int
    provenance: str
    routes: list[RouteLabel]
    rules: list[dict[str, str]]
    table: "GuidelineTable"
    outcome_routes: dict[str, str]
    steps: list[dict[str, Any]]


class AdmissionAnswer(Answer):
    reference: str
    state: Literal["being_admitted"]


RefusalCode = Literal["request_not_available", "source_wait_expired"]


class RequestStatus(Answer):
    """Only an expired source wait is distinguished from a generic refusal."""

    reference: str
    state: Literal["being_admitted", "admitted", "refused"]
    run_id: str | None = None
    existing: bool | None = None
    code: RefusalCode | None = None
    message: str | None = None


class SentRequest(RequestStatus):
    request_id: str
    run_status: str | None = None
    reason: str | None = None


class ContentNotice(Answer):
    visible: Literal[False]
    who: str


class StepOutline(Answer):
    id: str
    label: str
    status: str
    version: str | None = None
    # When the step was recorded as done; absent where no time was recorded for it.
    time: str | None = None


class DecisionOutline(Answer):
    reviewer: str
    at: str


class RunView(Answer):
    id: str
    type_id: str
    version: int
    workflow_id: str
    release_id: str
    release_digest: str
    status: str
    resubmission: int
    recommended_route: RouteLabel | None = None
    steps: list[StepOutline]
    decision: DecisionOutline | None = None
    content: ContentNotice


class InboxRow(Answer):
    id: str
    request_id: str
    resubmission: int
    route: RouteLabel
    created_at: str


class RunRef(Answer):
    id: str
    status: str


class ReviewFreshness(Answer):
    # "stale": too old, and not read again because the version takes no decision now.
    state: Literal["current", "reading_again", "stale", "closed"]
    as_of: str
    changes: list[str]


DecisionEligibility = Literal["eligible", "confirm_not_raiser", "not_independent", "not_reviewer"]


class SourceChange(Answer):
    item: str
    field: str
    before: str | None
    after: str | None


class VersionRefusal(Answer):
    code: str
    message: str


class Packet(Answer):
    type: dict[str, Any]
    request: dict[str, Any]
    outcome: str
    route: RouteLabel
    approval_level: str
    findings: list[dict[str, Any]]
    checks: list[dict[str, str]]
    comparison: list[dict[str, Any]]
    attachments: list[dict[str, Any]]
    notes: list[str]
    draft: dict[str, Any] | None
    evidence: dict[str, Any]
    digest: str
    run: RunRef
    freshness: ReviewFreshness
    decision_eligibility: DecisionEligibility
    source_changes: list[SourceChange]
    version_refusal: VersionRefusal | None = None


class HistoricalStudioResult(SavedResult):
    """UAT-3 accepted any integer for resubmission. Only an existing result can use this."""

    resubmission: int


class StudioResult(RootModel[SavedResult | HistoricalStudioResult]):
    """Studio readback includes verified UAT-3 approvals under their original contract."""


class Decision(Answer):
    run_id: str
    status: Literal["approved", "returned"]
    result: SavedResult | None

    @model_validator(mode="after")
    def approved_only(self) -> Self:
        if (self.status == "approved") != (self.result is not None):
            raise ValueError("Only an approval has a saved result.")
        return self


class PinnedFile(Answer):
    attachment_id: str
    name: str
    media_type: str
    size: int
    document_type: str | None = None
    restricted: bool | None = None
    bytes_digest: str | None = None


class GuidelinePin(Answer):
    id: str
    version: int
    digest: str


class ActiveWorkflow(Answer):
    workflow_id: str
    name: str
    release_id: str
    guideline: GuidelinePin
