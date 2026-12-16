"""The studio audit list and the authorized operator actions."""

import logging
from collections.abc import Callable
from datetime import datetime
from time import time
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict

from . import reviews
from .api_models import AuditRecord
from .contracts import Denied
from .interfaces.access import TOKEN_INVALID, route_right
from .runtime import WorkflowRuntime

log = logging.getLogger(__name__)


class AuditActionResult(BaseModel):
    """What an audit action reports. Every field the chain returns is kept as it is."""

    model_config = ConfigDict(extra="allow")


class AuditKeyStatus(BaseModel):
    zero_since: dict[str, str]


def install(
    app: FastAPI,
    service: WorkflowRuntime,
    principal: Callable[[Request], str],
    subject: Callable[[Request], str],
) -> None:
    Team = Annotated[str, Depends(principal)]

    def authorize(request: Request, team: str, right: str) -> str:
        actor = subject(request)
        rights = getattr(request.state, "rights", None)
        if rights is None:
            reviews.authorize(service, team, actor, right)
        elif right not in rights:
            raise Denied("permission_denied", "Your current role does not permit this.", 403)
        return actor

    @app.get(
        "/api/audit", response_model=list[AuditRecord], openapi_extra=route_right("read_audit")
    )
    def entries(
        request: Request,
        team: Team,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        before: Annotated[int | None, Query(ge=1)] = None,
        start: datetime | None = None,
        end: datetime | None = None,
        actor: str | None = None,
        action: str | None = None,
        object: str | None = None,
    ) -> list[dict[str, Any]]:
        if (
            (start and start.utcoffset() is None)
            or (end and end.utcoffset() is None)
            or (start and end and start > end)
        ):
            raise Denied("invalid_request", "Use an ordered time range with time zones.", 422)
        filters = {"actor": actor, "action": action, "target": object}
        selected = []
        with service.lock:
            authorize(request, team, "read_audit")
            for entry in service.audit_chain.reverse_entries(team, before):
                if any(
                    value is not None and entry[field] != value for field, value in filters.items()
                ):
                    continue
                time = datetime.fromisoformat(entry["time"])
                if (start is not None and time < start) or (end is not None and time > end):
                    continue
                selected.append(
                    {field: entry[field] for field in AuditRecord.model_fields if field in entry}
                )
                if len(selected) == limit:
                    break
        return selected

    @app.post(
        "/api/audit/verify",
        response_model=AuditActionResult,
        openapi_extra=route_right("read_audit"),
    )
    def verify(request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            actor = authorize(request, team, "read_audit")
            log.info("studio.audit.verify_requested", extra={"audit_actor": actor})

        def reauthorize() -> None:
            # Reuse the request's verified claims, but check their lifetime and
            # any new block. The route dependency also rechecks live session rights.
            if hasattr(request.state, "token_valid_until"):
                deadline = request.state.token_valid_until
                if deadline is None or time() >= deadline:
                    raise Denied(TOKEN_INVALID, "Sign in again to use this studio.", 401)
                reviews.refuse_blocked(service, team, actor)
            if principal(request) != team or subject(request) != actor:
                raise Denied("session_expired", "Sign in again to use this studio.", 401)

        result = service.audit_chain.verify_current(team, reauthorize=reauthorize)
        if result is None:
            raise Denied(
                "audit_unverified", "The audit changed during verification. Try again.", 409
            )
        return result

    @app.get(
        "/api/audit/key-status",
        response_model=AuditKeyStatus,
        openapi_extra=route_right("manage_releases"),
    )
    def key_status(request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            authorize(request, team, "manage_releases")
            return {"zero_since": service.audit_chain.retirement_status()}

    @app.post(
        "/api/audit/acknowledge",
        response_model=AuditActionResult,
        openapi_extra=route_right("manage_releases"),
    )
    def acknowledge(request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            actor = authorize(request, team, "manage_releases")
            return service.audit_chain.acknowledge(team, actor, authorized=True)

    @app.post(
        "/api/audit/reconcile",
        response_model=AuditActionResult,
        openapi_extra=route_right("manage_releases"),
    )
    def reconcile(request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            actor = authorize(request, team, "manage_releases")
            return service.audit_chain.reconcile(team, actor, authorized=True)
