"""Who sees a request's content, a record of each read, and retention (lane 9H).

`06-SPECS.md` section 14 (ID-14, OBS-6, DA-04). Content is request content, a review packet,
evidence, an AI draft, an attachment or a saved result. It is shown to the person or calling
application that submitted the request, to a holder of `review` and to a holder of
`read_evidence`, and only within the reader's scope for that type. Everyone else with `read`
gets the run's outline: its steps, their statuses and times, the version used, the route, and
who decided and when. A refused read has its own code, `content_not_permitted`.

The decision is the shared contract's, `workflow_studio_server.interfaces.content_access`. This module
adds what the read routes need around it, so that every route, lane 9I's attachment route and
the Finance desk's drilldowns use one helper: `require_content` refuses a reader who is not
entitled and records each kind of content it is about to return. Three seams stay narrow:

- **Rights** come from `caller_for`, which reads today's role table and, in hosted mode, the
  rights of the current token. Lane 7C replaces its body; nothing else here reads rights.
- **Scope** is the read check each route already applies (the Finance division or the type's
  own read hook) before it calls `require_content`. Lane 7C's scope grants replace that check.
- **Deletion and its audit** belong to lane 7E's writer, `audit_retention.apply`, which
  verifies the selection against the cutoffs, captures the signed bindings of what goes,
  deletes and writes one chained retention event in the same transaction. This module only
  chooses. Without that writer, a configured retention refuses and deletes nothing: a raw
  delete would erase decision and result evidence that the audit chain still expects.

Access records are business records, not audit records. Each allowed read writes one before
the content is returned, so content is never shown when its read cannot be recorded.
"""

import hashlib
import hmac
import importlib
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args
from uuid import uuid4

from workflow_studio_sdk.models import Reason, RunStatus

from . import finance, reviews
from .contracts import Denied, Wire, digest
from .interfaces.access import Caller
from .interfaces.content_access import (
    CONTENT_NOT_PERMITTED,
    AccessRecord,
    ContentKind,
    RequestOwnership,
)
from .interfaces.content_access import may_read_content as _shared_may_read
from .interfaces.storage import PAGE_SIZE
from .store.journal import JournalQueries

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

__all__ = [
    "CONTENT_NOT_PERMITTED",
    "AccessRecord",
    "Caller",
    "ContentKind",
    "may_read_content",
    "require_content",
]

CONTENT_KINDS: tuple[str, ...] = get_args(ContentKind)
WHO_CAN_SEE = (
    "Only the person or application that submitted this request, a reviewer, or an auditor, "
    "each within their scope for this type, can see its content."
)
ACCESS_KIND = "access_record"
# A request ID for a Finance case read, which belongs to the case rather than to one run.
CASE_PREFIX = "case:"


class OutlineStep(Wire):
    sequence: int
    node_id: str
    label: str
    status: Literal["started", "completed", "blocked"]
    time: str
    outcome: str | None = None
    code: str | None = None


class OutlineDecision(Wire):
    status: Literal["pending", "approved", "rejected", "expired"]
    decided_by: str | None
    decided_at: str | None


class ContentNotice(Wire):
    # Whether this reader may open the content; the outline itself never holds it.
    visible: bool
    who: str


class RunOutline(Wire):
    """A run without its content (ID-14): steps, statuses and times, the version, the route
    each step took, and who decided and when."""

    id: str
    workflow_name: str
    release_id: str
    version: int
    release_digest: str
    status: RunStatus
    created_at: str
    finished_at: str | None
    reason: Reason | None
    steps: list[OutlineStep]
    decision: OutlineDecision | None
    content: ContentNotice


class AccessRecordView(Wire):
    reader: str
    request_id: str
    content: ContentKind
    read_at: str
    # For an attachment: which file was handed over, and the verified digest of its bytes.
    attachment_id: str | None = None
    bytes_digest: str | None = None


def may_read_content(caller: Caller, submitter: str | None) -> bool:
    """The shared decision, scope aside: the route has already applied the reader's scope."""
    # A request with no recorded submitter is nobody's own.
    owner = RequestOwnership(type_id="", submitter=submitter or "\x00", scope_value=None)
    return _shared_may_read(caller, owner, ())


