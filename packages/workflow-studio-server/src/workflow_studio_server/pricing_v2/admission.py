"""Admission by source request ID, for types that read a source (lane 9B; AR-06, ID-18, BU-19).

``submit`` records the request under the caller and key and answers at once with a reference.
The worker then calls ``PricingAdmitter.admit``, which implements the shared ``Admitter``:

1. it reads the request, its raiser and its agreement (reads 2, 14 and 9);
2. it refuses with ``request_not_available`` if the record does not exist, the source
   refuses, or the submitter's scope does not cover the agreement's division;
3. it makes no second run for an open or approved run of the same record and resubmission:
   it answers with that run when the submitter may read its content, and refuses when not;
4. otherwise it admits the request and runs it to review.

Scope is lane 7C's scope grants (``scope_grants``), and in hosted header sign-in the one fixed
division everyone holds there. Who may read content, and the record of each read, are lane 9H's
(``content_access``): a reader needs the entitlement and the scope, and every allowed read is
recorded before the content is returned.
"""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from .. import (
    attachment_reviews,
    callers,
    content_access,
    finance,
    recording,
    reviews,
    scope_grants,
)
from ..api_limits import check_queue
from ..broker.attachment_operations import Profile
from ..broker.attachments import AttachmentBroker, Download
from ..broker.pricing_source import AttachmentInfo, attachment_digest
from ..contracts import Denied, digest
from ..interfaces import broker as broker_contract
from ..interfaces.access import UNREGISTERED_APPLICATION, ScopeGrant, scope_covers
from ..interfaces.admission import (
    REQUEST_NOT_AVAILABLE,
    AdmissionOutcome,
    Admitted,
    Admitter,
    PendingAdmission,
    Refused,
)
from ..interfaces.broker import BrokerClient, DataMark
from . import pack, packet, releases, source
from . import scheduling as jobs
from .broker import InProcessPricingBroker, ModelSetting
from .models import DecisionEligibility, RefusalCode
from .operations import (
    EvidenceExpired,
    Operations,
    Revoked,
    close_generation,
    receipt_proof,
    receipts_verified,
)
from .pipeline import (
    RETRIED,
    Calls,
    CallsExtractor,
    Checker,
    Extractor,
    LocalExtractor,
    SourceHeld,
    admission_reads,
    read_snapshot,
    run_review,
)
from .source import PricingSource

PENDING = "pricing_v2_admission"
SENT = "pricing_v2_sent"
RECORDS = "pricing_v2_record"
RUNS = recording.PRICING_V2_RUN
RESULTS = recording.PRICING_V2_RESULT
PINS = "pricing_v2_attachment_pin"
CLAIMS = jobs.JOBS
CLAIM_SECONDS = jobs.CLAIM_SECONDS
IN_PROGRESS = jobs.IN_PROGRESS
_claim = jobs.claim
_owns = jobs.owns
_release = jobs.release

NOT_AVAILABLE_MESSAGE = "This request is not available."
# A run in one of these states is the record's one run (section 8, admission step 3).
OPEN_OR_APPROVED = frozenset({"queued", "in_review", "held", "approved"})
# The synthetic scope each local fixture person starts with, granted by the release owner
# (06-SPECS 3.6: locally the fixture people come with fixture scopes). Everyone who reads
# needs it to see the type's requests at all; what a person may read of a request's content
# is still decided by their role (lane 9H), so the analyst, release owner and rule owner read
# a run's outline and nothing of its content.
LOCAL_SCOPES = {
    "requester": ("SYN-MERCURY",),
    "reviewer": ("SYN-MERCURY",),
    "developer": ("SYN-MERCURY",),
    "analyst": ("SYN-MERCURY",),
    "release-owner": ("SYN-MERCURY",),
    "rule-owner": ("SYN-MERCURY",),
}
LOCAL_GRANTOR = "release-owner"


def _limits(s: Any, run: dict[str, Any]) -> tuple[int, int]:
    return source.review_limits(s, run["release"])


def _retired_out(s: Any, team: str, run: dict[str, Any]) -> bool:
    """True when the run's version is retired and lets no waiting request be decided (BU-10).

    That is a version retired while suspended, or retired from active once its window has
    passed. A version only suspended keeps its reviews waiting, so a restoration can resume
    them. A governance record that cannot be read closes nothing; decisions are refused then.
    """
    if getattr(s, "_private_case", False):
        return False
    from .. import governance, versions

    try:
        record = governance.state(s, team, run["release"]["release_id"])
    except (Denied, KeyError, TypeError):
        return False
    return bool(record["status"] == "retired" and not versions.in_grace(s, record))


def _expire(s: Any, team: str, run: dict[str, Any]) -> dict[str, Any]:
    if not run.get("created_at") or run["status"] != "in_review":
        return run
    if _retired_out(s, team, run):
        run = {**run, "status": "closed", "closed": {"reason": "release_retired", "at": s.clock()}}
        with s.store.write():
            s.put(RUNS, run["id"], team, run)
            _finish_run(s, team, run["id"])
        return run
    expires, _ = _limits(s, run)
    if datetime.fromisoformat(s.clock()) < datetime.fromisoformat(run["created_at"]) + timedelta(
        seconds=expires
    ):
        return run
    run = {**run, "status": "expired"}
    with s.store.write():
        s.put(RUNS, run["id"], team, run)
        _finish_run(s, team, run["id"])
    return run


def close_retired(s: Any, team: str, release_id: str) -> int:
    """Close each review still waiting on a version that no longer lets it be decided.

    Called when a suspended version is retired. Only waiting reviews change, so a repeat
    changes nothing. Returns how many were closed.
    """
    closed = 0
    with s.lock:
        for row in s.items(RUNS, team, -1):
            if (
                row["status"] != "in_review"
                or row.get("release", {}).get("release_id") != release_id
            ):
                continue
            if _expire(s, team, row)["status"] == "closed":
                closed += 1
    return closed


def _fresh(s: Any, run: dict[str, Any], evidence: dict[str, Any] | None) -> bool:
    if evidence is None:
        return False
    return source.fresh(s, run["release"], (evidence[key] for key in ("as_of", "latest")))


def _matches_release_type(run: dict[str, Any]) -> bool:
    try:
        pin = run["release"]["type_pin"]
        return (pin["id"], pin["version"]) == (run["type_id"], run["version"])
    except (KeyError, TypeError):
        return False


def _verified_for_release(run: dict[str, Any]) -> bool:
    return _matches_release_type(run) and _verified(run)


def _verified(run: dict[str, Any]) -> bool:
    """Check the packet and receipt evidence against the admitted run."""
    built = run["packet"]
    observed = run.get("source_evidence")
    if not observed or not built:
        return False
    body = {k: v for k, v in built.items() if k != "digest"}
    try:
        # A UAT-3 refresh could build a v2 packet for a v3 release. Require
        # another review of the corrected packet even if source facts are unchanged.
        if built["type"] != {"id": run["type_id"], "version": run["version"]}:
            return False
        receipts = run["receipts"]
        source_bindings = {
            r["operation"]: {"step": r["source"]["step"], "digest": r["source"]["digest"]}
            for r in receipts
            if r.get("source")
        }
        return (
            bool(source_bindings)
            and receipts_verified(run)
            and digest(body) == built["digest"]
            and source_bindings == observed["bindings"]
            and digest(source_bindings)
            == observed["digest"]
            == built["evidence"].get("source_digest")
            and [r["output_digest"] for r in receipts if r["output_digest"]]
            == built["evidence"]["receipts"]
        )
    except (KeyError, TypeError, ValueError):
        return False


def _unavailable() -> Denied:
    return Denied("unavailable", "This item is not available in your workspace.", 404)


# Scope (lane 7C).


def seed_local_scopes(s: Any, team: str) -> None:
    """Local mode only: the fixture people's synthetic scope, granted through lane 7C as the
    release owner would, once. Preserve any existing grant or explicit revocation."""
    kind = scope_grants.scope_for(pack.TYPE_ID)
    if kind is None:
        return
    with finance.transaction(s):
        for subject, values in LOCAL_SCOPES.items():
            if scope_grants.values_for(s, team, subject, pack.TYPE_ID) is not None:
                continue
            granted = [value for value in values if value in kind.values]
            # The scope change also updates the v1 Finance grant. Carry its existing division.
            legacy = s.get("finance_grant", subject, team, required=False)
            if (
                finance.DIVISION in kind.values
                and legacy
                and finance.DIVISION in legacy["divisions"]
            ):
                granted.append(finance.DIVISION)
            if granted:
                scope_grants.change(s, team, LOCAL_GRANTOR, pack.TYPE_ID, subject, granted)


def header_mode(s: Any) -> bool:
    return bool(getattr(s, "pricing_v2_header_mode", False))


def grants(s: Any, team: str, subject: str) -> list[ScopeGrant]:
    if header_mode(s):
        return [ScopeGrant(subject, pack.TYPE_ID, frozenset({pack.HEADER_MODE_DIVISION}))]
    values = scope_grants.values_for(s, team, subject, pack.TYPE_ID)
    return [ScopeGrant(subject, pack.TYPE_ID, values)] if values else []


def in_scope(s: Any, team: str, subject: str, division: str) -> bool:
    return scope_covers(grants(s, team, subject), subject, pack.TYPE_ID, division)


# Content (lane 9H).


def _caller(
    s: Any, team: str, subject: str, rights: frozenset[str] | None
) -> content_access.Caller:
    return content_access.caller_for(s, team, subject, rights)


def _may_read(
    s: Any, team: str, subject: str, run: dict[str, Any], rights: frozenset[str] | None = None
) -> bool:
    return content_access.may_read_content(
        _caller(s, team, subject, rights), run["submitter"]
    ) and in_scope(s, team, subject, run["division"])


