"""Trusted offline freshness policy and source-version bindings, separate from capture time."""

from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING, Any

from workflow_studio_sdk.origins import DETERMINISTIC_CONNECTIONS

from .contracts import Denied, Operation, Workflow, digest
from .health import worker_stopping
from .interfaces.broker import TIME_LIMITS
from .store.due import schedule

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime


@dataclass(frozen=True)
class Policy:
    expires_after_seconds: int = 3600
    evidence_max_age_seconds: int = 3600

    def __post_init__(self) -> None:
        if not all(
            60 <= n <= 86400 for n in (self.expires_after_seconds, self.evidence_max_age_seconds)
        ):
            raise ValueError("Invalid trusted review freshness policy.")


def source_is_fresh(now: datetime, as_of: datetime, maximum_age: int) -> bool:
    """The source's watermark must be within the trusted review window."""
    return 0 <= (now - as_of).total_seconds() <= maximum_age


def seed(s: "WorkflowRuntime", team: str, operation: Operation) -> None:
    if operation.connection not in DETERMINISTIC_CONNECTIONS:
        return
    if s.get("fixture_source", operation.id, team, required=False) is None:
        # This version is the fixed offline fixture data, not a claim about a live source.
        s._insert(
            "fixture_source", operation.id, team, {"version": digest(operation), "as_of": s.clock()}
        )


def observe(s: "WorkflowRuntime", team: str, operation: Operation) -> dict[str, str] | None:
    if operation.connection not in DETERMINISTIC_CONNECTIONS:
        return None
    # The source's version is read through the broker, like every other source read.
    raw = s.broker_client.source_version(team, operation)
    try:
        if not isinstance(raw, dict) or not isinstance(raw["version"], str) or not raw["version"]:
            raise ValueError()
        as_of = datetime.fromisoformat(raw["as_of"])
        if as_of.tzinfo is None:
            raise ValueError()
        return {"operation_id": operation.id, "version": raw["version"], "as_of": raw["as_of"]}
    except (TypeError, ValueError, KeyError):
        raise Denied(
            "review_source_unverified", "Trusted source version and as-of time are required.", 409
        ) from None


def bind(
    s: "WorkflowRuntime",
    team: str,
    operation: Operation | None,
    receipt: dict[str, Any],
    snapshot: dict[str, str] | None,
) -> None:
    if snapshot is None or operation is None:
        return
    # With the broker as a service the snapshot is the broker's own answer to this read, so
    # there is no window in which the source could have changed under it.
    if not s.broker_client.remote and observe(s, team, operation) != snapshot:
        raise Denied(
            "review_superseded", "The source changed while this observation was produced.", 409
        )
    s._insert(
        "receipt_source", receipt["id"], team, {**snapshot, "receipt_digest": digest(receipt)}
    )


def check(
    s: "WorkflowRuntime",
    team: str,
    run: dict[str, Any],
    maximum_age: int,
    receipt_ids: list[str] | None = None,
) -> None:
    now = datetime.fromisoformat(s.clock())
    release = s.release(team, run["release_id"])
    operations = release["material"]["operations"]
    for receipt_id in receipt_ids if receipt_ids is not None else run["receipts"].values():
        receipt = s.receipt(team, run["id"], receipt_id)
        operation = operations.get(receipt["operation_id"])
        if operation is None:
            continue
        op = Operation.model_validate(operation)
        if op.connection not in DETERMINISTIC_CONNECTIONS:
            continue
        pinned = _pin(s, team, receipt, op)
        # A status read only describes the verified evidence on file. A decision, review
        # continuation or publish also needs the independent out-of-lock confirmation below.
        if not s.broker_client.remote:
            current = observe(s, team, op)
            if {k: pinned[k] for k in ("operation_id", "version", "as_of")} != current:
                raise _superseded()
        limit = min(maximum_age, s.review_policy.evidence_max_age_seconds)
        if not source_is_fresh(now, datetime.fromisoformat(pinned["as_of"]), limit):
            raise _stale()


def _unverified() -> Denied:
    return Denied("review_source_unverified", "The source observation is not verified.", 409)


def _superseded() -> Denied:
    return Denied("review_superseded", "The source version changed. Prepare a new proposal.", 409)


def _stale() -> Denied:
    return Denied("review_evidence_stale", "The trusted source is no longer fresh.", 409)


def _fenced() -> Denied:
    return Denied("worker_fenced", "This worker no longer owns the run.", 409)


def _pin(s: "WorkflowRuntime", team: str, receipt: dict[str, Any], op: Operation) -> dict[str, Any]:
    pinned = s.get("receipt_source", receipt["id"], team, required=False)
    if (
        pinned is None
        or pinned.get("receipt_digest") != digest(receipt)
        or pinned.get("operation_id") != op.id
        or not pinned.get("version")
        or (s.broker_client.remote and not pinned.get("data"))
    ):
        raise _unverified()
    return pinned


@dataclass(frozen=True)
class Source:
    operation: Operation
    receipt: dict[str, Any]
    pin: dict[str, Any]


@dataclass(frozen=True)
class Snapshot:
    """Facts authorized under the lock, including the signed epoch and all receipt bindings."""

    team: str
    generation: int
    run: dict[str, Any]
    governance: dict[str, Any]
    review: dict[str, Any] | None
    sources: tuple[Source, ...]
    maximum_age: int
    client: object
    lease: object

    def owns(self, s: "WorkflowRuntime") -> bool:
        return (
            not worker_stopping()
            and not s.closed
            and s.store.lease.held
            and self.lease is s.store.lease
            and self.generation == schedule(s.store).generation
            and self.client is s.broker_client
        )

    def revalidate(self, s: "WorkflowRuntime") -> None:
        if not self.owns(s) or capture(s, self.team, self.run["id"]) != self:
            raise _fenced()


