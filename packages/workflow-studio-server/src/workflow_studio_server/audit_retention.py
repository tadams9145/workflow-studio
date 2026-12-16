"""Apply an eligible retention selection and record its authority deletions atomically."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import recording, reviews
from .contracts import Denied, digest
from .store.audit import Entry
from .store.journal import AuditRevision, JournalQueries

if TYPE_CHECKING:
    from .content_access import ApplyRetention
    from .interfaces.storage import WriteTransaction
    from .runtime import WorkflowRuntime

# A decorating writer can call apply() inside the checked batch. It can reuse
# that verification only in its own context and before modifying any checked row.
_DELEGATION: ContextVar[tuple[object, str, bool, AuditRevision] | None] = ContextVar(
    "retention_delegation", default=None
)
_CLASSES = ("requests", "access_records", "deleted_drafts")
# Lane 9I's business record of an attachment download (attachment_reviews.ACCESS).
ATTACHMENT_ACCESS = "request_content_access"
_TERMINAL = frozenset({"completed", "blocked", "rejected"})


def _ineligible() -> Denied:
    return Denied("retention_ineligible", "The retention selection could not be verified.", 409)


def _before(value: Any, cutoff: datetime) -> bool:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return False
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)) < cutoff


def _run_family(
    s: "WorkflowRuntime", team: str, ids: Sequence[str], cutoff: datetime
) -> dict[str, dict[str, Any]]:
    runs = {key: s.get("run", key, team, required=False) for key in ids}
    eligible = {}
    for key, run in runs.items():
        if (
            run is None
            or run.get("id") != key
            or run.get("team") != team
            or run.get("_finance")
            or run.get("status") not in _TERMINAL
            or not _before(run.get("finished_at"), cutoff)
        ):
            raise _ineligible()
        eligible[key] = run

    # No workflow embeds another (BU-06), so every run stands alone. A run that still names a
    # parent or children is not one this build made, and it is kept for investigation.
    if any(
        run.get("_parent") or run.get("_children") or run.get("_child_intents")
        for run in eligible.values()
    ):
        raise _ineligible()
    return eligible


def _request_documents(
    s: "WorkflowRuntime", team: str, runs: Mapping[str, dict[str, Any]]
) -> set[tuple[str, str]]:
    documents = set()
    for key, run in runs.items():
        documents.update({("run", key), ("checkpoint_head", key)})
        for receipt_id in run["receipts"].values():
            receipt = s.receipt(team, key, receipt_id)
            source = s.get("receipt_source", receipt_id, team, required=False)
            if source is not None and source.get("receipt_digest") != digest(receipt):
                raise _ineligible()
            documents.update({("receipt", receipt_id), ("receipt_source", receipt_id)})
        if review_id := run.get("_review_id"):
            review = reviews.record(s, team, review_id)
            reviews.binding(s, team, run, review)
            documents.add(("review", review_id))
    return documents


def pricing_due(
    s: "WorkflowRuntime", team: str, cutoff: datetime, keys: Iterable[str]
) -> Iterator[str]:
    """Check one page using pricing's close, expiry and decision times."""
    from .pricing_v2 import admission as v2

    for key in keys:
        try:
            run = s.get(v2.RUNS, key, team)
            if run.get("id") != key:
                continue
            run = v2._expire(s, team, run)
        except Denied:
            continue
        moment = v2.finished_at(s, run)
        if run["status"] in v2.TERMINAL and moment is not None and moment < cutoff:
            yield key


def pricing_documents(
    s: "WorkflowRuntime", team: str, run_ids: Iterable[str], cutoff: datetime
) -> Iterator[tuple[str, str]]:
    """Recheck eligibility and stream all bound downloads, including interrupted calls."""
    from .pricing_v2 import admission as v2
    from .pricing_v2.operations import retention_documents

    for key in run_ids:
        run = s.get(v2.RUNS, key, team, required=False)
        moment = v2.finished_at(s, run) if run is not None else None
        if (
            run is None
            or run.get("id") != key
            or run.get("status") not in v2.TERMINAL
            or moment is None
            or not moment < cutoff
        ):
            raise _ineligible()
        yield v2.RUNS, key
        yield from retention_documents(s, team, key)
        for kind in (v2.RESULTS, v2.PINS):
            if s.get(kind, key, team, required=False) is not None:
                yield kind, key
        for kind in (v2.DOWNLOAD_INTENTS, v2.DOWNLOAD_RECEIPTS):
            for call in s.store.related_keys(kind, team, key):
                yield kind, call


def _queries(s: "WorkflowRuntime") -> JournalQueries:
    if not isinstance(s.store, JournalQueries):
        raise _ineligible()
    return s.store


