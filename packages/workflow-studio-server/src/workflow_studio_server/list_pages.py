"""User-facing document lists. Return summaries only after checking verified records."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from fastapi import FastAPI, Request
from pydantic import RootModel
from workflow_studio_sdk.release_contract import ReleaseId

from . import (
    content_access,
    custom_logic,
    finance_domain,
    governance,
    review_deadlines,
    reviews,
    scope_grants,
    type_packs,
)
from .api_models import REVIEW_STATUSES, RUN_STATUSES, DraftRecord, ReleaseSummary
from .contracts import Denied, Name, digest
from .interfaces.access import Caller
from .paging import ListResponse, PageCursor, PageLimit, listed
from .route_rights import declare
from .store.list_queries import RecordFilter, Selection

_DRAFT_RESPONSE_LIMIT = 8 * 1024 * 1024
ReleaseStatus = Literal["published", "active", "quarantined", "declined", "retired"]


class CurrentRelease(RootModel[ReleaseSummary | None]):
    """Null when no version of this workflow is active."""


@dataclass(frozen=True)
class _Visibility:
    signature: tuple[str, ...]
    divisions: tuple[str, ...]
    records: tuple[RecordFilter, ...]


def _scope(s: Any, team: str, caller: Caller) -> _Visibility:
    """Use the same effective grants to select candidates and sign continuations."""
    values = {
        kind: sorted(scope_grants.values_for(s, team, caller.object_id, kind) or ())
        for kind in scope_grants.scopes()
    }
    finance = s.get("finance_grant", caller.object_id, team, required=False)
    signature = (*sorted(caller.rights), digest({"types": values, "finance": finance}))
    records = []
    for pack in type_packs.packs():
        record, scope = pack.policy.record, pack.policy.scope
        if record is None or scope is None:
            continue
        # A packet field is not a record's entitlement. Derive candidate IDs
        # from the reviewed fixture just as scope_grants.require_record does.
        granted = values[pack.descriptor.id]
        operation = next(op for op in pack.operations if op.id == record.operation)
        allowed = tuple(
            case.inputs[record.key]
            for case in operation.fixture_cases
            if case.response and case.response.get(scope.name) in granted
        )
        records.append(RecordFilter(pack.descriptor.pin().digest, record.key, allowed))
    return _Visibility(signature, tuple((finance or {}).get("divisions", ())), tuple(records))


def review_list(
    s: Any,
    team: str,
    caller: Caller,
    readable: Callable[[str, Caller, str], dict[str, Any] | None],
    status: str | None,
    limit: int | None,
    cursor: str | None,
    workflow_id: str | None,
    needs_attention: bool,
    *,
    deadlines: bool = False,
) -> Any:
    reviews.authorize(s, team, caller.object_id, "read")
    if status is not None and status not in (*REVIEW_STATUSES, "expired"):
        raise Denied("invalid_request", "Use a status this list has.", 422)
    if needs_attention:
        if status not in (None, "pending"):
            raise Denied("invalid_request", "Only waiting reviews can be overdue.", 422)
        status = "pending"

    def keep(key: str) -> dict[str, Any] | None:
        review = readable(team, caller, key)
        if review is None or (status and review["status"] != status):
            return None
        if workflow_id is not None and review["packet"]["workflow_id"] != workflow_id:
            return None
        if not (needs_attention or deadlines):
            return review
        entry = review_deadlines.entry(s, team, review)
        if needs_attention:
            due = entry["decide_by"] or entry["expires_at"]
            if not due or datetime.fromisoformat(due) > datetime.fromisoformat(entry["checked_at"]):
                return None
        return entry if deadlines else review

    access = _scope(s, team, caller)
    sender = None if content_access.may_read_content(caller, None) else caller.object_id
    return listed(
        s,
        team,
        caller.object_id,
        "/api/review-status" if deadlines else "/api/reviews",
        "review",
        limit,
        cursor,
        keep,
        status=status,
        selection=Selection(
            workflow_id,
            sender=sender,
            finance=access.divisions,
            records=access.records,
            review_deadline=(
                s.clock(),
                s.review_policy.expires_after_seconds,
                s.review_policy.evidence_max_age_seconds,
                finance_domain._MAX_AGE,
            )
            if needs_attention
            else None,
        ),
        needs_attention=needs_attention,
        scope=access.signature,
    )


def run_list(
    s: Any,
    team: str,
    caller: Caller,
    may_read: Callable[[str, str, dict[str, Any]], bool],
    status: str | None,
    limit: int | None,
    cursor: str | None,
    workflow_id: str | None,
) -> Any:
    if status is not None and status not in RUN_STATUSES:
        raise Denied("invalid_request", "Use a status this list has.", 422)

    def keep(key: str) -> dict[str, Any] | None:
        run = s.get("run", key, team)
        if (status and run["status"] != status) or not may_read(team, caller.object_id, run):
            return None
        if (
            workflow_id is not None
            and s.release(team, run["release_id"])["workflow_id"] != workflow_id
        ):
            return None
        return {
            k: run[k] for k in ("id", "workflow_name", "version", "status", "created_at", "reason")
        }

    access = _scope(s, team, caller)
    return listed(
        s,
        team,
        caller.object_id,
        "/api/runs",
        "run",
        limit,
        cursor,
        keep,
        status=status,
        selection=Selection(workflow_id, finance=access.divisions, records=access.records),
        scope=access.signature,
    )


def release_summary(s: Any, team: str, record: dict[str, Any]) -> dict[str, Any]:
    item = {k: record[k] for k in ("id", "workflow_id", "version", "digest", "created_at")}
    try:
        item["status"] = governance.state(s, team, record["id"])["status"]
    except Denied:
        # An unverified state never qualifies as active.
        pass
    return item


def current(s: Any, team: str, workflow_id: str) -> dict[str, Any] | None:
    """Highest verified active version, independent of the order of insertion or restore."""

    def active(key: str) -> dict[str, Any] | None:
        record: dict[str, Any] = s.get("release", key, team)
        if record["id"] != key or record["workflow_id"] != workflow_id:
            return None
        return record if release_summary(s, team, record).get("status") == "active" else None

    with s.lock:
        result = listed(
            s,
            team,
            "",
            "current",
            "release",
            1,
            None,
            active,
            selection=Selection(workflow_id, release_status="active", by_version=True),
        )
        if result["items"]:
            record: dict[str, Any] = result["items"][0]
            return record
        if result["next_cursor"]:
            raise Denied(
                "release_inactive", "The current active version could not be verified.", 409
            )
        return None


def register(
    app: FastAPI,
    team_dependency: Any,
    s: Any,
    subject: Callable[[Request], str],
    visible_draft: Callable[[str, str, dict[str, Any]], bool],
) -> None:
    @app.get(
        "/api/workflows",
        response_model=ListResponse[DraftRecord],
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def workflows(
        request: Request,
        team: team_dependency,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
    ) -> Any:
        with s.lock:
            actor = subject(request)
            caller = content_access.caller_for(
                s, team, actor, getattr(request.state, "rights", None)
            )

            def keep(key: str) -> dict[str, Any] | None:
                record: dict[str, Any] = s.get("draft", key, team)
                if workflow_id is not None and record["spec"]["id"] != workflow_id:
                    return None
                return (
                    {"authoring_surface": "unresolved", **record}
                    if visible_draft(team, actor, record)
                    else None
                )

            result = listed(
                s,
                team,
                actor,
                "/api/workflows",
                "draft",
                limit,
                cursor,
                keep,
                selection=Selection(workflow_id),
                scope=tuple(sorted(caller.rights)),
                response_limit=_DRAFT_RESPONSE_LIMIT,
            )
            custom_logic.require_size(result, _DRAFT_RESPONSE_LIMIT)
            return result

    @app.get(
        "/api/releases",
        response_model=ListResponse[ReleaseSummary],
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def releases(
        request: Request,
        team: team_dependency,
        limit: PageLimit = None,
        cursor: PageCursor = None,
        workflow_id: Name | None = None,
        status: ReleaseStatus | None = None,
    ) -> Any:
        with s.lock:

            def keep(key: str) -> dict[str, Any] | None:
                record = s.get("release", key, team)
                if workflow_id is not None and record["workflow_id"] != workflow_id:
                    return None
                row = release_summary(s, team, record)
                return row if not status or row.get("status") == status else None

            return listed(
                s,
                team,
                subject(request),
                "/api/releases",
                "release",
                limit,
                cursor,
                keep,
                status=status,
                selection=Selection(workflow_id, release_status=status),
                store_status=False,
            )

    @app.get(
        "/api/releases/{release_id}",
        response_model=ReleaseSummary,
        response_model_exclude_unset=True,
        openapi_extra=declare("read"),
    )
    def release(release_id: ReleaseId, team: team_dependency) -> dict[str, Any]:
        with s.lock:
            return release_summary(s, team, s.release(team, release_id))

    @app.get(
        "/api/workflows/{workflow_id}/current-release",
        response_model=CurrentRelease,
        openapi_extra=declare("read"),
    )
    def current_release(workflow_id: Name, team: team_dependency) -> dict[str, Any] | None:
        with s.lock:
            active = current(s, team, workflow_id)
            return release_summary(s, team, active) if active else None


def version_rows(
    s: Any,
    team: str,
    actor: str,
    workflow_id: str,
    limit: int | None = None,
    cursor: str | None = None,
    *,
    newest: bool = False,
) -> Any:
    """Load only this workflow's keys. The lifecycle projection stays in versions.py."""

    def keep(key: str) -> dict[str, Any] | None:
        release = s.get("release", key, team)
        if release["workflow_id"] != workflow_id:
            return None
        try:
            record = governance.state(s, team, key)
        except Denied:
            record = None
        return {"release": release, "governance": record}

    return listed(
        s,
        team,
        actor,
        "/api/workflows/{workflow_id}/versions",
        "release",
        limit,
        cursor,
        keep,
        selection=Selection(workflow_id, by_version=newest),
    )
