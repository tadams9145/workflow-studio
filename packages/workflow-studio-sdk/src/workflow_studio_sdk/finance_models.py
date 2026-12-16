"""Shared bounded wire models for the synthetic ACR case API."""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BeforeValidator, Field, model_validator

from .contracts import Wire, digest, encoded
from .event_models import EventCursor
from .models import Digest, RunId
from .release_contract import ReleaseId
from .release_contract import WireTimestamp as ReleaseTimestamp
from .reviews import ReviewId

MAX_SEQUENCE = 2**53 - 1
CaseId = Annotated[str, Field(pattern=r"^ACR-[0-9]{1,24}$")]
AgreementId = Annotated[str, Field(pattern=r"^AGR-[0-9]{1,24}$")]
RequestKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,80}$")]
EventId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]
Generation = Annotated[int, Field(ge=1, le=MAX_SEQUENCE)]
ExpectedGeneration = Annotated[int, Field(ge=0, le=MAX_SEQUENCE)]
Revision = Annotated[int, Field(ge=1, le=MAX_SEQUENCE)]
# A local demo name, or a hosted sign-in's canonical object ID.
Subject = Annotated[
    str,
    Field(
        pattern=r"^(?:[a-z][a-z0-9_-]{0,63}"
        r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
    ),
]
Recommendation = Literal["continue", "return"]
DecisionId = Annotated[str, Field(pattern=r"^dec_[a-f0-9]{24}$")]
CaseReason = Annotated[str, Field(min_length=1, max_length=240)]
Label = Annotated[str, Field(min_length=1, max_length=64)]
SourceString = Annotated[str, Field(max_length=2000)]
SourceDate = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"),
    AfterValidator(lambda value: date.fromisoformat(value).isoformat()),
]
Amount = Annotated[str, Field(pattern=r"^-?(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$")]
DecisionReference = Annotated[str, Field(pattern=r"^C[0-9]{2}$")]


def _validate_timestamp(value: str) -> str:
    datetime.fromisoformat(value)
    return value


def _require_true(value: object) -> Literal[True]:
    if value is not True:
        raise ValueError("Expected a synthetic marker.")
    return True


WireTimestamp = Annotated[ReleaseTimestamp, AfterValidator(_validate_timestamp)]
Synthetic = Annotated[Literal[True], BeforeValidator(_require_true)]
DownstreamStatus = Literal[
    "submitted",
    "rejected",
    "correction_requested",
    "corrected",
    "approved",
    "posting_pending",
    "posting_succeeded",
    "posting_failed",
    "posting_unknown",
]


class RequestIntent(Wire):
    request_key: RequestKey


class CaseUpdate(RequestIntent):
    dossier: dict[str, Any]
    expected_generation: ExpectedGeneration
    reason: CaseReason | None = None


class CaseAssignment(RequestIntent):
    assignee: Subject
    expected_generation: Generation


class DownstreamAppend(RequestIntent):
    event_id: EventId
    sequence: Generation
    revision: Revision
    status: DownstreamStatus
    source_time: WireTimestamp


class DownstreamSnapshot(Wire):
    sequence: Generation
    revision: Revision
    generation: Generation
    status: DownstreamStatus
    source_time: WireTimestamp
    received_at: WireTimestamp
    current: bool


class DownstreamEvent(DownstreamSnapshot):
    event_id: EventId


class DownstreamPage(Wire):
    events: Annotated[list[DownstreamEvent], Field(max_length=100)]
    next_cursor: EventCursor | None
    snapshot: DownstreamSnapshot | None


class Assignment(Wire):
    assignee: Subject
    assigned_by: Subject
    assigned_at: WireTimestamp


class CaseRun(Wire):
    run_id: RunId
    release_id: ReleaseId
    generation: Generation
    status: Literal[
        "queued", "running", "recovering", "awaiting_review", "completed", "blocked", "rejected"
    ]
    created_at: WireTimestamp
    finished_at: WireTimestamp | None
    review_id: ReviewId | None


class Disposition(Wire):
    run_id: RunId
    generation: Generation
    review_id: ReviewId
    decision_id: DecisionId
    packet_digest: Digest
    result_digest: Digest
    recommendation: Recommendation
    published_at: WireTimestamp
    current: bool


class CaseHistory(Wire):
    generation: Generation
    revision: Revision
    source_as_of: WireTimestamp
    changed_at: WireTimestamp
    reason: CaseReason
    run: CaseRun | None
    disposition: Disposition | None


