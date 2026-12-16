"""Read and record independent approval of published rule versions."""

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from workflow_studio_sdk.logic_records import RuleApproval

from . import custom_logic
from .contracts import Name, Wire
from .route_rights import declare
from .runtime import WorkflowRuntime


class ApproveRule(Wire):
    digest: str


def register(
    app: FastAPI, team_dependency: Any, service: WorkflowRuntime, subject: Callable[[Request], str]
) -> None:
    path = "/api/logic/definitions/{logic_id}/versions/{version}/approval"

    @app.get(path, response_model=RuleApproval, openapi_extra=declare("read"))
    def status(
        logic_id: Name, version: int, request: Request, team: team_dependency
    ) -> RuleApproval:
        return custom_logic.approval_status(service, team, subject(request), logic_id, version)

    @app.post(path, response_model=RuleApproval, openapi_extra=declare("approve_tool"))
    def approve(
        logic_id: Name, version: int, body: ApproveRule, request: Request, team: team_dependency
    ) -> RuleApproval:
        return custom_logic.approve(service, team, subject(request), logic_id, version, body.digest)

    @app.get(
        "/api/logic/approvals",
        response_model=list[custom_logic.RuleApprovalContext],
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def approvals(
        request: Request, team: team_dependency, include_context: bool = False
    ) -> list[RuleApproval]:
        return custom_logic.approvals(
            service, team, subject(request), include_context=include_context
        )
