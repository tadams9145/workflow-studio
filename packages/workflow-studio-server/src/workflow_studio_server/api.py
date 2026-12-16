"""Synthetic same-origin API.

Locally, sessions are demo credentials, not enterprise identity. In hosted `entra` mode the
platform's sign-in supplies the person and `entra` derives their rights on every request.
"""

import asyncio
import os
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import Field, RootModel
from starlette.concurrency import run_in_threadpool
from starlette.routing import BaseRoute, Match
from workflow_studio_sdk.bundles import ConnectorPack, WorkflowBundle
from workflow_studio_sdk.capabilities import for_release
from workflow_studio_sdk.contracts import RequestKey
from workflow_studio_sdk.event_models import EVENT_CURSOR_PATTERN, EventPage
from workflow_studio_sdk.logic_contract import FrozenLogic
from workflow_studio_sdk.models import Evidence, GiveUpRequest, RequestStatus, RunId, RunView
from workflow_studio_sdk.release_contract import ReleaseContract, ReleaseId, ReleaseRecord
from workflow_studio_sdk.reviews import DecisionRequest, ReviewRecord

from . import (
    __version__,
    application_releases,
    attachment_reviews,
    audit_routes,
    authoring_surface,
    callers,
    case_comparison_api,
    content_access,
    custom_logic,
    entra,
    entra_token,
    finance,
    finance_events,
    governance,
    guidelines,
    list_pages,
    logic_approval_api,
    logic_assistance_api,
    logic_engine,
    pricing_cases,
    pricing_demo,
    review_deadlines,
    reviews,
    route_rights,
    scope_grants,
    type_cases,
    type_packs,
    type_summary,
    versions,
    versions_api,
)
from .api_audit import AuditedAPI
from .api_limits import ApiLimits, request_budget
from .api_models import (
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
    ReviewList,
    ReviewStatus,
    ReviewStatusList,
    RunList,
    SessionResponse,
    TypeRequest,
    ValidationRecord,
    WorkflowType,
    runtime_capabilities,
)
from .broker.attachments import AttachmentBroker
from .broker.pricing_source import AttachmentInfo, Identifier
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
from .health import Detail, Health
from .interfaces import access
from .interfaces.access import Caller
from .paging import PageCursor, PageLimit
from .profiles import Profile
from .route_rights import declare
from .runtime import WorkflowRuntime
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

    def __init__(self, idle: int | None = None, *, secure: bool = False) -> None:
        self.lock = threading.RLock()
        self.records: dict[str, dict[str, Any]] = {}
        self._rotated_pages: dict[str, float] = {}
        self._canvas_starts: dict[str, float] = {}
        self.idle = idle
        self.secure = secure
        self.clock: Callable[[], float] = time.monotonic

    def mint(
        self,
        team: str = "lab",
        subject: str = "anonymous",
        *,
        surface: authoring_surface.Surface = "python",
    ) -> tuple[str, dict[str, Any]]:
        token = secrets.token_urlsafe(32)
        issued = self.clock()
        record = {
            "team": team,
            "subject": subject,
            "csrf": secrets.token_urlsafe(32),
            "authoring_surface": surface,
            "expires": issued + (self.idle or 3600),
        }
        with self.lock:
            self.records = {k: v for k, v in self.records.items() if v["expires"] > issued}
            self._rotated_pages = {
                k: expiry for k, expiry in self._rotated_pages.items() if expiry > issued
            }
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

    def page_rotation_pending(self, token: str | None) -> bool:
        with self.lock:
            return bool(token and self._rotated_pages.get(digest(token), 0) > self.clock())

    def set_cookie(self, response: Response, token: str) -> None:
        response.set_cookie(
            "studio_session",
            token,
            httponly=True,
            samesite="strict",
            secure=self.secure,
            # Hosted sessions end on the server's idle timeout.
            max_age=None if self.idle is not None else 3600,
        )

    def _mark_canvas_start(self, response: Response, token: str | None) -> None:
        """A local document can mark the editor, but must not overwrite a sibling's sign-in."""
        marker = secrets.token_urlsafe(32)
        now = self.clock()
        self._canvas_starts = {
            k: expiry for k, expiry in self._canvas_starts.items() if expiry > now
        }
        self._canvas_starts[digest([marker, token])] = now + 300
        response.set_cookie(
            "studio_canvas_start",
            marker,
            path="/api/session",
            max_age=300,
            httponly=True,
            samesite="strict",
            secure=self.secure,
        )

    def consume_canvas_start(self, marker: str | None, token: str | None) -> bool:
        with self.lock:
            return bool(
                marker and self._canvas_starts.pop(digest([marker, token]), 0) > self.clock()
            )

    def open_canvas(
        self, response: Response, token: str | None, *, person: entra.Principal | None = None
    ) -> None:
        """Bind a live identity to Builder or defer anonymous startup to the browser."""
        with self.lock:
            record = self.find(token)
            if record is not None and record["authoring_surface"] == "canvas":
                return
            # Only the first page arriving with a live API cookie can rotate it.
            if record is None and self.page_rotation_pending(token):
                return
            if token and record is not None:
                self._rotated_pages[digest(token)] = min(record["expires"], self.clock() + 60)
            self.revoke(token)
            if person is not None:
                # The hosted gate has checked the platform principal and refreshed roles.
                new_token, _ = self.mint(entra.TEAM, person.subject, surface="canvas")
            elif record is None:
                self._mark_canvas_start(response, token)
                return
            else:
                new_token, new_record = self.mint(
                    record["team"], record["subject"], surface="canvas"
                )
                # Opening the page cannot extend a local sign-in beyond its original lifetime.
                new_record["expires"] = record["expires"]
            self.set_cookie(response, new_token)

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


# What a registered calling application may do (06-SPECS 3.3): submit to its workflows and
# read the requests it submitted. Lane 6E's status by request key joins this list.
APPLICATION_ROUTES = frozenset(
    {
        ("POST", "/api/submissions"),
        ("POST", "/api/releases/{release_id}/requests"),
        ("GET", "/api/runs/{run_id}"),
        ("GET", "/api/runs/{run_id}/events"),
        ("GET", "/api/releases/{release_id}/eligibility"),
        # The status and recovery of a key the application itself sent. Neither route reads
        # anything else: the runtime hashes the key with the caller, and answers only for
        # a run that caller submitted (`WorkflowRuntime.request_status`).
        ("GET", "/api/submissions/by-key/{key}"),
        ("POST", "/api/submissions/by-key/give-up"),
        # Pricing types 2 and 3 share a source-ID endpoint. Only caller-owned references
        # and request keys are readable here. Run, packet and decision routes stay separate.
        ("POST", "/api/pricing-review/v2/requests"),
        ("GET", "/api/pricing-review/v2/requests/{reference}"),
        ("GET", "/api/pricing-review/v2/requests/{reference}/status"),
        ("GET", "/api/pricing-review/v2/requests/{reference}/result"),
        ("GET", "/api/pricing-review/v2/requests/by-key/{key}"),
        ("POST", "/api/pricing-review/v2/requests/by-key/{key}/give-up"),
    }
)