def caller_for(
    service: "WorkflowRuntime", team: str, subject: str, token_rights: frozenset[str] | None = None
) -> Caller:
    """The reader and their current rights. Lane 7C replaces this body and nothing else.

    Today rights are the role table's record for the principal. In hosted mode the request's
    own roles bound them as well, so a stored right never lends a read more than the token
    carries.
    """
    record = service.get("principal", subject, team, required=False)
    rights = (
        frozenset(record.get("permissions", ()))
        if record and record.get("enabled")
        else frozenset()
    )
    if token_rights is not None:
        rights &= token_rights
    return Caller(subject, "person", rights)


def refused() -> Denied:
    return Denied(CONTENT_NOT_PERMITTED, WHO_CAN_SEE, 403)


def record_read(
    service: "WorkflowRuntime", team: str, reader: str, request_id: str, kind: ContentKind
) -> None:
    record = AccessRecord(reader, request_id, kind, service.clock())
    service.put(ACCESS_KIND, "acc_" + uuid4().hex, team, asdict(record))


def permit(caller: Caller, submitter: str | None) -> None:
    if not may_read_content(caller, submitter):
        raise refused()


def require_content(
    service: "WorkflowRuntime",
    team: str,
    caller: Caller,
    request_id: str,
    submitter: str | None,
    kinds: Iterable[ContentKind],
) -> None:
    """Refuse a reader who is not entitled; otherwise record each kind before it is shown.

    The one helper every content read uses, lane 9I's attachment route included. The caller
    returns the content only after this returns, so a read that cannot be recorded is never
    shown.
    """
    permit(caller, submitter)
    with service.lock:
        for kind in kinds:
            record_read(service, team, caller.object_id, request_id, kind)


def verified_digest(data: bytes, pinned_digest: str | None) -> str:
    """The digest of the decoded bytes about to be handed over, which must be the one pinned
    for that file. A file that does not match is withheld as not available."""
    handed = hashlib.sha256(data).hexdigest()
    if not pinned_digest or not hmac.compare_digest(handed, pinned_digest):
        raise Denied("attachment_not_available", "The attachment is not available.", 502)
    return handed


def record_attachment_read(
    service: "WorkflowRuntime",
    team: str,
    caller: Caller,
    request_id: str,
    submitter: str | None,
    *,
    attachment_id: str,
    pinned_digest: str | None,
    data: bytes,
) -> str:
    """Record, once, that this caller is being handed this file. Call it after the caller and
    the pin have been checked again, inside the write that ends the read. The record holds
    metadata only: who, which request, which file, when, and the verified digest."""
    handed = verified_digest(data, pinned_digest)
    permit(caller, submitter)
    record = asdict(AccessRecord(caller.object_id, request_id, "attachment", service.clock()))
    record.update(attachment_id=attachment_id, bytes_digest=handed)
    with service.lock:
        service.put(ACCESS_KIND, "acc_" + uuid4().hex, team, record)
    return handed


def receipt_kind(receipt: Mapping[str, Any]) -> ContentKind:
    """A receipt of a model's answer is an AI draft; every other receipt is evidence."""
    return "draft" if "model" in receipt else "evidence"


# Lane 9I records each attachment download as a business record of its own shape.
ATTACHMENT_ACCESS_KIND = "request_content_access"


def reads_of(service: "WorkflowRuntime", team: str, request_id: str) -> list[dict[str, Any]]:
    """The access records of one request, newest first, attachment downloads included.

    Read in full and filtered here: the store has no index for it until lane 7B2.
    """
    with service.lock:
        records = [
            record
            for key in service.keys(ACCESS_KIND, team, limit=_ALL)
            if (record := service.get(ACCESS_KIND, key, team))["request_id"] == request_id
        ]
        for key in service.keys(ATTACHMENT_ACCESS_KIND, team, limit=_ALL):
            download = service.get(ATTACHMENT_ACCESS_KIND, key, team)
            if download.get("run_id") == request_id:
                row = asdict(
                    AccessRecord(download["who"], request_id, "attachment", download["at"])
                )
                for name in ("attachment_id", "bytes_digest"):
                    if download.get(name):
                        row[name] = download[name]
                records.append(row)
    return sorted(records, key=lambda record: str(record["read_at"]), reverse=True)


