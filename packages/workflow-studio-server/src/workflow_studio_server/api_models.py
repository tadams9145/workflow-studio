"""Document the API's stable response fields and workflow-dependent JSON values."""

from typing import Annotated, Any, Literal

from pydantic import Field, RootModel
from workflow_studio_sdk.bundles import Scenario
from workflow_studio_sdk.certified_authoring import CreateTypeWorkflow as CreateTypeWorkflow
from workflow_studio_sdk.certified_authoring import ExampleCase
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.contracts import TypePin
from workflow_studio_sdk.models import Reason, RunId
from workflow_studio_sdk.release_contract import (
    ReleaseDigest,
    ReleaseId,
    ReleaseManifest,
    ReleaseVersion,
)
from workflow_studio_sdk.reviews import ReviewRecord

from . import __version__
from .contracts import Issue, Name, Operation, Wire, Workflow
from .type_packs import FormField, ObservedField


class Capabilities(Wire):
    schema_version: Literal[1]
    runtime_version: str
    mode: Literal["offline"]
    workflow_schema_versions: list[Literal[1, 2, 3, 4]]
    release_contract_versions: list[Literal[1, 2]]
    logic_languages: list[str]
    logic_evaluators: list[str]
    logic_profiles: list[str]
    logic_source_formats: list[str]
    event_envelope_versions: list[Literal[1]]


def runtime_capabilities() -> Capabilities:
    return Capabilities(
        schema_version=1,
        runtime_version=__version__,
        mode="offline",
        workflow_schema_versions=[1, 2, 3, 4],
        release_contract_versions=[1, 2],
        logic_languages=["workflow-studio.logic/1"],
        logic_evaluators=["workflow-studio.eval/1"],
        logic_profiles=["bounded/1"],
        logic_source_formats=["csv_table", "json_table", "spreadsheet_formula"],
        event_envelope_versions=[1],
    )


class IdentityResponse(Wire):
    team: str
    subject: str
    csrf: str


class SessionResponse(IdentityResponse):
    name: str
    mode: Literal["offline"]
    sign_in_mode: Literal["local", "entra", "entra-token"]
    permissions: list[str]
    roles: list[
        Literal[
            "Developer",
            "Analyst",
            "Rule owner",
            "Release owner",
            "Requester",
            "Reviewer",
            "Auditor",
        ]
    ]
    fixture_sign_in: bool


class DraftRecord(Wire):
    authoring_surface: Literal["python", "canvas", "unresolved"] = "unresolved"
    spec: Workflow
    revision: Annotated[int, Field(ge=1)]
    saved_at: str


class IntegrationProjectResponse(Wire):
    files: dict[str, str]
    manifest: ReleaseManifest


class OperationRecord(Wire):
    operation: Operation
    status: Literal["draft", "approved"]


class CatalogRecord(OperationRecord):
    request_schema: dict[str, Any]
    response_schema: dict[str, Any]
    endpoint: str


class ConnectorRecord(Wire):
    id: Name
    version: str
    operations: list[Name]
    status: Literal["draft"]


class ValidationRecord(Wire):
    valid: bool
    issues: list[Issue]


class ImportPreviewRecord(ValidationRecord):
    workflow: Workflow
    operations: list[Operation]
    tests: list[Scenario]
    cases: list[ExampleCase] | None = Field(default=None, exclude_if=lambda value: value is None)


class ReleaseSummary(Wire):
    id: ReleaseId
    workflow_id: Name
    version: ReleaseVersion
    digest: ReleaseDigest
    created_at: str
    # Omitted when the version's governance record cannot be verified.
    status: Literal["published", "active", "quarantined", "declined", "retired"] | None = None


class RunSummary(Wire):
    id: RunId
    workflow_name: str
    version: ReleaseVersion
    status: Literal[
        "queued", "running", "recovering", "awaiting_review", "completed", "blocked", "rejected"
    ]
    created_at: str
    reason: Reason | None


class ReviewStatus(Wire):
    """When a review must be decided and whether a decision would be accepted now.

    Every field describes the single server moment `checked_at`: the entry is evaluated with
    the service clock held at that moment.

    `expires_at` is the expiry stored in the review packet. `decide_by` is the effective
    deadline while the review is pending: the earlier of that expiry, the server's current
    review policy and the moment the evidence becomes too old, so it can be earlier than
    `expires_at`. `evidence_valid_until` is the moment the evidence becomes too old.

    `blocker` names the first of `not_pending`, `release_inactive`, `review_expired` and
    `evidence_stale` that applies. `evidence_stale` covers every refusal about the age or
    date of the evidence: evidence that is too old, and evidence dated after `checked_at`.
    `can_decide` is false with no blocker when a decision would be refused for a reason not
    named here.

    When something the entry needs cannot be verified, such as a damaged receipt or a missing
    release governance record, the entry is still returned with `can_decide` false, `blocker`
    null, and null for each of `release_status`, `evidence_valid_until` and `decide_by` that
    could not be established.
    """

    review_id: str
    run_id: str
    status: Literal["pending", "approved", "rejected", "expired"]
    release_status: Literal["published", "active", "quarantined"] | None
    expires_at: str
    evidence_valid_until: str | None
    decide_by: str | None
    can_decide: bool
    blocker: Literal["not_pending", "release_inactive", "review_expired", "evidence_stale"] | None
    checked_at: str


class AuditRecord(Wire):
    sequence: int
    actor: str
    actor_kind: Literal["person", "application", "rehearsal_application", "system"]
    action: str
    kind: str
    target: str
    digest: str
    time: str
    previous_hash: str
    hash: str
    request_id: str | None = None
    packet_digest: str | None = None
    reconciliation: int | None = None


class OfferedType(Wire):
    id: Name
    version: ReleaseVersion
    workflow_id: Name | None
    label: str
    noun: str
    description: str
    pin: TypePin


class WorkflowType(Wire):
    definition: CertifiedType
    pin: TypePin
    form: list[FormField]
    observed: list[ObservedField]
    cases: list[ExampleCase]
    access: list[str]


class TypeRequest(Wire):
    form: Annotated[dict[Name, Annotated[str, Field(max_length=80)]], Field(max_length=12)]
    idempotency_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,80}$")]


# Paged lists (06-SPECS section 2.2 item 5): one page when the caller sends limit or cursor.
RUN_STATUSES = (
    "queued",
    "running",
    "recovering",
    "awaiting_review",
    "completed",
    "blocked",
    "rejected",
)
REVIEW_STATUSES = ("pending", "approved", "rejected")


class RunPage(Wire):
    items: list[RunSummary]
    next_cursor: str | None


class ReviewStatusPage(Wire):
    items: list[ReviewStatus]
    next_cursor: str | None


class ReviewPage(Wire):
    items: list[ReviewRecord]
    next_cursor: str | None


class RunList(RootModel[list[RunSummary] | RunPage]):
    """The whole list as an array, or one page when the caller sent limit or cursor."""


class ReviewList(RootModel[list[ReviewRecord] | ReviewPage]):
    """The whole list as an array, or one page when the caller sent limit or cursor."""


class ReviewStatusList(RootModel[list[ReviewStatus] | ReviewStatusPage]):
    """The whole list as an array, or one page when the caller sent limit or cursor."""
