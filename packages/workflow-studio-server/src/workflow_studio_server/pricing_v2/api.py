"""Routes for pricing review version 2 (lane 9B), served locally and in each hosted sign-in.

Each route declares its right, which lane 7C's principal check enforces, and names its typed
answer for the API reference. Admission runs after the answer is sent, never while the caller
waits, and answers the same way whichever refusal it was.
"""

from collections.abc import Callable
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import Response
from pydantic import Field

from ..broker.attachments import AttachmentBroker
from ..contracts import Denied, Name, Wire
from ..interfaces.access import route_right
from . import admission, guideline, models, pack, real

PREFIX = "/api/pricing-review/v2"
SourceRequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
RequestKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]
ReleaseId = Annotated[str, Field(pattern=r"^rel_[a-f0-9]{24}$")]
SignIn = Literal["local", "header", "token"]
# Refuses an application's request to a workflow it is not registered for (lane 7C).
ApplicationCheck = Callable[[Request, str, str], None]


def _no_source() -> Denied:
    return Denied(
        "pricing_source_unavailable",
        "Pricing review version 2 has no pricing source configured in this studio.",
        503,
    )


def _rights(request: Request) -> frozenset[str] | None:
    """In hosted mode, the rights this request's own roles carry (lane 9H's bound)."""
    rights = getattr(request.state, "rights", None)
    return frozenset(rights) if rights is not None else None


class AdmissionBody(Wire):
    workflow_id: Name
    request_id: SourceRequestId
    key: RequestKey
    release_id: ReleaseId | None = None


class DecisionBody(Wire):
    action: Literal["approve", "return"]
    not_raiser_confirmed: bool = False
    reason: Annotated[str, Field(max_length=500)] | None = None
    packet_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


def guideline_view(service: Any, team: str, actor: str) -> dict[str, Any]:
    """The pack's fixed checks, its routes and steps, and the guideline table version in use."""
    fixed = set(real.STRUCTURAL)
    pin = real.latest_pin(service, team, actor)
    table: dict[str, Any] = {"id": pack.GUIDELINE_TABLE_ID, "version": None, "approved": False}
    if pin is not None:
        from .. import custom_logic

        status = custom_logic.approval_status(service, team, actor, pin.id, pin.version)
        table = {
            "id": pin.id,
            "version": pin.version,
            "approved": status.status == "approved" and status.digest == pin.digest,
        }
    return {
        "id": guideline.GUIDELINE_ID,
        "version": guideline.GUIDELINE_VERSION,
        "provenance": guideline.PROVENANCE,
        "routes": [{"id": r, "label": guideline.ROUTE_LABELS[r]} for r in guideline.ROUTE_ORDER],
        "rules": [
            {"id": rule.id, "class": rule.rule_class, "label": rule.label, "route": rule.route}
            for rule in guideline.RULES
            if rule.id in fixed
        ]
        + [
            {
                "id": real.UNREQUESTED_ITEM,
                "class": "ai-assisted",
                "label": "A document names an item that is not on the request",
                "route": "return-to-preparer",
            }
        ],
        "table": table,
        "outcome_routes": dict(pack.OUTCOME_ROUTES),
        "steps": [step.__dict__ for step in pack.STEPS],
    }


_BINARY: dict[int | str, dict[str, Any]] = {
    200: {
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}
    }
}


