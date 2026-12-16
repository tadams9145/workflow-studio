"""FastAPI entry point for the separately packaged synthetic Finance Desk."""

import re
import secrets
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi import Path as PathParameter
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from workflow_studio_sdk import (
    Client,
    DecisionRequest,
    FinanceClient,
    ReleaseContract,
    StudioRequestError,
)
from workflow_studio_sdk.finance_models import (
    CaseAssignment,
    CaseUpdate,
    DownstreamAppend,
    Generation,
    RequestIntent,
)

from .business import BusinessDesk, BusinessStore
from .service import Binder, Desk, require
from .session import COOKIE, SESSION_AGE, Identity, Session, Sessions
from .storage import Store
from .web import DeskBoundary, DeskError, studio_error, unavailable

_KEY = r"^[A-Za-z0-9_-]{8,80}$"
_ASSESSMENT = r"^asm_[a-f0-9]{32}$"
_RUN = r"^run_[a-f0-9]{24}$"
_ACR = r"^ACR-[0-9]{1,24}$"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
type ACR = Annotated[str, Field(pattern=_ACR)]
type CasePath = Annotated[str, PathParameter(pattern=_ACR)]
type Agreement = Annotated[str, Field(pattern=r"^AGR-[0-9]{1,24}$")]
type RequestKey = Annotated[str, Field(pattern=_KEY)]
type WorkspaceMode = Literal["legacy", "business"]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SignIn(Body):
    access_code: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,256}$")]


class Assessment(Body):
    acr_id: ACR
    revision: Annotated[int, Field(ge=1, le=2**31 - 1)]
    agreement_id: Agreement
    request_key: RequestKey
    supersedes: Annotated[str, Field(pattern=_ASSESSMENT)] | None = None


class BusinessAssessment(Body):
    generation: Generation
    dossier: dict[str, Any]
    request_key: RequestKey


class Decision(Body):
    packet_digest: str
    decision: Literal["approve", "reject"]
    reason: str
    request_key: RequestKey

    def to_sdk(self) -> DecisionRequest:
        try:
            return DecisionRequest(
                packet_digest=self.packet_digest,
                decision=self.decision,
                reason=self.reason,
                idempotency_key=self.request_key,
            )
        except ValidationError:
            raise DeskError(
                422, "invalid_request", "Check the packet, decision and reason."
            ) from None


class EventRequest(Body):
    limit: Annotated[int, Field(ge=1, le=100)] = 40


class ACRRecord(Body):
    acr_id: ACR
    revision: Annotated[int, Field(ge=1, le=2**31 - 1)]
    agreement_id: Agreement
    customer: Annotated[str, Field(min_length=1, max_length=120)]
    title: Annotated[str, Field(min_length=1, max_length=120)]
    source_as_of: Annotated[str, Field(min_length=1, max_length=64)]
    scenario: Annotated[str, Field(pattern=r"^(continue|return|stale_source|missing_agreement)$")]


def _token(request: Request) -> str | None:
    value = request.cookies.get(COOKIE, "")
    return value if _TOKEN.fullmatch(value) else None


def _csrf(request: Request, session: Session) -> None:
    token = request.headers.get("x-desk-csrf", "")
    if not _TOKEN.fullmatch(token) or not secrets.compare_digest(token, session.csrf):
        raise DeskError(403, "csrf_denied", "Reload the desk session before submitting a change.")


def _session_response(
    request: Request,
    session: Session,
    principal: Identity | None,
    workspace_mode: WorkspaceMode,
) -> JSONResponse:
    response = JSONResponse(
        {
            "authenticated": principal is not None,
            "subject": principal.subject if principal else None,
            "team": principal.team if principal else None,
            "permissions": list(principal.permissions) if principal else [],
            "csrf": session.csrf,
            "synthetic": True,
            "workspace_mode": workspace_mode,
        }
    )
    response.set_cookie(
        COOKIE,
        session.token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        max_age=SESSION_AGE,
        path="/desk",
    )
    return response