class CaseSummary(Wire):
    acr_id: CaseId
    generation: Generation
    revision: Revision
    division: Label
    agreement_id: AgreementId
    source_as_of: WireTimestamp
    source_fresh: bool
    updated_at: WireTimestamp
    age_seconds: Annotated[int, Field(ge=0, le=MAX_SEQUENCE)]
    current_run: CaseRun | None
    current_disposition: Disposition | None
    assignment: Assignment | None
    downstream: DownstreamSnapshot | None


class CaseList(Wire):
    cases: Annotated[list[CaseSummary], Field(max_length=100)]


class SourceDocument(Wire):
    id: SourceString
    text: SourceString


class SourceChange(Wire):
    id: SourceString
    kind: SourceString
    current: Amount | None
    requested: Amount | None
    pc1: Amount | None
    preferred: Amount | None
    currency: SourceString
    unit: SourceString
    document_id: SourceString


class SourceDossier(Wire):
    acr_id: CaseId
    revision: Revision
    agreement_id: AgreementId
    division: Label
    source_as_of: WireTimestamp
    effective_on: SourceDate
    opa_status: SourceString
    policy_id: SourceString
    documents: Annotated[list[SourceDocument], Field(max_length=4)]
    changes: Annotated[list[SourceChange], Field(max_length=8)]
    coverage_complete: bool

    @model_validator(mode="after")
    def bounded(self) -> "SourceDossier":
        if len(encoded(self).encode()) > 16000:
            raise ValueError("Source dossier exceeds its response bound.")
        return self


class CaseSnapshot(CaseSummary):
    dossier: SourceDossier
    history: Annotated[list[CaseHistory], Field(max_length=50)]
    history_truncated: bool
    assignment_history: Annotated[list[Assignment], Field(max_length=50)]
    assignment_history_truncated: bool
    policy_disclaimer: SourceString
    sla: Literal["not_configured"]
    risk: Literal["not_configured"]

    @model_validator(mode="after")
    def matches_dossier(self) -> "CaseSnapshot":
        if any(
            getattr(self, name) != getattr(self.dossier, name)
            for name in ("acr_id", "revision", "agreement_id", "division", "source_as_of")
        ):
            raise ValueError("Case identity differs from the returned dossier.")
        return self


class Claim(Wire):
    claim_id: Annotated[str, Field(pattern=r"^clm_[a-f0-9]{24}$")]
    acr_id: CaseId
    generation: Generation
    run_id: RunId
    release_id: ReleaseId
    review_id: ReviewId
    decision_id: DecisionId
    packet_digest: Digest
    result_digest: Digest
    recommendation: Recommendation
    fields: Annotated[dict[str, Any], Field(min_length=1, max_length=12)]
    claimed_at: WireTimestamp
    current: bool
    synthetic: Synthetic

    @model_validator(mode="after")
    def matches_result(self) -> "Claim":
        if (
            len(encoded(self.fields).encode()) > 16000
            or digest(self.fields) != self.result_digest
            or self.fields.get("acr_id") != self.acr_id
            or self.fields.get("recommendation") != self.recommendation
        ):
            raise ValueError("Claim identity differs from the returned result.")
        return self


class FixtureRole(Wire):
    subject: Subject
    role: Literal["specialist", "independent_coe", "controls_observer", "supervisor"]
    divisions: Annotated[list[Label], Field(max_length=8)]
    approval_levels: Annotated[list[Label], Field(max_length=8)]


class DemoPolicy(Wire):
    id: Label
    synthetic: Synthetic
    disclaimer: SourceString
    division: Label
    currency: Label
    unit: Label
    freshness_max_age_seconds: Annotated[int, Field(ge=1, le=86400)]
    delta_scale: Annotated[int, Field(ge=0, le=6)]
    rounding: Label
    approval_level: Label
    route_role: Label
    return_role: Label
    price_rule_id: Label
    reference_comparison: Label
    opa_rule_id: Label
    opa_held_kind: Label
    change_kinds: Annotated[list[Label], Field(min_length=1, max_length=8)]
    opa_statuses: Annotated[list[Label], Field(min_length=1, max_length=8)]
    owner_decisions: Annotated[list[DecisionReference], Field(max_length=12)]


class PolicyView(Wire):
    policy: DemoPolicy
    digest: Digest
    disclaimer: SourceString
    unresolved_decisions: Annotated[list[DecisionReference], Field(max_length=12)]
    roles: Annotated[list[FixtureRole], Field(max_length=8)]

    @model_validator(mode="after")
    def matches_digest(self) -> "PolicyView":
        if digest(self.policy) != self.digest:
            raise ValueError("Policy content differs from the returned digest.")
        return self
