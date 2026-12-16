"""When a review must be decided, and whether a decision submitted now would be accepted.

Reads only. The deadlines mirror the checks a decision passes through: the packet expiry in
`reviews.live`, source freshness in `freshness.check`, and for the pricing review the
source watermark limits that `finance.eligible` applies.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from workflow_studio_sdk.origins import DETERMINISTIC_CONNECTIONS

from . import finance, finance_domain, governance, reviews, versions
from .contracts import Denied, Operation, digest

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

Blocker = Literal["not_pending", "release_inactive", "review_expired", "evidence_stale"]
# The earliest and latest moments at which the evidence is still acceptable; None if unbounded.
Window = tuple[datetime | None, datetime | None]


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _earliest(*moments: datetime | None) -> datetime | None:
    known = [moment for moment in moments if moment is not None]
    return min(known) if known else None


def _latest(*moments: datetime | None) -> datetime | None:
    known = [moment for moment in moments if moment is not None]
    return max(known) if known else None


def _join(first: Window, second: Window) -> Window:
    return _latest(first[0], second[0]), _earliest(first[1], second[1])


def _source_window(
    s: "WorkflowRuntime",
    team: str,
    run: dict[str, Any],
    limit: int,
    receipt_ids: list[str] | None = None,
) -> Window:
    """When each pinned source observation is neither in the future nor too old."""
    operations = s.release(team, run["release_id"])["material"]["operations"]
    window: Window = (None, None)
    for receipt_id in receipt_ids if receipt_ids is not None else run["receipts"].values():
        receipt = s.receipt(team, run["id"], receipt_id)
        operation = operations.get(receipt["operation_id"])
        if operation is None:
            continue
        if Operation.model_validate(operation).connection not in DETERMINISTIC_CONNECTIONS:
            continue
        pinned = s.get("receipt_source", receipt_id, team, required=False)
        if pinned is None or pinned.get("receipt_digest") != digest(receipt):
            # The decision is refused as unverified, so no window can be established.
            raise Denied("review_source_unverified", "The source observation is not verified.", 409)
        as_of = _time(pinned["as_of"])
        window = _join(window, (as_of, as_of + timedelta(seconds=limit)))
    return window


def evidence_window(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], packet: dict[str, Any]
) -> Window:
    """Raises `Denied` when the evidence the window depends on cannot be verified."""
    window: Window = (None, None)
    if finance.protected_id(packet["workflow_id"]) or run.get("_finance"):
        as_of = _time(finance.bound(run)["source_as_of"])
        window = (as_of, as_of + timedelta(seconds=finance_domain._MAX_AGE))
    if not run.get("_finance"):
        limit = min(packet["evidence_max_age_seconds"], s.review_policy.evidence_max_age_seconds)
        window = _join(window, _source_window(s, team, run, limit, list(packet["receipt_digests"])))
    return window


def expiry(s: "WorkflowRuntime", packet: dict[str, Any]) -> datetime:
    return min(
        _time(packet["expires_at"]),
        _time(packet["created_at"]) + timedelta(seconds=s.review_policy.expires_after_seconds),
    )


def schedule_refresh(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], packet: dict[str, Any]
) -> None:
    """Set the indexed hint at pause and after every successful renewal.

    Evidence is valid through its last microsecond. A deadline or a retired release
    can always close the run sooner. Older rows without this hint are due immediately.
    """
    from .store.due import stamp

    run["_review_expires_at"] = stamp(expiry(s, packet))
    run.pop("_refresh_retries", None)
    run["_refresh_at"] = "9999"
    if not run.get("_finance"):
        _, until = evidence_window(s, team, run, packet)
        if until is not None:
            run["_refresh_at"] = stamp(until + timedelta(microseconds=1))


@contextmanager
def _clock_held_at(s: "WorkflowRuntime", moment: str) -> Iterator[None]:
    """Every check that reads the service clock sees `moment` until the block ends.

    Holds the service lock, so no state-changing operation that takes the lock can observe
    the pinned value. A read outside the lock during the block sees `moment`, which is at most
    the duration of the block earlier than the real time.
    """
    with s.lock:
        previous: Callable[[], str] | None = vars(s).get("clock")
        s.clock = lambda: moment
        try:
            yield
        finally:
            if previous is not None:
                s.clock = previous
            else:
                delattr(s, "clock")


def entry(s: "WorkflowRuntime", team: str, review: dict[str, Any]) -> dict[str, Any]:
    """Describe one review at one moment of the server clock.

    The caller has already authorized the read. Anything the entry needs that cannot be
    verified leaves its field null and the entry undecidable without a named blocker; the
    entry itself is always returned.
    """
    with s.lock:
        checked_at = s.clock()
        with _clock_held_at(s, checked_at):
            try:
                return _describe(s, team, review, checked_at)
            except (KeyError, TypeError, ValueError, AttributeError):
                # A stored record that lacks what a description needs.
                packet = review["packet"]
                return {
                    "review_id": packet["id"],
                    "run_id": packet["run_id"],
                    "status": review["status"],
                    "release_status": None,
                    "expires_at": packet["expires_at"],
                    "evidence_valid_until": None,
                    "decide_by": None,
                    "can_decide": False,
                    "blocker": None,
                    "checked_at": checked_at,
                }


def _describe(
    s: "WorkflowRuntime", team: str, review: dict[str, Any], checked_at: str
) -> dict[str, Any]:
    now = _time(checked_at)
    packet = review["packet"]
    expires = expiry(s, packet)
    verified = True
    run: dict[str, Any] | None = None
    release_status: str | None = None
    window: Window | None = None
    try:
        run = s.get("run", packet["run_id"], team)
    except Denied:
        verified = False
    if run is not None:
        try:
            release_status = governance.state(s, team, run["release_id"])["status"]
        except Denied:
            verified = False
        try:
            window = evidence_window(s, team, run, packet)
        except Denied:
            verified = False
    pending = (
        None
        if run is None
        else review["status"] == "pending"
        and not review["decision"]
        and run["status"] == "awaiting_review"
    )
    blocker: Blocker | None = None
    if verified and window is not None:
        not_before, valid_until = window
        if not pending:
            blocker = "not_pending"
        elif release_status != "active" and not (
            run is not None and versions.in_grace(s, governance.state(s, team, run["release_id"]))
        ):
            blocker = "release_inactive"
        elif now >= expires:
            blocker = "review_expired"
        elif (valid_until is not None and now > valid_until) or (
            not_before is not None and now < not_before
        ):
            blocker = "evidence_stale"
    can_decide = verified and blocker is None
    if can_decide and run is not None:
        # Any other check a decision runs, apart from who the reviewer is.
        try:
            reviews.live(s, team, run, review)
        except Denied:
            can_decide = False
    if not can_decide and blocker is None:
        # Refused for a reason this entry does not name, so it states no deadline either.
        window = None
    valid_until = window[1] if window is not None else None
    decide_by = _earliest(expires, valid_until) if pending is True and window is not None else None
    return {
        "review_id": packet["id"],
        "run_id": packet["run_id"],
        "status": review["status"],
        "release_status": release_status,
        "expires_at": packet["expires_at"],
        "evidence_valid_until": valid_until.isoformat() if valid_until else None,
        "decide_by": decide_by.isoformat() if decide_by else None,
        "can_decide": can_decide,
        "blocker": blocker,
        "checked_at": checked_at,
    }