@contextmanager
def batch(
    s: "WorkflowRuntime",
    team: str,
    writer: "ApplyRetention",
    *,
    requests: bool,
    continuation: bool,
) -> Iterator[tuple["WriteTransaction", "ApplyRetention"]]:
    """Verify outside the business transaction, then fence the exact state at commit.

    Each sweep verifies its entire journal, authority and dependent bindings once.
    Only consecutive, successfully committed pages on the same writer can reuse
    that check. An intervening change, restart or lost witness forces a fresh check.
    """
    chain = s.audit_chain
    queries = _queries(s)
    delegated = _DELEGATION.get()
    if writer is apply and delegated is not None and delegated[:3] == (s, team, requests):
        with s.lock:
            if delegated[3] != queries.retention_revision(team, writing=True):
                raise Denied("retention_audit_unverified", "The checked store changed.", 409)
            with s.store.write() as tx:
                yield tx, _write_selection
        return
    for scan in chain.scans(team, continuation=continuation, requests=requests):
        if requests and scan.report is not None and scan.report["status"] == "ok":
            try:
                queries.verify_retention_bindings(team)
            except Denied:
                # A legitimate deletion can race a page read. Only treat the
                # observation as a fault if it still describes this workspace.
                with s.lock:
                    if not chain.scan_current(team, scan):
                        continue
                raise
        with s.lock:
            if not chain.scan_current(team, scan):
                continue
            with s.store.write() as tx:
                if scan.revision != queries.retention_revision(team, writing=True):
                    raise Denied("retention_audit_unverified", "The checked store changed.", 409)
                if scan.report is not None:
                    chain.confirm_retention(team, scan.report)
                chain.retention_revisions.pop(team, None)
                if writer is not apply:
                    token = _DELEGATION.set((s, team, requests, scan.revision))
                    try:
                        yield tx, writer
                    finally:
                        _DELEGATION.reset(token)
                    return
                yield tx, _write_selection
                successor = queries.retention_revision(team, writing=True)
            if successor is not None:
                chain.retention_revisions[team] = (successor, requests)
            return
    raise Denied("retention_audit_unverified", "The checked store changed. Retry the batch.", 409)


def apply(
    service: "WorkflowRuntime",
    team: str,
    deleted: Mapping[str, Sequence[str]],
    *,
    now: datetime,
    requests: timedelta | None,
    access_records: timedelta | None,
    deleted_drafts: timedelta | None = None,
) -> Entry | None:
    """Check a direct selection or join the scheduler's preflighted transaction."""
    if all(period is None for period in (requests, access_records, deleted_drafts)):
        return None
    with batch(service, team, apply, requests=requests is not None, continuation=False):
        return _write_selection(
            service,
            team,
            deleted,
            now=now,
            requests=requests,
            access_records=access_records,
            deleted_drafts=deleted_drafts,
        )


def _write_selection(
    service: "WorkflowRuntime",
    team: str,
    deleted: Mapping[str, Sequence[str]],
    *,
    now: datetime,
    requests: timedelta | None,
    access_records: timedelta | None,
    deleted_drafts: timedelta | None = None,
) -> Entry | None:
    """Revalidate the selection in the deletion transaction after the full preflight."""
    periods = (requests, access_records, deleted_drafts)
    selected = {name: sorted(deleted.get(name, ())) for name in _CLASSES}
    if (
        now.utcoffset() is None
        or set(deleted) - set(_CLASSES)
        or selected["deleted_drafts"]  # Workflows have no deletion operation yet.
        or any(
            (ids and period is None)
            or (period is not None and period <= timedelta())
            or len(ids) != len(set(ids))
            for ids, period in zip(selected.values(), periods, strict=True)
        )
    ):
        raise _ineligible()
    if all(period is None for period in periods):
        return None

    with service.store.write() as tx:
        from .pricing_v2 import admission as v2

        # A pricing v2 run lives in its own store and is checked by its own rules.
        v2_ids = {k for k in selected["requests"] if service.get(v2.RUNS, k, team, required=False)}
        if any(service.get("run", key, team, required=False) is not None for key in v2_ids):
            raise _ineligible()
        ordinary = [k for k in selected["requests"] if k not in v2_ids]
        runs = _run_family(service, team, ordinary, now - requests) if requests else {}
        documents = _request_documents(service, team, runs)
        for run_id in runs:
            for key in service.store.related_keys("request", team, run_id):
                # Keep the content-free request and request_owner as consumed keys.
                if service.get("type_request", key, team, required=False) is not None:
                    tx.delete("type_request", key, team)
        if requests is not None:
            for kind, key in pricing_documents(service, team, sorted(v2_ids), now - requests):
                if kind in recording.RETENTION_AUTHORITY_KINDS:
                    documents.add((kind, key))
                else:
                    tx.delete(kind, key, team)
        if access_records is not None:
            cutoff = now - access_records
            for key in selected["access_records"]:
                # Lane 9H's records of reads, and lane 9I's of attachment downloads.
                record = service.get("access_record", key, team, required=False)
                kind, moment = "access_record", (record or {}).get("read_at")
                attachment = service.get(ATTACHMENT_ACCESS, key, team, required=False)
                if record is not None and attachment is not None:
                    raise _ineligible()
                if record is None:
                    record = attachment
                    kind, moment = ATTACHMENT_ACCESS, (record or {}).get("at")
                if record is None or not _before(moment, cutoff):
                    raise _ineligible()
                documents.add((kind, key))

        proofs = []
        for kind, key in sorted(documents):
            if kind in recording.RETENTION_AUTHORITY_KINDS:
                signed = service.store.signed(kind, key, team)
                if signed is None:
                    raise _ineligible()
                body, _, sequence = signed
                if recording.authority(kind, body):
                    proofs.append(
                        recording.retention_proof(
                            kind, key, sequence, recording.authority_digest(kind, body)
                        )
                    )
            tx.delete(kind, key, team)
        for run_id in runs:
            service.store.delete_checkpoints(team, run_id)

        target = ";".join(f"{name}={len(ids)}" for name, ids in selected.items())
        return recording.change(
            service,
            team,
            "studio",
            "retention",
            "retention",
            target,
            digest(selected),
            actor_kind="system",
            retention_proofs=sorted(proofs) or None,
            time=now.isoformat(),
        )
