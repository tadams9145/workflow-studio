"""Calling applications and blocks (`06-SPECS.md` sections 3.1 and 3.3; ID-06, ID-15).

A release owner registers a calling application by object ID, with a display name and the
workflows it may use, and changes or removes it. A registered application can submit to those
workflows and read what it submitted; nothing else. An application that is not registered is
refused with its own code even when its token is valid.

A release owner can block a person or an application by object ID. The block is checked
straight after the token on every request. It also disables the caller's stored rights in the
same transaction, so that a run resumed for a blocked submitter is refused as well; the next
request after an unblock works the rights out again from the token.

Each registration, change, removal, block and unblock is an authority record with its audit
record.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import FastAPI, Request
from pydantic import Field, StringConstraints

from . import authority, finance, reviews
from .contracts import Denied, Name, Wire
from .interfaces.access import CALLER_BLOCKED, UNREGISTERED_APPLICATION
from .route_rights import declare

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

APPLICATION = "calling_application"
BLOCK = "caller_block"
ObjectId = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
]
# A local fixture person's role ID may be blocked too.
Subject = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
DisplayName = Annotated[
    str, StringConstraints(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")
]


class RegisterApplication(Wire):
    display_name: DisplayName
    workflow_ids: Annotated[list[Name], Field(min_length=1, max_length=50)]


class ApplicationRecord(Wire):
    object_id: str
    display_name: str
    workflow_ids: list[str]
    changed_by: str
    changed_at: str


class BlockRecord(Wire):
    object_id: str
    blocked: bool
    changed_by: str
    changed_at: str


def blocked() -> Denied:
    return Denied(CALLER_BLOCKED, "A release owner has blocked this caller.", 403)


def unregistered() -> Denied:
    return Denied(
        UNREGISTERED_APPLICATION, "This application is not registered in the Studio.", 403
    )


def is_blocked(service: "WorkflowRuntime", team: str, object_id: str) -> bool:
    record = service.get(BLOCK, object_id, team, required=False)
    return bool(record and record["blocked"])


def registration(service: "WorkflowRuntime", team: str, object_id: str) -> dict[str, Any] | None:
    record = service.get(APPLICATION, object_id, team, required=False)
    return record if record and record["workflow_ids"] else None


def require_workflow(
    service: "WorkflowRuntime", team: str, object_id: str, workflow_id: str
) -> None:
    """Refuse an application a workflow it is not registered for."""
    record = registration(service, team, object_id)
    if record is None:
        raise unregistered()
    if workflow_id not in record["workflow_ids"]:
        raise Denied(
            "application_workflow_denied",
            "This application is not registered for this workflow.",
            403,
        )


def application_record(
    service: "WorkflowRuntime", actor: str, object_id: str, request: RegisterApplication | None
) -> dict[str, Any]:
    return {
        "object_id": object_id,
        "display_name": request.display_name if request else "",
        "workflow_ids": sorted(set(request.workflow_ids)) if request else [],
        "changed_by": actor,
        "changed_at": service.clock(),
    }


def change_application(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    object_id: str,
    request: RegisterApplication | None,
) -> dict[str, Any]:
    with finance.transaction(service):
        reviews.authorize(service, team, actor, "manage_releases")
        existing = service.get(APPLICATION, object_id, team, required=False)
        body = application_record(service, actor, object_id, request)
        action = (
            "application_removed"
            if request is None
            else "application_changed"
            if existing and existing["workflow_ids"]
            else "application_registered"
        )
        authority.record(service, team, actor, action, APPLICATION, object_id, body)
    return body


def block_records(
    service: "WorkflowRuntime", team: str, actor: str, object_id: str, block: bool
) -> tuple[dict[str, Any], list[authority.Row]]:
    previous = service.get(BLOCK, object_id, team, required=False)
    body = {
        "object_id": object_id,
        "blocked": block,
        "changed_by": actor,
        "changed_at": service.clock(),
    }
    principal = service.get("principal", object_id, team, required=False)
    # The block and the stored rights it switches are one authority change.
    rights: list[authority.Row] = []
    if block:
        was_enabled = bool(principal and principal.get("enabled"))
        if previous and previous["blocked"]:
            was_enabled = previous.get("was_enabled", False)
        body["was_enabled"] = was_enabled
        if principal and principal.get("enabled"):
            rights.append(("principal", object_id, {**principal, "enabled": False}))
    elif previous and previous["blocked"] and principal and previous.get("was_enabled"):
        # Locally nothing works the rights out again, so the stored state comes back.
        rights.append(("principal", object_id, {**principal, "enabled": True}))
    return body, rights


def change_block(
    service: "WorkflowRuntime", team: str, actor: str, object_id: str, block: bool
) -> dict[str, Any]:
    with finance.transaction(service):
        reviews.authorize(service, team, actor, "manage_releases")
        if block and object_id == actor:
            raise Denied("self_block", "Ask another release owner to block this caller.", 409)
        body, rights = block_records(service, team, actor, object_id, block)
        authority.record(
            service,
            team,
            actor,
            "caller_blocked" if block else "caller_unblocked",
            BLOCK,
            object_id,
            body,
            also=rights,
        )
    return {k: body[k] for k in ("object_id", "blocked", "changed_by", "changed_at")}


def register(
    app: FastAPI,
    team_dependency: Any,
    service: "WorkflowRuntime",
    subject: Callable[[Request], str],
) -> None:
    manage = declare("manage_releases")

    @app.get(
        "/api/access/applications", response_model=list[ApplicationRecord], openapi_extra=manage
    )
    def applications(request: Request, team: team_dependency) -> list[dict[str, Any]]:
        with service.lock:
            reviews.authorize(service, team, subject(request), "manage_releases")
            return [r for r in service.items(APPLICATION, team, limit=10_000) if r["workflow_ids"]]

    @app.put(
        "/api/access/applications/{object_id}",
        response_model=ApplicationRecord,
        openapi_extra=manage,
    )
    def register_application(
        object_id: ObjectId, body: RegisterApplication, request: Request, team: team_dependency
    ) -> dict[str, Any]:
        return change_application(service, team, subject(request), object_id, body)

    @app.delete(
        "/api/access/applications/{object_id}",
        response_model=ApplicationRecord,
        openapi_extra=manage,
    )
    def remove_application(
        object_id: ObjectId, request: Request, team: team_dependency
    ) -> dict[str, Any]:
        return change_application(service, team, subject(request), object_id, None)

    @app.get("/api/access/blocks", response_model=list[BlockRecord], openapi_extra=manage)
    def blocks(request: Request, team: team_dependency) -> list[dict[str, Any]]:
        with service.lock:
            reviews.authorize(service, team, subject(request), "manage_releases")
            return [
                {k: r[k] for k in ("object_id", "blocked", "changed_by", "changed_at")}
                for r in service.items(BLOCK, team, limit=10_000)
                if r["blocked"]
            ]

    @app.put("/api/access/blocks/{object_id}", response_model=BlockRecord, openapi_extra=manage)
    def block(object_id: Subject, request: Request, team: team_dependency) -> dict[str, Any]:
        return change_block(service, team, subject(request), object_id, True)

    @app.delete("/api/access/blocks/{object_id}", response_model=BlockRecord, openapi_extra=manage)
    def unblock(object_id: Subject, request: Request, team: team_dependency) -> dict[str, Any]:
        return change_block(service, team, subject(request), object_id, False)
