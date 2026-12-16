"""Execute and judge synthetic examples in a private in-process workflow runtime."""

from collections.abc import Callable, Mapping, Sequence
from queue import Empty, Queue
from threading import BoundedSemaphore, Thread
from time import monotonic
from typing import Any, Literal, cast
from uuid import uuid4

from workflow_studio_sdk import DecisionRequest, Scenario, WorkflowBundle
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.contracts import comparison_key, digest
from workflow_studio_sdk.models import RunView

from . import custom_logic, finance, governance, recording, reviews, type_packs
from .audit_chain import AuditChain
from .contracts import Denied, Workflow
from .finance_models import CaseUpdate
from .fixtures import operations, template
from .model_adapter import ScriptedAdapter
from .row_auth import cursor_key
from .runtime import WorkflowRuntime
from .store import IDENTITY, Store, memory

CASE_TEAM = "example"
REQUESTER = "case-requester"
REVIEWER = "case-reviewer"
CASE_SECONDS = 2
SET_SECONDS = 30
MAX_CASES = 12
_WORKERS = BoundedSemaphore(8)


class _PrivateAuditChain:
    """The journal a case run's private store keeps, with nothing anchored or verified.

    The recorder writes every authority change with an audit entry, so a case run's changes
    go through it too and leave entries in the private store. The store is thrown away with
    the run, so there is no one to anchor them to, nothing to verify and no restore to
    reconcile: the chain is always healthy and this only reports the journal's last entry.
    """

    def __init__(self, runtime: "CaseRuntime") -> None:
        self._runtime = runtime
        self.pending: set[str] = set()

    def status(self, team: str) -> str:
        return "ok"

    def require_writer(self, team: str) -> None:
        return None

    def tail(self, team: str, *, allow_anchored_tail: bool = False) -> dict[str, Any] | None:
        return recording.journal_tail(self._runtime, team)


