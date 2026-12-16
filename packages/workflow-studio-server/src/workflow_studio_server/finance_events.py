"""Ordered, local status reports for the synthetic downstream rehearsal."""

from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import finance
from .contracts import Denied, digest
from .finance_models import DownstreamAppend, DownstreamPage, DownstreamSnapshot
from .run_events import scoped_cursor, scoped_position

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

MAX_DOWNSTREAM_EVENTS = 100
EVENT_SCOPE = "workflow-studio.finance-events"
_POSTING_REPORTS = frozenset({"posting_succeeded", "posting_failed", "posting_unknown"})
_TRANSITIONS = {
    None: frozenset({"submitted", "correction_requested"}),
    "submitted": frozenset({"approved", "rejected", "correction_requested"}),
    "rejected": frozenset({"correction_requested", "corrected"}),
    "correction_requested": frozenset({"corrected"}),
    "corrected": frozenset({"submitted", "correction_requested"}),
    "approved": frozenset({"posting_pending"}) | _POSTING_REPORTS,
    "posting_pending": _POSTING_REPORTS,
    "posting_unknown": frozenset({"posting_succeeded", "posting_failed"}),
    "posting_succeeded": frozenset(),
    "posting_failed": frozenset(),
}


def _conflict() -> Denied:
    return Denied("finance_event_conflict", "An event ID or sequence has already been used.", 409)


def _transition() -> Denied:
    return Denied(
        "finance_event_transition", "The report does not follow the current simulated status.", 409
    )


def _can_report(
    s: "WorkflowRuntime", team: str, saved: dict[str, Any], body: DownstreamAppend
) -> None:
    prior = saved["downstream"]
    status = prior["status"] if prior else None
    if body.status not in _TRANSITIONS[status]:
        raise _transition()
    if body.revision != saved["dossier"]["revision"]:
        raise Denied("finance_event_revision", "Use the current case source revision.", 409)
    if prior is not None:
        if body.status == "corrected":
            if body.revision <= prior["revision"]:
                raise Denied(
                    "finance_event_revision",
                    "Register a newer source revision before correction.",
                    409,
                )
        elif body.revision != prior["revision"] or prior["generation"] != saved["generation"]:
            raise Denied(
                "finance_event_revision", "The previous report belongs to older facts.", 409
            )
    if body.status == "submitted" or (
        body.status == "correction_requested" and status in (None, "corrected")
    ):
        disposition = saved["current_disposition"]
        recommendation = "continue" if body.status == "submitted" else "return"
        if (
            not disposition
            or disposition["recommendation"] != recommendation
            or s.get("finance_claim", disposition["run_id"], team, required=False) is None
            or not finance.disposition_current(s, team, disposition)
        ):
            raise _transition()


def _retained(
    s: "WorkflowRuntime", team: str, acr_id: str, case: dict[str, Any]
) -> list[dict[str, Any]]:
    record = s.get("finance_feed", acr_id, team, required=False)
    events: list[dict[str, Any]] = record["events"] if record else []
    snapshot = case["downstream"]
    if snapshot is None and not events:
        return events
    if (
        snapshot is None
        or not events
        or {key: events[-1][key] for key in snapshot} != snapshot
        or any(
            event["sequence"] != events[0]["sequence"] + offset
            for offset, event in enumerate(events)
        )
    ):
        raise finance.run_error()
    return events


def _receipt_time(s: "WorkflowRuntime", body: DownstreamAppend, prior: Any) -> str:
    now = s.clock()
    try:
        source_time = datetime.fromisoformat(body.source_time)
        if source_time > datetime.fromisoformat(now) or (
            prior and source_time < datetime.fromisoformat(prior["source_time"])
        ):
            raise ValueError("Event time ordering.")
    except (TypeError, ValueError):
        raise Denied(
            "finance_event_time",
            "Use a valid, ordered source time that is no later than receipt.",
            409,
        ) from None
    return now