def _require(
    s: Any,
    team: str,
    subject: str,
    run: dict[str, Any],
    kinds: list[Any],
    rights: frozenset[str] | None,
) -> None:
    """Refuse a reader outside scope, then let lane 9H refuse or record each kind read."""
    if not in_scope(s, team, subject, run["division"]):
        raise content_access.refused()
    content_access.require_content(
        s, team, _caller(s, team, subject, rights), run["id"], run["submitter"], kinds
    )


# Submission and status, while the caller waits.


Resolver = Callable[[Any, str, str], dict[str, Any]]


def submit(
    s: Any,
    team: str,
    submitter: str,
    source_request_id: str,
    request_key: str,
    workflow_id: str,
    *,
    release_id: str | None = None,
    resolve: Resolver | None = None,
) -> dict[str, Any]:
    """Record a request against a workflow's active version 2 release, or refuse it.

    A repeated key answers with its reference whatever the release's state is now. A new one
    is refused, before anything is written, unless the workflow has an active release pinned
    to the offered version 2 type (``releases.resolve``)."""
    with s.lock, s.store.write():
        reviews.authorize(s, team, submitter, "submit")
        key = digest({"submitter": submitter, "key": request_key})
        known = s.get(SENT, key, team, required=False)
        if known is not None:
            if known.get("state") == "abandoned":
                raise Denied(
                    "request_abandoned", "This request key was given up. Use a new key.", 409
                )
            pending = s.get(PENDING, known["reference"], team)
            if (pending["source_request_id"], pending["workflow_id"]) != (
                source_request_id,
                workflow_id,
            ):
                raise Denied(
                    "request_key_reused", "This key was sent with a different request.", 409
                )
            _require_release(pending["release"], release_id)
            return {"reference": pending["reference"], "state": "being_admitted"}
        if resolve is None and release_id is not None:
            release = releases.resolve(s, team, workflow_id, release_id=release_id)
        else:
            release = (resolve or releases.resolve)(s, team, workflow_id)
        _require_release(release, release_id)
        check_queue(len(s._pending_run_keys(queued_only=True)) + jobs.queued(s), s.queue_capacity)
        kind = jobs.charge(s)
        reference = f"adm-{uuid4().hex}"
        body = PendingAdmission(
            reference, team, workflow_id, submitter, request_key, source_request_id
        ).__dict__
        record = {**body, "release": release, "state": "being_admitted", "at": s.clock()}
        if kind == "application":
            callers.require_workflow(s, team, submitter, workflow_id)
            record["application"] = True
        s.put(PENDING, reference, team, record)
        s.put(SENT, key, team, {"reference": reference})
        _schedule_admission(s, team, record)
    jobs.wake(s)
    return {"reference": reference, "state": "being_admitted"}


def _require_release(release: dict[str, Any], release_id: str | None) -> None:
    if release_id is not None and release["release_id"] != release_id:
        raise Denied("pricing_release_mismatch", "This request does not use that release.", 409)


def pending(s: Any, team: str, reference: str) -> PendingAdmission:
    record = s.get(PENDING, reference, team)
    return PendingAdmission(
        record["reference"],
        record["workspace"],
        record["workflow_id"],
        record["submitter"],
        record["request_key"],
        record["source_request_id"],
    )


def refusal_code(record: dict[str, Any]) -> RefusalCode:
    """Only reveal the deadline on a caller's own recorded source timeout."""
    if (record.get("closed") or {}).get("reason") == "source_wait_expired":
        return "source_wait_expired"
    return REQUEST_NOT_AVAILABLE


def status(s: Any, team: str, subject: str, reference: str) -> dict[str, Any]:
    """What happened to a reference. Only the caller who sent it may ask."""
    with s.lock:
        record = s.get(PENDING, reference, team, required=False)
        if record is None or record["submitter"] != subject:
            raise _unavailable()
        registration = s.get(callers.APPLICATION, subject, team, required=False)
        if record.get("application") or registration is not None:
            allowed = (registration or {}).get("workflow_ids", [])
            if record["workflow_id"] not in allowed:
                raise _unavailable()
            if record["state"] == "admitted":
                run = s.get(RUNS, record["run_id"], team, required=False)
                if (
                    not run
                    or run["submitter"] != subject
                    or run["workflow_id"] not in allowed
                    or not in_scope(s, team, subject, run["division"])
                ):
                    raise _unavailable()
    if record["state"] == "refused":
        code = refusal_code(record)
        return {
            "reference": reference,
            "state": "refused",
            "code": code,
            "message": (
                "The wait for the pricing source expired."
                if code == "source_wait_expired"
                else NOT_AVAILABLE_MESSAGE
            ),
        }
    if record["state"] == "admitted":
        return {
            "reference": reference,
            "state": "admitted",
            "run_id": record["run_id"],
            "existing": record["existing"],
        }
    job = s.get(jobs.JOBS, f"admission:{reference}", team, required=False) or {}
    status = {"reference": reference, "state": "being_admitted"}
    if job.get("waiting") == "source":
        status["message"] = "Waiting for the pricing source."
    return status


def mine(
    s: Any, team: str, subject: str, limit: int = 50, *, rights: frozenset[str] | None = None
) -> list[dict[str, Any]]:
    """What this caller sent, newest first, with each run's status. Nobody else's keys."""
    from . import pages

    return list(pages.sent(s, team, subject, limit=limit, rights=rights)["items"])


# The worker.


# The extractor (or None when the release has no extract block), the checker over the
# release's pinned table, and whether the release has a summarise block.
Parts = tuple[Extractor | CallsExtractor | None, Checker, bool]