def _refusal(request: Request, error: Denied) -> JSONResponse:
    request.state.telemetry_refusal = error.code
    response = JSONResponse({"code": error.code, "message": error.message}, error.status)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def create_app(
    service: WorkflowRuntime,
    *,
    fixture_access: dict[str, tuple[str, str]] | None = None,
    boundary: entra.Boundary | None = None,
    attachment_broker: AttachmentBroker | None = None,
    limits: ApiLimits | None = None,
    health: Health | None = None,
    profile: Profile = "development",
    pricing_service: Any = None,
) -> FastAPI:
    """``pricing_service`` is the broker service (``broker.remote.RemoteBroker``) that pricing
    review version 2 runs through with token sign-in: every read, model call and file goes
    through it, checked under ``profile``, and studio holds no pricing source."""
    hosted_entra = boundary is not None and boundary.sign_in_mode == "entra"
    token_mode = boundary is not None and boundary.sign_in_mode == "entra-token"
    if pricing_service is not None and (attachment_broker is not None or not token_mode):
        raise ValueError("Pricing runs through the broker service only with token sign-in, alone.")
    if profile == "production" and (fixture_access or (boundary is not None and not token_mode)):
        raise ValueError("STUDIO_PROFILE=production refuses the fixture and legacy sign-in modes.")
    if (hosted_entra or token_mode) and fixture_access:
        raise ValueError("Entra sign-in never accepts fixture access codes.")
    if token_mode and (boundary is None or boundary.validator is None):
        raise ValueError("Token sign-in needs a token validator.")
    app = AuditedAPI(
        title="Workflow Studio · synthetic API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.router.route_class = StrictJSONRoute
    sessions = (
        Sessions(boundary.idle_seconds, secure=boundary.secure_cookies) if boundary else Sessions()
    )
    app.state.sessions = sessions
    limits = limits or ApiLimits(os.environ)
    service.queue_capacity = limits.values["queued_runs"]
    app.add_middleware(BoundedBody, limit=limits.values["request_body_bytes"])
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
            request.state.telemetry_refusal = "origin_denied"
            response: Response = JSONResponse(
                {"code": "origin_denied", "message": f"Use this studio from {where}."},
                status_code=403,
            )
            if boundary is not None and boundary.content_security_policy:
                response.headers["Content-Security-Policy"] = boundary.content_security_policy
            return response
        try:
            if request.url.path.startswith("/api/"):
                caller = getattr(request.state, "caller", None)
                if caller is None:
                    person = getattr(request.state, "principal", None)
                    session = sessions.find(request.cookies.get("studio_session"))
                    if person is not None:
                        caller = Caller(person.subject, "person", frozenset())
                    elif session is not None and session["subject"] != "anonymous":
                        caller = Caller(
                            f"{session['team']}/{session['subject']}", "person", frozenset()
                        )
                with request_budget(limits, caller):
                    response = await call_next(request)
            else:
                response = await call_next(request)
        except Denied as error:
            response = _refusal(request, error)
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
        if boundary is not None and boundary.content_security_policy:
            response.headers["Content-Security-Policy"] = boundary.content_security_policy
        return response

    # One request at a time per person, so a request's role sync and its handler never
    # interleave with another request carrying a different role set for the same subject.
    person_locks: dict[str, asyncio.Lock] = {}

    if boundary is None:
        # Locally, a route the framework adds (the API reference) has no dependency of ours,
        # so its declared right is checked here, as every other route checks its own: a
        # session whose person holds the right. Hosted gates already require a role for it.
        @app.middleware("http")
        async def framework_rights(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            declared = route_rights.FRAMEWORK_ROUTES.get(request.url.path)
            if declared is None or request.method not in ("GET", "HEAD"):
                return await call_next(request)
            try:
                record = sessions.lookup(request.cookies.get("studio_session"))
                if callers.is_blocked(service, record["team"], record["subject"]):
                    raise callers.blocked()
                with service.lock:
                    reviews.authorize(service, record["team"], record["subject"], "read")
                    if declared != "read":
                        reviews.authorize(service, record["team"], record["subject"], declared)
            except Denied as error:
                return _refusal(request, error)
            return await call_next(request)

    if boundary is not None:
        # Registered last, so it runs first: before body limits, routing and handlers.
        @app.middleware("http")
        async def hosted_gate(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            path = request.url.path
            if access.admits_without_sign_in(access.PUBLIC, request.method, path):
                return await call_next(request)
            if (request.url.hostname or "").lower() not in boundary.allowed_hosts:
                return _refusal(
                    request, Denied("host_denied", f"Use this studio from {where}.", 403)
                )
            if token_mode:
                return await call_next(request)
            token = request.cookies.get("studio_session")

            async def serve(person: entra.Principal | None = None) -> Response:
                page = await call_next(request)
                if (
                    request.method == "GET"
                    and not path.startswith("/api/")
                    and page.status_code == 200
                    and page.headers.get("content-type", "").partition(";")[0] == "text/html"
                    and "set-cookie" not in page.headers
                ):
                    sessions.open_canvas(page, token, person=person)
                return page

            if not hosted_entra:
                return await serve()
            try:
                person = entra.read_principal(request.headers)
            except Denied as error:
                # A session is never used without the principal that opened it.
                sessions.revoke(token)
                return _refusal(request, error)
            request.state.telemetry_roles = person.roles
            async with person_locks.setdefault(person.subject, asyncio.Lock()):
                record = sessions.find(token)
                if record is not None and record["subject"] != person.subject:
                    sessions.revoke(token)
                    response = _refusal(
                        request,
                        Denied(
                            "session_principal_changed",
                            "The signed-in person changed. Reload the studio.",
                            401,
                        ),
                    )
                    response.delete_cookie("studio_session", secure=True, httponly=True)
                    return response
                api = path.startswith("/api/")
                opening = path == "/api/session" and request.method == "GET"
                if record is None and api and not opening:
                    return _refusal(
                        request,
                        Denied(
                            "session_expired",
                            "The studio session expired. Reload to start a new session.",
                            401,
                        ),
                    )
                # Roles are re-read from the platform principal on every request.
                try:
                    rights = await run_in_threadpool(entra.sync, service, person)
                except Denied as error:
                    return _refusal(request, error)
                if api and not rights and not opening:
                    return _refusal(
                        request,
                        Denied("role_required", "Ask for a Studio role to use this studio.", 403),
                    )
                request.state.principal = person
                request.state.rights = frozenset(rights)
                return await serve(person)

    if token_mode:
        assert boundary is not None and boundary.validator is not None
        validator = boundary.validator

        def refuse(request: Request, error: Denied) -> Response:
            response = _refusal(request, error)
            if boundary.content_security_policy:
                response.headers["Content-Security-Policy"] = boundary.content_security_policy
            if error.status == 401:
                response.headers["WWW-Authenticate"] = "Bearer"
            return response

        # Registered last, so it runs first. No cookie and no session: every API request
        # carries its own token, and its rights are worked out from that token alone.
        @app.middleware("http")
        async def token_gate(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            path, method = request.url.path, request.method
            # The matched route's own declaration decides; nothing is skipped by its path. A
            # request no route matches is refused like any other without a token.
            route = matched_route(request.scope)
            declaration = route_rights.required(route) if route is not None else None
            open_route = declaration is not None and route_rights.admits_without_sign_in(
                declaration, method, path
            )
            if open_route and declaration == route_rights.PUBLIC:
                return await call_next(request)
            if (request.url.hostname or "").lower() not in boundary.allowed_hosts:
                return refuse(request, Denied("host_denied", f"Use this studio from {where}.", 403))
            if open_route:
                # The interface's shell and static files: they hold no data, and a page
                # carries no token.
                return await call_next(request)
            values = request.headers.getlist("authorization")
            scheme, _, presented = (values[0] if len(values) == 1 else "").partition(" ")
            try:
                if scheme.lower() != "bearer" or not presented:
                    raise entra_token.TokenRefused()
                token = await run_in_threadpool(validator.validate, presented.strip())
            except entra_token.TokenRefused:
                return refuse(
                    request, Denied(access.TOKEN_INVALID, "Sign in again to use this studio.", 401)
                )
            # A block is checked straight after the token, on every request (ID-15).
            if await run_in_threadpool(callers.is_blocked, service, entra.TEAM, token.object_id):
                return refuse(request, callers.blocked())
            person, rights, kind = entra.token_rights(
                token, allow_role_applications=boundary.allow_role_applications
            )
            request.state.telemetry_roles = person.roles
            caller = access.Caller(
                person.subject,
                "rehearsal_application" if kind == "rehearsal" else kind,  # type: ignore[arg-type]
                frozenset(rights),
            )
            if kind == "application":
                if callers.registration(service, entra.TEAM, token.object_id) is None:
                    return refuse(request, callers.unregistered())
                path_template = getattr(route, "path", None)
                if route is None or (method, path_template) not in APPLICATION_ROUTES:
                    return refuse(
                        request,
                        Denied("permission_denied", "Applications may only submit and read.", 403),
                    )
            # A signed-in route admits a person with no role; every other route needs a right.
            if not rights and not (
                declaration == route_rights.SIGNED_IN and route_rights.allows(declaration, caller)
            ):
                return refuse(
                    request,
                    Denied("role_required", "Ask for a Studio role to use this studio.", 403),
                )
            async with person_locks.setdefault(person.subject, asyncio.Lock()):
                grant = await run_in_threadpool(
                    scope_grants.values_for, service, entra.TEAM, person.subject, "pricing-review"
                )
                await run_in_threadpool(
                    entra.store_rights,
                    service,
                    person.subject,
                    rights,
                    scope_grants.divisions(grant),
                    scoped=grant is not None,
                )
                request.state.principal = person
                request.state.rights = frozenset(rights)
                request.state.caller_kind = kind
                # The shared contract's view of who is calling, for limits and later lanes.
                request.state.caller = caller
                request.state.authoring_surface = (
                    "canvas"
                    if token.kind == "person"
                    and boundary.spa_client_id
                    and token.authorized_party == boundary.spa_client_id.lower()
                    else "python"
                )
                request.state.token_valid_until = token.valid_until
                return await call_next(request)

    @app.exception_handler(Denied)
    async def denied(request: Request, error: Denied) -> JSONResponse:
        request.state.telemetry_refusal = error.code
        message = (
            entra.HOSTED_MESSAGES.get(error.code, error.message) if boundary else error.message
        )
        body: dict[str, Any] = {"code": error.code, "message": message}
        if isinstance(error, custom_logic.ValidationDenied):
            body.update(error.identifiers)
        if isinstance(error, versions.ReleaseRefusal):
            body.update(
                replacement_id=error.replacement_id,
                replacement_version=error.replacement_version,
            )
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
        if token_mode:
            permission = route_rights.required(request.scope["route"])
            caller: access.Caller = request.state.caller
            # A right also needs read, as every role carries it; the contract decides the rest.
            if not route_rights.allows(permission, caller) or (
                permission in access.RIGHTS and "read" not in caller.rights
            ):
                raise Denied("permission_denied", "Your current role does not permit this.", 403)
            return entra.TEAM
        record = sessions.lookup(request.cookies.get("studio_session"))
        if callers.is_blocked(service, record["team"], record["subject"]):
            raise callers.blocked()
        request.state.authoring_surface = record["authoring_surface"]
        token = request.headers.get("x-studio-csrf", "")
        if request.method != "GET" and (
            not token.isascii() or not secrets.compare_digest(token, record["csrf"])
        ):
            raise Denied("csrf_denied", "Reload the studio before submitting this change.", 403)
        # The route's own declaration names the right; nothing is inferred from the path.
        permission = route_rights.required(request.scope["route"])
        if permission == route_rights.SIGNED_IN:
            return str(record["team"])
        with service.lock:
            reviews.authorize(service, record["team"], record["subject"], "read")
            if permission != "read":
                reviews.authorize(service, record["team"], record["subject"], permission)
        if hosted_entra and not {"read", permission} <= request.state.rights:
            # Persisted rights never lend this request more than its own roles carry.
            raise Denied("permission_denied", "Your current role does not permit this.", 403)
        return str(record["team"])

    Team = Annotated[str, Depends(principal)]

    if health is not None:
        # Any detail beyond "up" needs a signed-in person with a role (06-SPECS 6).
        @app.get("/api/health", include_in_schema=False, openapi_extra=declare("read"))
        def health_detail(_team: Team) -> Detail:
            return health.details()

    def subject(request: Request) -> str:
        if token_mode:
            return str(request.state.principal.subject)
        return str(sessions.lookup(request.cookies.get("studio_session"))["subject"])

    def attachment_reader_current(request: Request, team: str, actor: str) -> None:
        if token_mode:
            # The signature and claims were verified at entry. Recheck their lifetime
            # locally so a download never needs a second identity-provider lookup.
            deadline = request.state.token_valid_until
            if deadline is None or validator.now() >= deadline:
                raise Denied(access.TOKEN_INVALID, "Sign in again to use this studio.", 401)
        if principal(request) != team or subject(request) != actor:
            raise Denied("session_expired", "Sign in again to use this studio.", 401)

    def is_application(request: Request) -> bool:
        return token_mode and request.state.caller_kind == "application"

    def application_workflow(request: Request, team: str, release_id: str) -> None:
        """A calling application submits only to the workflows it is registered for."""
        if is_application(request):
            with service.lock:
                workflow_id = service.release(team, release_id)["workflow_id"]
                callers.require_workflow(service, team, subject(request), workflow_id)

    def application_run(request: Request, run: dict[str, Any]) -> None:
        """A calling application reads only the requests it submitted."""
        if is_application(request) and run.get("_submitter") != subject(request):
            raise Denied("unavailable", "This item is not available in your workspace.", 404)

    def reader(request: Request, team: str) -> content_access.Caller:
        """Who is reading, with the rights this request carries (lane 9H on lane 7C)."""
        if token_mode:
            caller: content_access.Caller = request.state.caller
            return caller
        rights = request.state.rights if hosted_entra else None
        return content_access.caller_for(service, team, subject(request), rights)

    def packet_entitled(caller: content_access.Caller, packet: dict[str, Any]) -> bool:
        return content_access.may_read_content(caller, packet["submitter"])

    def authorize_run_read(
        team: str, actor: str, run: dict[str, Any], *, finance_only: bool = False
    ) -> None:
        if run.get("_finance"):
            finance.authorize(service, team, actor, "read", finance.bound(run)["division"])
        elif not finance_only:
            service.type_read_check(
                team, actor, service.release(team, run["release_id"]), run_id=run["id"]
            )

    def may_read_run(team: str, actor: str, run: dict[str, Any]) -> bool:
        try:
            authorize_run_read(team, actor, run)
        except Denied as error:
            if run.get("_finance") and error.status != 403:
                raise
            return False
        return True

    @app.get("/api/session", response_model=SessionResponse, openapi_extra=declare("signed_in"))
    def session(request: Request) -> JSONResponse:
        if token_mode:
            # No session exists in token mode: this only reports who the token names.
            named: entra.Principal = request.state.principal
            rights = sorted(request.state.rights)
            return JSONResponse(
                {
                    "team": entra.TEAM,
                    "name": "Synthetic workspace",
                    "csrf": "",
                    "mode": "offline",
                    "sign_in_mode": "entra-token",
                    "subject": named.subject,
                    "permissions": rights,
                    "roles": entra.labels(named.roles) if rights else [],
                    "fixture_sign_in": False,
                }
            )
        token = request.cookies.get("studio_session")
        record = sessions.find(token)
        person: entra.Principal | None = getattr(request.state, "principal", None)
        if profile == "production" and person is None:
            raise entra.sign_in_required()
        if record is None:
            # The first browser read consumes its document marker once. A sibling
            # that already has an identity above always keeps it. A stale read
            # without a fresh marker must never overwrite that identity.
            marker = request.cookies.get("studio_canvas_start")
            if not hosted_entra and sessions.consume_canvas_start(marker, token):
                token, record = sessions.mint(surface="canvas")
            elif sessions.page_rotation_pending(token) or (
                (token or marker) and request.headers.get("x-studio-authoring-surface") == "canvas"
            ):
                raise Denied(
                    "session_expired",
                    "Studio could not finish opening. Reload the page to start a new session.",
                    401,
                )
            elif hosted_entra and person:
                token, record = sessions.mint(entra.TEAM, person.subject)
            else:
                token, record = sessions.mint()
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
        if (
            token != request.cookies.get("studio_session")
            or request.headers.get("x-studio-authoring-surface") != "canvas"
        ):
            sessions.set_cookie(response, token)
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
            token, record = sessions.mint(*match, surface=request.state.authoring_surface)
            response = JSONResponse(
                {"team": record["team"], "subject": record["subject"], "csrf": record["csrf"]}
            )
            sessions.set_cookie(response, token)
            return response

    if not hosted_entra and not token_mode and profile == "development":
        # Outside local mode rights come only from the platform or the token; no such route.
        app.post(
            "/api/session/identity",
            response_model=IdentityResponse,
            openapi_extra=declare("signed_in"),
        )(fixture_sign_in)

    @app.get("/api/capabilities", openapi_extra=declare("read"))
    def capabilities(team: Team) -> Capabilities:
        return runtime_capabilities()

    def authorize_review_read(team: str, actor: str, packet: dict[str, Any]) -> None:
        if finance.protected_id(packet["workflow_id"]):
            authorize_run_read(
                team, actor, service.get("run", packet["run_id"], team), finance_only=True
            )
        else:
            service.type_read_check(
                team, actor, service.release(team, packet["release_id"]), run_id=packet["run_id"]
            )

    def readable(team: str, caller: Caller, review_id: str) -> dict[str, Any] | None:
        try:
            review = reviews.record(service, team, review_id)
            authorize_review_read(team, caller.object_id, review["packet"])
            if packet_entitled(caller, review["packet"]):
                return review
        except (Denied, KeyError, TypeError, ValueError, AttributeError):
            # Unverifiable reviews must not hide other reviews; never shown to someone who
            # may not be entitled to them.
            return None
        return None

    def readable_review(team: str, actor: str, review_id: str) -> dict[str, Any]:
        reviews.authorize(service, team, actor, "read")
        review = reviews.record(service, team, review_id)
        authorize_review_read(team, actor, review["packet"])
        return review

    @app.get(
        "/api/reviews",
        response_model=ReviewList,
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def review_inbox(
        request: Request,
        team: Team,
        status: str | None = None,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
        needs_attention: bool = False,
    ) -> Any:
        with service.lock:
            caller = reader(request, team)
            shown = list_pages.review_list(
                service, team, caller, readable, status, limit, cursor, workflow_id, needs_attention
            )
            items = shown["items"] if isinstance(shown, dict) else shown
            for review in items:
                packet = review["packet"]
                content_access.require_content(
                    service,
                    team,
                    caller,
                    packet["run_id"],
                    packet["submitter"],
                    ["packet"],
                )
            return shown

    @app.get(
        "/api/reviews/{review_id}",
        response_model=ReviewRecord,
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def review_packet(review_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            caller = reader(request, team)
            review = readable_review(team, caller.object_id, review_id)
            packet = review["packet"]
            content_access.require_content(
                service,
                team,
                caller,
                packet["run_id"],
                packet["submitter"],
                ["packet"],
            )
            return review

    @app.get(
        "/api/reviews/{review_id}/attachments",
        response_model=list[AttachmentInfo],
        openapi_extra=declare("read"),
    )
    def review_attachments(
        review_id: Identifier, request: Request, team: Team
    ) -> list[AttachmentInfo]:
        if attachment_broker is None:
            return []
        with service.lock:
            try:
                binding = attachment_reviews.entitled(
                    service,
                    team,
                    subject(request),
                    review_id,
                    current_rights=getattr(request.state, "rights", None),
                )
            except Denied as error:
                if error.code == "attachment_not_available":
                    return []
                raise
            return list(binding.files)

    @app.get(
        "/api/reviews/{review_id}/attachments/{attachment_id}",
        response_class=Response,
        openapi_extra=declare("read"),
        responses={
            200: {
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"},
                    }
                }
            }
        },
    )
    def review_attachment(
        review_id: Identifier,
        attachment_id: Identifier,
        request: Request,
        team: Team,
    ) -> Response:
        if attachment_broker is None:
            raise Denied("attachment_not_available", "The attachment is not available.", 404)
        actor = subject(request)
        file = attachment_reviews.download(
            service,
            team,
            actor,
            review_id,
            attachment_id,
            attachment_broker,
            current_rights=getattr(request.state, "rights", None),
            revalidate_caller=lambda: attachment_reader_current(request, team, actor),
        )
        return Response(
            file.data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(file.name, safe="")
            },
        )

    @app.get("/api/review-status", response_model=ReviewStatusList, openapi_extra=declare("read"))
    def review_statuses(
        request: Request,
        team: Team,
        status: str | None = None,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
        needs_attention: bool = False,
    ) -> Any:
        with service.lock:
            caller = reader(request, team)
            return list_pages.review_list(
                service,
                team,
                caller,
                readable,
                status,
                limit,
                cursor,
                workflow_id,
                needs_attention,
                deadlines=True,
            )

    @app.get(
        "/api/review-status/{review_id}", response_model=ReviewStatus, openapi_extra=declare("read")
    )
    def review_status(review_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            caller = reader(request, team)
            try:
                review = readable_review(team, caller.object_id, review_id)
            except (KeyError, TypeError, ValueError, AttributeError):
                # The run behind the review lacks what the access check needs.
                raise Denied(
                    "review_integrity", "The review's run failed verification.", 409
                ) from None
            # A status goes only where its packet may go; it is not content, so not recorded.
            if not packet_entitled(caller, review["packet"]):
                raise content_access.refused()
            return review_deadlines.entry(service, team, review)

    @app.post(
        "/api/reviews/{review_id}/decisions",
        response_model=ReviewRecord,
        response_model_exclude_unset=True,
        openapi_extra=declare("review"),
    )
    def review_decision(
        review_id: str, body: DecisionRequest, request: Request, team: Team
    ) -> dict[str, Any]:
        decided = reviews.decide(service, team, subject(request), review_id, body)
        # The answer carries the packet again: a read of its content like any other.
        packet = decided["packet"]
        content_access.require_content(
            service,
            team,
            reader(request, team),
            packet["run_id"],
            packet["submitter"],
            ["packet"],
        )
        return decided

    audit_routes.install(app, service, principal, subject)

    @app.get(
        "/api/pricing-review/blueprint",
        response_model=pricing_demo.PricingBlueprint,
        openapi_extra=declare("read"),
    )
    def pricing_blueprint(team: Team) -> dict[str, Any]:
        return {"workflow": pricing_demo.workflow(), "cases": pricing_demo.example_cases()}

    @app.post(
        "/api/pricing-review/example-input",
        response_model=pricing_demo.PricingInput,
        openapi_extra=declare("read"),
    )
    def pricing_example(body: pricing_demo.RequestExample, team: Team) -> dict[str, Any]:
        return pricing_demo.fresh_input(
            service.clock(), requested=body.requested, opa_status=body.opa_status
        )

    @app.get(
        "/api/catalog",
        response_model=list[CatalogRecord],
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def catalog(team: Team) -> list[dict[str, Any]]:
        records = service.items("operation", team)
        for record in records:
            op = Operation.model_validate(record["operation"])
            record["request_schema"] = json_schema(op.inputs)
            record["response_schema"] = json_schema(op.outputs)
            record["endpoint"] = f"POST /synthetic/operations/{op.id}"
        return records

    @app.post(
        "/api/operations",
        status_code=201,
        response_model=OperationRecord,
        openapi_extra=declare("author"),
    )
    def register(body: Operation, request: Request, team: Team) -> dict[str, Any]:
        return service.register(team, body, actor=subject(request))

    @app.post(
        "/api/operations/{operation_id}/approve",
        response_model=OperationRecord,
        openapi_extra=declare("approve_tool"),
    )
    def approve(operation_id: str, request: Request, team: Team) -> dict[str, Any]:
        return service.approve(team, operation_id, actor=subject(request))

    @app.post(
        "/api/connectors",
        status_code=201,
        response_model=ConnectorRecord,
        openapi_extra=declare("author"),
    )
    def connector(body: ConnectorPack, request: Request, team: Team) -> dict[str, Any]:
        return service.register_connector(team, body, actor=subject(request))

    @app.post(
        "/api/imports/preview", response_model=ImportPreviewRecord, openapi_extra=declare("author")
    )
    def import_preview(body: ImportRequest, team: Team) -> dict[str, Any]:
        return service.import_preview(team, body.document)

    @app.post(
        "/api/imports", status_code=201, response_model=DraftRecord, openapi_extra=declare("author")
    )
    def import_workflow(body: ImportRequest, request: Request, team: Team) -> dict[str, Any]:
        return service.import_workflow(
            team,
            body.document,
            actor=subject(request),
            surface=authoring_surface.requested(request),
        )

    @app.get(
        "/api/workflows/{workflow_id}/bundle",
        response_model=WorkflowBundle,
        openapi_extra=declare("read"),
    )
    def export_bundle(workflow_id: str, request: Request, team: Team) -> dict[str, Any]:
        return service.export_bundle(team, workflow_id, actor=subject(request)).model_dump()

    def visible_draft(team: str, actor: str, record: dict[str, Any]) -> bool:
        try:
            spec = Workflow.model_validate(record["spec"])
            custom_logic.workflow_access(service, team, actor, spec)
        except Denied as error:
            if error.status != 403:
                raise
            return False
        return True

    list_pages.register(app, Team, service, subject, visible_draft)

    @app.put(
        "/api/workflows/{workflow_id}/authoring-surface",
        response_model=DraftRecord,
        openapi_extra=declare("author"),
    )
    def resolve_draft_surface(
        workflow_id: Name, body: authoring_surface.Resolution, request: Request, team: Team
    ) -> dict[str, Any]:
        if body.surface != authoring_surface.requested(request):
            raise Denied("authoring_surface_mismatch", "Confirm from the originating editor.", 409)
        return authoring_surface.reconcile(service, team, subject(request), workflow_id, body)

    @app.get("/api/workflows/{workflow_id}", openapi_extra=declare("read"))
    def workflow(workflow_id: str, request: Request, team: Team) -> DraftRecord:
        with service.lock:
            record = service.get("draft", workflow_id, team)
            if not visible_draft(team, subject(request), record):
                raise Denied("unavailable", "This workflow is not available.", 404)
            return DraftRecord.model_validate(record)

    @app.put(
        "/api/workflows/{workflow_id}", response_model=DraftRecord, openapi_extra=declare("author")
    )
    def save(workflow_id: str, body: SaveRequest, request: Request, team: Team) -> dict[str, Any]:
        if body.spec.schema_version == 4:
            raise Denied("logic_route_required", "Save schema 4 on the logic workflow route.")
        if workflow_id != body.spec.id:
            raise Denied("workflow_mismatch", "The workflow ID must match its address.")
        return service.save(
            team,
            body.spec,
            body.revision,
            actor=subject(request),
            surface=authoring_surface.requested(request),
        )

    @app.put(
        "/api/logic/workflows/{workflow_id}",
        response_model=DraftRecord,
        openapi_extra=declare("author"),
    )
    def save_logic_workflow(
        workflow_id: str, body: SaveRequest, request: Request, team: Team
    ) -> dict[str, Any]:
        if body.spec.schema_version != 4 or workflow_id != body.spec.id:
            raise Denied("workflow_mismatch", "Supply schema 4 and match the workflow address.")
        return service.save(
            team,
            body.spec,
            body.revision,
            actor=subject(request),
            surface=authoring_surface.requested(request),
        )

    @app.post("/api/validate", response_model=ValidationRecord, openapi_extra=declare("author"))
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

    @app.post(
        "/api/logic/validate", response_model=ValidationRecord, openapi_extra=declare("author")
    )
    def logic_validation(body: Workflow, request: Request, team: Team) -> dict[str, Any]:
        if body.schema_version != 4:
            raise Denied("logic_route_required", "Supply a schema 4 workflow.")
        with service.lock:
            actor = subject(request)
            custom_logic.workflow_access(service, team, actor, body)
            issues = validate(
                body,
                service.catalog(team),
                types=service.offered_types(),
                approved_rules=custom_logic.approved_rules(service, team),
            )
        return {"valid": not issues, "issues": [i.model_dump() for i in issues]}

    @app.post(
        "/api/logic/parse",
        response_model=custom_logic.ParsedExpression,
        openapi_extra=declare("author_rule"),
    )
    def parse_logic(body: custom_logic.ParseLogic, team: Team) -> dict[str, Any]:
        try:
            expr = logic_engine.parse_expression(body.source, id_prefix=body.id_prefix)
        except ValueError as error:
            raise Denied("invalid_expression", str(error)) from None
        return {"expr": expr}

    @app.get(
        "/api/logic/definitions",
        response_model=list[custom_logic.LogicIndex],
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def logic_drafts(request: Request, team: Team) -> list[dict[str, Any]]:
        return custom_logic.drafts(service, team, subject(request))

    @app.get(
        "/api/logic/definitions/{logic_id}",
        response_model=custom_logic.LogicDraftRecord,
        openapi_extra=declare("read"),
    )
    def logic_draft(logic_id: Name, request: Request, team: Team) -> dict[str, Any]:
        return custom_logic.draft(service, team, subject(request), logic_id)

    @app.put(
        "/api/logic/definitions/{logic_id}",
        response_model=custom_logic.LogicDraftRecord,
        openapi_extra=declare("author_rule"),
    )
    def save_logic(
        logic_id: Name, body: custom_logic.SaveLogic, request: Request, team: Team
    ) -> dict[str, Any]:
        return custom_logic.save(service, team, subject(request), logic_id, body)

    @app.post(
        "/api/logic/definitions/{logic_id}/guideline-preview",
        response_model=guidelines.PreviewResult,
        openapi_extra=declare("author_rule"),
    )
    def preview_guideline(
        logic_id: Name, body: guidelines.Preview, request: Request, team: Team
    ) -> guidelines.PreviewResult:
        return guidelines.preview(service, team, subject(request), logic_id, body)

    @app.post(
        "/api/logic/definitions/{logic_id}/test",
        response_model=custom_logic.LogicTestRecord,
        openapi_extra=declare("author_rule"),
    )
    def test_logic(
        logic_id: Name, body: custom_logic.TestLogic, request: Request, team: Team
    ) -> dict[str, Any]:
        return custom_logic.test(service, team, subject(request), logic_id, body)

    @app.post(
        "/api/logic/definitions/{logic_id}/publish",
        response_model=FrozenLogic,
        openapi_extra=declare("author_rule"),
    )
    def publish_logic(
        logic_id: Name, body: custom_logic.PublishLogic, request: Request, team: Team
    ) -> dict[str, Any]:
        return custom_logic.publish(service, team, subject(request), logic_id, body)

    @app.get(
        "/api/logic/definitions/{logic_id}/versions",
        response_model=list[FrozenLogic],
        openapi_extra=declare("read"),
    )
    def logic_versions(logic_id: Name, request: Request, team: Team) -> list[dict[str, Any]]:
        return custom_logic.versions(service, team, subject(request), logic_id)

    @app.get(
        "/api/logic/definitions/{logic_id}/versions/{version}",
        response_model=FrozenLogic,
        openapi_extra=declare("read"),
    )
    def logic_version(logic_id: Name, version: int, request: Request, team: Team) -> dict[str, Any]:
        return custom_logic.version(service, team, subject(request), logic_id, version)

    @app.get(
        "/api/logic/definitions/{logic_id}/usage",
        response_model=list[custom_logic.LogicUsage],
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def logic_usage(logic_id: Name, request: Request, team: Team) -> list[dict[str, Any]]:
        return custom_logic.usage(service, team, subject(request), logic_id)

    @app.post(
        "/api/logic/import/preview",
        response_model=ImportPreviewRecord,
        openapi_extra=declare("author"),
    )
    def logic_import_preview(
        body: custom_logic.LogicImport, request: Request, team: Team
    ) -> dict[str, Any]:
        custom_logic.require_size(body.document, 8 * 1024 * 1024)
        return service.import_preview(
            team, encoded(body.document), logic=True, actor=subject(request)
        )

    @app.post(
        "/api/logic/import",
        status_code=201,
        response_model=DraftRecord,
        openapi_extra=declare("author"),
    )
    def logic_import(
        body: custom_logic.LogicImport, request: Request, team: Team
    ) -> dict[str, Any]:
        custom_logic.require_size(body.document, 8 * 1024 * 1024)
        return service.import_workflow(
            team,
            encoded(body.document),
            logic=True,
            actor=subject(request),
            surface=authoring_surface.requested(request),
        )

    @app.get(
        "/api/logic/workflows/{workflow_id}/qualify",
        response_model=custom_logic.ImportComparisons,
        openapi_extra=declare("read"),
    )
    def compare_logic_import(workflow_id: Name, request: Request, team: Team) -> dict[str, Any]:
        return custom_logic.import_comparisons(service, team, subject(request), workflow_id)

    @app.post(
        "/api/logic/workflows/{workflow_id}/qualify",
        response_model=list[FrozenLogic],
        openapi_extra=declare("author_rule"),
    )
    def qualify_logic_import(
        workflow_id: Name, body: custom_logic.QualifyImport, request: Request, team: Team
    ) -> list[dict[str, Any]]:
        return custom_logic.qualify_import(
            service,
            team,
            subject(request),
            workflow_id,
            body,
            surface=authoring_surface.requested(request),
        )

    def offered_pack(type_id: str, version: int | None = None) -> type_packs.TypePack:
        # By ID alone the earliest offered version (version 1); a later one only by name.
        try:
            return type_packs.get(type_id, version)
        except KeyError:
            raise Denied(
                "certified_type_unavailable", "This certified type is not offered here.", 404
            ) from None

    @app.get("/api/workflow-types", response_model=list[OfferedType], openapi_extra=declare("read"))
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

    @app.get(
        "/api/workflow-types/{type_id}", response_model=WorkflowType, openapi_extra=declare("read")
    )
    def workflow_type(
        type_id: Name,
        request: Request,
        team: Team,
        version: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    ) -> WorkflowType:
        pack = offered_pack(type_id, version)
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
        "/api/workflow-types/{type_id}/workflows",
        status_code=201,
        response_model=DraftRecord,
        openapi_extra=declare("author"),
    )
    def create_type_workflow(
        type_id: Name,
        body: CreateTypeWorkflow,
        request: Request,
        team: Team,
        version: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    ) -> dict[str, Any]:
        pack = offered_pack(type_id, version)
        kind = pack.descriptor
        actor = subject(request)
        if kind.workflow_id is not None and kind.workflow_id != body.id:
            raise Denied(
                "workflow_mismatch", "This certified type requires its reserved workflow ID."
            )
        optional = {role.node: role.role for role in kind.roles if not role.required}
        chosen = set(body.optional)
        with service.store.write():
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
                    return service.save(
                        team, spec, 0, actor=actor, surface=authoring_surface.requested(request)
                    )
            raise Denied(
                "invalid_variant", "Choose an accepted set of optional roles for this type."
            )

    @app.get(
        "/api/workflows/{workflow_id}/cases",
        response_model=CasePanelResponse,
        openapi_extra=declare("read"),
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
        openapi_extra=declare("author"),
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
                    try:
                        cases.append(pricing_cases.pricing_case(case))
                    except ValueError:
                        raise Denied(
                            "invalid_cases",
                            f"Case “{case.name}” needs a complete request and expected route.",
                        ) from None
                body = pricing_cases.CaseRunRequest(revision=body.revision, cases=cases)
            return pricing_cases.run_tests(
                service,
                team,
                subject(request),
                workflow_id,
                body,
                surface=authoring_surface.requested(request),
            )
        if not isinstance(body, type_cases.TypeCaseRunRequest):
            raise Denied(
                "type_invalid_cases", "Supply the expectations for this type's observed fields."
            )
        return type_cases.run_type_cases(
            service,
            team,
            subject(request),
            workflow_id,
            body,
            surface=authoring_surface.requested(request),
        )

    @app.post(
        "/api/workflows/{workflow_id}/cases/confirm",
        response_model=CasePanelResponse,
        openapi_extra=declare("author"),
    )
    def confirm_type_cases(
        workflow_id: str, body: type_cases.ConfirmRequest, request: Request, team: Team
    ) -> type_cases.TypeCaseState | pricing_cases.CaseState:
        if pricing_cases.reserves(workflow_id):
            return pricing_cases.confirm(
                service,
                team,
                subject(request),
                workflow_id,
                body,
                surface=authoring_surface.requested(request),
            )
        return type_cases.TypeCaseState.model_validate(
            type_cases.RECORDS.confirm(
                service,
                team,
                subject(request),
                workflow_id,
                body,
                surface=authoring_surface.requested(request),
            ).model_dump()
        )

    @app.get(
        "/api/releases/{release_id}/evidence",
        response_model=ReleaseEvidenceResponse,
        openapi_extra=declare("read"),
    )
    def type_release_evidence(
        release_id: ReleaseId, request: Request, team: Team
    ) -> type_cases.TypeReleaseEvidence | pricing_cases.ReleaseEvidence:
        return type_cases.release_evidence(service, team, subject(request), release_id)

    @app.get(
        "/api/workflows/{workflow_id}/pricing-cases",
        response_model=pricing_cases.CaseState,
        openapi_extra=declare("read"),
    )
    def pricing_case_panel(
        workflow_id: str, revision: int, request: Request, team: Team
    ) -> pricing_cases.CaseState:
        return pricing_cases.state(service, team, subject(request), workflow_id, revision)

    @app.post(
        "/api/workflows/{workflow_id}/pricing-cases/test",
        response_model=pricing_cases.CaseState,
        openapi_extra=declare("author"),
    )
    def test_pricing_cases(
        workflow_id: str, body: pricing_cases.CaseRunRequest, request: Request, team: Team
    ) -> pricing_cases.CaseState:
        return pricing_cases.run_tests(
            service,
            team,
            subject(request),
            workflow_id,
            body,
            surface=authoring_surface.requested(request),
        )

    @app.post(
        "/api/workflows/{workflow_id}/pricing-cases/confirm",
        response_model=pricing_cases.CaseState,
        openapi_extra=declare("author"),
    )
    def confirm_pricing_summary(
        workflow_id: str, body: pricing_cases.ConfirmRequest, request: Request, team: Team
    ) -> pricing_cases.CaseState:
        return pricing_cases.confirm(
            service,
            team,
            subject(request),
            workflow_id,
            body,
            surface=authoring_surface.requested(request),
        )

    @app.get(
        "/api/releases/{release_id}/pricing-cases",
        response_model=pricing_cases.ReleaseEvidence,
        openapi_extra=declare("read"),
    )
    def pricing_release_evidence(
        release_id: ReleaseId, request: Request, team: Team
    ) -> pricing_cases.ReleaseEvidence:
        return pricing_cases.release_evidence(service, team, subject(request), release_id)

    @app.post(
        "/api/workflows/{workflow_id}/publish",
        response_model=ReleaseRecord,
        openapi_extra=declare("publish"),
    )
    def publish(
        workflow_id: str, body: PublishRequest, request: Request, team: Team
    ) -> JSONResponse:
        # Return the committed record exactly.
        return JSONResponse(
            service.publish(
                team,
                workflow_id,
                body.revision,
                actor=subject(request),
                surface=authoring_surface.requested(request),
            )
        )

    @app.post(
        "/api/releases/{release_id}/activate",
        response_model=versions_api.GovernanceResponse,
        openapi_extra=declare("activate"),
    )
    def activate(
        release_id: ReleaseId, request: Request, team: Team, versioned: bool = False
    ) -> dict[str, Any]:
        answer = service.activate(team, release_id, actor=subject(request), profile=profile)
        if versioned:
            return versions_api.version_governance(
                service, team, release_id, subject(request), profile
            )
        return answer

    @app.post(
        "/api/releases/{release_id}/quarantine",
        response_model=versions_api.GovernanceResponse,
        openapi_extra=declare("manage_releases"),
    )
    def quarantine(
        release_id: ReleaseId, request: Request, team: Team, versioned: bool = False
    ) -> dict[str, Any]:
        answer = service.quarantine(team, release_id, actor=subject(request))
        if versioned:
            return versions_api.version_governance(
                service, team, release_id, subject(request), profile
            )
        return answer

    @app.post(
        "/api/releases/{release_id}/restore",
        response_model=versions_api.GovernanceResponse,
        openapi_extra=declare("manage_releases"),
    )
    def restore(
        release_id: ReleaseId, request: Request, team: Team, versioned: bool = False
    ) -> dict[str, Any]:
        answer = service.restore(team, release_id, actor=subject(request))
        if versioned:
            return versions_api.version_governance(
                service, team, release_id, subject(request), profile
            )
        return answer

    @app.get(
        "/api/releases/{release_id}/governance",
        response_model=versions_api.VersionGovernance,
        openapi_extra=declare("read"),
    )
    def release_governance(release_id: ReleaseId, request: Request, team: Team) -> dict[str, Any]:
        return versions_api.version_governance(service, team, release_id, subject(request), profile)

    def read_release_contract(release_id: str, request: Request, team: str) -> ReleaseContract:
        with service.lock:
            actor = subject(request)
            reviews.authorize(service, team, actor, "read")
            try:
                raw = service.release(team, release_id)
                spec = Workflow.model_validate(raw["material"]["spec"])
                custom_logic.workflow_access(service, team, actor, spec)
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

    @app.get("/api/releases/{release_id}/contract", openapi_extra=declare("read"))
    def release_contract(release_id: str, request: Request, team: Team) -> ReleaseContract:
        return read_release_contract(release_id, request, team)

    @app.get("/api/releases/{release_id}/integration", openapi_extra=declare("read"))
    def release_integration(
        release_id: str,
        request: Request,
        team: Team,
        language: Literal["python", "typescript"] = "python",
        profile: Literal["local", "application"] = "local",
    ) -> IntegrationProjectResponse:
        contract = read_release_contract(release_id, request, team)
        try:
            protocol = for_release(contract)
        except ValueError:
            raise Denied(
                "unsupported_export",
                "This release has no verified caller for this target. Check the type, "
                "confirm the corrected summary and activate a new release.",
                409,
            ) from None
        try:
            protocol.require_target(language, application=profile == "application")
        except ValueError as error:
            # Target guidance is fixed SDK text, separate from material validation errors.
            raise Denied("unsupported_export", str(error), 409) from None
        if protocol.admission_mode == "pricing":
            evidence = type_cases.release_evidence(service, team, subject(request), release_id)
            if not isinstance(evidence, type_cases.TypeReleaseEvidence):
                raise Denied(
                    "type_summary_changed", "Submit the reviewed pricing release again.", 409
                )
            type_summary.require_confirmed_projection(contract.release, evidence)
        return IntegrationProjectResponse.model_validate(
            custom_logic.integration_project(
                contract, language, application=profile == "application"
            )
        )

    def answers_while_caller_waits(team: Team) -> None:
        """Outside local mode every run executes in the worker, so this route refuses at
        entry, before its body is read (AR-25), once the caller's own right is checked: a
        caller without the right is refused for that first. Requests use the submissions
        route."""
        del team
        if boundary is not None and boundary.sign_in_mode != "local":
            raise Denied(
                "durable_required",
                "This Studio runs every request in its worker. Submit the request instead.",
                409,
            )

    def run(body: RunRequest, request: Request, team: Team) -> dict[str, Any]:
        return service.run(
            team, body.release_id, body.inputs, body.idempotency_key, actor=subject(request)
        )

    if profile == "development":
        app.post(
            "/api/runs",
            status_code=201,
            response_model=RunView,
            response_model_exclude_unset=True,
            dependencies=[Depends(answers_while_caller_waits)],
            openapi_extra=declare("submit"),
        )(run)

    def caller_access(request: Request, team: str) -> application_releases.Access:
        return application_releases.Access.check(
            service, team, reader(request, team), local=boundary is None
        )

    @app.get(
        "/api/releases/{release_id}/eligibility",
        response_model=application_releases.Eligibility,
        openapi_extra=declare("read"),
    )
    def release_eligibility(
        release_id: ReleaseId, workflow_id: Name, request: Request, team: Team
    ) -> dict[str, Any]:
        with service.lock:
            return caller_access(request, team).eligibility(
                workflow_id,
                release_id,
                pricing_source=pricing_source_ready,
            )

    @app.post(
        "/api/submissions",
        status_code=202,
        response_model=RunView,
        response_model_exclude_unset=True,
        openapi_extra=declare("submit"),
    )
    def submit(body: RunRequest, request: Request, team: Team) -> dict[str, Any]:
        application_workflow(request, team, body.release_id)
        return service.submit(
            team,
            body.release_id,
            body.inputs,
            body.idempotency_key,
            actor=subject(request),
        )

    @app.get(
        "/api/submissions/by-key/{key}",
        response_model=RequestStatus,
        openapi_extra=declare("read"),
    )
    def status_by_key(key: RequestKey, request: Request, team: Team) -> RequestStatus:
        return RequestStatus(service.request_status(team, subject(request), key))

    @app.post(
        "/api/submissions/by-key/give-up",
        response_model=RequestStatus,
        openapi_extra=declare("submit"),
    )
    def give_up_key(body: GiveUpRequest, request: Request, team: Team) -> RequestStatus:
        return RequestStatus(service.request_status(team, subject(request), body.key, give_up=True))

    @app.post(
        "/api/releases/{release_id}/requests",
        status_code=202,
        response_model=RunView,
        response_model_exclude_unset=True,
        openapi_extra=declare("submit"),
    )
    def submit_type_request(
        release_id: ReleaseId, body: TypeRequest, request: Request, team: Team
    ) -> dict[str, Any]:
        actor = subject(request)
        application_workflow(request, team, release_id)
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
                if "inputs" not in prior:
                    # Its inputs went with its run: retained on signed proof, else a fault.
                    accepted_request = service.get("request", scoped_key, team, required=False)
                    if accepted_request is None:
                        raise Denied(
                            "request_integrity",
                            "The saved request failed its integrity check.",
                            409,
                        )
                    raise content_access.settled_request(service, team, accepted_request["run_id"])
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
            accepted = service._replay(team, release_id, inputs, key, durable=True, actor=actor)
            if accepted is None:
                if pack.policy.admission == "source":
                    # Give the installed source adapter's refusal before reserving the key.
                    pack.before_submit(service, team, actor, inputs)
                    raise Denied("release_unavailable", "Use the source admission route.", 409)
                scope_grants.require_record(service, team, actor, release, inputs, new=True)
                service.check_admission_capacity(durable=True)
            if prior is not None and accepted is None:
                authorize_admission(pack)
            prepared = {
                "release_id": release_id,
                "form_digest": fingerprint,
                "inputs": inputs,
                "run_id": accepted["id"] if accepted is not None else None,
            }
            try:
                with service.joined():
                    if prior is None:
                        service._insert("type_request", scoped_key, team, prepared)
                    pack.before_submit(service, team, actor, inputs)
                    run = service.submit(team, release_id, inputs, key, actor=actor)
            except Denied as error:
                # A temporary domain refusal keeps the exact materialized inputs.
                # The failed admission, including any source edits, has rolled back.
                if (
                    prior is None
                    and accepted is None
                    and error.code in {"source_pending", "source_unavailable", "rule_unapproved"}
                ):
                    service._insert("type_request", scoped_key, team, prepared)
                raise
            return run

    @app.get("/api/runs", response_model=RunList, openapi_extra=declare("read"))
    def runs(
        request: Request,
        team: Team,
        status: str | None = None,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
    ) -> Any:
        with service.lock:
            return list_pages.run_list(
                service,
                team,
                reader(request, team),
                may_read_run,
                status,
                limit,
                cursor,
                workflow_id,
            )

    @app.get(
        "/api/runs/{run_id}",
        response_model=RunView,
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def view(run_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            caller = reader(request, team)
            run = service.get("run", run_id, team)
            authorize_run_read(team, caller.object_id, run)
            application_run(request, run)
            content_access.permit(caller, run.get("_submitter"))
            shown = service.view(team, run_id)
            kinds: list[content_access.ContentKind] = ["request"]
            if shown.get("result") is not None:
                kinds.append("result")
            content_access.require_content(
                service, team, caller, run_id, run.get("_submitter"), kinds
            )
            return shown

    @app.get(
        "/api/runs/{run_id}/outline",
        response_model=content_access.RunOutline,
        openapi_extra=declare("read"),
    )
    def run_outline(run_id: str, request: Request, team: Team) -> dict[str, Any]:
        """The run without its content, for any reader in scope (06-SPECS.md section 14)."""
        with service.lock:
            caller = reader(request, team)
            run = service.get("run", run_id, team)
            authorize_run_read(team, caller.object_id, run)
            application_run(request, run)
            return content_access.outline(service, team, run_id, caller)

    @app.get(
        "/api/runs/{run_id}/access-records",
        response_model=list[content_access.AccessRecordView],
        response_model_exclude_none=True,
        openapi_extra=declare("read_evidence"),
    )
    def run_access_records(run_id: str, request: Request, team: Team) -> list[dict[str, Any]]:
        """Who read this request's content, and when. Auditors only (OBS-6)."""
        with service.lock:
            caller = reader(request, team)
            if "read_evidence" not in caller.rights:
                raise Denied("permission_denied", "Your current role does not permit this.", 403)
            run = service.get("run", run_id, team, required=False)
            if run is None:
                # A pricing v2 run lives in its own store, under its own scope check.
                from .pricing_v2 import admission as pricing_v2_admission

                return pricing_v2_admission.audit_reads(
                    service, team, caller.object_id, run_id, caller.rights
                )
            authorize_run_read(team, caller.object_id, run)
            return content_access.reads_of(service, team, run_id)

    @app.get("/api/runs/{run_id}/events", openapi_extra=declare("read"))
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
            actor = subject(request)
            reviews.authorize(service, team, actor, "read")
            run = service.get("run", run_id, team)
            authorize_run_read(team, actor, run)
            application_run(request, run)
            return service.events(team, run_id, cursor, limit)

    @app.get(
        "/api/runs/{run_id}/evidence/{receipt_id}",
        response_model=Evidence,
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def receipt(run_id: str, receipt_id: str, request: Request, team: Team) -> dict[str, Any]:
        with service.lock:
            caller = reader(request, team)
            run = service.get("run", run_id, team)
            authorize_run_read(team, caller.object_id, run)
            content_access.permit(caller, run.get("_submitter"))
            evidence = service.receipt(team, run_id, receipt_id)
            content_access.require_content(
                service,
                team,
                caller,
                run_id,
                run.get("_submitter"),
                [content_access.receipt_kind(evidence)],
            )
            return evidence

    @app.get("/api/finance/cases", openapi_extra=declare("read"))
    def finance_cases(request: Request, team: Team) -> CaseList:
        return finance.list_cases(service, team, subject(request))

    @app.get("/api/finance/cases/{acr_id}", openapi_extra=declare("read"))
    def finance_case(acr_id: CaseId, request: Request, team: Team) -> CaseSnapshot:
        with service.lock:
            caller = reader(request, team)
            snapshot = finance.read_case(service, team, caller.object_id, acr_id)
            # The case's dossier is the request content the desk drills down to.
            content_access.require_case(service, team, caller, snapshot.model_dump())
            return snapshot

    @app.put("/api/finance/cases/{acr_id}", openapi_extra=declare("submit"))
    def finance_update(
        acr_id: CaseId, body: CaseUpdate, request: Request, team: Team
    ) -> CaseSnapshot:
        actor = subject(request)
        snapshot = finance.update_case(service, team, actor, acr_id, body)
        content_access.record_case_writer(service, team, acr_id, actor)
        return snapshot

    @app.post("/api/finance/runs/{run_id}/consume", openapi_extra=declare("submit"))
    def finance_consume(run_id: RunId, body: RequestIntent, request: Request, team: Team) -> Claim:
        return finance.consume(service, team, subject(request), run_id, body)

    @app.get("/api/finance/policy", openapi_extra=declare("read"))
    def finance_policy(request: Request, team: Team) -> PolicyView:
        return finance.policy(service, team, subject(request))

    @app.post("/api/finance/cases/{acr_id}/events", openapi_extra=declare("submit"))
    def finance_event_append(
        acr_id: CaseId, body: DownstreamAppend, request: Request, team: Team
    ) -> DownstreamSnapshot:
        return finance_events.append(service, team, subject(request), acr_id, body)

    @app.get("/api/finance/cases/{acr_id}/events", openapi_extra=declare("read"))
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

    @app.post("/api/finance/cases/{acr_id}/assignment", openapi_extra=declare("finance_assign"))
    def finance_assign(
        acr_id: CaseId, body: CaseAssignment, request: Request, team: Team
    ) -> CaseSnapshot:
        return finance.assign(service, team, subject(request), acr_id, body)

    logic_approval_api.register(app, Team, service, subject)
    versions_api.register(app, Team, service, subject)
    case_comparison_api.register(app, Team, service, subject)
    logic_assistance_api.register(app, Team)
    if not hosted_entra:
        # With header sign-in everyone holds the one fixed division (06-SPECS 3.6), and
        # nobody registers applications or blocks callers.
        scope_grants.register(app, Team, service, subject)
        callers.register(app, Team, service, subject)

    # Version 2 of the pricing review (lane 9B). Locally and in the synthetic sandbox's header
    # sign-in it runs on its in-process synthetic source. With token sign-in, new work
    # requires the configured broker. Stored application reads remain available without it.
    # A hosted Studio with local sign-in serves no version 2 routes.
    pricing_source_ready = False
    if token_mode or (profile == "development" and (boundary is None or hosted_entra)):
        from .pricing_v2 import api as pricing_v2_api
        from .pricing_v2 import application as pricing_application

        def application_workflow_id(request: Request, team: str, workflow_id: str) -> None:
            """A calling application sends version 2 requests only to its registered workflows."""
            if is_application(request):
                with service.lock:
                    callers.require_workflow(service, team, subject(request), workflow_id)

        from .pricing_v2.remote import remote_admitter

        pricing_v2_api.register(
            app,
            Team,
            service,
            subject,
            admitter=(
                remote_admitter(service, pricing_service, profile=profile)
                if pricing_service is not None
                else None
            ),
            sign_in="token" if token_mode else "header" if hosted_entra else "local",
            broker=attachment_broker if token_mode else None,
            application=application_workflow_id,
            revalidate_attachment_reader=attachment_reader_current,
        )
        pricing_source_ready = getattr(service, "pricing_worker", None) is not None
        # Reading a saved result or recovering a key never requires the source broker.
        pricing_application.register(app, Team, service, caller_access)

    def matched_route(scope: Any) -> BaseRoute | None:
        """The route the router will run for this request, by path and method."""
        for candidate in app.router.routes:
            if candidate.matches(scope)[0] == Match.FULL:
                return candidate
        return None

    return app
