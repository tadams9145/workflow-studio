"""Routes for the version life cycle and the release views (lane 9D)."""

from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Path, Request
from pydantic import Field, RootModel

from . import governance, list_pages, reviews, versions
from .api_models import ReleaseSummary
from .contracts import Denied, Name, Wire
from .paging import ListPage, PageCursor, PageLimit
from .profiles import Profile
from .route_rights import declare
from .runtime import WorkflowRuntime

ReleaseId = Annotated[str, Path(pattern=r"^rel_[0-9a-f]{24}$")]
ReviewId = Annotated[str, Path(pattern=r"^rev_[0-9a-f]{24}$")]


class VersionGovernance(governance.ReleaseGovernance):
    """Live projection, never stored in the historical governance or release record."""

    release_id: str
    workflow_id: Name
    version: int = Field(ge=1)
    submission_policy: Literal["required", "untyped-development", "untyped-production"]
    activatable: bool
    current: ReleaseSummary | None
    activation_cases: versions.ActivationCases | None


class GovernanceResponse(RootModel[VersionGovernance | governance.ReleaseGovernance]):
    """Version-bound projection on request, original governance for existing SDKs."""


def version_governance(
    service: WorkflowRuntime, team: str, release_id: str, actor: str, profile: Profile
) -> dict[str, Any]:
    """Bind status, evidence policy and the active comparison to this exact release."""
    with service.lock:
        record = governance.state(service, team, release_id)
        release = service.release(team, release_id)
        typed = service.release_type(release) is not None
        production = profile == "production" or service.profile == "production"
        current = versions.current(service, team, release["workflow_id"])
        try:
            cases = versions.activation_cases(service, team, release_id)
        except Denied:
            # As in describe_versions, a damaged replay must not prevent suspension.
            cases = None
        return {
            **record,
            "release_id": release_id,
            "workflow_id": release["workflow_id"],
            "version": release["version"],
            "submission_policy": (
                "required"
                if typed
                else "untyped-production"
                if production
                else "untyped-development"
            ),
            "activatable": (typed or not production)
            and versions.may_activate(service, team, actor, release_id, record),
            "current": list_pages.release_summary(service, team, current) if current else None,
            "activation_cases": cases,
        }


class DeclineRequest(Wire):
    reason: str = Field(min_length=1, max_length=500)


class VersionEntry(Wire):
    release_id: str
    version: int
    digest: str
    created_at: str | None = None
    status: str | None = None
    reason: str | None = None
    changed_by: str | None = None
    changed_at: str | None = None
    decidable_until: str | None = None
    activation_cases: dict[str, Any] | None = None
    certification: str | None = None
    parts: dict[str, list[str]] = Field(default_factory=dict)
    # For the person reading the list only: whether they may activate this version.
    activatable: bool | None = None


class Lifecycle(Wire):
    workflow_id: str
    current: str | None
    versions: list[VersionEntry]


class LifecyclePage(ListPage[VersionEntry]):
    workflow_id: str
    current: str | None
    current_version: int | None


class LifecycleResponse(RootModel[Lifecycle | LifecyclePage]):
    """All versions or a page of versions, with the current release identified."""


class PartUse(Wire):
    workflow_id: str
    release_id: str
    version: int
    status: str | None


class SourceChange(Wire):
    operation_id: str
    before: str
    after: str


class FieldChange(Wire):
    field: str
    before: Any = None
    after: Any = None


class EvidenceChanges(Wire):
    review_id: str
    superseded_run_id: str
    superseded_review_id: str
    sources: list[SourceChange]
    fields: list[FieldChange]


class EvidenceChangesView(Wire):
    """None for a packet that replaced no other."""

    changes: EvidenceChanges | None


class CertificationView(Wire):
    type_id: str
    version: int
    digest: str
    process_owner: str | None = None
    security_reviewer: str | None = None
    signed_on: str | None = None
    filed_at: str | None = None
    provisional_reason: str | None = None
    entered_by: str
    entered_at: str


class CertificationSetting(Wire):
    mode: Literal["off", "required", "provisional"]
    records: list[CertificationView]


def register(
    app: FastAPI, team_dependency: Any, service: WorkflowRuntime, subject: Callable[[Request], str]
) -> None:
    def reader(request: Request, team: str) -> str:
        actor = subject(request)
        reviews.authorize(service, team, actor, "read")
        return actor

    @app.post(
        "/api/releases/{release_id}/decline",
        response_model=governance.ReleaseGovernance,
        openapi_extra=declare("manage_releases"),
    )
    def decline(
        release_id: ReleaseId, body: DeclineRequest, request: Request, team: team_dependency
    ) -> dict[str, Any]:
        return service.decline(team, release_id, actor=subject(request), reason=body.reason)

    @app.post(
        "/api/releases/{release_id}/retire",
        response_model=governance.ReleaseGovernance,
        openapi_extra=declare("manage_releases"),
    )
    def retire(release_id: ReleaseId, request: Request, team: team_dependency) -> dict[str, Any]:
        return service.retire(team, release_id, actor=subject(request))

    @app.get(
        "/api/workflows/{workflow_id}/versions",
        response_model=LifecycleResponse,
        openapi_extra=declare("read"),
    )
    def lifecycle(
        workflow_id: Name,
        request: Request,
        team: team_dependency,
        limit: PageLimit = None,
        cursor: PageCursor = None,
    ) -> dict[str, Any]:
        with service.lock:
            actor = reader(request, team)
            if limit is None and cursor is None:
                return versions.lifecycle(service, team, workflow_id, actor)
            rows = list_pages.version_rows(service, team, actor, workflow_id, limit, cursor)
            current = versions.current(service, team, workflow_id)
            return {
                "workflow_id": workflow_id,
                "current": current["id"] if current else None,
                "current_version": current["version"] if current else None,
                "items": versions.describe_versions(service, team, actor, rows["items"]),
                "next_cursor": rows["next_cursor"],
            }

    @app.get(
        "/api/parts/{kind}/{part_id}/usage",
        response_model=list[PartUse],
        openapi_extra=declare("read"),
    )
    def usage(
        kind: Literal["operation", "rule"],
        part_id: Annotated[str, Path(min_length=1, max_length=200)],
        request: Request,
        team: team_dependency,
    ) -> list[dict[str, Any]]:
        with service.lock:
            reader(request, team)
            return versions.where_used(service, team, kind, part_id)

    @app.get(
        "/api/reviews/{review_id}/changes",
        response_model=EvidenceChangesView,
        openapi_extra=declare("read"),
    )
    def changes(review_id: ReviewId, request: Request, team: team_dependency) -> dict[str, Any]:
        """What changed since a superseded packet, for the reviewer of its replacement."""
        return {"changes": versions.evidence_changes(service, team, subject(request), review_id)}

    @app.get(
        "/api/certifications",
        response_model=CertificationSetting,
        openapi_extra=declare("read"),
    )
    def certifications(request: Request, team: team_dependency) -> dict[str, Any]:
        with service.lock:
            reader(request, team)
            return {
                "mode": versions.certification_mode(getattr(service, "profile", None)),
                "records": versions.certifications(service, team),
            }

    @app.post(
        "/api/certifications",
        response_model=CertificationView,
        openapi_extra=declare("manage_releases"),
    )
    def certify(
        body: versions.CertificationEntry, request: Request, team: team_dependency
    ) -> dict[str, Any]:
        return versions.certify(service, team, subject(request), body)