_STEP_FIELDS = ("sequence", "node_id", "label", "status", "time", "outcome", "code")


def outline(service: "WorkflowRuntime", team: str, run_id: str, caller: Caller) -> dict[str, Any]:
    """The run without its content: what any reader with `read` in scope may see. It says
    whether this reader may open the content, so an interface need never be refused."""
    with service.lock:
        run = service.get("run", run_id, team)
        decision = None
        if run.get("_review_id"):
            saved = reviews.record(service, team, run["_review_id"])
            reviews.binding(service, team, run, saved)
            made = saved.get("decision") or {}
            decision = {
                "status": saved["status"],
                "decided_by": made.get("reviewer"),
                "decided_at": made.get("decided_at"),
            }
        return {
            "id": run["id"],
            "workflow_name": run["workflow_name"],
            "release_id": run["release_id"],
            "version": run["version"],
            "release_digest": run["release_digest"],
            "status": run["status"],
            "created_at": run["created_at"],
            "finished_at": run["finished_at"],
            "reason": run["reason"],
            "steps": [
                {name: step[name] for name in _STEP_FIELDS if step.get(name) is not None}
                for step in run["steps"]
            ],
            "decision": decision,
            "content": {
                "visible": may_read_content(caller, run.get("_submitter")),
                "who": WHO_CAN_SEE,
            },
        }


CASE_WRITER_KIND = "case_writer"


def record_case_writer(service: "WorkflowRuntime", team: str, acr_id: str, subject: str) -> None:
    """Remember who supplied a Finance case's source, a content-free business record. The
    case itself records no author."""
    with service.lock:
        saved = service.get(CASE_WRITER_KIND, acr_id, team, required=False) or {"writers": []}
        if subject not in saved["writers"]:
            service.put(
                CASE_WRITER_KIND, acr_id, team, {"writers": sorted({*saved["writers"], subject})}
            )


def case_submitters(service: "WorkflowRuntime", team: str, snapshot: Mapping[str, Any]) -> set[str]:
    """A Finance case's own people: whoever supplied its source, is assigned to it, or
    submitted one of its runs. Its content goes to them, to reviewers and to auditors."""
    people: set[str] = set()
    writers = service.get(CASE_WRITER_KIND, str(snapshot["acr_id"]), team, required=False)
    people.update(writers["writers"] if writers else ())
    assignment = snapshot.get("assignment") or {}
    if assignment.get("assignee"):
        people.add(str(assignment["assignee"]))
    runs = [snapshot.get("current_run")] + [row.get("run") for row in snapshot.get("history", [])]
    for item in runs:
        if not isinstance(item, Mapping) or not item.get("run_id"):
            continue
        run = service.get("run", str(item["run_id"]), team, required=False)
        if run is not None and run.get("_submitter"):
            people.add(str(run["_submitter"]))
    return people


def require_case(
    service: "WorkflowRuntime", team: str, caller: Caller, snapshot: Mapping[str, Any]
) -> None:
    """The Finance desk's case drilldown returns the dossier, which is request content."""
    with service.lock:
        entitled = caller.object_id in case_submitters(service, team, snapshot)
        if not entitled and not may_read_content(caller, None):
            raise refused()
        record_read(
            service, team, caller.object_id, CASE_PREFIX + str(snapshot["acr_id"]), "request"
        )


# Retention (DA-04) ------------------------------------------------------------------------

RETENTION_SETTINGS = {
    "requests": "STUDIO_RETENTION_REQUESTS_DAYS",
    "access_records": "STUDIO_RETENTION_ACCESS_RECORDS_DAYS",
    "deleted_drafts": "STUDIO_RETENTION_DELETED_DRAFTS_DAYS",
}
# The names lane 7E's recording gives a system action: actor `studio`, kind `system`, and the
# action `retention`, which needs no authority record of its own.
RETENTION_ACTOR = "studio"
RETENTION_ACTION = "retention"
REQUEST_RETAINED = "request_retained"
_STATE_KIND = "retention_state"
_FINISHED = frozenset({"completed", "blocked", "rejected"})
_ALL = 1_000_000_000