def capture(s: "WorkflowRuntime", team: str, run_id: str) -> Snapshot:
    """Call under the writer lock, before dispatch and again at settlement."""
    from . import evidence, governance, recording, review_deadlines, reviews, versions

    if worker_stopping() or s.closed or not s.store.lease.held:
        raise _fenced()
    recording.require_decisions(s, team)
    run = s.get("run", run_id, team)
    if run["status"] not in ("awaiting_review", "running") or run.get("_superseded_by"):
        raise _fenced()
    release = s.release(team, run["release_id"])
    if release["digest"] != run["release_digest"]:
        raise _unverified()
    state = governance.state(s, team, run["release_id"])
    if state["status"] != "active" and not versions.in_grace(s, state):
        raise _fenced()
    actor = run["_submitter"]
    reviews.authorize_submitter(s, team, actor)
    spec = Workflow.model_validate(release["material"]["spec"])
    s.certified_release_check(team, release)
    pack = s.release_pack(release)
    s._type_authorize(team, actor, spec, pack, "submit")
    maximum_age = s.review_policy.evidence_max_age_seconds
    saved = None
    receipt_ids = list(run["receipts"].values())
    if run.get("_review_id"):
        saved = reviews.record(s, team, run["_review_id"])
        if run["status"] == "awaiting_review" and (
            saved["status"] != "pending" or saved["decision"]
        ):
            raise _fenced()
        reviews.binding(s, team, run, saved)
        packet = saved["packet"]
        if datetime.fromisoformat(s.clock()) >= review_deadlines.expiry(s, packet):
            raise Denied(
                "review_expired", "The review expired. Start a new run with current evidence.", 409
            )
        maximum_age = min(maximum_age, packet["evidence_max_age_seconds"])
        receipt_ids = list(packet["receipt_digests"])
        if saved["decision"]:
            reviewer = saved["decision"]["reviewer"]
            if reviewer == actor:
                raise _fenced()
            reviews.authorize(s, team, reviewer, "read")
            reviews.authorize(s, team, reviewer, "review")
            s._type_authorize(team, reviewer, spec, pack, "review")
    evidence.check(s, team, run, receipt_ids)
    operations = release["material"]["operations"]
    for raw in operations.values():
        s._assert_approved(team, Operation.model_validate(raw))
    sources = []
    for receipt_id in receipt_ids:
        receipt = s.receipt(team, run_id, receipt_id)
        raw = operations.get(receipt["operation_id"])
        if raw is not None:
            operation = Operation.model_validate(raw)
            if operation.connection in DETERMINISTIC_CONNECTIONS:
                sources.append(Source(operation, receipt, _pin(s, team, receipt, operation)))
    return Snapshot(
        team,
        schedule(s.store).generation,
        run,
        state,
        saved,
        tuple(sources),
        maximum_age,
        s.broker_client,
        s.store.lease,
    )


@dataclass(frozen=True)
class Confirmation:
    snapshot: Snapshot
    answers: tuple[tuple[Source, dict[str, Any]], ...]
    deadline: float

    def validate(self, s: "WorkflowRuntime", *, allow_changes: bool = False) -> None:
        self.snapshot.revalidate(s)
        now = datetime.fromisoformat(s.clock())
        if monotonic() >= self.deadline:
            raise _unverified()
        for source, answer in self.answers:
            if not source_is_fresh(
                now, datetime.fromisoformat(answer["as_of"]), self.snapshot.maximum_age
            ):
                raise _stale()
            if not allow_changes and moved(source, answer):
                raise _superseded()


def moved(source: Source, answer: dict[str, Any]) -> bool:
    return (answer["version"], answer.get("data")) != (
        source.pin["version"],
        source.pin.get("data"),
    )


def reread(s: "WorkflowRuntime", snapshot: Snapshot, *, stale_only: bool = False) -> Confirmation:
    """Only this phase talks to the remote broker. Never hold the store across it."""
    answers = []
    now = datetime.fromisoformat(s.clock())
    deadline = monotonic() + TIME_LIMITS["read"][2]

    def remaining() -> float:
        return deadline - monotonic()

    for source in snapshot.sources:
        if stale_only and source_is_fresh(
            now, datetime.fromisoformat(source.pin["as_of"]), snapshot.maximum_age
        ):
            continue
        if not snapshot.owns(s):
            raise _fenced()
        if remaining() <= 0:
            raise _unverified()
        if s.broker_client.remote:
            answer = s.broker_client.reread(
                snapshot.team, snapshot.run, source.receipt, source.operation, remaining
            )
        else:
            answer = observe(s, snapshot.team, source.operation)
        if (
            remaining() <= 0
            or not isinstance(answer, dict)
            or answer.get("operation_id") != source.operation.id
            or not isinstance(answer.get("version"), str)
            or not answer["version"]
            or (s.broker_client.remote and not answer.get("data"))
        ):
            raise _unverified()
        try:
            if datetime.fromisoformat(answer["as_of"]).tzinfo is None:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise _unverified() from None
        answers.append((source, answer))
    return Confirmation(snapshot, tuple(answers), deadline)


def confirm_running(
    s: "WorkflowRuntime", team: str, run_id: str, epoch: int
) -> Confirmation | None:
    """The caller validates the answer under the lock before making a review transition."""
    if not s.broker_client.remote:
        return None
    with s.lock:
        run = s.assert_worker(team, run_id, epoch)
        if run.get("_finance"):
            return None
        snapshot = capture(s, team, run_id)
    return reread(s, snapshot)
