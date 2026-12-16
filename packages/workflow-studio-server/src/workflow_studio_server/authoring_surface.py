"""SD-09. Authoring protocol is separate from permissions and release material."""

from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import Request
from pydantic import Field

from . import custom_logic, finance, reviews
from .contracts import Denied, Wire, Workflow, digest

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

Surface = Literal["canvas", "python"]


class Resolution(Wire):
    revision: Annotated[int, Field(ge=1)]
    surface: Surface


def requested(request: Request) -> Surface:
    # A header is a consistency check. The session or verified token sets the editor.
    values = request.headers.getlist("x-studio-authoring-surface")
    if values and values not in (["python"], ["canvas"]):
        raise Denied("invalid_request", "Choose one authoring surface.", 422)
    surface = getattr(request.state, "authoring_surface", None)
    if surface not in ("python", "canvas") or (values or ["python"]) != [surface]:
        raise Denied(
            "authoring_surface_mismatch",
            "Open Studio in the original editor and sign in again.",
            409,
        )
    return "canvas" if surface == "canvas" else "python"


def require(draft: dict[str, Any], surface: Surface) -> None:
    owner = draft.get("authoring_surface")
    if owner not in ("python", "canvas"):
        raise Denied(
            "authoring_surface_unknown",
            "This draft predates authoring ownership. A recorded author must confirm its origin.",
            409,
        )
    if owner != surface:
        raise Denied(
            "authoring_surface_mismatch",
            "This draft is read-only here. Edit it in "
            + ("the visual builder." if owner == "canvas" else "the Python SDK."),
            409,
        )


def reconcile(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
    resolution: Resolution,
) -> dict[str, Any]:
    """Assign an unmarked historical draft once, leaving all release evidence intact."""
    with service.lock, service.store.write() as tx:
        reviews.authorize(service, team, actor, "author")
        draft = service.get("draft", workflow_id, team)
        spec = Workflow.model_validate(draft["spec"])
        service._authorize_type(team, actor, spec)
        if finance.protected(spec):
            finance.authorize(service, team, actor, "author")
        else:
            service._type_authorize(team, actor, spec, service.draft_pack(spec), "author")
        custom_logic.workflow_access(service, team, actor, spec)
        attribution = service.get("draft_governance", workflow_id, team, required=False)
        if not attribution or actor not in attribution["authors"]:
            raise Denied("permission_denied", "A recorded author must confirm the origin.", 403)
        if (
            "authoring_surface" in draft
            or draft["revision"] != resolution.revision
            or attribution["revision"] != resolution.revision
        ):
            raise Denied("draft_conflict", "Reload the draft and verify its origin.", 409)
        resolved = {**draft, "authoring_surface": resolution.surface}
        tx.insert(
            "draft_surface_resolution",
            workflow_id,
            team,
            {
                **resolution.model_dump(),
                "actor": actor,
                "at": service.clock(),
                "spec_digest": digest(spec),
            },
        )
        tx.put("draft", workflow_id, team, resolved)
        return resolved