class PricingAdmitter(Admitter):
    """Admits and runs requests. ``parts_for`` gives a run its extractor and checker."""

    def __init__(
        self,
        s: Any,
        source: PricingSource | None,
        *,
        model: ModelSetting = "scripted",
        parts_for: Callable[[str, str, dict[str, Any]], Parts],
        still_active: Callable[[Any, str, str], bool] | None = None,
        service: BrokerClient | None = None,
        profile: Profile = "development",
    ):
        """``source`` is read in process. With ``service``, the broker service carries every
        read, model call and file instead, each checked by ``remote``, and there is no
        ``source`` at all (``remote_admitter``). ``profile`` is this studio's own."""
        if (source is None) == (service is None):
            raise ValueError("Give a pricing source or the broker service, not both.")
        self.s = s
        self.source = source
        self.model = model
        self.parts_for = parts_for
        self.still_active = still_active
        self.service = service
        self.profile: Profile = profile
        # Lane 9I's broker fetches pinned files for entitled readers, in process.
        self.attachments = AttachmentBroker(source, None) if source is not None else None

    def broker(self, mark: DataMark | None = None) -> BrokerClient:
        """The broker for one request's calls. Through the service, its answers must carry the
        data mark the request was admitted with (``mark``) once it has one."""
        if self.service is not None:
            from .remote import RemotePricingBroker

            return RemotePricingBroker(
                self.service, profile=self.profile, pinned_mark=mark, clock=self.s.clock
            )
        assert self.source is not None
        return InProcessPricingBroker(self.source, model=self.model)

    def admit(self, pending: PendingAdmission) -> AdmissionOutcome:
        """A direct worker pass. The HTTP path only writes the pending record."""
        s, team = self.s, pending.workspace
        key = f"admission:{pending.reference}"
        with s.lock:
            saved = s.get(PENDING, pending.reference, team)
            if saved["state"] != "being_admitted":
                return _recorded(s, team, pending.reference)
            if asdict(pending) != {k: saved[k] for k in asdict(pending)}:
                raise _unavailable()
            epoch = _claim(s, team, key, lambda: _being_admitted(s, team, pending.reference))
        if epoch is None:
            raise jobs.busy()
        with jobs.executing(s, team, key, epoch):
            try:
                return self._admit(pending, key, epoch)
            except EvidenceExpired:
                _wait_for_fresh_evidence(s, team, key, epoch)
                raise jobs.busy() from None
            except Revoked:
                return self._settle(pending, key, epoch, Refused())
            finally:
                _release(s, team, key, epoch)

    def _calls(self, work: Operations) -> Calls:
        """The admission and review share one generation and one verified data mark."""
        execution = jobs.current.get()
        if execution is None:
            raise jobs.busy()
        broker = jobs.LeasedBroker(self.broker(work.mark), execution)
        calls = Calls(broker, work.workspace, work.run_id, "real", clock=self.s.clock, journal=work)
        bind = getattr(self.s, "pricing_bind_calls", None)
        if bind is not None:
            bind(calls, execution)
        return calls

    def _run_operations(
        self,
        team: str,
        run: dict[str, Any],
        key: str,
        epoch: int,
        job: dict[str, Any],
        *,
        refresh: bool = False,
    ) -> Operations:
        from .remote import recorded_mark

        s = self.s

        def guard() -> None:
            held = jobs.require(s, team, key, epoch)
            if (
                held["run_id"] != run["id"]
                or held["generation"] != job["generation"]
                or held.get("reader") != job.get("reader")
                or s.get(RUNS, run["id"], team, required=False) != run
            ):
                raise jobs.busy()
            if _past(s, held) or not (
                self._refresh_allowed(team, run, held) if refresh else self._may_run(team, run)
            ):
                raise Revoked

        return Operations(
            s,
            team,
            run["id"],
            run["request_id"],
            run["release"],
            run["submitter"],
            guard,
            profile=self.profile,
            remote=self.service is not None,
            edition=run.get("edition"),
            mark=recorded_mark(run),
            previous=run,
            refresh=refresh,
            legacy=bool(job.get("legacy")),
        )

    def _admit(self, pending: PendingAdmission, key: str, epoch: int) -> AdmissionOutcome:
        s, team = self.s, pending.workspace
        with s.lock:
            job = jobs.require(s, team, key, epoch)
            record = s.get(PENDING, pending.reference, team)
            release = record.get("release")
            if (
                not release
                or not self._release_open(team, release, admitted=False)
                or not _current(s, team, record)
                or _past(s, job)
            ):
                return self._settle(pending, key, epoch, Refused())
            if (waiting := job.get("waiting_for")) and s.get(
                jobs.RESERVATIONS, waiting, team, required=False
            ) is not None:
                _wait_for_record(s, team, key, epoch, job, waiting)
                raise jobs.busy()
            reserved = job.get("reservation")
            if reserved:
                reservation = s.get(jobs.RESERVATIONS, reserved, team)
                if reservation["job"] != key:
                    raise jobs.busy()
                run = reservation["run"]
                if run["release"] != release or not _current(s, team, record, run["division"]):
                    return self._settle(pending, key, epoch, Refused())
        run_id, generation = job["run_id"], job["generation"]
        expected = reservation if reserved else None

        def guard() -> None:
            held = jobs.require(s, team, key, epoch)
            if (
                held["run_id"] != run_id
                or held["generation"] != generation
                or s.get(PENDING, pending.reference, team) != record
                or held.get("reservation") != (reserved if expected else None)
                or (expected and s.get(jobs.RESERVATIONS, reserved, team) != expected)
            ):
                raise jobs.busy()
            division = expected["run"]["division"] if expected else None
            if (
                _past(s, held)
                or not _current(s, team, record, division)
                or not self._release_open(team, release, admitted=False)
            ):
                raise Revoked

        work = Operations(
            s,
            team,
            run_id,
            pending.source_request_id,
            release,
            pending.submitter,
            guard,
            profile=self.profile,
            remote=self.service is not None,
            admission_generation=generation + 1,
            reservation=expected,
            legacy=bool(job.get("legacy")),
        )
        if not reserved:
            calls = self._calls(work)
            try:
                admitted = admission_reads(calls, pending.source_request_id, work.initial_edition)
            except SourceHeld as failure:
                if failure.status not in RETRIED:
                    return self._settle(pending, key, epoch, Refused())
                with s.lock, s.store.write():
                    job = jobs.require(s, team, key, epoch)
                    if (
                        not _current(s, team, record)
                        or not self._release_open(team, release, admitted=False)
                        or _past(s, job)
                    ):
                        return self._settle(pending, key, epoch, Refused())
                    work.finish()
                    _source_wait(s, team, key, epoch, job)
                raise jobs.busy() from None
            division = str(admitted.agreement.get("division"))
            resubmission = admitted.request.get("resubmission")
            if type(resubmission) is not int or not 0 <= resubmission < 2**53:
                return self._settle(pending, key, epoch, Refused())
            reserved = f"{pending.source_request_id}#{resubmission}"
            with s.lock, s.store.write():
                job = jobs.require(s, team, key, epoch)
                if (
                    not _current(s, team, record, division)
                    or not self._release_open(team, release, admitted=False)
                    or _past(s, job)
                ):
                    return self._settle(pending, key, epoch, Refused())
                existing = _existing(s, team, reserved, pending.submitter)
                if existing is not None:
                    return self._settle(pending, key, epoch, existing)
                if s.get(jobs.RESERVATIONS, reserved, team, required=False) is not None:
                    # Do not spend on another review. Requalify this caller on a later pass.
                    work.finish()
                    _wait_for_record(s, team, key, epoch, job, reserved, requalify=True)
                    run = None
                else:
                    run = {
                        "id": job["run_id"],
                        "type_id": pack.TYPE_ID,
                        "version": int(
                            (release.get("type_pin") or {}).get("version", pack.VERSION)
                        ),
                        "workflow_id": pending.workflow_id,
                        "release": release,
                        "request_id": pending.source_request_id,
                        "edition": admitted.request.get("edition"),
                        "resubmission": resubmission,
                        "division": division,
                        "submitter": pending.submitter,
                        "raiser_directory_id": admitted.raiser.get("directory_id"),
                        "status": "queued",
                        "created_at": record["at"],
                    }
                    if record.get("application"):
                        run["application"] = True
                    mark = work.mark if self.service is not None else None
                    if mark is not None:
                        run["source_mark"] = mark
                    expected = {
                        "job": key,
                        "run": run,
                        "observations": asdict(admitted),
                        "receipts": calls.receipts,
                    }
                    s.put(jobs.RESERVATIONS, reserved, team, expected)
                    # An earlier owner may have been refused. This job now owns
                    # the reservation and must never wait on itself after a crash.
                    job.pop("waiting_for", None)
                    job.pop("waiting", None)
                    s.put(jobs.JOBS, key, team, {**job, "reservation": reserved})
            if run is None:
                raise jobs.busy()
        done, pin = self._review(team, {**run, "_work": work})
        return self._settle(
            pending,
            key,
            epoch,
            Admitted(run["id"], run["resubmission"], existing=False),
            new=(reserved, done, pin, work),
        )

    def _settle(
        self,
        pending: PendingAdmission,
        job_id: str,
        epoch: int,
        outcome: AdmissionOutcome,
        *,
        new: tuple[str, dict[str, Any], dict[str, Any] | None, Operations] | None = None,
    ) -> AdmissionOutcome:
        """Publish the reviewed run, its pin and reference together, or none of them."""
        s, team = self.s, pending.workspace
        with s.lock, s.store.write():
            job = jobs.require(s, team, job_id, epoch)
            record = s.get(PENDING, pending.reference, team)
            if record["state"] != "being_admitted":
                raise jobs.busy()
            if new is not None:
                record_key, run, pin, work = new
                reservation = s.get(jobs.RESERVATIONS, record_key, team)
                if (
                    job["reservation"] != record_key
                    or reservation["job"] != job_id
                    or any(run.get(k) != v for k, v in reservation["run"].items() if k != "status")
                    or record["release"] != run["release"]
                ):
                    raise jobs.busy()
                if not self._may_run(team, run, admitted=False):
                    outcome, new = Refused(), None
                else:
                    existing = _existing(s, team, record_key, pending.submitter)
                    if existing is not None:
                        outcome, new = existing, None
            if _past(s, job):
                outcome, new = Refused(), None
                record["closed"] = {"reason": "source_wait_expired", "at": s.clock()}
            if new is not None:
                record_key, run, pin, work = new
                work.verify_run(run)
                work.finish(keep=run.get("held_on") in HELD_ON_GUIDELINE)
                s.put(RUNS, run["id"], team, run)
                s.put(RECORDS, record_key, team, {"run_id": run["id"]})
                if pin is not None:
                    s.put(PINS, run["id"], team, pin)
                _schedule_run(s, team, run, legacy=job.get("legacy", False))
            if isinstance(outcome, Admitted):
                update = {
                    "state": "admitted",
                    "run_id": outcome.run_id,
                    "existing": outcome.existing,
                }
            else:
                update = {"state": "refused"}
            s.put(PENDING, pending.reference, team, {**record, **update})
            jobs.finish(s, team, job_id, published=new is not None)
            jobs.finish(s, team, f"expire:{job_id}")
        return outcome

    def _review(
        self, team: str, run: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Run outside the lock. Private reads and the pin become visible only at settlement."""
        s = self.s
        run = run.copy()
        work: Operations = run.pop("_work")
        extractor, checker, summarise = self.parts_for(team, run["submitter"], run["release"])
        calls = self._calls(work)
        execution = jobs.current.get()
        assert execution is not None
        with s.lock:
            job = execution.verify()
            saved = None
            if reserved := job.get("reservation"):
                saved = s.get(jobs.RESERVATIONS, reserved, team)
                if saved["job"] != execution.key or saved["run"] != run:
                    raise jobs.busy()
                work.check_admission(saved)
        # Replay signed outputs through the original input/operation validators.
        # Only an upgraded or expired reservation needs new reads at its pinned edition.
        try:
            admitted = admission_reads(calls, run["request_id"], work.initial_edition)
            if (
                saved is not None
                and not work.revalidating
                and (
                    asdict(admitted) != saved["observations"] or calls.receipts != saved["receipts"]
                )
            ):
                raise Denied("receipt_unbound", "The admitted observations changed.", 409)
            if (
                admitted.request.get("edition") != run.get("edition")
                or admitted.request.get("resubmission") != run["resubmission"]
                or admitted.agreement.get("division") != run["division"]
                or (
                    saved is not None
                    and admitted.raiser.get("directory_id") != run["raiser_directory_id"]
                )
            ):
                raise SourceHeld(source.REQUEST, "malformed")
        except SourceHeld as failure:
            held = {
                **run,
                "status": "held",
                "held_on": failure.read,
                "packet": None,
                "receipts": calls.receipts,
                "source_evidence": None,
                "executed_at": s.clock(),
                "evidence_generation": work.generation,
            }
            held["receipt_proof"] = receipt_proof(held)
            return held, None
        legacy = not work.known_budget
        result = run_review(
            calls,
            run["request_id"],
            admitted=admitted,
            edition=run.get("edition"),
            extract=extractor is not None and not legacy,
            extractor=extractor,
            checker=checker,
            summarise=summarise and not legacy,
            model_budget_unverified=legacy and bool(run["release"]["nodes"]),
            type_version=int(run.get("version", pack.VERSION)),
        )
        done = {
            **run,
            "status": result.status,
            "evidence_generation": work.generation,
            "held_on": result.held_on,
            "packet": result.packet,
            "receipts": result.receipts,
            "source_evidence": result.source_evidence,
            "executed_at": s.clock(),
            "raiser_directory_id": admitted.raiser.get("directory_id"),
        }
        done["receipt_proof"] = receipt_proof(done)
        pin = (
            _file_pin(done, result.facts.attachments, result.packet)
            if result.facts is not None and result.packet is not None
            else None
        )
        return done, pin

    def retry_held(self, team: str, run_id: str) -> bool:
        """Recheck rights before dispatch and before replacing a held or legacy queued run."""
        s = self.s
        key = f"held:{run_id}"
        epoch = _claim(s, team, key, lambda: _retryable(s.get(RUNS, run_id, team, required=False)))
        if epoch is None:
            return False
        with jobs.executing(s, team, key, epoch):
            try:
                with s.lock, s.store.write():
                    job = jobs.require(s, team, key, epoch)
                    run = s.get(RUNS, run_id, team)
                    if _close_due(s, team, run, job):
                        return True
                    if not self._may_run(team, run) or not _guideline_ready(s, team, run):
                        _recheck(s, team, key, epoch, job)
                        return False
                work = self._run_operations(team, run, key, epoch, job)
                done, pin = self._review(team, {**run, "_work": work})
                with s.lock, s.store.write():
                    if not _owns(s, team, key, epoch):
                        return False
                    if s.get(RUNS, run_id, team, required=False) != run:
                        jobs.finish(s, team, key)
                        return False
                    if _close_due(s, team, run, job):
                        return True
                    if not self._may_run(team, run):
                        return False
                    work.verify_run(done)
                    work.finish(keep=done.get("held_on") in HELD_ON_GUIDELINE)
                    s.put(RUNS, run_id, team, done)
                    if pin is not None:
                        s.put(PINS, run_id, team, pin)
                    if _source_held(done):
                        _source_wait(s, team, key, epoch, job)
                    elif _retryable(done):
                        _recheck(s, team, key, epoch, job)
                    else:
                        jobs.finish(s, team, key)
                return True
            except EvidenceExpired:
                _wait_for_fresh_evidence(s, team, key, epoch)
                return False
            except Revoked:
                with s.lock, s.store.write():
                    job = jobs.require(s, team, key, epoch)
                    if not _close_due(s, team, run, job):
                        _recheck(s, team, key, epoch, job)
                return False
            finally:
                _release(s, team, key, epoch)

    def _may_run(self, team: str, run: dict[str, Any], *, admitted: bool = True) -> bool:
        return self._release_open(team, run["release"], admitted=admitted) and _current(
            self.s, team, run, run["division"]
        )

    def _release_open(self, team: str, release: dict[str, Any], *, admitted: bool) -> bool:
        """A new request needs an active release; a run already admitted follows the generic
        rule for admitted requests, active or retired from active within its grace."""
        if not admitted:
            if self.still_active is not None:
                return self.still_active(self.s, team, release["release_id"])
            return releases.still_active(self.s, team, release)
        return releases.runnable(self.s, team, release)

    def refresh(self, team: str, run_id: str) -> None:
        """Dispatch one due reread for the entitled reader who requested it."""
        s = self.s
        key = f"refresh:{run_id}"
        with s.lock:
            run = s.get(RUNS, run_id, team, required=False)
            if run is None or run["status"] != "in_review":
                return
            if _verified_for_release(run) and _fresh(s, run, run.get("source_evidence")):
                jobs.finish(s, team, key)
                return
            # A direct call may create a ticket. Dispatching a reader's ticket must
            # never silently substitute the submitter after the reader loses access.
            if not (s.get(jobs.JOBS, key, team, required=False) or {}).get("ticket"):
                request_refresh(s, team, run_id, run["submitter"])
            epoch = _claim(s, team, key, lambda: True)
        if epoch is None:
            return
        with jobs.executing(s, team, key, epoch):
            try:
                self._refresh(team, run, key, epoch)
            except EvidenceExpired:
                _wait_for_fresh_evidence(s, team, key, epoch)
            except Revoked:
                with s.lock, s.store.write():
                    job = jobs.require(s, team, key, epoch)
                    if not _close_due(s, team, run, job):
                        jobs.finish(s, team, key)
            finally:
                _release(s, team, key, epoch)

    def _refresh(self, team: str, run: dict[str, Any], key: str, epoch: int) -> None:
        s, run_id = self.s, run["id"]
        with s.lock, s.store.write():
            job = jobs.require(s, team, key, epoch)
            if _close_due(s, team, run, job):
                return
            if not self._refresh_allowed(team, run, job):
                jobs.finish(s, team, key)
                return
        observed = run.get("source_evidence")
        verified = _verified_for_release(run)
        work = self._run_operations(team, run, key, epoch, job, refresh=True)
        calls = self._calls(work)
        try:
            snapshot = read_snapshot(calls, run["request_id"], run.get("edition"))
        except SourceHeld:
            snapshot = None
        if (
            snapshot is None
            or not _fresh(s, run, snapshot.evidence)
            or snapshot.facts.agreement.get("division") != run["division"]
            or snapshot.facts.request.get("resubmission") != run["resubmission"]
            or snapshot.facts.request.get("edition") != run.get("edition")
        ):
            with s.lock, s.store.write():
                work.finish()
                _source_wait(s, team, key, epoch, job)
            return
        facts = snapshot.facts
        updated = {**run, "source_evidence": snapshot.evidence}
        new_pin = None
        if observed is None or not verified or snapshot.evidence["digest"] != observed["digest"]:
            extractor, checker, summarise = self.parts_for(team, job["reader"], run["release"])
            # Only a ledger that can verify remaining budget may enable refreshed AI work.
            permitted = work.known_budget
            try:
                result = run_review(
                    calls,
                    run["request_id"],
                    snapshot=snapshot,
                    checker=checker,
                    extract=permitted and extractor is not None,
                    extractor=extractor,
                    summarise=permitted and summarise,
                    model_budget_unverified=not permitted and bool(run["release"]["nodes"]),
                    type_version=int(run["version"]),
                )
            except Denied as error:
                # The reader can lose access between the final read and guideline lookup.
                if error.code in {"caller_blocked", "permission_denied"}:
                    raise Revoked from error
                if error.code not in {"logic_scope", "unavailable"}:
                    raise
                _recheck(s, team, key, epoch, job)
                return
            if result.packet is None:
                _recheck(s, team, key, epoch, job)
                return
            old_bindings = (observed or {}).get("bindings", {})
            changed = [
                value["step"]
                for op, value in snapshot.evidence["bindings"].items()
                if old_bindings.get(op) != value
            ]
            labels = {step.id: step.label for step in pack.STEPS}
            updated.update(
                evidence_generation=work.generation,
                packet=result.packet,
                receipts=result.receipts,
                executed_at=s.clock(),
                raiser_directory_id=facts.raiser.get("directory_id"),
                refreshed_packet=True,
                source_changes=(
                    packet.source_changes(run["packet"], result.packet) if verified else []
                ),
                evidence_changes=sorted({labels.get(step, "Source request") for step in changed}),
            )
            new_pin = _file_pin(updated, facts.attachments, result.packet)
        else:
            work.bind_evidence(
                run["request_id"], snapshot.edition, snapshot.evidence, calls.receipts
            )
        if new_pin is not None or "receipt_proof" in updated:
            updated["receipt_proof"] = receipt_proof(updated)
        with s.lock, s.store.write():
            jobs.require(s, team, key, epoch)
            if s.get(RUNS, run_id, team, required=False) != run:
                jobs.finish(s, team, key)
                return
            if _close_due(s, team, run, job):
                return
            if not self._refresh_allowed(team, run, job):
                jobs.finish(s, team, key)
                return
            if new_pin is not None:
                work.verify_run(updated)
            work.finish()
            if not _verified_for_release(updated) or not _fresh(s, run, snapshot.evidence):
                _source_wait(s, team, key, epoch, job)
                return
            s.put(RUNS, run_id, team, updated)
            if new_pin is not None:
                s.put(PINS, run_id, team, new_pin)
            jobs.finish(s, team, key)

    def _refresh_allowed(self, team: str, run: dict[str, Any], job: dict[str, Any]) -> bool:
        return (
            job["generation"] == run.get("evidence_generation", 0) + 1
            and self._takes_decisions(team, run)
            and _reader_may_refresh(self.s, team, job["reader"], run)
        )

    def _takes_decisions(self, team: str, run: dict[str, Any]) -> bool:
        """The decision's own life-cycle rule: active, or retired from active within its window.
        A private case store holds no version to check, as in ``decide``."""
        if getattr(self.s, "_private_case", False):
            return True
        return self._release_open(team, run["release"], admitted=True)


def _version_refusal(s: Any, team: str, release: dict[str, Any]) -> Denied | None:
    """Why a run's version takes no decision now, as the decision would be refused; None while
    it does (active, or retired from active within its window, BU-10)."""
    if getattr(s, "_private_case", False):
        return None
    try:
        releases.require_runnable(s, team, release)
    except Denied as refused:
        return refused
    return None


def manifest_files(
    attachments: list[dict[str, Any]], built: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The attachment list as the run read it, with each file's digest where it was read."""
    digests = {
        f["attachment_id"]: f.get("bytes_digest") for f in (built or {}).get("attachments", [])
    }
    kept = ("attachment_id", "name", "media_type", "size", "document_type", "restricted")
    return [
        {
            **{key: entry[key] for key in kept if key in entry},
            "bytes_digest": attachment_digest(
                entry.get("bytes_digest"), digests.get(entry["attachment_id"])
            ),
        }
        for entry in attachments
    ]


def _file_pin(
    run: dict[str, Any], attachments: list[dict[str, Any]], built: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "run_id": run["id"],
        "request_id": run["request_id"],
        "edition": run.get("edition"),
        "division": run["division"],
        "release_digest": run["release"]["release_digest"],
        "packet_digest": (built or {}).get("digest"),
        "files": manifest_files(attachments, built),
    }


# Work ownership and the submitter's current access.


def _current(s: Any, team: str, record: dict[str, Any], division: str | None = None) -> bool:
    subject = record["submitter"]
    try:
        reviews.authorize_submitter(s, team, subject)
        if record.get("application") or s.get(callers.APPLICATION, subject, team, required=False):
            callers.require_workflow(s, team, subject, record["workflow_id"])
    except Denied as error:
        if error.code not in {
            "access_revoked",
            UNREGISTERED_APPLICATION,
            "application_workflow_denied",
        }:
            raise
        return False
    if division is None:
        return bool(grants(s, team, subject))
    return in_scope(s, team, subject, division)


def _deadline(s: Any, record: dict[str, Any]) -> datetime:
    # A legacy pending row without a release is refused without a broker call.
    expires, _ = _limits(s, record if record.get("release") else {"release": {}})
    return jobs.instant(record.get("created_at") or record["at"]) + timedelta(seconds=expires)


def _schedule_admission(s: Any, team: str, record: dict[str, Any], *, legacy: bool = False) -> bool:
    at = jobs.instant(record["at"])
    deadline = min(_deadline(s, record), at + timedelta(days=1))
    jobs.enqueue(s, team, f"expire:admission:{record['reference']}", deadline)
    return jobs.enqueue(
        s,
        team,
        f"admission:{record['reference']}",
        at,
        run_id=f"pr2-{uuid4().hex}",
        generation=0,
        legacy=legacy,
        deadline=deadline.isoformat(),
    )


def _source_held(run: dict[str, Any]) -> bool:
    return run["status"] == "held" and run.get("held_on") in source.USED_READS


def _schedule_run(s: Any, team: str, run: dict[str, Any], *, legacy: bool = False) -> bool:
    if not (_retryable(run) or run["status"] == "in_review"):
        return False
    run_id = run["id"]
    expiry = _deadline(s, run)
    added = jobs.enqueue(s, team, f"expire:{run_id}", expiry)
    if not _retryable(run):
        return added
    due = jobs.now(s)
    metadata: dict[str, Any] = {"legacy": legacy, "run_id": run_id, "generation": 0}
    if _source_held(run):
        original = jobs.instant(run["created_at"])
        expiry = min(expiry, original + timedelta(days=1))
        if not legacy:
            due += timedelta(minutes=1)
        metadata.update(waiting="source", retries=1)
    return (
        jobs.enqueue(
            s, team, f"held:{run_id}", min(due, expiry), deadline=expiry.isoformat(), **metadata
        )
        or added
    )


def _past(s: Any, job: dict[str, Any]) -> bool:
    return jobs.now(s) >= jobs.instant(job["deadline"])


def _wait_for_record(
    s: Any,
    team: str,
    key: str,
    epoch: int,
    job: dict[str, Any],
    record: str,
    *,
    requalify: bool = False,
) -> None:
    # Only the first lookup and requalification need source reads. Subsequent
    # waits are one signed lookup while the other owner holds the reservation.
    waits = job.get("waits", 0)
    delay = timedelta(seconds=min(60, 5 * 2 ** min(waits, 4)))
    jobs.defer(
        s,
        team,
        key,
        epoch,
        min(jobs.now(s) + delay, jobs.instant(job["deadline"])),
        waiting="reservation",
        waiting_for=record,
        generation=job["generation"] + int(requalify),
        waits=waits + 1,
    )


def _wait_for_fresh_evidence(s: Any, team: str, key: str, epoch: int) -> None:
    # Keep this generation open. Re-entry verifies the saved reservation and
    # archives the expired snapshot before opening its replacement.
    with s.lock, s.store.write():
        _source_wait(s, team, key, epoch, jobs.require(s, team, key, epoch), advance=False)


def _source_wait(
    s: Any, team: str, key: str, epoch: int, job: dict[str, Any], *, advance: bool = True
) -> None:
    from ..runtime import source_retry_after

    retries = int(job.get("retries", 0))
    moment = jobs.now(s)
    deadline = min(jobs.instant(job["deadline"]), moment + timedelta(days=1))
    jobs.defer(
        s,
        team,
        key,
        epoch,
        min(deadline, moment + source_retry_after(retries)),
        retries=retries + 1,
        generation=job["generation"] + int(advance and key.startswith("admission:")),
        waiting="source",
        deadline=deadline.isoformat(),
    )


def _recheck(s: Any, team: str, key: str, epoch: int, job: dict[str, Any]) -> None:
    jobs.defer(
        s, team, key, epoch, min(jobs.instant(job["deadline"]), jobs.now(s) + timedelta(minutes=1))
    )


def _close_due(s: Any, team: str, run: dict[str, Any], job: dict[str, Any]) -> bool:
    if _retired_out(s, team, run):
        reason = "release_retired"
    elif (
        job.get("waiting") == "source"
        and _past(s, job)
        and jobs.instant(job["deadline"]) >= jobs.instant(run["created_at"]) + timedelta(days=1)
    ):
        reason = "source_wait_expired"
    elif jobs.now(s) >= _deadline(s, run):
        reason = "review_expired"
    elif _past(s, job):
        reason = "source_wait_expired"
    else:
        return False
    closed = {**run, "status": "closed", "closed": {"reason": reason, "at": s.clock()}}
    if reason == "review_expired":
        closed["status"] = "expired"
    s.put(RUNS, run["id"], team, closed)
    _finish_run(s, team, run["id"])
    return True


def _finish_run(s: Any, team: str, run_id: str) -> None:
    close_generation(s, team, run_id)
    for purpose in ("expire", "held", "refresh"):
        jobs.finish(s, team, f"{purpose}:{run_id}")


def _guideline_ready(s: Any, team: str, run: dict[str, Any]) -> bool:
    if run.get("held_on") not in HELD_ON_GUIDELINE:
        return True
    from .. import custom_logic

    pin = run["release"]["guideline"]
    approval = custom_logic.approval_status(s, team, run["submitter"], pin["id"], pin["version"])
    return bool(approval.status == "approved" and approval.digest == pin["digest"])


def _being_admitted(s: Any, team: str, reference: str) -> bool:
    record = s.get(PENDING, reference, team, required=False)
    return record is not None and record["state"] == "being_admitted"


def _retryable(run: dict[str, Any] | None) -> bool:
    if run is None:
        return False
    return (
        run["status"] == "queued"
        or _source_held(run)
        or (run["status"] == "held" and run.get("held_on") in HELD_ON_GUIDELINE)
    )


def _recorded(s: Any, team: str, reference: str) -> AdmissionOutcome:
    """The outcome another worker already recorded for a request."""
    record = s.get(PENDING, reference, team)
    if record["state"] != "admitted":
        return Refused()
    run = s.get(RUNS, record["run_id"], team, required=False)
    if run is None:
        return Refused()  # Keep the settled reference and its retention proof intact.
    return Admitted(record["run_id"], int(run["resubmission"]), existing=record["existing"])


def _existing(s: Any, team: str, record_key: str, submitter: str) -> AdmissionOutcome | None:
    """The record's one open or approved run (section 8, admission step 3): the existing run
    when the submitter may read its content, a refusal when not, and None when there is none."""
    index = s.get(RECORDS, record_key, team, required=False)
    if index is None:
        return None
    run = s.get(RUNS, index["run_id"], team, required=False)
    if run is None:
        return Refused()  # The consumed index never permits another run of a retained record.
    if run["status"] not in OPEN_OR_APPROVED:
        return None
    if _may_read(s, team, submitter, run):
        return Admitted(run["id"], int(run["resubmission"]), existing=True)
    return Refused()


def _local_parts(team: str, actor: str, release: dict[str, Any]) -> Parts:
    from .pipeline import _local_checker

    return (None, _local_checker, "summarise" in release.get("nodes", ()))


def local_admitter(
    s: Any,
    *,
    source: PricingSource | None = None,
    model: ModelSetting = "scripted",
    still_active: Callable[[Any, str, str], bool] | None = None,
) -> PricingAdmitter:
    """The local stand-ins: the corpus source and the pack's own rules. Tests only."""
    from .fixture_source import CorpusPricingSource

    admitter = PricingAdmitter(
        s,
        source or CorpusPricingSource(clock=lambda: datetime.fromisoformat(s.clock())),
        model=model,
        parts_for=_local_parts,
        still_active=still_active,
    )

    def parts(team: str, actor: str, release: dict[str, Any]) -> Parts:
        extract = None
        if "extract" in release.get("nodes", ()):
            extract = LocalExtractor()
        return (extract, _local_parts(team, actor, release)[1], "summarise" in release["nodes"])

    admitter.parts_for = parts
    return admitter


def real_admitter(
    s: Any,
    *,
    source: PricingSource | None = None,
    model: ModelSetting = "scripted",
    still_active: Callable[[Any, str, str], bool] | None = None,
    broker: AttachmentBroker | None = None,
) -> PricingAdmitter:
    """Lane 9A's source, lane 9I's extraction and the guideline table the release pins.

    ``broker`` is the Studio's configured attachment broker: its source and its extraction
    are used as they are. Without one, the in-process synthetic source and scripted extraction
    run, which only local and header sign-in do."""
    from workflow_studio_sdk.logic_contract import LogicPin

    from . import real

    if broker is not None:
        chosen: PricingSource = broker.source
        extraction: AttachmentBroker | None = broker
    else:
        chosen = source or real.mock_source(clock=lambda: s.clock())
        extraction = real.attachment_broker(chosen) if model == "scripted" else None

    def parts(team: str, actor: str, release: dict[str, Any]) -> Parts:
        nodes = release.get("nodes", ())
        pin = LogicPin.model_validate(release["guideline"])
        extractor = (
            real.extractor(extraction) if extraction is not None and "extract" in nodes else None
        )
        check = real.checker(s, team, actor, pin, workflow_id=release["workflow_id"])
        return (extractor, check, "summarise" in nodes)

    return PricingAdmitter(s, chosen, model=model, parts_for=parts, still_active=still_active)


HELD_ON_GUIDELINE = frozenset({"guideline_unapproved"})


def _reader_may_refresh(s: Any, team: str, reader: str, run: dict[str, Any]) -> bool:
    try:
        reviews.authorize(s, team, reader, "read")
    except Denied as error:
        if error.code not in {"caller_blocked", "permission_denied"}:
            raise
        return False
    return _may_read(s, team, reader, run)


def request_refresh(s: Any, team: str, run_id: str, reader: str) -> None:
    """Opening stale evidence queues one durable reread, even across repeated opens."""
    with s.lock, s.store.write():
        run = s.get(RUNS, run_id, team, required=False)
        if (
            run is None
            or run["status"] != "in_review"
            or not _reader_may_refresh(s, team, reader, run)
        ):
            return
        key = f"refresh:{run_id}"
        job = s.get(jobs.JOBS, key, team, required=False) or {}
        if job.get("ticket"):
            if job["reader"] == reader or _reader_may_refresh(s, team, job["reader"], run):
                return
            jobs.rebind_refresh(s, team, run_id, reader)
        elif not jobs.enqueue(
            s,
            team,
            key,
            jobs.now(s),
            reader=reader,
            run_id=run_id,
            deadline=_deadline(s, run).isoformat(),
            generation=run.get("evidence_generation", 0) + 1,
        ):
            return
    jobs.wake(s)


def process_job(s: Any, team: str, key: str, admitter: PricingAdmitter) -> bool:
    """Dispatch a signed ticket. Every handler claims and rechecks readiness under lock."""
    purpose, _, identity = key.partition(":")
    with s.lock:
        if purpose == "admission":
            ready = _being_admitted(s, team, identity)
        else:
            run = s.get(RUNS, identity, team, required=False)
            ready = (
                _retryable(run)
                if purpose == "held"
                else run is not None and run["status"] == "in_review"
            )
        if not ready:
            jobs.finish(s, team, key)
            return False
    try:
        if purpose == "admission":
            admitter.admit(pending(s, team, identity))
            return True
        if purpose == "held":
            admitter.retry_held(team, identity)
        elif purpose == "refresh":
            admitter.refresh(team, identity)
        else:
            raise Denied("integrity_failed", "A pricing job failed verification.", 409)
    except Denied as error:
        if error.code != IN_PROGRESS:
            raise
    return False


def process_pending(s: Any, team: str, admitter: PricingAdmitter, limit: int = 100) -> int:
    """One bounded manual pass, using the same due tickets as the supervisor."""
    if limit <= 0:
        return 0
    return sum(
        process_job(s, owner, key, admitter)
        for owner, key in jobs.due(s, team=team, limit=min(limit, 100))
    )


# Reading and deciding.


def runs(s: Any, team: str) -> list[dict[str, Any]]:
    return list(s.items(RUNS, team, -1))


Rights = frozenset[str] | None


def inbox(s: Any, team: str, subject: str, rights: Rights = None) -> list[dict[str, Any]]:
    """Runs waiting for a decision whose content this reviewer may read, oldest first."""
    from . import pages

    return list(reversed(pages.runs(s, team, subject, inbox=True, rights=rights)))


# Retention (lane 9H, 06-SPECS.md section 14): a decided, expired or closed run, with its
# saved result and attachment pin, goes when its period has passed. The admission, the sent
# key and the record's index stay, so a key stays consumed and a record never gets a second run.
TERMINAL = frozenset({"approved", "returned", "expired", "closed"})
# What stays of a retained run: no packet, evidence or result, only keys and indexes.
KEPT = (PENDING, SENT, RECORDS)


def finished_at(s: Any, run: dict[str, Any]) -> datetime | None:
    """When a run was finished, from what was recorded: the decision, the end of its review
    window, or its closing when its version was retired. None for a run that is not finished."""
    if run.get("status") in ("approved", "returned"):
        moment = (run.get("decision") or {}).get("at")
    elif run.get("status") == "closed":
        moment = (run.get("closed") or {}).get("at")
    elif run.get("status") == "expired" and run.get("created_at"):
        expires, _ = _limits(s, run)
        return _aware(datetime.fromisoformat(run["created_at"]) + timedelta(seconds=expires))
    else:
        return None
    return _aware(datetime.fromisoformat(moment)) if moment else None


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def retention_due(s: Any, team: str, cutoff: datetime) -> list[str]:
    """Runs finished before the cutoff. An expired-in-place review is marked expired first."""
    from .. import audit_retention

    due: list[str] = []
    cursor = None
    while True:
        page = s.store.list_page(RUNS, team, cursor=cursor)
        due.extend(audit_retention.pricing_due(s, team, cutoff, page.keys))
        cursor = page.cursor
        if cursor is None:
            return due


def retention_documents(
    s: Any, team: str, run_ids: list[str], cutoff: datetime
) -> set[tuple[str, str]]:
    """Compatibility view of the audited writer's verified selection."""
    from .. import audit_retention

    return set(audit_retention.pricing_documents(s, team, run_ids, cutoff))


def _visible(s: Any, team: str, subject: str, run: dict[str, Any]) -> bool:
    """Whether a run is one of the caller's type's requests they may see at all: within their
    scope for its division (06-SPECS 3.6). A person with a role and no scope sees none."""
    division = run.get("division")
    return isinstance(division, str) and in_scope(s, team, subject, division)


def run_view(s: Any, team: str, subject: str, run_id: str) -> dict[str, Any]:
    """The run without content (lane 9H's outline), for a holder of ``read`` within the run's
    division. A run outside the caller's scope answers exactly as one that does not exist, and
    is neither projected nor expired on the caller's behalf."""
    reviews.authorize(s, team, subject, "read")
    with s.lock:
        run = s.get(RUNS, run_id, team, required=False)
        if run is None or not _visible(s, team, subject, run):
            raise _unavailable()
        return _outline(_expire(s, team, run))


def run_history(s: Any, team: str, subject: str, limit: int = 50) -> list[dict[str, Any]]:
    """The newest runs within the caller's scope, at most ``limit`` of them, newest first.
    Runs outside the scope are skipped before anything is projected or expired, so they
    neither appear nor take a place among the ``limit``."""
    from . import pages

    return list(pages.runs(s, team, subject, limit=limit)["items"])


def _receipt_step(receipt: dict[str, Any]) -> str:
    """The step a receipt belongs to: recorded, or named in its call ID, run:...:step:n."""
    step = receipt.get("step")
    if isinstance(step, str):
        return step
    parts = str(receipt.get("call_id", "")).split(":")
    return parts[-2] if len(parts) >= 3 else ""


def _step_times(run: dict[str, Any], receipts: list[dict[str, Any]]) -> dict[str, str]:
    """Only times that were recorded: the request's acceptance, each call's answer, the end
    of the execution for what it computed without a call, and the decision. A run recorded
    before these times were kept shows none for those steps; nothing is inferred."""
    times: dict[str, str] = {}
    if run.get("created_at"):
        times["request"] = str(run["created_at"])
    for receipt in receipts:
        step, at = _receipt_step(receipt), receipt.get("at")
        if step and isinstance(at, str) and at > times.get(step, ""):
            times[step] = at
    if run.get("executed_at"):
        # A step done inside the execution with no call of its own (the condition, the rules,
        # an in-process extraction) was recorded when that execution was saved.
        for step in ("read-request", "read-context", "in-flight", "extract", "check", "summarise"):
            times.setdefault(step, str(run["executed_at"]))
    decision = run.get("decision")
    if decision and decision.get("at"):
        times["review"] = str(decision["at"])
        if run.get("status") == "approved":
            # The saved result is written with the approval, in one transaction.
            times["save"] = str(decision["at"])
    return times


def _outline(run: dict[str, Any]) -> dict[str, Any]:
    """Project lifecycle metadata without source IDs, evidence, decision reasons or AI text."""
    release = run["release"]
    built = run.get("packet")
    decision = run.get("decision")
    steps: list[dict[str, str]] = []
    if built is not None:
        receipts = run.get("receipts", [])
        summary: dict[str, Any] = next((r for r in receipts if r["operation"] == pack.SUMMARY), {})
        source: dict[str, Any] = next(
            (
                r["answered_by"]
                for r in receipts
                if r["operation"].startswith("source:") and r["answered_by"]
            ),
            {},
        )
        versions = {
            "read-request": source.get("version"),
            "read-context": source.get("version"),
            "check": str(release["guideline"]["version"]),
            "summarise": (summary.get("answered_by") or {}).get("served"),
        }
        extraction = any(row["status"] != "not-verified" for row in built["comparison"])
        times = _step_times(run, receipts)
        statuses = {
            "extract": "completed" if extraction else "unverified",
            "summarise": "completed" if built["draft"] is not None else "no-draft",
            "review": "completed" if decision else "waiting",
            "save": {"approved": "completed", "returned": "skipped"}.get(run["status"], "waiting"),
        }
        for step in pack.STEPS:
            if step.optional and step.id not in release["nodes"]:
                continue
            entry = {
                "id": step.id,
                "label": step.label,
                "status": statuses.get(step.id, "completed"),
            }
            if version := versions.get(step.id):
                entry["version"] = version
            if entry["status"] not in ("waiting", "skipped") and (at := times.get(step.id)):
                entry["time"] = at
            steps.append(entry)
    return {
        "id": run["id"],
        "type_id": run["type_id"],
        "version": run["version"],
        "workflow_id": run["workflow_id"],
        "release_id": release["release_id"],
        "release_digest": release["release_digest"],
        "status": run["status"],
        "resubmission": run["resubmission"],
        "recommended_route": built["route"] if built is not None else None,
        "steps": steps,
        "decision": {"reviewer": decision["reviewer"], "at": decision["at"]} if decision else None,
        "content": {"visible": False, "who": content_access.WHO_CAN_SEE},
    }


def read_packet(
    s: Any, team: str, subject: str, run_id: str, rights: Rights = None
) -> dict[str, Any]:
    reviews.authorize(s, team, subject, "read")
    with s.lock:
        run = s.get(RUNS, run_id, team)
        built = run.get("packet")
        if built is None:
            if not _may_read(s, team, subject, run, rights):
                raise content_access.refused()
            raise Denied("packet_not_ready", "This request is not ready for review yet.", 409)
        kinds = ["request", "packet", "evidence"] + (["draft"] if built.get("draft") else [])
        _require(s, team, subject, run, kinds, rights)
        run = _expire(s, team, run)
        observed = run.get("source_evidence")
        state = "closed"
        refused = None
        if run["status"] == "in_review":
            # A stale packet is read again only for a version that can take its decision; for
            # any other the packet says it is not being read and why (the decision's refusal).
            refused = _version_refusal(s, team, run["release"])
            if _verified_for_release(run) and _fresh(s, run, observed):
                state = "current"
            else:
                state = "stale" if refused is not None else "reading_again"
        return {
            **built,
            "request": {
                key: value
                for key, value in built["request"].items()
                if key not in ("raiser_id", "raiser_directory_id")
            },
            "run": {"id": run["id"], "status": run["status"]},
            "decision_eligibility": (
                _independence(run, subject)
                if "review" in _caller(s, team, subject, rights).rights
                else "not_reviewer"
            ),
            "source_changes": run.get("source_changes", []),
            "version_refusal": (
                {"code": refused.code, "message": refused.message} if refused is not None else None
            ),
            "freshness": {
                "state": state,
                "as_of": (observed or built["evidence"])["as_of"],
                "changes": run.get("evidence_changes", []),
            },
        }


def audit_reads(
    s: Any, team: str, subject: str, run_id: str, rights: Rights = None
) -> list[dict[str, Any]]:
    """The record of who read one run's content, newest first (OBS-6), for a holder of
    `read_evidence` within the run's division. A run outside that scope answers as one that
    does not exist."""
    reviews.authorize(s, team, subject, "read")
    with s.lock:
        if "read_evidence" not in _caller(s, team, subject, rights).rights:
            raise Denied("permission_denied", "Your current role does not permit this.", 403)
        run = s.get(RUNS, run_id, team, required=False)
        if run is None or not in_scope(s, team, subject, run["division"]):
            raise _unavailable()
        return content_access.reads_of(s, team, run_id)


def content_reads(s: Any, team: str, run_id: str) -> list[dict[str, Any]]:
    """Lane 9H's access records of one run, oldest first."""
    return list(reversed(content_access.reads_of(s, team, run_id)))


def read_result(
    s: Any, team: str, subject: str, run_id: str, release_id: str, rights: Rights = None
) -> dict[str, Any]:
    reviews.authorize(s, team, subject, "read")
    with s.lock:
        run = s.get(RUNS, run_id, team)
        if not _may_read(s, team, subject, run, rights):
            raise content_access.refused()
        _require_release(run["release"], release_id)
        result: dict[str, Any] | None = s.get(RESULTS, run_id, team, required=False)
        if run["status"] != "approved" or result is None:
            raise Denied("pricing_result_unavailable", "No approved result is available.", 409)
        try:
            checked = packet.verified_studio_result(run, result)
        except ValueError:
            raise Denied(
                "integrity_failed", "The stored pricing result failed verification.", 409
            ) from None
        _require(s, team, subject, run, ["result"], rights)
        return checked


def _independence(run: dict[str, Any], subject: str) -> DecisionEligibility:
    raiser = run.get("raiser_directory_id")
    if subject in (run["submitter"], raiser):
        return "not_independent"
    return "confirm_not_raiser" if raiser is None else "eligible"


def decide(
    s: Any,
    team: str,
    reviewer: str,
    run_id: str,
    action: str,
    *,
    not_raiser_confirmed: bool = False,
    rights: Rights = None,
    reason: str | None = None,
    packet_digest: str | None = None,
) -> dict[str, Any]:
    if action not in ("approve", "return"):
        raise Denied("invalid_decision", "Choose approve or return.", 422)
    reviews.authorize(s, team, reviewer, "review")
    with s.lock:
        run = s.get(RUNS, run_id, team)
        if not _may_read(s, team, reviewer, run, rights):
            raise content_access.refused()
        run = _expire(s, team, run)
        if run["status"] == "expired":
            raise Denied(
                "review_expired", "The review expired. Start a new run with current evidence.", 409
            )
        if run["status"] == "closed":
            if (run.get("closed") or {}).get("reason") == "source_wait_expired":
                raise Denied(
                    "source_wait_expired", "The request closed while waiting for its source.", 409
                )
            # Closed because its version was retired (BU-10): say so, as the life cycle does.
            from .. import versions

            raise versions.refusal(s, team, run["release"]["release_id"], "retired")
        if run["status"] != "in_review":
            raise Denied("not_in_review", "This request is not waiting for a decision.", 409)
        # The submitter, and the person the source names as having raised it, never decide.
        eligibility = _independence(run, reviewer)
        if eligibility == "not_independent":
            raise Denied(
                "reviewer_not_independent",
                "You submitted or raised this request, so another reviewer must decide it.",
                403,
            )
        if eligibility == "confirm_not_raiser" and not not_raiser_confirmed:
            raise Denied(
                "raiser_confirmation_required",
                "Confirm that you did not raise this request before you decide.",
                409,
            )
        if not getattr(s, "_private_case", False):
            # A reread can repair an old packet, but cannot change the admitted release.
            if not _matches_release_type(run):
                raise Denied(
                    "pricing_release_mismatch", "This request does not use that release.", 409
                )
            if not _verified(run) or not _fresh(s, run, run["source_evidence"]):
                raise Denied("review_evidence_stale", "The trusted source is no longer fresh.", 409)
            if (packet_digest is not None or run.get("refreshed_packet")) and packet_digest != run[
                "packet"
            ]["digest"]:
                raise Denied(
                    "review_superseded",
                    "The source changed when it was read again. Review the current packet.",
                    409,
                )
        reason = reason.strip() if reason is not None else ""
        if action == "approve" and reason:
            raise Denied(
                "approval_has_return_reason",
                "Choose Return to send a return reason, or approve without it.",
                422,
            )
        if action == "return" and (not reason or len(reason) > 500):
            raise Denied(
                "return_reason_required", "Enter a return reason of 1 to 500 characters.", 422
            )
        decision = {
            "reviewer": reviewer,
            "action": action,
            "at": s.clock(),
            "packet_digest": run["packet"]["digest"],
            "not_raiser_confirmed": not_raiser_confirmed,
        }
        if action == "return":
            decision["reason"] = reason
        status_after = "approved" if action == "approve" else "returned"
        run = {**run, "status": status_after, "decision": decision}
        saved = None
        if action == "approve":
            # Validate the prospective approval with the same checks used on readback.
            # A self-consistent packet may still belong to another resubmission.
            try:
                if run["id"] != run_id or run["packet"]["request"]["division"] != run["division"]:
                    raise ValueError
                saved = packet.approval_result(run)
            except (KeyError, TypeError, ValueError):
                raise Denied(
                    "integrity_failed", "The pricing approval failed verification.", 409
                ) from None
        # The decision, saved result and both journal entries share the outer commit.
        with s.store.write():
            # The shared version life cycle, read in this same write: a suspended or declined
            # version takes no decision, and a retired one only within its window (BU-10). A
            # private case store rehearses a draft's cases and holds no version to check.
            if not getattr(s, "_private_case", False):
                releases.require_runnable(s, team, run["release"])
            _finish_run(s, team, run_id)
            recording.change(
                s,
                team,
                reviewer,
                "review_decision",
                RUNS,
                run_id,
                digest(decision),
                recording.Change(RUNS, run_id, run),
                packet_digest=decision["packet_digest"],
                request_id=run_id,
                time=decision["at"],
            )
            if saved is not None:
                recording.change(
                    s,
                    team,
                    reviewer,
                    "save_result",
                    RESULTS,
                    run_id,
                    digest(saved),
                    recording.Change(RESULTS, run_id, saved, insert=True),
                    packet_digest=decision["packet_digest"],
                    request_id=run_id,
                    time=decision["at"],
                )
                # The answer returns the saved result: a read of content, recorded in the
                # same commit as the decision (lane 9H, OBS-6).
                content_access.record_read(s, team, reviewer, run_id, "result")
    return {"run_id": run_id, "status": status_after, "result": saved}


def _download_pin(
    s: Any,
    team: str,
    subject: str,
    run_id: str,
    attachment_id: str,
    rights: Rights,
) -> tuple[dict[str, Any], dict[str, Any], tuple[str, str], AttachmentInfo]:
    if callers.is_blocked(s, team, subject):
        raise callers.blocked()
    reviews.authorize(s, team, subject, "read")
    if rights is not None and "read" not in rights:
        raise content_access.refused()
    run = s.get(RUNS, run_id, team)
    if not _may_read(s, team, subject, run, rights):
        raise content_access.refused()
    pin = s.get(PINS, run_id, team, required=False)
    if pin is None or run.get("packet") is None:
        raise Denied("attachment_not_available", "The attachment is not available.", 404)
    try:
        release_digest = run["release"]["release_digest"]
        packet_body = run["packet"]
        packet_digest = packet_body["digest"]
        if (
            run["id"] != run_id
            or any(pin[key] != run[key] for key in ("request_id", "edition", "division"))
            or pin["run_id"] != run_id
            or pin.get("release_digest", release_digest) != release_digest
            or pin.get("packet_digest", packet_digest) != packet_digest
            or digest({k: v for k, v in packet_body.items() if k != "digest"}) != packet_digest
        ):
            raise ValueError("attachment binding changed")
        entries = [entry for entry in pin["files"] if entry["attachment_id"] == attachment_id]
        if not entries:
            raise Denied("attachment_not_available", "The attachment is not available.", 404)
        if len(entries) != 1:
            raise ValueError("duplicate attachment binding")
        info = AttachmentInfo.model_validate(entries[0])
        if "packet_digest" not in pin and not any(
            entry["attachment_id"] == attachment_id
            and entry.get("bytes_digest") == info.bytes_digest
            for entry in packet_body["attachments"]
        ):
            raise ValueError("legacy attachment is not bound to the packet")
    except (KeyError, TypeError, ValueError):
        raise Denied(
            "attachment_binding_invalid", "The attachment binding failed verification.", 409
        ) from None
    return run, pin, (release_digest, packet_digest), info


def download(
    s: Any,
    team: str,
    subject: str,
    run_id: str,
    attachment_id: str,
    admitter: PricingAdmitter,
    rights: Rights = None,
    *,
    revalidate_caller: Callable[[], None] | None = None,
) -> Download:
    """Fetch one pinned file, then recheck the caller and pin before recording the access.

    With the broker service behind this admitter there is one path: ``download_through_broker``,
    under the profile the admitter was built with."""
    if admitter.service is not None:
        return download_through_broker(
            s,
            team,
            subject,
            run_id,
            attachment_id,
            admitter.service,
            rights,
            revalidate_caller=revalidate_caller,
            profile=admitter.profile,
        )
    with s.lock:
        _, pin, version, info = _download_pin(s, team, subject, run_id, attachment_id, rights)
    if admitter.attachments is None:
        raise Denied("attachment_not_available", "The attachment is not available.", 404)
    file = attachment_reviews.fetch_pinned(
        admitter.attachments, pin["request_id"], pin["edition"], info
    )
    _hand_over(
        s, team, subject, run_id, attachment_id, rights, pin, version, file.data, revalidate_caller
    )
    return file


def _hand_over(
    s: Any,
    team: str,
    subject: str,
    run_id: str,
    attachment_id: str,
    rights: Rights,
    pin: dict[str, Any],
    version: tuple[str, str],
    data: bytes,
    revalidate_caller: Callable[[], None] | None,
) -> None:
    """The one write that ends every download, however the file was fetched: recheck the caller
    and the pin, then record one metadata-only access for bytes that are the pinned file."""
    with s.lock, s.store.write():
        if revalidate_caller is not None:
            revalidate_caller()
        run, current, current_version, current_info = _download_pin(
            s, team, subject, run_id, attachment_id, rights
        )
        if current != pin or current_version != version:
            raise Denied("attachment_binding_invalid", "The attachment binding changed.", 409)
        if not in_scope(s, team, subject, run["division"]):
            raise content_access.refused()
        # One metadata-only record, only for bytes that are the file pinned (lane 9H).
        content_access.record_attachment_read(
            s,
            team,
            _caller(s, team, subject, rights),
            run_id,
            run["submitter"],
            attachment_id=attachment_id,
            pinned_digest=current_info.bytes_digest,
            data=data,
        )


# A download through the broker (06-SPECS 4.1, 4.7 and 14): its own intent and receipt,
# metadata only, beside the access record. Nothing of the run, packet or result is written.
DOWNLOAD_INTENTS = "attachment_download_intent"
DOWNLOAD_RECEIPTS = "attachment_download_receipt"


class _StoreLedger:
    """Each record is its own committed write. The access record is ``_hand_over``'s.

    Each write first finds its run still there, in the same transaction, so a download that
    meets a retention sweep is refused rather than leaving records of a retained run."""

    def __init__(self, s: Any, team: str, run_id: str, hand_over: Callable[[], None]) -> None:
        self._s, self._team, self._run_id, self._hand_over = s, team, run_id, hand_over

    def _run_kept(self, binding: broker_contract.Binding) -> None:
        if binding.run_id != self._run_id or binding.workspace != self._team:
            raise Denied(
                broker_contract.RECEIPT_UNBOUND, "The download is bound to another run.", 409
            )
        if self._s.get(RUNS, self._run_id, self._team, required=False) is None:
            raise _unavailable()

    def save_intent(self, intent: broker_contract.Intent) -> None:
        with self._s.lock, self._s.store.write():
            self._run_kept(intent.binding)
            self._s.put(DOWNLOAD_INTENTS, intent.binding.call_id, self._team, asdict(intent))

    def save_receipt(self, receipt: broker_contract.Receipt) -> None:
        key = receipt.binding.call_id
        with self._s.lock, self._s.store.write():
            self._run_kept(receipt.binding)
            saved = self._s.get(DOWNLOAD_INTENTS, key, self._team, required=False)
            intent = None
            if saved is not None:
                intent = broker_contract.Intent(
                    broker_contract.OperationRef(**saved["operation"]),
                    broker_contract.Binding(**saved["binding"]),
                )
            if not broker_contract.receipt_bound(receipt, intent):
                raise Denied(
                    broker_contract.RECEIPT_UNBOUND,
                    "The download receipt has no matching saved intent.",
                    409,
                )
            self._s.put(DOWNLOAD_RECEIPTS, key, self._team, asdict(receipt))

    def record_access(self, receipt: broker_contract.Receipt) -> None:
        self._hand_over()


def download_through_broker(
    s: Any,
    team: str,
    subject: str,
    run_id: str,
    attachment_id: str,
    client: broker_contract.BrokerClient,
    rights: Rights = None,
    *,
    revalidate_caller: Callable[[], None] | None = None,
    profile: Profile,
) -> Download:
    """Fetch one pinned file through the broker's ``fetch-attachment`` and hand it over.

    ``profile`` is the running Studio's own, from its configuration; nothing here reads it
    from the process environment.

    A reader who may not read it is refused before anything is written or asked. Otherwise:
    an intent, the bounded attempts, a receipt, studio's own decoding against the pin with lane
    9I's decoder, and then ``_hand_over``, the same single write the in-process path ends with.
    A refused, failed or unverified fetch leaves its receipt and no access record."""
    from ..broker.attachment_operations import FETCH_REF
    from ..broker.attachment_wire import download_encoded_limit
    from ..broker.pricing_source import Observation as SourceObservation
    from . import remote

    with s.lock:
        run, pin, version, info = _download_pin(s, team, subject, run_id, attachment_id, rights)
    if not pin["edition"] or info.is_restricted or info.bytes_digest is None:
        raise Denied("attachment_not_available", "The attachment is not available.", 404)
    if profile not in ("development", "production"):
        raise ValueError("A download needs the running Studio's profile.")
    pinned = broker_contract.DownloadPin(
        pin["request_id"],
        pin["edition"],
        attachment_id,
        info.bytes_digest,
        info.size,
        info.media_type,
    )
    call_id = "dl_" + uuid4().hex[:24]
    held: list[Download] = []

    def verified(answer: broker_contract.BrokerAnswer) -> bool:
        seen = answer.observation.answered_by
        if not isinstance(seen, broker_contract.SourceAnswered):
            return False
        # Size, output digest, source name and the run's recorded mark (lane 9B), first.
        try:
            remote.check_download(answer, run, profile)
        except remote.Unchecked:
            return False
        decoded = Download.from_wire(
            answer.output,
            observation=SourceObservation(
                seen.name,
                seen.version,
                seen.data == "synthetic",
                datetime.fromisoformat(answer.observation.ended_at),
            ),
            expected_digest=pinned.bytes_digest,
            expected_size=pinned.size,
            expected_media_type=pinned.media_type,
        )
        # Studio's own pins: size, media type and digest again, and the name pinned at admission.
        try:
            held.append(remote.pinned_file(decoded, pinned, info.name))
        except remote.Unchecked:
            return False
        return True

    def hand_over() -> None:
        _hand_over(
            s,
            team,
            subject,
            run_id,
            attachment_id,
            rights,
            pin,
            version,
            held[0].data,
            revalidate_caller,
        )

    answer = broker_contract.fetch_for_reader(
        client,
        _StoreLedger(s, team, run_id, hand_over),
        FETCH_REF,
        lambda attempt: broker_contract.download_binding(
            team, run_id, call_id, attempt, pinned, "real"
        ),
        pinned.inputs(),
        broker_contract.CallLimits(
            broker_contract.TIME_LIMITS["read"][2], download_encoded_limit(), 0
        ),
        verified,
    )
    if answer is None or not held:
        raise Denied("attachment_not_available", "The attachment is not available.", 502)
    return held[0]


def attachment_list(
    s: Any, team: str, subject: str, run_id: str, rights: Rights = None
) -> list[dict[str, Any]]:
    reviews.authorize(s, team, subject, "read")
    run = s.get(RUNS, run_id, team)
    if not _may_read(s, team, subject, run, rights):
        raise content_access.refused()
    pin = s.get(PINS, run_id, team, required=False)
    return [] if pin is None else list(pin["files"])
