"""Pricing lists. Scope and authority are checked before expiry, projection or content reads."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import FastAPI, Request
from workflow_studio_sdk.contracts import ReviewPolicy

from .. import content_access, list_pages, reviews
from ..contracts import Denied, Name, digest
from ..interfaces.access import ALL, route_right
from ..paging import ListResponse, PageCursor, PageLimit, listed
from ..store.list_queries import Selection
from . import admission, models, pack, releases

ROOT = "/api/pricing-review/v2"
RunStatus = Literal["queued", "held", "in_review", "approved", "returned", "closed", "expired"]
RequestState = Literal["being_admitted", "admitted", "refused"]


class Waiting(models.InboxRow):
    overdue: bool


def _scope(s: Any, team: str, subject: str) -> tuple[str, ...]:
    return tuple(
        sorted(value for grant in admission.grants(s, team, subject) for value in grant.values)
    )


def _overdue(s: Any, run: dict[str, Any]) -> bool:
    # Expired or retired reviews are no longer pending. For work that still waits, the
    # earlier source watermark determines when a reviewer must refresh the evidence.
    evidence = run.get("source_evidence") or {}
    _, seconds = admission._limits(s, run)
    now = datetime.fromisoformat(s.clock())
    for key in ("as_of", "latest"):
        mark = evidence.get(key)
        if not isinstance(mark, str):
            continue
        try:
            if now - datetime.fromisoformat(mark) > timedelta(seconds=seconds):
                return True
        except (ValueError, TypeError, OverflowError):
            # An unreadable watermark cannot establish a deadline. The other
            # watermark may still establish one, as in the database selection.
            continue
    return False


def runs(
    s: Any,
    team: str,
    subject: str,
    *,
    inbox: bool = False,
    rights: admission.Rights = None,
    limit: int | None = None,
    cursor: str | None = None,
    workflow_id: str | None = None,
    status: str | None = None,
    needs_attention: bool = False,
) -> Any:
    with s.lock:
        reviews.authorize(s, team, subject, "review" if inbox else "read")
        caller = admission._caller(s, team, subject, rights)
        if inbox and "review" not in caller.rights:
            raise Denied("permission_denied", "Review permission is required.", 403)
        values = _scope(s, team, subject)
        if inbox:
            status = "in_review"

        def keep(key: str) -> dict[str, Any] | None:
            run = s.get(admission.RUNS, key, team)
            if workflow_id is not None and run.get("workflow_id") != workflow_id:
                return None
            if not admission._visible(s, team, subject, run):
                return None
            if inbox and not content_access.may_read_content(caller, run["submitter"]):
                return None
            run = admission._expire(s, team, run)
            if status and run["status"] != status:
                return None
            if not inbox:
                return admission._outline(run)
            overdue = _overdue(s, run)
            if needs_attention and not overdue:
                return None
            return {
                "id": run["id"],
                "request_id": run["request_id"],
                "resubmission": run["resubmission"],
                "route": run["packet"]["route"],
                "created_at": run["created_at"],
                "overdue": overdue,
            }

        return listed(
            s,
            team,
            subject,
            ROOT + ("/inbox" if inbox else "/runs"),
            admission.RUNS,
            limit,
            cursor,
            keep,
            status=status,
            needs_attention=needs_attention,
            selection=Selection(
                workflow_id,
                None if ALL in values else values,
                # An in-review row may close on this very read.
                include_waiting=status in ("closed", "expired"),
                evidence_deadline=(
                    s.clock(),
                    s.review_policy.evidence_max_age_seconds,
                    ReviewPolicy().evidence_max_age_seconds,
                )
                if needs_attention
                else None,
            ),
            scope=(*sorted(caller.rights), digest(values)),
        )


def sent(
    s: Any,
    team: str,
    subject: str,
    *,
    rights: admission.Rights = None,
    limit: int | None = None,
    cursor: str | None = None,
    workflow_id: str | None = None,
    status: str | None = None,
) -> Any:
    with s.lock:
        reviews.authorize(s, team, subject, "read")
        values = _scope(s, team, subject)

        def keep(reference: str) -> dict[str, Any] | None:
            record = s.get(admission.PENDING, reference, team)
            if record["submitter"] != subject or (status and record["state"] != status):
                return None
            if workflow_id is not None and record.get("workflow_id") != workflow_id:
                return None
            if not values:
                return None
            stored = None
            if record["state"] == "admitted":
                stored = s.get(admission.RUNS, record["run_id"], team, required=False)
                if stored is not None and not admission._visible(s, team, subject, stored):
                    return None
            row = {
                **admission.status(s, team, subject, reference),
                "request_id": record["source_request_id"],
            }
            if row["state"] != "admitted":
                return row
            if stored is None:
                if not content_access.retention_proven(s, team, row["run_id"]):
                    raise content_access.settled_request(s, team, row["run_id"])
                row["run_status"] = "retained"
                return row
            run = admission._expire(s, team, stored)
            row["run_status"] = run["status"]
            reason = (run.get("decision") or {}).get("reason")
            if reason and admission._may_read(s, team, subject, run, rights):
                admission._require(s, team, subject, run, ["packet"], rights)
                row["reason"] = reason
            return row

        return listed(
            s,
            team,
            subject,
            ROOT + "/requests",
            admission.PENDING,
            limit,
            cursor,
            keep,
            status=status,
            selection=Selection(
                workflow_id,
                None if ALL in values else values,
                sender=subject,
                state=status,
                sent_run_kind=admission.RUNS,
            ),
            scope=(
                *sorted(admission._caller(s, team, subject, rights).rights),
                digest(values),
            ),
            store_status=False,
        )


def offered(
    s: Any,
    team: str,
    subject: str,
    limit: int | None,
    cursor: str | None,
    workflow_id: str | None,
    *,
    rights: admission.Rights = None,
) -> Any:
    with s.lock:

        def keep(key: str) -> dict[str, Any] | None:
            record = s.get("release", key, team)
            workflow = record["workflow_id"]
            if workflow_id is not None and workflow != workflow_id:
                return None
            try:
                release = releases.resolve(s, team, workflow, release_id=key)
            except Denied:
                # An indexed active status is only a hint. Resolve the same verified
                # current release as the direct route when this candidate is unusable.
                try:
                    current = list_pages.current(s, team, workflow)
                    if current is None or current["id"] == key:
                        return None
                    record, key = current, current["id"]
                    release = releases.resolve(s, team, workflow, release_id=key)
                except Denied:
                    return None
            if release["release_id"] != key:
                return None
            return {
                "workflow_id": workflow,
                "name": record["material"]["spec"].get("name", ""),
                "release_id": key,
                "guideline": release["guideline"],
            }

        return listed(
            s,
            team,
            subject,
            ROOT + "/workflows",
            "release",
            limit,
            cursor,
            keep,
            selection=Selection(workflow_id, release_status="active", pricing_type=pack.TYPE_ID),
            scope=tuple(sorted(admission._caller(s, team, subject, rights).rights)),
        )


def register(
    app: FastAPI,
    team_dependency: Any,
    s: Any,
    subject: Callable[[Request], str],
    rights: Callable[[Request], admission.Rights],
) -> None:
    @app.get(
        ROOT + "/workflows",
        response_model=ListResponse[models.ActiveWorkflow],
        openapi_extra=route_right("read"),
    )
    def pricing_v2_workflows(
        request: Request,
        team: team_dependency,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
    ) -> Any:
        return offered(
            s, team, subject(request), limit, cursor, workflow_id, rights=rights(request)
        )

    @app.get(
        ROOT + "/requests",
        response_model=ListResponse[models.SentRequest],
        response_model_exclude_unset=True,
        openapi_extra=route_right("read"),
    )
    def pricing_v2_mine(
        request: Request,
        team: team_dependency,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
        status: RequestState | None = None,
    ) -> Any:
        return sent(
            s,
            team,
            subject(request),
            rights=rights(request),
            limit=limit,
            cursor=cursor,
            workflow_id=workflow_id,
            status=status,
        )

    @app.get(
        ROOT + "/inbox",
        response_model=ListResponse[Waiting],
        openapi_extra=route_right("read"),
    )
    def pricing_v2_inbox(
        request: Request,
        team: team_dependency,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
        needs_attention: bool = False,
        status: Literal["in_review"] = "in_review",
    ) -> Any:
        return runs(
            s,
            team,
            subject(request),
            rights=rights(request),
            inbox=True,
            limit=limit,
            cursor=cursor,
            workflow_id=workflow_id,
            needs_attention=needs_attention,
        )

    @app.get(
        ROOT + "/runs",
        response_model=ListResponse[models.RunView],
        openapi_extra=route_right("read"),
    )
    def pricing_v2_history(
        request: Request,
        team: team_dependency,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
        status: RunStatus | None = None,
    ) -> Any:
        return runs(
            s,
            team,
            subject(request),
            rights=rights(request),
            limit=limit,
            cursor=cursor,
            workflow_id=workflow_id,
            status=status,
        )