def append(
    s: "WorkflowRuntime", team: str, subject: str, acr_id: str, body: DownstreamAppend
) -> DownstreamSnapshot:
    with finance.transaction(s):
        finance.authorize(s, team, subject, "submit")
        saved = finance.case(s, team, acr_id)
        finance.authorize(s, team, subject, "submit", saved["dossier"]["division"])
        key, fingerprint, prior_intent = finance.intent(s, team, subject, "event", acr_id, body)
        if prior_intent is not None:
            return DownstreamSnapshot.model_validate(finance.downstream_view(saved, prior_intent))
        identity = digest([acr_id, body.event_id])
        event_fingerprint = digest(body.model_dump(exclude={"request_key"}))
        prior_event = s.get("finance_event_identity", identity, team, required=False)
        fields = body.model_dump(exclude={"request_key", "event_id"})
        if prior_event is not None:
            if prior_event["fingerprint"] != event_fingerprint:
                raise _conflict()
            report = {
                **fields,
                "received_at": prior_event["received_at"],
                "generation": prior_event["generation"],
            }
        else:
            last = saved["downstream"]
            expected = 1 if last is None else last["sequence"] + 1
            if body.sequence < expected:
                raise _conflict()
            if body.sequence > expected:
                raise Denied(
                    "finance_event_gap",
                    "Earlier events are missing. Reconcile the saved status.",
                    409,
                )
            _can_report(s, team, saved, body)
            received_at = _receipt_time(s, body, last)
            report = {**fields, "received_at": received_at, "generation": saved["generation"]}
            events = _retained(s, team, acr_id, saved)
            events.append({"event_id": body.event_id, **report})
            s._insert(
                "finance_event_identity",
                identity,
                team,
                {
                    "fingerprint": event_fingerprint,
                    "received_at": received_at,
                    "generation": saved["generation"],
                },
            )
            finance.write(
                s, team, "finance_feed", acr_id, {"events": events[-MAX_DOWNSTREAM_EVENTS:]}
            )
            saved["downstream"] = report
            finance.write(s, team, "finance_case", acr_id, saved)
        snapshot = DownstreamSnapshot.model_validate(finance.downstream_view(saved, report))
        finance.save_intent(s, team, key, fingerprint, snapshot.model_dump())
        return snapshot


def page(
    s: "WorkflowRuntime", team: str, subject: str, acr_id: str, cursor: str | None, limit: int
) -> DownstreamPage:
    with s.lock:
        finance.authorize(s, team, subject, "read")
        saved = finance.case(s, team, acr_id)
        finance.authorize(s, team, subject, "read", saved["dossier"]["division"])
        try:
            position = (
                scoped_position(
                    s._event_key,
                    EVENT_SCOPE,
                    team,
                    acr_id,
                    cursor,
                    prior_keys=s._prior_event_keys,
                )
                if cursor is not None
                else None
            )
        except Denied:
            raise Denied("invalid_cursor", "Use a cursor issued for this case.", 422) from None
        retained = _retained(s, team, acr_id, saved)
        if not retained and position is None:
            return DownstreamPage(events=[], next_cursor=None, snapshot=None)
        if not retained or (position is not None and position > retained[-1]["sequence"]):
            raise Denied("invalid_cursor", "Use a cursor issued for this case.", 422)
        first = retained[0]["sequence"]
        if position is not None and position < first - 1:
            raise Denied(
                "finance_cursor_expired",
                "Read the current case snapshot, then restart at retained events.",
                410,
            )
        start = position - first + 1 if position is not None else 0
        events = retained[start : start + limit]
        boundary = events[-1]["sequence"] if events else position
        assert boundary is not None
        return DownstreamPage.model_validate(
            {
                "events": [finance.downstream_view(saved, event) for event in events],
                "next_cursor": scoped_cursor(s._event_key, EVENT_SCOPE, team, acr_id, boundary),
                "snapshot": finance.downstream_view(saved, saved["downstream"]),
            }
        )