class CaseRuntime(WorkflowRuntime):
    """The workflow engine with a private store, synthetic adapters, and two actors."""

    _private_case = True

    def __init__(self, pack: type_packs.TypePack | None = None) -> None:
        self._case_pack = pack
        private = memory.MemoryStore()
        # The private store keeps the contract's shape for everything the engine calls; the
        # casts say so to the type checker, which cannot see a structural match here.
        self.store = cast(Store, private)
        self._configure_runtime(ScriptedAdapter(), True, fixtures=False)
        self.lock = private.lock
        self.audit_chain = cast(AuditChain, _PrivateAuditChain(self))
        try:
            self._store_id = private.get(*IDENTITY)["id"]
            self._event_key = cursor_key(private.key(), self._store_id)
            self._prior_event_keys = ()
            self._seed()
        except BaseException:
            self.close()
            raise

    def _seed(self) -> None:
        # The two actors exist only inside this private store, and are recorded like any
        # other principal: the recorder is the only writer of authority records (AR-03).
        recording.principal(
            self,
            CASE_TEAM,
            "case-runtime",
            REQUESTER,
            {
                "enabled": True,
                "permissions": [
                    "read",
                    "submit",
                    "author",
                    "author_rule",
                    "author_uncertified",
                    "publish",
                    "synthetic_ledger_write",
                ],
            },
        )
        recording.principal(
            self,
            CASE_TEAM,
            "case-runtime",
            REVIEWER,
            {
                "enabled": True,
                "permissions": ["read", "review", "approve_tool", "activate", "manage_releases"],
            },
        )
        finance.provision(self, CASE_TEAM, reviewers={REQUESTER: False, REVIEWER: True})
        if self._case_pack is not None:
            return
        with self.joined():
            for operation in operations():
                # Registered by one actor and approved by the other, as any operation is.
                governance.registration(
                    self, CASE_TEAM, operation.model_dump(), REQUESTER, actor_kind="system"
                )
                self.approve(CASE_TEAM, operation.id, actor=REVIEWER)

    def offered_types(self) -> tuple[CertifiedType, ...]:
        if self._case_pack is None:
            return super().offered_types()
        return (self._case_pack.descriptor,)

    def _reserving_types(self) -> tuple[CertifiedType, ...]:
        if self._case_pack is None:
            return super()._reserving_types()
        return self.offered_types()

    def draft_pack(self, spec: Workflow) -> type_packs.TypePack | None:
        if self._case_pack is None:
            return super().draft_pack(spec)
        kind = self._case_pack.descriptor
        if spec.certified_type == kind.pin() or (
            spec.certified_type is None and spec.id == kind.workflow_id
        ):
            return self._case_pack
        raise Denied("case_artifacts_unavailable", "The frozen case type is unavailable.", 409)

    def release_pack(self, release: Mapping[str, Any]) -> type_packs.TypePack | None:
        if self._case_pack is None:
            return super().release_pack(release)
        return self.draft_pack(Workflow.model_validate(release["material"]["spec"]))

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.store.close()

    def publish_example(self, bundle: WorkflowBundle) -> str:
        workflow = bundle.content.workflow
        pack = self.draft_pack(workflow)
        if pack is not None:
            with self.joined():
                if self._case_pack is None:
                    type_packs.install(self, CASE_TEAM, pack, author=REQUESTER, approver=REVIEWER)
                for rule in workflow.logic_definitions.values():
                    custom_logic.install_version(
                        self, CASE_TEAM, rule, author=REQUESTER, approver=REVIEWER
                    )

        if workflow.id == "service-brief" and digest(template()) != digest(workflow):
            raise ValueError("Use a unique workflow ID in the test bundle.")
        with self.joined():
            for op in bundle.content.operations:
                existing = self.get("operation", op.id, CASE_TEAM, required=False)
                if existing is None and self._case_pack is not None:
                    # This is the approved contract from the checked draft or frozen release.
                    finance.verify_operation(op)
                    governance.registration(
                        self, CASE_TEAM, op.model_dump(), REQUESTER, actor_kind="system"
                    )
                elif existing is None:
                    self.register(CASE_TEAM, op, actor=REQUESTER)
                elif digest(existing["operation"]) != digest(op):
                    raise ValueError("The bundled operation differs from the built-in fixture.")
                owner = self.get("operation_governance", op.id, CASE_TEAM)
                if owner.get("approved_by") != REVIEWER or existing is None:
                    self.approve(CASE_TEAM, op.id, actor=REVIEWER)
        draft = self.save(CASE_TEAM, workflow, 0, actor=REQUESTER)
        release = self.publish(CASE_TEAM, workflow.id, draft["revision"], actor=REQUESTER)
        self.activate(CASE_TEAM, release["id"], actor=REVIEWER)
        return str(release["id"])


def _timeout() -> Denied:
    return Denied("case_time_limit", "The example cases exceeded their time budget.", 409)


def run_set[T, R](items: Sequence[T], evaluate: Callable[[T], R]) -> list[R]:
    # Load the shared interpreter before starting any individual case's deadline.
    # A fresh SDK process has not imported LangGraph or its checkpoint saver yet.
    from . import graph  # noqa: F401
    from .checkpoints import LocalCheckpoints  # noqa: F401

    if len(items) > MAX_CASES:
        raise Denied("case_set_too_large", "Run at most 12 example cases at a time.", 422)
    ends = monotonic() + SET_SECONDS
    results = []
    for item in items:
        deadline = min(monotonic() + CASE_SECONDS, ends)
        if not _WORKERS.acquire(timeout=max(0, deadline - monotonic())):
            raise _timeout()
        finished: Queue[tuple[bool, Any]] = Queue(maxsize=1)

        def work(item: T = item, finished: Queue[tuple[bool, Any]] = finished) -> None:
            try:
                finished.put((True, evaluate(item)))
            except BaseException as error:
                finished.put((False, error))
            finally:
                _WORKERS.release()

        # A slow synchronous fixture can only affect its private store. Bound the
        # caller's wait and cap the number of workers that may still be unwinding.
        if deadline <= monotonic():
            _WORKERS.release()
            raise _timeout()
        try:
            Thread(target=work, daemon=True, name="studio-example").start()
        except BaseException:
            _WORKERS.release()
            raise
        try:
            success, value = finished.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            raise _timeout() from None
        if monotonic() > deadline:
            raise _timeout()
        if not success:
            raise value
        results.append(value)
    return results