class ApplyRetention(Protocol):
    """Lane 7E's `audit_retention.apply`: delete exactly `deleted` and audit it, in the open
    transaction. `deleted` maps each class to the IDs to delete; `requests` lists run IDs,
    each family's children included."""

    def __call__(
        self,
        service: "WorkflowRuntime",
        team: str,
        deleted: Mapping[str, list[str]],
        *,
        now: datetime,
        requests: timedelta | None,
        access_records: timedelta | None,
        deleted_drafts: timedelta | None,
    ) -> Any: ...


@dataclass(frozen=True)
class RetentionPolicy:
    """A period for each class. A class with no period is never deleted."""

    requests: timedelta | None = None
    access_records: timedelta | None = None
    deleted_drafts: timedelta | None = None

    def any(self) -> bool:
        return any(period is not None for period in asdict(self).values())


@dataclass(frozen=True)
class RetentionReport:
    counts: dict[str, int]
    ids_digest: str
    deleted: dict[str, list[str]] = field(repr=False)
    more: bool = False


def retention_policy(environ: Mapping[str, str]) -> RetentionPolicy:
    """Read each period as a whole number of days. A malformed value stops the start and its
    message names the setting, never the value (`06-SPECS.md` section 1)."""
    periods: dict[str, timedelta] = {}
    for name, setting in RETENTION_SETTINGS.items():
        raw = environ.get(setting)
        if raw is None:
            continue
        if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
            raise ValueError(f"{setting} must be a whole number of days, at least 1.")
        periods[name] = timedelta(days=int(raw))
    return RetentionPolicy(**periods)


