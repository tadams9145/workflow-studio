"""Synthetic same-origin API.

Locally, sessions are demo credentials, not enterprise identity. In hosted `entra` mode the
platform's sign-in supplies the person and `entra` derives their rights on every request.
"""

import asyncio
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from eva_workflow_sdk.bundles import ConnectorPack, WorkflowBundle
from eva_workflow_sdk.event_models import EVENT_CURSOR_PATTERN, EventPage
from eva_workflow_sdk.logic_contract import FrozenLogic
from eva_workflow_sdk.models import Evidence, RunId, RunView
from eva_workflow_sdk.release_contract import ReleaseContract, ReleaseId, ReleaseRecord
from eva_workflow_sdk.reviews import DecisionRequest, ReviewRecord
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import Field, RootModel
from starlette.concurrency import run_in_threadpool

from . import (
    __version__,
    child_calls,
    custom_logic,
    entra,
    extension_calls,
    finance,
    finance_events,
    governance,
    logic_approval_api,
    logic_assistance_api,
    pricing_cases,
    pricing_demo,
    review_deadlines,
    reviews,
    type_cases,
    type_packs,
)
from .api_audit import AuditedAPI
from .api_models import (
    AuditRecord,
    Capabilities,
    CatalogRecord,
    ConnectorRecord,
    CreateTypeWorkflow,
    DraftRecord,
    IdentityResponse,
    ImportPreviewRecord,
    IntegrationProjectResponse,
    OfferedType,
    OperationRecord,
    ReleaseSummary,
    ReviewStatus,
    RunSummary,
    SessionResponse,
    TypeRequest,
    ValidationRecord,
    WorkflowType,
    runtime_capabilities,
)
from .contracts import (
    Denied,
    Name,
    Operation,
    RunRequest,
    Wire,
    Workflow,
    check_payload,
    digest,
    encoded,
    json_schema,
)
from .finance_models import (
    CaseAssignment,
    CaseId,
    CaseList,
    CaseSnapshot,
    CaseUpdate,
    Claim,
    DownstreamAppend,
    DownstreamPage,
    DownstreamSnapshot,
    PolicyView,
    RequestIntent,
)
from .runtime import Studio
from .strict_json import BoundedBody, StrictJSONRoute
from .validation import validate


class SaveRequest(Wire):
    spec: Workflow
    revision: Annotated[int, Field(ge=0)]


class PublishRequest(Wire):
    revision: Annotated[int, Field(ge=1)]


class ImportRequest(Wire):
    document: Annotated[str, Field(min_length=2, max_length=65536)]


class FixtureSignIn(Wire):
    access_code: Annotated[str, Field(min_length=16, max_length=128)]


class CasePanelResponse(RootModel[type_cases.TypeCaseState | pricing_cases.CaseState]):
    pass


class CaseTestRequest(RootModel[type_cases.TypeCaseRunRequest | pricing_cases.CaseRunRequest]):
    pass


class ReleaseEvidenceResponse(
    RootModel[type_cases.TypeReleaseEvidence | pricing_cases.ReleaseEvidence]
):
    pass


class Sessions:
    """Local sessions last an hour. With `idle` set, each use extends the session by `idle`."""

    def __init__(self, idle: int | None = None) -> None:
        self.lock = threading.Lock()
        self.records: dict[str, dict[str, Any]] = {}
        self.idle = idle
        self.clock: Callable[[], float] = time.monotonic

    def mint(self, team: str = "lab", subject: str = "anonymous") -> tuple[str, dict[str, Any]]:
        token = secrets.token_urlsafe(32)
        issued = self.clock()
        record = {
            "team": team,
            "subject": subject,
            "csrf": secrets.token_urlsafe(32),
            "expires": issued + (self.idle or 3600),
        }
        with self.lock:
            self.records = {k: v for k, v in self.records.items() if v["expires"] > issued}
            self.records[token] = record
        return token, record

    def find(self, token: str | None) -> dict[str, Any] | None:
        now = self.clock()
        with self.lock:
            record = self.records.get(token or "")
            if record is None or record["expires"] <= now:
                return None
            if self.idle:
                record["expires"] = now + self.idle
        return record

    def lookup(self, token: str | None) -> dict[str, Any]:
        record = self.find(token)
        if record is None:
            raise Denied(
                "session_expired",
                "The local demo session expired. Reload to start a new session.",
                401,
            )
        return record

    def revoke(self, token: str | None) -> None:
        with self.lock:
            self.records.pop(token or "", None)