def register(
    app: FastAPI,
    team_dependency: Any,
    service: Any,
    subject: Callable[[Request], str],
    *,
    admitter: admission.PricingAdmitter | None = None,
    header_mode: bool = False,
    sign_in: SignIn | None = None,
    broker: AttachmentBroker | None = None,
    application: ApplicationCheck | None = None,
    revalidate_attachment_reader: Callable[[Request, str, str], None] | None = None,
) -> None:
    """Every served request is held to the active version 2 release of the workflow it names
    (``releases.resolve``); ``create_app`` passes no admitter, so the real parts run.

    ``sign_in`` says who grants scope. Locally the fixture people's synthetic scope is granted
    on first use; with header sign-in everyone holds the one fixed division (06-SPECS 3.6);
    with token sign-in only a release owner's grant (lane 7C) gives scope, and nothing is
    seeded. Token sign-in runs only on the studio's configured ``broker``, its source and its
    extraction: with none, every route here refuses and nothing is recorded."""
    mode: SignIn = sign_in or ("header" if header_mode else "local")
    worker: admission.PricingAdmitter | None
    if admitter is not None:
        worker = admitter
    elif mode == "token":
        worker = admission.real_admitter(service, broker=broker) if broker else None
    elif broker is not None:
        worker = admission.real_admitter(service, broker=broker)
    else:
        try:
            # Locally and in header sign-in, the in-process synthetic source. An image without
            # the synthetic data package (06-SPECS section 12) has none: every route refuses.
            worker = admission.real_admitter(service)
        except ModuleNotFoundError:
            worker = None
    service.pricing_v2_header_mode = mode == "header"
    service.pricing_worker = worker
    seeded: set[str] = set()

    def local_team(team: team_dependency) -> str:
        if worker is None:
            raise _no_source()
        # Locally, the fixture people's synthetic scope, granted through 7C on first use.
        if mode == "local" and team not in seeded:
            admission.seed_local_scopes(service, team)
            seeded.add(team)
        return str(team)

    def running() -> admission.PricingAdmitter:
        if worker is None:
            raise _no_source()
        return worker

    Team = Annotated[str, Depends(local_team)]

    @app.get(
        f"{PREFIX}/guideline",
        response_model=models.GuidelineView,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_guideline(request: Request, team: Team) -> dict[str, Any]:
        return guideline_view(service, team, subject(request))

    @app.post(
        f"{PREFIX}/requests",
        status_code=202,
        response_model=models.AdmissionAnswer,
        openapi_extra=route_right("submit"),
    )
    def pricing_v2_submit(body: AdmissionBody, request: Request, team: Team) -> dict[str, Any]:
        if application is not None:
            application(request, team, body.workflow_id)
        return admission.submit(
            service,
            team,
            subject(request),
            body.request_id,
            body.key,
            body.workflow_id,
            release_id=body.release_id,
        )

    from . import pages

    pages.register(app, Team, service, subject, _rights)

    @app.get(
        f"{PREFIX}/requests/{{reference}}",
        response_model=models.RequestStatus,
        response_model_exclude_none=True,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_status(reference: str, request: Request, team: Team) -> dict[str, Any]:
        return admission.status(service, team, subject(request), reference)

    @app.get(
        f"{PREFIX}/runs/{{run_id}}",
        response_model=models.RunView,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_run(run_id: str, request: Request, team: Team) -> dict[str, Any]:
        return admission.run_view(service, team, subject(request), run_id)

    @app.get(
        f"{PREFIX}/runs/{{run_id}}/packet",
        response_model=models.Packet,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_packet(run_id: str, request: Request, team: Team) -> dict[str, Any]:
        packet = admission.read_packet(service, team, subject(request), run_id, _rights(request))
        if worker is not None and packet["freshness"]["state"] == "reading_again":
            admission.request_refresh(service, team, run_id, subject(request))
        return packet

    @app.get(
        f"{PREFIX}/runs/{{run_id}}/result",
        response_model=models.StudioResult,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_result(
        run_id: str, request: Request, team: Team, release_id: ReleaseId
    ) -> dict[str, Any]:
        return admission.read_result(
            service, team, subject(request), run_id, release_id, _rights(request)
        )

    @app.post(
        f"{PREFIX}/runs/{{run_id}}/decision",
        response_model=models.Decision,
        openapi_extra=route_right("review"),
    )
    def pricing_v2_decide(
        run_id: str, body: DecisionBody, request: Request, team: Team
    ) -> dict[str, Any]:
        return admission.decide(
            service,
            team,
            subject(request),
            run_id,
            body.action,
            not_raiser_confirmed=body.not_raiser_confirmed,
            rights=_rights(request),
            reason=body.reason,
            packet_digest=body.packet_digest,
        )

    @app.get(
        f"{PREFIX}/runs/{{run_id}}/attachments",
        response_model=list[models.PinnedFile],
        response_model_exclude_none=True,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_attachments(run_id: str, request: Request, team: Team) -> list[dict[str, Any]]:
        return admission.attachment_list(service, team, subject(request), run_id, _rights(request))

    @app.get(
        f"{PREFIX}/runs/{{run_id}}/attachments/{{attachment_id}}",
        response_class=Response,
        responses=_BINARY,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_attachment(
        run_id: str, attachment_id: str, request: Request, team: Team
    ) -> Response:
        actor = subject(request)

        def revalidate() -> None:
            if revalidate_attachment_reader is not None:
                revalidate_attachment_reader(request, team, actor)

        file = admission.download(
            service,
            team,
            actor,
            run_id,
            attachment_id,
            running(),
            _rights(request),
            revalidate_caller=revalidate,
        )
        return Response(
            file.data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(file.name, safe=""),
                "Cache-Control": "no-store",
            },
        )