def prepare_inputs(runtime: CaseRuntime, bundle: WorkflowBundle, inputs: dict[str, Any]) -> None:
    workflow = bundle.content.workflow
    pack = runtime.draft_pack(workflow)
    if workflow.id in finance.WORKFLOW_IDS:
        dossier = inputs["dossier"]
        if pack is None:
            source_time = str(dossier["source_as_of"])
            runtime.clock = lambda: source_time
        finance.update_case(
            runtime,
            CASE_TEAM,
            REQUESTER,
            dossier["acr_id"],
            CaseUpdate(dossier=dossier, expected_generation=0, request_key=uuid4().hex),
        )
    elif pack is not None:
        pack.before_submit(runtime, CASE_TEAM, REQUESTER, inputs)


def evaluate_case(
    runtime: CaseRuntime,
    bundle: WorkflowBundle,
    inputs: dict[str, Any],
    *,
    action: Literal["approve", "reject"] | None = None,
) -> tuple[RunView, dict[str, Any] | None]:
    workflow = bundle.content.workflow
    release = runtime.publish_example(bundle)
    prepare_inputs(runtime, bundle, inputs)
    if any(node.kind == "review" for node in workflow.nodes):
        admitted = runtime.submit(CASE_TEAM, release, inputs, uuid4().hex, actor=REQUESTER)
        runtime.work_next()
        run = RunView.model_validate(runtime.view(CASE_TEAM, admitted["id"]))
    else:
        run = RunView.model_validate(
            runtime.run(CASE_TEAM, release, inputs, uuid4().hex, actor=REQUESTER)
        )
    if action is None or run.status != "awaiting_review" or run.approval is None:
        return run, None
    record = reviews.record(runtime, CASE_TEAM, run.approval.review_id)
    fields = record["packet"]["fields"]
    try:
        reviews.decide(
            runtime,
            CASE_TEAM,
            REVIEWER,
            run.approval.review_id,
            DecisionRequest(
                packet_digest=record["packet_digest"],
                decision=action,
                reason="Synthetic example decision.",
                idempotency_key=uuid4().hex,
            ),
        )
    except Denied as error:
        return run, {"fields": fields, "code": error.code}
    runtime.work_next()
    return RunView.model_validate(runtime.view(CASE_TEAM, run.id)), {"fields": fields}


def run_bundle_tests(bundle: WorkflowBundle) -> dict[str, Any]:
    """Offline SDK scenarios use the same private execution as the server cases."""
    type_packs.validate()

    def evaluate(case: Scenario) -> dict[str, Any]:
        runtime = CaseRuntime()
        try:
            pack = runtime.draft_pack(bundle.content.workflow)
            inputs = pack.refresh_input(case.inputs, runtime.clock()) if pack else case.inputs
            run, _ = evaluate_case(runtime, bundle, inputs)
            passed = run.status == case.status
            report: dict[str, Any] = {"name": case.name, "status": run.status}
            if case.status == "blocked":
                passed = (
                    passed
                    and run.result is None
                    and run.reason is not None
                    and run.reason.code == case.reason
                )
            elif case.status == "awaiting_review":
                passed = (
                    passed
                    and run.result is None
                    and run.approval is not None
                    and run.approval.status == "pending"
                )
            elif run.result is not None:
                receipt = runtime.receipt(CASE_TEAM, run.id, run.result.receipt_id)
                passed = (
                    passed
                    and digest(receipt["payload"]) == digest(run.result.fields)
                    and all(
                        key in run.result.fields
                        and comparison_key(run.result.fields[key]) == comparison_key(value)
                        for key, value in case.expected_fields.items()
                    )
                )
                report["publish_node"] = receipt["node_id"]
            else:
                passed = False
            return {**report, "passed": passed}
        finally:
            runtime.close()

    reports = run_set(bundle.content.tests, evaluate)
    return {
        "mode": "synthetic/offline",
        "workflow": bundle.content.workflow.id,
        "passed": bool(reports) and all(report["passed"] for report in reports),
        "cases": reports,
        "case_count": len(reports),
        "digest": bundle.digest,
    }