def _refusal(error: Denied) -> JSONResponse:
    response = JSONResponse({"code": error.code, "message": error.message}, error.status)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def create_app(
    service: Studio,
    *,
    fixture_access: dict[str, tuple[str, str]] | None = None,
    boundary: entra.Boundary | None = None,
) -> FastAPI:
    hosted_entra = boundary is not None and boundary.sign_in_mode == "entra"
    if hosted_entra and fixture_access:
        raise ValueError("Entra sign-in never accepts fixture access codes.")
    app = AuditedAPI(
        title="Workflow Studio · synthetic API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.router.route_class = StrictJSONRoute
    sessions = Sessions(boundary.idle_seconds if boundary else None)
    app.state.sessions = sessions
    expected_origin = boundary.public_origin if boundary else None

    # Hosted paths keep messages neutral about where the studio runs.
    where = "this studio's address" if boundary else "its local address"
    failure = (
        "The service could not complete this request."
        if boundary
        else "The local service could not complete this request."
    )

    @app.middleware("http")
    async def same_origin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        origin = request.headers.get("origin")
        if origin and origin != (expected_origin or f"{request.url.scheme}://{request.url.netloc}"):
            return JSONResponse(
                {"code": "origin_denied", "message": f"Use this studio from {where}."},
                status_code=403,
            )
        try:
            response = await call_next(request)
        except Exception:
            response = JSONResponse(
                {
                    "code": "service_unavailable",
                    "message": f"{failure} Your saved records remain available.",
                },
                status_code=500,
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.add_middleware(BoundedBody)

    def set_session_cookie(response: Response, token: str) -> None:
        if boundary is None:
            response.set_cookie(
                "studio_session", token, httponly=True, samesite="strict", max_age=3600
            )
        else:
            # A browser-session cookie; the server ends it when idle.
            response.set_cookie(
                "studio_session",
                token,
                httponly=True,
                samesite="strict",
                secure=boundary.secure_cookies,
            )

    # One request at a time per person, so a request's role sync and its handler never
    # interleave with another request carrying a different role set for the same subject.
    person_locks: dict[str, asyncio.Lock] = {}

    if boundary is not None:
        # Registered last, so it runs first: before body limits, routing and handlers.
        @app.middleware("http")
        async def hosted_gate(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            path = request.url.path
            if path == "/healthz":
                return await call_next(request)
            if (request.url.hostname or "").lower() not in boundary.allowed_hosts:
                return _refusal(Denied("host_denied", f"Use this studio from {where}.", 403))
            if not hosted_entra:
                return await call_next(request)
            token = request.cookies.get("studio_session")
            try:
                person = entra.read_principal(request.headers)
            except Denied as error:
                # A session is never used without the principal that opened it.
                sessions.revoke(token)
                return _refusal(error)
            async with person_locks.setdefault(person.subject, asyncio.Lock()):
                record = sessions.find(token)
                if record is not None and record["subject"] != person.subject:
                    sessions.revoke(token)
                    response = _refusal(
                        Denied(
                            "session_principal_changed",
                            "The signed-in person changed. Reload the studio.",
                            401,
                        )
                    )
                    response.delete_cookie("studio_session", secure=True, httponly=True)
                    return response
                api = path.startswith("/api/")
                opening = path == "/api/session" and request.method == "GET"
                if record is None and api and not opening:
                    return _refusal(
                        Denied(
                            "session_expired",
                            "The studio session expired. Reload to start a new session.",
                            401,
                        )
                    )
                # Roles are re-read from the platform principal on every request.
                rights = await run_in_threadpool(entra.sync, service, person)
                if api and not rights and not opening:
                    return _refusal(
                        Denied("role_required", "Ask for a Studio role to use this studio.", 403)
                    )
                request.state.principal = person
                request.state.rights = frozenset(rights)
                minted = None
                if record is None and not api:
                    # The first page load binds a session to this person.
                    minted, _ = sessions.mint(entra.TEAM, person.subject)
                page = await call_next(request)
                if minted is not None:
                    set_session_cookie(page, minted)
                return page

    @app.exception_handler(Denied)
    async def denied(_request: Request, error: Denied) -> JSONResponse:
        message = (
            entra.HOSTED_MESSAGES.get(error.code, error.message) if boundary else error.message
        )
        body = {"code": error.code, "message": message}
        if isinstance(error, custom_logic.ValidationDenied):
            body.update(error.identifiers)
        return JSONResponse(body, status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, _error: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {
                "code": "invalid_request",
                "message": "Check field names, value types, and required fields. Extra fields are not supported.",
            },
            status_code=422,
        )

    def principal(request: Request) -> str:
        record = sessions.lookup(request.cookies.get("studio_session"))
        token = request.headers.get("x-studio-csrf", "")
        if request.method != "GET" and (
            not token.isascii() or not secrets.compare_digest(token, record["csrf"])
        ):
            raise Denied("csrf_denied", "Reload the studio before submitting this change.", 403)
        if request.url.path == "/api/session/identity":
            return str(record["team"])
        with service.lock:
            reviews.authorize(service, record["team"], record["subject"], "read")
            if request.method != "GET" and request.url.path != "/api/session/identity":
                permission = (
                    "read"
                    if request.url.path == "/api/pricing-review/example-input"
                    else "approve_tool"
                    if request.method == "POST"
                    and request.scope["route"].path
                    == "/api/logic/definitions/{logic_id}/versions/{version}/approval"
                    else "author_rule"
                    if request.url.path.startswith(
                        ("/api/logic/definitions/", "/api/logic/assistance/")
                    )
                    or request.url.path == "/api/logic/parse"
                    or (
                        request.url.path.startswith("/api/logic/workflows/")
                        and request.url.path.endswith("/qualify")
                    )
                    else "approve_tool"
                    if request.url.path.startswith("/api/operations/")
                    and request.url.path.endswith("/approve")
                    else "activate"
                    if request.url.path.startswith("/api/releases/")
                    and request.url.path.endswith("/activate")
                    else "manage_releases"
                    if request.url.path.startswith("/api/releases/")
                    and request.url.path.endswith(("/quarantine", "/restore"))
                    else "publish"
                    if request.url.path.endswith("/publish")
                    else "review"
                    if request.url.path.startswith("/api/reviews/")
                    else "finance_assign"
                    if request.url.path.startswith("/api/finance/")
                    and request.url.path.endswith("/assignment")
                    else "submit"
                    if request.url.path in ("/api/runs", "/api/submissions")
                    or request.url.path.startswith("/api/finance/")
                    or request.scope["route"].path == "/api/releases/{release_id}/requests"
                    else "author"
                )
                reviews.authorize(service, record["team"], record["subject"], permission)
            else:
                permission = "read"
        if hosted_entra and not {"read", permission} <= request.state.rights:
            # Persisted rights never lend this request more than its own roles carry.
            raise Denied("permission_denied", "Your current role does not permit this.", 403)
        return str(record["team"])

    Team = Annotated[str, Depends(principal)]

    def subject(request: Request) -> str:
        return str(sessions.lookup(request.cookies.get("studio_session"))["subject"])

    def authorize_run_read(
        team: str, actor: str, run: dict[str, Any], *, finance_only: bool = False
    ) -> None:
        if run.get("_finance"):
            finance.authorize(service, team, actor, "read", finance.bound(run)["division"])
        elif not finance_only:
            service.type_read_check(team, actor, service.release(team, run["release_id"]))

    def may_read_run(team: str, actor: str, run: dict[str, Any]) -> bool:
        try:
            authorize_run_read(team, actor, run)
        except Denied as error:
            if run.get("_finance") and error.status != 403:
                raise
            return False
        return True

    @app.get("/api/session", response_model=SessionResponse)
    def session(request: Request) -> JSONResponse:
        token = request.cookies.get("studio_session")
        record = sessions.find(token)
        person: entra.Principal | None = getattr(request.state, "principal", None)
        if record is None:
            token, record = (
                sessions.mint(entra.TEAM, person.subject)
                if hosted_entra and person
                else sessions.mint()
            )
        identity = service.get("principal", record["subject"], record["team"], required=False)
        if hosted_entra:
            identity = {
                "enabled": bool(request.state.rights),
                "permissions": sorted(request.state.rights),
            }
        roles = person.roles if hosted_entra and person else (record["subject"],)
        response = JSONResponse(
            {
                "team": record["team"],
                "name": "Synthetic workspace",
                "csrf": record["csrf"],
                "mode": "offline",
                "sign_in_mode": boundary.sign_in_mode if boundary else "local",
                "subject": record["subject"],
                "permissions": identity["permissions"]
                if identity and identity.get("enabled")
                else [],
                "roles": entra.labels(roles) if identity and identity.get("enabled") else [],
                "fixture_sign_in": bool(fixture_access),
            }
        )
        assert token is not None
        set_session_cookie(response, token)
        return response

    def fixture_sign_in(body: FixtureSignIn, request: Request, team: Team) -> JSONResponse:
        match = next(
            (
                identity
                for code, identity in (fixture_access or {}).items()
                if body.access_code.isascii() and secrets.compare_digest(code, body.access_code)
            ),
            None,
        )
        if match is None:
            raise Denied(
                "fixture_sign_in_denied",
                "Use a current local fixture access code from the server terminal.",
                403,
            )
        with service.lock:
            reviews.authorize(service, *match, "read")
            with sessions.lock:
                sessions.records.pop(request.cookies.get("studio_session", ""), None)
            token, record = sessions.mint(*match)
            response = JSONResponse(
                {"team": record["team"], "subject": record["subject"], "csrf": record["csrf"]}
            )
            set_session_cookie(response, token)
            return response

    if not hosted_entra:
        # In entra mode rights come only from platform roles; this route does not exist.
        app.post("/api/session/identity", response_model=IdentityResponse)(fixture_sign_in)

    @app.get("/api/capabilities")
    def capabilities(team: Team) -> Capabilities:
        return runtime_capabilities()

    def authorize_review_read(team: str, actor: str, packet: dict[str, Any]) -> None:
        if finance.protected_id(packet["workflow_id"]):
            authorize_run_read(
                team, actor, service.get("run", packet["run_id"], team), finance_only=True
            )
        else:
            service.type_read_check(team, actor, service.release(team, packet["release_id"]))

    def visible_reviews(team: str, actor: str) -> list[dict[str, Any]]:
        reviews.authorize(service, team, actor, "read")
        visible = []
        for review_id in service.keys("review", team):
            try:
                review = reviews.record(service, team, review_id)
                authorize_review_read(team, actor, review["packet"])
            except (Denied, KeyError, TypeError, ValueError, AttributeError):
                # Unverifiable reviews must not hide other reviews in the workspace.
                continue
            visible.append(review)
        return visible

    def listed_statuses(team: str, actor: str) -> list[dict[str, Any]]:
        """Each review whose visibility can be established; one unreadable record hides only itself."""
        reviews.authorize(service, team, actor, "read")
        entries = []
        for review_id in service.keys("review", team):
            try:
                review = reviews.record(service, team, review_id)
                authorize_review_read(team, actor, review["packet"])
            except (Denied, KeyError, TypeError, ValueError, AttributeError):
                # Never shown to someone who may not be entitled to it.
                continue
            entries.append(review_deadlines.entry(service, team, review))
        return entries

    def readable_review(team: str, actor: str, review_id: str) -> dict[str, Any]:
        reviews.authorize(service, team, actor, "read")
        review = reviews.record(service, team, review_id)
        authorize_review_read(team, actor, review["packet"])
        return review

    @app.get("/api/reviews", response_model=list[ReviewRecord], response_model_exclude_unset=True)
    def review_inbox(request: Request, team: Team) -> list[dict[str, Any]]:
        with service.lock:
            return visible_reviews(team, subject(request))

    @app.get(
        "/api/reviews/{review_id}", response_model=ReviewRecord, response_model_exclude_unset=True
    )
    def review_packet(review_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            return readable_review(team, subject(request), review_id)

    @app.get("/api/review-status", response_model=list[ReviewStatus])
    def review_statuses(request: Request, team: Team) -> list[dict[str, Any]]:
        with service.lock:
            return listed_statuses(team, subject(request))

    @app.get("/api/review-status/{review_id}", response_model=ReviewStatus)
    def review_status(review_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            try:
                review = readable_review(team, subject(request), review_id)
            except (KeyError, TypeError, ValueError, AttributeError):
                # The run behind the review lacks what the access check needs.
                raise Denied(
                    "review_integrity", "The review's run failed verification.", 409
                ) from None
            return review_deadlines.entry(service, team, review)

    @app.post(
        "/api/reviews/{review_id}/decisions",
        response_model=ReviewRecord,
        response_model_exclude_unset=True,
    )
    def review_decision(
        review_id: str, body: DecisionRequest, request: Request, team: Team
    ) -> dict[str, Any]:
        actor = sessions.lookup(request.cookies.get("studio_session"))
        return reviews.decide(service, team, actor["subject"], review_id, body)

    @app.get("/api/audit", response_model=list[AuditRecord])
    def security_audit(
        team: Team, limit: Annotated[int, Query(ge=1, le=100)] = 50
    ) -> list[dict[str, Any]]:
        # Newest first: audit rows are only ever inserted.
        return service.items("security_audit", team, limit)

    @app.get("/api/pricing-review/blueprint", response_model=pricing_demo.PricingBlueprint)
    def pricing_blueprint(team: Team) -> dict[str, Any]:
        return {"workflow": pricing_demo.workflow(), "cases": pricing_demo.example_cases()}

    @app.post("/api/pricing-review/example-input", response_model=pricing_demo.PricingInput)
    def pricing_example(body: pricing_demo.RequestExample, team: Team) -> dict[str, Any]:
        return pricing_demo.fresh_input(
            service.clock(), requested=body.requested, opa_status=body.opa_status
        )

    @app.get("/api/catalog", response_model=list[CatalogRecord], response_model_exclude_unset=True)
    def catalog(team: Team) -> list[dict[str, Any]]:
        records = service.items("operation", team)
        for record in records:
            op = Operation.model_validate(record["operation"])
            record["request_schema"] = json_schema(op.inputs)
            record["response_schema"] = json_schema(op.outputs)
            record["endpoint"] = f"POST /synthetic/operations/{op.id}"
        return records

    @app.post("/api/operations", status_code=201, response_model=OperationRecord)
    def register(body: Operation, request: Request, team: Team) -> dict[str, Any]:
        return service.register(team, body, actor=subject(request))

    @app.post("/api/operations/{operation_id}/approve", response_model=OperationRecord)
    def approve(operation_id: str, request: Request, team: Team) -> dict[str, Any]:
        return service.approve(team, operation_id, actor=subject(request))

    @app.post("/api/connectors", status_code=201, response_model=ConnectorRecord)
    def connector(body: ConnectorPack, request: Request, team: Team) -> dict[str, Any]:
        return service.register_connector(team, body, actor=subject(request))

    @app.post("/api/imports/preview", response_model=ImportPreviewRecord)
    def import_preview(body: ImportRequest, team: Team) -> dict[str, Any]:
        return service.import_preview(team, body.document)

    @app.post("/api/imports", status_code=201, response_model=DraftRecord)
    def import_workflow(body: ImportRequest, request: Request, team: Team) -> dict[str, Any]:
        return service.import_workflow(team, body.document, actor=subject(request))

    @app.get("/api/workflows/{workflow_id}/bundle", response_model=WorkflowBundle)
    def export_bundle(workflow_id: str, request: Request, team: Team) -> dict[str, Any]:
        return service.export_bundle(team, workflow_id, actor=subject(request)).model_dump()

    def visible_draft(team: str, actor: str, record: dict[str, Any]) -> bool:
        try:
            spec = Workflow.model_validate(record["spec"])
            custom_logic.workflow_access(service, team, actor, spec)
            child_calls.verify_releases(service, team, spec, author=actor)
        except Denied as error:
            if error.status != 403:
                raise
            return False
        return True

    @app.get("/api/workflows", response_model=list[DraftRecord], response_model_exclude_unset=True)
    def workflows(request: Request, team: Team) -> list[dict[str, Any]]:
        with service.lock:
            records = [
                record
                for record in service.items("draft", team)
                if visible_draft(team, subject(request), record)
            ]
            custom_logic.require_size(records, 8 * 1024 * 1024)
            return records

    @app.get("/api/workflows/{workflow_id}")
    def workflow(workflow_id: str, request: Request, team: Team) -> DraftRecord:
        with service.lock:
            record = service.get("draft", workflow_id, team)
            if not visible_draft(team, subject(request), record):
                raise Denied("unavailable", "This workflow is not available.", 404)
            return DraftRecord.model_validate(record)

    @app.put("/api/workflows/{workflow_id}", response_model=DraftRecord)
    def save(workflow_id: str, body: SaveRequest, request: Request, team: Team) -> dict[str, Any]:
        if body.spec.schema_version == 4:
            raise Denied("logic_route_required", "Save schema 4 on the logic workflow route.")
        if workflow_id != body.spec.id:
            raise Denied("workflow_mismatch", "The workflow ID must match its address.")
        return service.save(team, body.spec, body.revision, actor=subject(request))

    @app.put("/api/logic/workflows/{workflow_id}", response_model=DraftRecord)
    def save_logic_workflow(
        workflow_id: str, body: SaveRequest, request: Request, team: Team
    ) -> dict[str, Any]:
        if body.spec.schema_version != 4 or workflow_id != body.spec.id:
            raise Denied("workflow_mismatch", "Supply schema 4 and match the workflow address.")
        return service.save(team, body.spec, body.revision, actor=subject(request))

    @app.post("/api/validate", response_model=ValidationRecord)
    def validation(body: Workflow, team: Team) -> dict[str, Any]:
        if body.schema_version == 4:
            raise Denied("logic_route_required", "Validate schema 4 on the logic validation route.")
        with service.lock:
            issues = validate(
                body,
                service.catalog(team),
                types=service.offered_types(),
                approved_rules=custom_logic.approved_rules(service, team),
            )
        return {"valid": not issues, "issues": [i.model_dump() for i in issues]}

    @app.post("/api/logic/validate", response_model=ValidationRecord)
    def logic_validation(body: Workflow, request: Request, team: Team) -> dict[str, Any]:
        if body.schema_version != 4:
            raise Denied("logic_route_required", "Supply a schema 4 workflow.")
        with service.lock:
            actor = subject(request)
            custom_logic.workflow_access(service, team, actor, body)
            child_calls.verify_releases(service, team, body, author=actor)
            extension_calls.validate_extensions(body)
            issues = validate(
                body,
                service.catalog(team),
                types=service.offered_types(),
                approved_rules=custom_logic.approved_rules(service, team),
            )
        return {"valid": not issues, "issues": [i.model_dump() for i in issues]}

    @app.post("/api/logic/parse", response_model=custom_logic.ParsedExpression)
    def parse_logic(body: custom_logic.ParseLogic, team: Team) -> dict[str, Any]:
        try:
            expr = custom_logic.logic_engine.parse_expression(body.source, id_prefix=body.id_prefix)
        except ValueError as error:
            raise Denied("invalid_expression", str(error)) from None
        return {"expr": expr}

    @app.get(
        "/api/logic/definitions",
        response_model=list[custom_logic.LogicIndex],
        response_model_exclude_unset=True,
    )
    def logic_drafts(request: Request, team: Team) -> list[dict[str, Any]]:
        return custom_logic.drafts(service, team, subject(request))

    @app.get("/api/logic/definitions/{logic_id}", response_model=custom_logic.LogicDraftRecord)
    def logic_draft(logic_id: Name, request: Request, team: Team) -> dict[str, Any]:
        return custom_logic.draft(service, team, subject(request), logic_id)

    @app.put("/api/logic/definitions/{logic_id}", response_model=custom_logic.LogicDraftRecord)
    def save_logic(
        logic_id: Name, body: custom_logic.SaveLogic, request: Request, team: Team
    ) -> dict[str, Any]:
        return custom_logic.save(service, team, subject(request), logic_id, body)

    @app.post("/api/logic/definitions/{logic_id}/test", response_model=custom_logic.LogicTestRecord)
    def test_logic(
        logic_id: Name, body: custom_logic.TestLogic, request: Request, team: Team
    ) -> dict[str, Any]:
        return custom_logic.test(service, team, subject(request), logic_id, body)

    @app.post("/api/logic/definitions/{logic_id}/publish", response_model=FrozenLogic)
    def publish_logic(
        logic_id: Name, body: custom_logic.PublishLogic, request: Request, team: Team
    ) -> dict[str, Any]:
        return custom_logic.publish(service, team, subject(request), logic_id, body)

    @app.get("/api/logic/definitions/{logic_id}/versions", response_model=list[FrozenLogic])
    def logic_versions(logic_id: Name, request: Request, team: Team) -> list[dict[str, Any]]:
        return custom_logic.versions(service, team, subject(request), logic_id)

    @app.get("/api/logic/definitions/{logic_id}/versions/{version}", response_model=FrozenLogic)
    def logic_version(logic_id: Name, version: int, request: Request, team: Team) -> dict[str, Any]:
        return custom_logic.version(service, team, subject(request), logic_id, version)

    @app.get(
        "/api/logic/definitions/{logic_id}/usage",
        response_model=list[custom_logic.LogicUsage],
        response_model_exclude_unset=True,
    )
    def logic_usage(logic_id: Name, request: Request, team: Team) -> list[dict[str, Any]]:
        return custom_logic.usage(service, team, subject(request), logic_id)

    @app.post("/api/logic/import/preview", response_model=ImportPreviewRecord)
    def logic_import_preview(
        body: custom_logic.LogicImport, request: Request, team: Team
    ) -> dict[str, Any]:
        custom_logic.require_size(body.document, 8 * 1024 * 1024)
        return service.import_preview(
            team, encoded(body.document), logic=True, actor=subject(request)
        )

    @app.post("/api/logic/import", status_code=201, response_model=DraftRecord)
    def logic_import(
        body: custom_logic.LogicImport, request: Request, team: Team
    ) -> dict[str, Any]:
        custom_logic.require_size(body.document, 8 * 1024 * 1024)
        return service.import_workflow(
            team,
            encoded(body.document),
            logic=True,
            actor=subject(request),
        )

    @app.get(
        "/api/logic/workflows/{workflow_id}/qualify", response_model=custom_logic.ImportComparisons
    )
    def compare_logic_import(workflow_id: Name, request: Request, team: Team) -> dict[str, Any]:
        return custom_logic.import_comparisons(service, team, subject(request), workflow_id)

    @app.post("/api/logic/workflows/{workflow_id}/qualify", response_model=list[FrozenLogic])
    def qualify_logic_import(
        workflow_id: Name, body: custom_logic.QualifyImport, request: Request, team: Team
    ) -> list[dict[str, Any]]:
        return custom_logic.qualify_import(service, team, subject(request), workflow_id, body)

    @app.get("/api/logic/runs/{run_id}/reconcile", response_model=extension_calls.ReconcileRecord)
    def inspect_effect(
        run_id: RunId, node_id: Name, request: Request, team: Team
    ) -> dict[str, Any]:
        return extension_calls.reconcile(
            service, team, subject(request), run_id, node_id, commit=False
        )

    @app.post("/api/logic/runs/{run_id}/reconcile", response_model=extension_calls.ReconcileRecord)
    def reconcile_effect(
        run_id: RunId, body: extension_calls.ReconcileRequest, request: Request, team: Team
    ) -> dict[str, Any]:
        return extension_calls.reconcile(
            service, team, subject(request), run_id, body.node_id, commit=True
        )

    def offered_pack(type_id: str) -> type_packs.TypePack:
        try:
            return type_packs.get(type_id)
        except KeyError:
            raise Denied(
                "certified_type_unavailable", "This certified type is not offered here.", 404
            ) from None

    @app.get("/api/workflow-types", response_model=list[OfferedType])
    def workflow_types(team: Team) -> list[OfferedType]:
        return [
            OfferedType(
                id=kind.id,
                version=kind.version,
                workflow_id=kind.workflow_id,
                label=kind.label,
                noun=kind.noun,
                description=kind.description,
                pin=kind.pin(),
            )
            for kind in service.offered_types()
        ]

    @app.get("/api/workflow-types/{type_id}", response_model=WorkflowType)
    def workflow_type(type_id: Name, request: Request, team: Team) -> WorkflowType:
        pack = offered_pack(type_id)
        pricing = type_cases.is_pricing(pack)
        with service.lock:
            pack.authorize(service, team, subject(request), "read")
            cases = (
                [pricing_cases.full_case(case) for case in pricing_demo.example_cases()]
                if pricing
                else list(pack.cases)
            )
        return WorkflowType(
            definition=pack.descriptor,
            pin=pack.descriptor.pin(),
            form=list(pack.form),
            observed=list(pack.observed),
            cases=cases,
            access=list(pack.access_notes),
        )

    @app.post(
        "/api/workflow-types/{type_id}/workflows", status_code=201, response_model=DraftRecord
    )
    def create_type_workflow(
        type_id: Name, body: CreateTypeWorkflow, request: Request, team: Team
    ) -> dict[str, Any]:
        pack = offered_pack(type_id)
        kind = pack.descriptor
        actor = subject(request)
        if kind.workflow_id is not None and kind.workflow_id != body.id:
            raise Denied(
                "workflow_mismatch", "This certified type requires its reserved workflow ID."
            )
        optional = {role.node: role.role for role in kind.roles if not role.required}
        chosen = set(body.optional)
        with service.lock, service.db:
            pack.authorize(service, team, actor, "author")
            if service.get("draft", body.id, team, required=False) is not None:
                raise Denied("workflow_exists", "A draft already uses this workflow ID.", 409)
            for template in kind.templates():
                roles = {optional[node.id] for node in template.nodes if node.id in optional}
                if roles == chosen and len(body.optional) == len(chosen):
                    spec = template.model_copy(
                        update={"id": body.id, "name": body.name, "certified_type": kind.pin()}
                    )
                    # Save commits both the starter cases and the draft together.
                    type_cases.initialize(service, team, spec.id, pack)
                    return service.save(team, spec, 0, actor=actor)
            raise Denied(
                "invalid_variant", "Choose an accepted set of optional roles for this type."
            )

    @app.get(
        "/api/workflows/{workflow_id}/cases",
        response_model=CasePanelResponse,
    )
    def case_panel(
        workflow_id: str, revision: Annotated[int, Query(ge=1)], request: Request, team: Team
    ) -> type_cases.TypeCaseState | pricing_cases.CaseState:
        if pricing_cases.reserves(workflow_id):
            return pricing_cases.state(service, team, subject(request), workflow_id, revision)
        return type_cases.TypeCaseState.model_validate(
            type_cases.RECORDS.state(
                service, team, subject(request), workflow_id, revision
            ).model_dump()
        )

    @app.post(
        "/api/workflows/{workflow_id}/cases/test",
        response_model=CasePanelResponse,
    )
    def test_type_cases(
        workflow_id: str,
        payload: CaseTestRequest,
        request: Request,
        team: Team,
    ) -> type_cases.TypeCaseState | pricing_cases.CaseState:
        body = payload.root
        if pricing_cases.reserves(workflow_id):
            with service.lock:
                finance.authorize(service, team, subject(request), "author")
            if isinstance(body, type_cases.TypeCaseRunRequest):
                cases = []
                for case in body.cases:
                    if (
                        case.inputs is None
                        or set(case.expected) != {"route"}
                        or case.expected["route"] not in {"route", "return"}
                    ):
                        raise Denied(
                            "invalid_cases",
                            f"Case “{case.name}” needs a complete request and expected route.",
                        )
                    cases.append(
                        pricing_demo.PricingCase.model_validate(
                            {
                                "name": case.name,
                                "inputs": case.inputs,
                                "action": case.action,
                                "expected_outcome": case.expected_outcome,
                                "expected_route": case.expected["route"],
                            }
                        )
                    )
                body = pricing_cases.CaseRunRequest(revision=body.revision, cases=cases)
            return pricing_cases.run_tests(service, team, subject(request), workflow_id, body)
        if not isinstance(body, type_cases.TypeCaseRunRequest):
            raise Denied(
                "type_invalid_cases", "Supply the expectations for this type's observed fields."
            )
        return type_cases.run_type_cases(service, team, subject(request), workflow_id, body)

    @app.post(
        "/api/workflows/{workflow_id}/cases/confirm",
        response_model=CasePanelResponse,
    )
    def confirm_type_cases(
        workflow_id: str, body: type_cases.ConfirmRequest, request: Request, team: Team
    ) -> type_cases.TypeCaseState | pricing_cases.CaseState:
        if pricing_cases.reserves(workflow_id):
            return pricing_cases.confirm(service, team, subject(request), workflow_id, body)
        return type_cases.TypeCaseState.model_validate(
            type_cases.RECORDS.confirm(
                service, team, subject(request), workflow_id, body
            ).model_dump()
        )

    @app.get(
        "/api/releases/{release_id}/evidence",
        response_model=ReleaseEvidenceResponse,
    )
    def type_release_evidence(
        release_id: ReleaseId, request: Request, team: Team
    ) -> type_cases.TypeReleaseEvidence | pricing_cases.ReleaseEvidence:
        return type_cases.release_evidence(service, team, subject(request), release_id)

    @app.get("/api/workflows/{workflow_id}/pricing-cases", response_model=pricing_cases.CaseState)
    def pricing_case_panel(workflow_id: str, revision: int, request: Request, team: Team):
        return pricing_cases.state(service, team, subject(request), workflow_id, revision)

    @app.post(
        "/api/workflows/{workflow_id}/pricing-cases/test", response_model=pricing_cases.CaseState
    )
    def test_pricing_cases(
        workflow_id: str, body: pricing_cases.CaseRunRequest, request: Request, team: Team
    ):
        return pricing_cases.run_tests(service, team, subject(request), workflow_id, body)

    @app.post(
        "/api/workflows/{workflow_id}/pricing-cases/confirm", response_model=pricing_cases.CaseState
    )
    def confirm_pricing_summary(
        workflow_id: str, body: pricing_cases.ConfirmRequest, request: Request, team: Team
    ):
        return pricing_cases.confirm(service, team, subject(request), workflow_id, body)

    @app.get(
        "/api/releases/{release_id}/pricing-cases", response_model=pricing_cases.ReleaseEvidence
    )
    def pricing_release_evidence(release_id: ReleaseId, request: Request, team: Team):
        return pricing_cases.release_evidence(service, team, subject(request), release_id)

    @app.post("/api/workflows/{workflow_id}/publish", response_model=ReleaseRecord)
    def publish(
        workflow_id: str, body: PublishRequest, request: Request, team: Team
    ) -> JSONResponse:
        # Return the committed record exactly.
        return JSONResponse(
            service.publish(team, workflow_id, body.revision, actor=subject(request))
        )

    @app.post("/api/releases/{release_id}/activate", response_model=governance.ReleaseGovernance)
    def activate(release_id: ReleaseId, request: Request, team: Team) -> dict[str, Any]:
        return service.activate(team, release_id, actor=subject(request))

    @app.post("/api/releases/{release_id}/quarantine", response_model=governance.ReleaseGovernance)
    def quarantine(release_id: ReleaseId, request: Request, team: Team) -> dict[str, Any]:
        return service.quarantine(team, release_id, actor=subject(request))

    @app.post("/api/releases/{release_id}/restore", response_model=governance.ReleaseGovernance)
    def restore(release_id: ReleaseId, request: Request, team: Team) -> dict[str, Any]:
        return service.restore(team, release_id, actor=subject(request))

    @app.get("/api/releases/{release_id}/governance", response_model=governance.ReleaseGovernance)
    def release_governance(release_id: ReleaseId, team: Team) -> dict[str, Any]:
        return governance.state(service, team, release_id)

    @app.get(
        "/api/releases", response_model=list[ReleaseSummary], response_model_exclude_unset=True
    )
    def releases(team: Team) -> list[dict[str, Any]]:
        def summary(r: dict[str, Any]) -> dict[str, Any]:
            item = {k: v for k, v in r.items() if k != "material"}
            try:
                item["status"] = governance.state(service, team, r["id"])["status"]
            except Denied:
                # Listed without a status; every route that runs or changes it still refuses.
                pass
            return item

        with service.lock:
            return [summary(r) for r in service.items("release", team)]

    def read_release_contract(release_id: str, request: Request, team: str) -> ReleaseContract:
        with service.lock:
            actor = sessions.lookup(request.cookies.get("studio_session"))["subject"]
            reviews.authorize(service, team, actor, "read")
            try:
                raw = service.release(team, release_id)
                spec = Workflow.model_validate(raw["material"]["spec"])
                custom_logic.workflow_access(service, team, actor, spec)
                child_calls.verify_releases(service, team, spec, author=actor)
                contract = ReleaseContract.model_validate(
                    {"schema_version": 2 if spec.schema_version == 4 else 1, "release": raw}
                )
                if contract.release.id != release_id:
                    raise ValueError("Release identity mismatch.")
            except (ValueError, TypeError, KeyError, RecursionError):
                raise Denied(
                    "release_integrity", "The published version failed its integrity check.", 409
                ) from None
            governance.require_active(service, team, release_id)
        return contract

    @app.get("/api/releases/{release_id}/contract")
    def release_contract(release_id: str, request: Request, team: Team) -> ReleaseContract:
        return read_release_contract(release_id, request, team)

    @app.get("/api/releases/{release_id}/integration")
    def release_integration(
        release_id: str,
        request: Request,
        team: Team,
        language: Literal["python", "typescript"] = "python",
    ) -> IntegrationProjectResponse:
        contract = read_release_contract(release_id, request, team)
        return IntegrationProjectResponse.model_validate(
            custom_logic.integration_project(contract, language)
        )

    @app.post(
        "/api/runs", status_code=201, response_model=RunView, response_model_exclude_unset=True
    )
    def run(body: RunRequest, request: Request, team: Team) -> dict[str, Any]:
        return service.run(
            team, body.release_id, body.inputs, body.idempotency_key, actor=subject(request)
        )

    @app.post(
        "/api/submissions",
        status_code=202,
        response_model=RunView,
        response_model_exclude_unset=True,
    )
    def submit(body: RunRequest, request: Request, team: Team) -> dict[str, Any]:
        return service.submit(
            team,
            body.release_id,
            body.inputs,
            body.idempotency_key,
            actor=sessions.lookup(request.cookies.get("studio_session"))["subject"],
        )

    @app.post(
        "/api/releases/{release_id}/requests",
        status_code=202,
        response_model=RunView,
        response_model_exclude_unset=True,
    )
    def submit_type_request(
        release_id: ReleaseId, body: TypeRequest, request: Request, team: Team
    ) -> dict[str, Any]:
        actor = subject(request)
        key = body.idempotency_key
        scoped_key = service.request_key(actor, key)

        def conflict() -> Denied:
            return Denied(
                "idempotency_conflict",
                "Use a new request key for a different release or form.",
                409,
            )

        def authorize_admission(pack: type_packs.TypePack) -> None:
            reviews.authorize(service, team, actor, "submit")
            pack.authorize(service, team, actor, "submit")
            governance.require_active(service, team, release_id)

        with service.lock:
            release = service.release(team, release_id)
            kind = service.release_type(release)
            if kind is None:
                raise Denied(
                    "release_unavailable", "This release has no certified request form.", 409
                )
            pack = type_packs.pinned(kind.pin())
            if pack is None:
                raise Denied(
                    "certified_type_unavailable",
                    "This release's certified type is unavailable.",
                    422,
                )
            try:
                form = type_packs.form_values(pack, body.form)
            except ValueError:
                raise Denied("invalid_inputs", "Use values allowed by the request form.") from None
            fingerprint = digest(form)
            prior = service.get("type_request", scoped_key, team, required=False)
            if prior is not None:
                if prior["release_id"] != release_id or prior["form_digest"] != fingerprint:
                    raise conflict()
                inputs = prior["inputs"]
            else:
                authorize_admission(pack)
                try:
                    inputs = pack.build_input(form, service.clock())
                    spec = Workflow.model_validate(release["material"]["spec"])
                    check_payload(spec.inputs, inputs)
                    RunRequest(release_id=release_id, inputs=inputs, idempotency_key=key)
                except (TypeError, ValueError, KeyError):
                    raise Denied(
                        "invalid_inputs", "Use values allowed by the request form."
                    ) from None
            # A key also used through the raw submission API must agree before any writes.
            accepted = service._replay(
                team, release_id, inputs, key, durable=True, actor=actor, parent=None
            )
            if prior is None:
                with service.joined():
                    service._insert(
                        "type_request",
                        scoped_key,
                        team,
                        {"release_id": release_id, "form_digest": fingerprint, "inputs": inputs},
                    )
            elif accepted is None:
                authorize_admission(pack)
            pack.before_submit(service, team, actor, inputs)
            return service.submit(team, release_id, inputs, key, actor=actor)

    @app.get("/api/runs", response_model=list[RunSummary])
    def runs(request: Request, team: Team) -> list[dict[str, Any]]:
        with service.lock:
            actor = subject(request)
            return [
                {
                    k: r[k]
                    for k in ("id", "workflow_name", "version", "status", "created_at", "reason")
                }
                for r in service.items("run", team)
                if may_read_run(team, actor, r)
            ]

    @app.get("/api/runs/{run_id}", response_model=RunView, response_model_exclude_unset=True)
    def view(run_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            authorize_run_read(team, subject(request), service.get("run", run_id, team))
            return service.view(team, run_id)

    @app.get("/api/runs/{run_id}/children", response_model=list[child_calls.ChildRun])
    def run_children(run_id: str, request: Request, team: Team) -> list[dict[str, Any]]:
        with service.lock:
            actor = subject(request)
            reviews.authorize(service, team, actor, "read")
            run = service.get("run", run_id, team)
            authorize_run_read(team, actor, run)
            return child_calls.read_children(service, team, run)

    @app.get("/api/runs/{run_id}/events")
    def run_events(
        run_id: str,
        request: Request,
        team: Team,
        cursor: Annotated[
            str | None,
            Query(
                description="An opaque next_cursor from this run. Omit to start at retained events.",
                json_schema_extra={"pattern": EVENT_CURSOR_PATTERN},
            ),
        ] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
    ) -> EventPage:
        with service.lock:
            actor = sessions.lookup(request.cookies.get("studio_session"))["subject"]
            reviews.authorize(service, team, actor, "read")
            authorize_run_read(team, actor, service.get("run", run_id, team))
            return service.events(team, run_id, cursor, limit)

    @app.get(
        "/api/runs/{run_id}/evidence/{receipt_id}",
        response_model=Evidence,
        response_model_exclude_unset=True,
    )
    def receipt(run_id: str, receipt_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            authorize_run_read(team, subject(request), service.get("run", run_id, team))
            return service.receipt(team, run_id, receipt_id)

    @app.get("/api/finance/cases")
    def finance_cases(request: Request, team: Team) -> CaseList:
        return finance.list_cases(service, team, subject(request))

    @app.get("/api/finance/cases/{acr_id}")
    def finance_case(acr_id: CaseId, request: Request, team: Team) -> CaseSnapshot:
        return finance.read_case(service, team, subject(request), acr_id)

    @app.put("/api/finance/cases/{acr_id}")
    def finance_update(
        acr_id: CaseId, body: CaseUpdate, request: Request, team: Team
    ) -> CaseSnapshot:
        return finance.update_case(service, team, subject(request), acr_id, body)

    @app.post("/api/finance/runs/{run_id}/consume")
    def finance_consume(run_id: RunId, body: RequestIntent, request: Request, team: Team) -> Claim:
        return finance.consume(service, team, subject(request), run_id, body)

    @app.get("/api/finance/policy")
    def finance_policy(request: Request, team: Team) -> PolicyView:
        return finance.policy(service, team, subject(request))

    @app.post("/api/finance/cases/{acr_id}/events")
    def finance_event_append(
        acr_id: CaseId, body: DownstreamAppend, request: Request, team: Team
    ) -> DownstreamSnapshot:
        return finance_events.append(service, team, subject(request), acr_id, body)

    @app.get("/api/finance/cases/{acr_id}/events")
    def finance_event_page(
        acr_id: CaseId,
        request: Request,
        team: Team,
        cursor: Annotated[
            str | None,
            Query(
                max_length=128,
                description="Use a next_cursor issued for this case.",
                json_schema_extra={"pattern": EVENT_CURSOR_PATTERN},
            ),
        ] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 40,
    ) -> DownstreamPage:
        return finance_events.page(service, team, subject(request), acr_id, cursor, limit)

    @app.post("/api/finance/cases/{acr_id}/assignment")
    def finance_assign(
        acr_id: CaseId, body: CaseAssignment, request: Request, team: Team
    ) -> CaseSnapshot:
        return finance.assign(service, team, subject(request), acr_id, body)

    logic_approval_api.register(app, Team, service, subject)
    logic_assistance_api.register(app, Team)
    return app