def _moment(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _before(value: Any, cutoff: datetime) -> bool:
    """True only for a readable time before the cutoff; an unreadable one is kept."""
    moment = _moment(value)
    return moment is not None and moment < cutoff


def _expired_runs(
    service: "WorkflowRuntime", team: str, cutoff: datetime, keys: Iterable[str]
) -> list[str]:
    expired = []
    for key in keys:
        try:
            run = service.get("run", key, team)
        except Denied:
            # A record that cannot be verified is left for investigation, never removed.
            continue
        # No workflow embeds another (BU-06), so a run that names a parent or children is not
        # one this build made and is left for investigation. The Finance desk's runs keep
        # their records until lane 9F removes the desk; the writer refuses them.
        if (
            run.get("_finance")
            or run.get("_parent")
            or run.get("_children")
            or run.get("_child_intents")
            or run.get("status") not in _FINISHED
        ):
            continue
        if run.get("id") == key and _before(run.get("finished_at"), cutoff):
            expired.append(key)
    return expired


def _lane_7e_writer() -> Any:
    """Lane 7E's writer verifies the family against the cutoffs, captures the signed
    bindings of what goes, deletes and writes one chained event. Where it exists it is the
    writer; it is looked up by name so this module does not depend on its lane."""
    try:
        return importlib.import_module(f"{__package__}.audit_retention").apply
    except ImportError:
        return None


_writer: Any = _lane_7e_writer()


RETENTION_UNAVAILABLE = "retention_writer_unavailable"


def writer_available() -> bool:
    return _writer is not None


def default_writer() -> ApplyRetention:
    """Lane 7E's writer; a configured retention refuses without it."""
    if _writer is None:
        raise Denied(
            RETENTION_UNAVAILABLE,
            "Retention needs the audited retention writer, which this build does not have. "
            "Nothing was deleted.",
            503,
        )
    writer: ApplyRetention = _writer
    return writer


def _ids_digest(deleted: Mapping[str, list[str]]) -> str:
    return digest({name: sorted(deleted.get(name, ())) for name in RETENTION_SETTINGS})


def _discover(
    service: "WorkflowRuntime",
    team: str,
    policy: RetentionPolicy,
    moment: datetime,
    state: dict[str, Any],
    budget: int,
) -> tuple[dict[str, list[str]], dict[str, Any] | None]:
    """Spend the budget on examined rows, even when none of them are eligible."""
    from . import audit_retention
    from .pricing_v2 import admission as pricing

    selected: dict[str, list[str]] = {name: [] for name in RETENTION_SETTINGS}
    kinds: list[str] = []
    if policy.requests is not None:
        kinds.extend(("run", pricing.RUNS))
    if policy.access_records is not None:
        kinds.extend((ACCESS_KIND, ATTACHMENT_ACCESS_KIND))
    # No workflow deletion operation exists, so there are no eligible deleted drafts.
    cursor = state.get("cursor")
    start = kinds.index(state["kind"]) if state else 0
    for kind in kinds[start:]:
        if not budget:
            return selected, {"kind": kind, "cursor": None}
        if kind in ("run", pricing.RUNS) and isinstance(service.store, JournalQueries):
            page = service.store.retention_candidates(kind, team, cursor=cursor, limit=budget)
        else:
            page = service.store.list_page(kind, team, cursor=cursor, limit=budget)
        budget -= len(page.keys)
        if kind in ("run", pricing.RUNS):
            assert policy.requests is not None
            cutoff = moment - policy.requests
            if kind == "run":
                selected["requests"].extend(_expired_runs(service, team, cutoff, page.keys))
            else:
                selected["requests"].extend(
                    audit_retention.pricing_due(service, team, cutoff, page.keys)
                )
        else:
            assert policy.access_records is not None
            field = "read_at" if kind == ACCESS_KIND else "at"
            for key in page.keys:
                record = service.get(kind, key, team, required=False)
                if record is not None and _before(
                    record.get(field), moment - policy.access_records
                ):
                    selected["access_records"].append(key)
        if page.cursor is not None:
            return selected, {"kind": kind, "cursor": page.cursor}
        cursor = None
    return selected, None


def _retention_batch(
    service: "WorkflowRuntime",
    team: str,
    policy: RetentionPolicy,
    *,
    now: str | None,
    apply: ApplyRetention | None,
    batch_size: int,
    daily: bool,
) -> RetentionReport | None:
    if not policy.any():
        return None
    if type(batch_size) is not int or not 1 <= batch_size <= PAGE_SIZE:
        raise ValueError(f"Choose a retention batch of 1 to {PAGE_SIZE} rows.")
    moment = _moment(now or service.clock())
    if moment is None:
        raise ValueError("The retention time is not a time.")
    checked_at = moment
    state_key = "daily_progress" if daily else "manual"
    settings = digest({name: str(value) for name, value in asdict(policy).items()})
    with service.lock:
        # UAT-3 only understands daily.last_run. Keep its throttle unchanged until
        # the final page commits, so rollback during a sweep never disables the job.
        marker = service.get(_STATE_KIND, "daily", team, required=False) if daily else None
        last_run = marker.get("last_run") if marker else None
        if last_run is not None and not _before(last_run, moment - timedelta(days=1)):
            return None
        saved = service.get(_STATE_KIND, state_key, team, required=False)
        writer = apply or default_writer()
        # Pin a sweep's cutoffs across restarts. A policy change must re-evaluate
        # the selection from the beginning under the new periods.
        # An intervening legacy sweep also resets the cursor and the pinned cutoff.
        state = (
            saved
            if saved and saved.get("policy") == settings and saved.get("last_run") == last_run
            else {}
        )
        if state:
            moment = datetime.fromisoformat(state["started"])

    from . import audit_retention

    with audit_retention.batch(
        service, team, writer, requests=policy.requests is not None, continuation=bool(state)
    ) as (tx, commit):
        if tx.get(_STATE_KIND, state_key, team, required=False) != saved or (
            daily and tx.get(_STATE_KIND, "daily", team, required=False) != marker
        ):
            raise Denied("retention_ineligible", "The retention cursor has changed.", 409)
        deleted, progress = _discover(service, team, policy, moment, state, batch_size)
        for ids in deleted.values():
            ids.sort()
        entry = commit(
            service,
            team,
            deleted,
            now=moment,
            requests=policy.requests,
            access_records=policy.access_records,
            deleted_drafts=policy.deleted_drafts,
        )
        _record_retention(service, team, deleted, entry)
        # An interruption before the event and all its proofs commit cannot
        # move the cursor. The daily throttle starts only on the final page.
        if progress:
            tx.put(
                _STATE_KIND,
                state_key,
                team,
                {
                    **progress,
                    "started": moment.isoformat(),
                    "policy": settings,
                    "last_run": last_run,
                },
            )
        else:
            if daily:
                tx.put(_STATE_KIND, "daily", team, {"last_run": checked_at.isoformat()})
            if saved:
                tx.delete(_STATE_KIND, state_key, team)
    counts = {name: len(ids) for name, ids in deleted.items()}
    return RetentionReport(counts, _ids_digest(deleted), deleted, progress is not None)


def run_retention(
    service: "WorkflowRuntime",
    team: str,
    policy: RetentionPolicy,
    *,
    now: str | None = None,
    apply: ApplyRetention | None = None,
    batch_size: int = PAGE_SIZE,
) -> RetentionReport | None:
    """Run one audited batch. Repeat while the report says more rows remain."""
    return _retention_batch(
        service, team, policy, now=now, apply=apply, batch_size=batch_size, daily=False
    )


def retention_due(
    service: "WorkflowRuntime",
    team: str,
    policy: RetentionPolicy,
    *,
    now: str | None = None,
    apply: ApplyRetention | None = None,
    batch_size: int = PAGE_SIZE,
) -> RetentionReport | None:
    """Run one daily task batch, resuming unfinished work on the next check."""
    return _retention_batch(
        service, team, policy, now=now, apply=apply, batch_size=batch_size, daily=True
    )


RETAINED_KIND = "request_retained"
SWEEP_KIND = "retention_sweep"


def _sweep_key(sequence: int) -> str:
    return f"seq_{sequence:019d}"


def _record_retention(
    service: "WorkflowRuntime", team: str, deleted: Mapping[str, list[str]], entry: Any
) -> None:
    """Leave signed, content-free proof that these runs were retained, in the writer's
    transaction: the sweep's selection under the sequence of its chained retention event,
    and one pointer to it for each run. A missing run is called retained only on this
    proof; without it, it is a fault (`retention_proven`)."""
    sequence = entry.get("sequence") if isinstance(entry, Mapping) else None
    if (
        type(sequence) is not int
        or sequence < 1
        or entry.get("action") != RETENTION_ACTION
        or entry.get("actor") != RETENTION_ACTOR
        or entry.get("actor_kind") != "system"
        or entry.get("digest") != _ids_digest(deleted)
        or service.audit_chain.entries(team, sequence - 1, 1) != [entry]
    ):
        raise Denied(
            RETENTION_UNAVAILABLE, "The retention writer gave no audit event to prove.", 503
        )
    if not deleted["requests"]:
        return
    selection = {name: list(deleted.get(name, ())) for name in RETENTION_SETTINGS}
    finance.write(
        service,
        team,
        SWEEP_KIND,
        _sweep_key(sequence),
        {"sequence": sequence, "selection": selection},
    )
    for run_id in selection["requests"]:
        finance.write(
            service, team, RETAINED_KIND, run_id, {"run_id": run_id, "retention_sequence": sequence}
        )


def retention_proven(service: "WorkflowRuntime", team: str, run_id: str) -> bool:
    """True only when this run's signed pointer names a signed sweep that lists it and whose
    selection is exactly the one its chained retention event recorded. A record that fails
    its signature, or any mismatch, proves nothing."""
    try:
        proof = service.get(RETAINED_KIND, run_id, team, required=False)
        if proof is None or proof.get("run_id") != run_id:
            return False
        sequence = proof.get("retention_sequence")
        if type(sequence) is not int or sequence < 1:
            return False
        sweep = service.get(SWEEP_KIND, _sweep_key(sequence), team, required=False)
        if sweep is None or sweep.get("sequence") != sequence:
            return False
        selection = sweep.get("selection")
        if not isinstance(selection, Mapping) or run_id not in selection.get("requests", ()):
            return False
        found = service.audit_chain.entries(team, sequence - 1, 1)
    except (Denied, KeyError, TypeError, ValueError, AttributeError):
        return False
    if not found:
        return False
    event = found[0]
    return bool(
        event.get("sequence") == sequence
        and event.get("action") == RETENTION_ACTION
        and event.get("digest") == digest(dict(selection))
    )


def settled_request(service: "WorkflowRuntime", team: str, run_id: str) -> Denied:
    """The answer for a signed request whose run is gone: retained on proof, else a fault."""
    if retention_proven(service, team, run_id):
        return retained_request()
    return Denied("request_integrity", "The saved request failed its integrity check.", 409)


def retained_request() -> Denied:
    return Denied(
        REQUEST_RETAINED,
        "This request was removed at the end of its retention period. Its key cannot be used "
        "again; send a new request with a new key.",
        409,
    )