def create_app(
    *,
    client_factory: Callable[[], Client],
    bind_workflow: Binder,
    release_contract: ReleaseContract,
    db_path: str | Path,
    queue_records: Iterable[Mapping[str, object]] = (),
    origin: str | None = None,
    adopt_release: bool = False,
    acknowledge_behavior_change: bool = False,
    workspace_mode: WorkspaceMode = "legacy",
) -> FastAPI:
    """Create a same-origin desk with a trusted generated binder for the supplied contract."""
    contract = ReleaseContract.load(release_contract.dumps())
    release = contract.release
    workflows = {"legacy": "finance-acr-review", "business": "finance-acr-business-v1"}
    if release.workflow_id != workflows.get(workspace_mode):
        raise ValueError("Bind the Finance Desk to the published workflow for its workspace mode.")
    queue = tuple(ACRRecord.model_validate(dict(record)).model_dump() for record in queue_records)
    if workspace_mode == "business" and queue:
        raise ValueError("Register business cases through the Studio business source API.")
    if len(queue) > 200 or len({(r["acr_id"], r["revision"]) for r in queue}) != len(queue):
        raise ValueError("Use a bounded queue with unique ACR revisions.")
    store = (BusinessStore if workspace_mode == "business" else Store)(
        db_path,
        contract,
        adopt_release=adopt_release,
        acknowledge_behavior_change=acknowledge_behavior_change,
    )
    desk: Desk = (
        BusinessDesk(store, bind_workflow, release.workflow_id)
        if isinstance(store, BusinessStore)
        else Desk(store, bind_workflow, release.workflow_id)
    )
    sessions = Sessions(client_factory)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            sessions.close()

    app = FastAPI(
        title="Synthetic ACR Finance Review Desk",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.add_middleware(DeskBoundary, origin=origin)

    @app.exception_handler(DeskError)
    async def desk_error(_request: Request, error: DeskError) -> JSONResponse:
        return error.response()

    @app.exception_handler(StudioRequestError)
    async def sdk_error(_request: Request, error: StudioRequestError) -> JSONResponse:
        return studio_error(error).response()

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _error: RequestValidationError) -> JSONResponse:
        return DeskError(
            422, "invalid_request", "Check field names, types and required fields."
        ).response()

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, error: HTTPException) -> JSONResponse:
        return DeskError(
            error.status_code, "unavailable", "This desk endpoint is unavailable."
        ).response()

    @app.exception_handler(Exception)
    async def unknown_error(_request: Request, _error: Exception) -> JSONResponse:
        response = DeskError(
            500, "service_unavailable", "The local desk could not complete this request."
        ).response()
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/desk/session")
    def session(request: Request) -> JSONResponse:
        with sessions.access(_token(request), create=True) as record:
            principal = None
            if record.client is not None:
                try:
                    _, principal = sessions.current(record)
                except DeskError as error:
                    if error.status not in (401, 403):
                        raise
            return _session_response(request, record, principal, workspace_mode)

    @app.post("/desk/session/identity")
    def sign_in(request: Request, body: SignIn) -> JSONResponse:
        with sessions.access(_token(request)) as record:
            _csrf(request, record)
            principal = sessions.sign_in(record, body.access_code)
            return _session_response(request, record, principal, workspace_mode)

    def current(
        request: Request,
        record: Session,
        permission: str = "read",
        *,
        studio_finance_read: bool = False,
    ) -> tuple[Client, Identity]:
        if request.method != "GET":
            _csrf(request, record)
        client, principal = sessions.current(record)
        require(principal, permission)
        if workspace_mode == "business":
            if principal.team != store.team:
                raise unavailable()
            if not studio_finance_read:
                # The trusted policy read checks the current single-division Finance grant.
                FinanceClient(client).policy()
        return client, principal

    def assessment_id(value: str) -> str:
        if not re.fullmatch(_ASSESSMENT, value):
            raise unavailable()
        return value

    assessment_path = "/desk/assessments"
    if isinstance(desk, BusinessDesk):
        business = desk
        assessment_path = "/desk/business/assessments"

        @app.get("/desk/business/policy")
        def business_policy(request: Request) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, _ = current(request, record, studio_finance_read=True)
                return FinanceClient(client).policy()

        @app.get("/desk/business/cases")
        def business_cases(request: Request) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, _ = current(request, record, studio_finance_read=True)
                return FinanceClient(client).cases()

        @app.get("/desk/business/cases/{acr_id}")
        def business_case(request: Request, acr_id: CasePath) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, _ = current(request, record, studio_finance_read=True)
                return FinanceClient(client).case(acr_id)

        @app.put("/desk/business/cases/{acr_id}")
        def update_case(request: Request, acr_id: CasePath, body: CaseUpdate) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record)
                return business.mutate(
                    client,
                    principal,
                    body.request_key,
                    "source_update",
                    acr_id,
                    body.model_dump(exclude={"request_key"}, exclude_none=True),
                )

        @app.post("/desk/business/cases/{acr_id}/assignment")
        def assign_case(request: Request, acr_id: CasePath, body: CaseAssignment) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record)
                return business.mutate(
                    client,
                    principal,
                    body.request_key,
                    "assignment",
                    acr_id,
                    body.model_dump(exclude={"request_key"}),
                )

        @app.get("/desk/business/cases/{acr_id}/events")
        def case_events(
            request: Request,
            acr_id: CasePath,
            cursor: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
            limit: Annotated[int, Query(ge=1, le=100)] = 40,
        ) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, _ = current(request, record, studio_finance_read=True)
                try:
                    return FinanceClient(client).events(acr_id, cursor=cursor, limit=limit)
                except ValueError:
                    raise DeskError(
                        422, "invalid_cursor", "Use a cursor issued for this case."
                    ) from None

        @app.post("/desk/business/cases/{acr_id}/events")
        def append_event(
            request: Request, acr_id: CasePath, body: DownstreamAppend
        ) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record)
                return business.mutate(
                    client,
                    principal,
                    body.request_key,
                    "event",
                    acr_id,
                    body.model_dump(exclude={"request_key"}),
                )

        @app.get("/desk/business/intents")
        def business_intents(request: Request) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                _, principal = current(request, record)
                return {"intents": business.business_store.business_intents(principal)}

        @app.post("/desk/business/intents/{request_key}/replay")
        def replay_business_intent(
            request: Request, request_key: Annotated[str, PathParameter(pattern=_KEY)]
        ) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record)
                return business.replay_business(client, principal, request_key)

        @app.post(assessment_path)
        def submit_business(request: Request, body: BusinessAssessment) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record, "submit")
                return desk.prepare(
                    client,
                    principal,
                    body.request_key,
                    body.model_dump(exclude={"request_key"}),
                    None,
                )

        @app.post("/desk/business/runs/{run_id}/consume")
        def consume_run(
            request: Request,
            run_id: Annotated[str, PathParameter(pattern=_RUN)],
            body: RequestIntent,
        ) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record)
                return business.mutate(client, principal, body.request_key, "consume", run_id, {})

        @app.post(assessment_path + "/{id}/consume")
        def consume_business(request: Request, id: str, body: RequestIntent) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record, "submit")
                row = desk.get(principal, assessment_id(id))
                run_id = row["run_id"]
                if run_id is None:
                    raise DeskError(
                        409, "run_unavailable", "This assessment has no acknowledged run."
                    )
                result = desk.view(client, principal, row)
                result["handoff"] = business.mutate(
                    client, principal, body.request_key, "consume", run_id, {}
                )
                return result
    else:

        @app.get("/desk/acrs")
        def acrs(request: Request) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                current(request, record)
                return {"acrs": queue}

        @app.post(assessment_path)
        def submit(request: Request, body: Assessment) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record, "submit")
                inputs = body.model_dump(include={"acr_id", "revision", "agreement_id"})
                return desk.prepare(client, principal, body.request_key, inputs, body.supersedes)

        @app.post(assessment_path + "/{id}/consume")
        def consume(request: Request, id: str) -> dict[str, Any]:
            with sessions.access(_token(request)) as record:
                client, principal = current(request, record)

                def check_authority() -> None:
                    current(request, record)

                return desk.consume(
                    client, principal, desk.get(principal, assessment_id(id)), check_authority
                )

    @app.get("/desk/releases")
    def releases(request: Request) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            _, principal = current(request, record)
            return store.releases(principal.team)

    @app.get(assessment_path)
    def assessments(request: Request) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            client, principal = current(request, record)
            return {"assessments": desk.summaries(client, principal)}

    @app.get(assessment_path + "/{id}")
    def assessment(request: Request, id: str) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            client, principal = current(request, record)
            return desk.view(client, principal, desk.get(principal, assessment_id(id)))

    @app.post(assessment_path + "/{id}/replay")
    def replay(request: Request, id: str) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            client, principal = current(request, record, "submit")
            return desk.replay(client, principal, desk.get(principal, assessment_id(id)))

    @app.get(assessment_path + "/{id}/evidence")
    def evidence(request: Request, id: str) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            client, principal = current(request, record)
            row = desk.readable(principal, desk.get(principal, assessment_id(id)))
            return desk.evidence(client, row)

    @app.post(assessment_path + "/{id}/decisions")
    def decide(request: Request, id: str, body: Decision) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            client, principal = current(request, record, "review")
            return desk.decide(
                client, principal, desk.get(principal, assessment_id(id)), body.to_sdk()
            )

    @app.post(assessment_path + "/{id}/events")
    def events(request: Request, id: str, body: EventRequest | None = None) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            client, principal = current(request, record)
            return desk.events(
                client,
                principal,
                desk.get(principal, assessment_id(id)),
                limit=body.limit if body else 40,
                reconcile=False,
            )

    @app.post(assessment_path + "/{id}/reconcile-events")
    def reconcile(request: Request, id: str, body: EventRequest | None = None) -> dict[str, Any]:
        with sessions.access(_token(request)) as record:
            client, principal = current(request, record)
            return desk.events(
                client,
                principal,
                desk.get(principal, assessment_id(id)),
                limit=body.limit if body else 40,
                reconcile=True,
            )

    return app
