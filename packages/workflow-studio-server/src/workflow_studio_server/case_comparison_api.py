"""Optional offline draft rehearsal and recorded activation evidence."""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import FastAPI, Query, Request

from . import activation_replays, authoring_surface, case_comparison, type_cases
from .comparison_report import Comparison
from .route_rights import declare
from .runtime import WorkflowRuntime
from .versions_api import ReleaseId


def register(
    app: FastAPI, team_dependency: Any, service: WorkflowRuntime, subject: Callable[[Request], str]
) -> None:
    @app.get(
        "/api/releases/{release_id}/activation-replays",
        response_model=activation_replays.History,
        openapi_extra=declare("read"),
    )
    def replays(
        release_id: ReleaseId,
        request: Request,
        team: team_dependency,
        before: Annotated[int | None, Query(ge=1)] = None,
    ) -> activation_replays.History:
        return activation_replays.history(service, team, subject(request), release_id, before)

    @app.post(
        "/api/workflows/{workflow_id}/cases/compare",
        response_model=Comparison,
        openapi_extra=declare("author"),
    )
    def compare(
        workflow_id: str,
        body: type_cases.TypeCaseRunRequest,
        request: Request,
        team: team_dependency,
    ) -> Comparison:
        return case_comparison.compare(
            service,
            team,
            subject(request),
            workflow_id,
            body,
            surface=authoring_surface.requested(request),
        )
