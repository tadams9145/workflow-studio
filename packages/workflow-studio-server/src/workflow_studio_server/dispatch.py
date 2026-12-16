"""Reconcile a generic operation against the frozen release and its signed inputs.

The graph checkpoints between nodes. A Studio dispatch lives inside one node, so its
identity, intent and attempt reservation must commit independently of the next checkpoint.
"""

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from . import finance, reviews, versions
from .broker.table import reference
from .contracts import Denied, Operation, Workflow, digest
from .interfaces.broker import Binding, Intent

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

UNKNOWN_OUTCOME = "The operation outcome is uncertain; automatic replay is refused."
MAX_ATTEMPTS = 3


def call_id(workspace: str, run_id: str, step_id: str) -> str:
    return "call_" + digest([workspace, run_id, step_id])[:24]


def invalid() -> Denied:
    return Denied("checkpoint_integrity", "The interrupted operation failed verification.", 409)


def identity(
    s: "WorkflowRuntime", run: dict[str, Any], operation: Operation, inputs_digest: str
) -> dict[str, Any]:
    """A single slot per node. Changed facts enter the generic executor as a new run."""
    node_id = run["next_node"]
    ref = reference(operation)
    if ref.effect not in ("read", "generate"):
        raise Denied("outcome_unknown", UNKNOWN_OUTCOME, 409)
    binding = Binding(
        run["team"],
        run["id"],
        node_id,
        call_id(run["team"], run["id"], node_id),
        1,
        inputs_digest,
        "case" if s._case_rehearsal else "real",
    )
    return {
        "intent": asdict(Intent(ref, binding)),
        "generation": digest(
            [
                run["release_id"],
                run["release_digest"],
                run["_submitter"],
                run["inputs"],
                run.get("_finance"),
                run["receipts"],
            ]
        ),
        "invocation_id": run["steps"][-1]["invocation_id"],
        "epoch": run["_execution"]["epoch"],
        "window": run.get("_source_hold", {}).get("retries", 0),
    }


def authorize(s: "WorkflowRuntime", team: str, run: dict[str, Any]) -> Operation:
    """Recheck the claim's authority immediately before sending and accepting an answer."""
    if not s.store.lease.held:
        raise Denied("worker_fenced", "This worker no longer owns the run.", 409)
    reviews.authorize_submitter(s, team, run.get("_submitter"))
    versions.require_runnable(s, team, run["release_id"])
    release = s.release(team, run["release_id"])
    if release["digest"] != run["release_digest"] or run["team"] != team:
        raise invalid()
    spec = Workflow.model_validate(release["material"]["spec"])
    node = next(n for n in spec.nodes if n.id == run["next_node"])
    if node.kind != "operation" or node.operation is None:
        raise Denied("outcome_unknown", UNKNOWN_OUTCOME, 409)
    s._type_authorize(team, run["_submitter"], spec, s.release_pack(release), "submit")
    if finance.protected(spec):
        finance.eligible(s, team, run)
    operation = Operation.model_validate(release["material"]["operations"][node.operation])
    s._assert_approved(team, operation)
    return operation


def guard(s: "WorkflowRuntime", team: str, run_id: str, dispatch: dict[str, Any]) -> dict[str, Any]:
    run = s._assert_invocation(team, run_id, dispatch["epoch"], dispatch["invocation_id"])
    s.check_source_deadline(run)
    if run["_execution"].get("dispatch") != dispatch:
        raise invalid()
    return reconcile(s, team, run)


def _first_legacy_read(execution: dict[str, Any], slot: dict[str, Any]) -> bool:
    intent = slot["intent"]
    return (
        "checkpoint" not in execution
        and intent["operation"]["effect"] == "read"
        and execution["node_attempts"][intent["binding"]["step_id"]] == 1
        and slot["window"] == 0
    )


def _unstarted(slot: dict[str, Any]) -> dict[str, Any]:
    """The UAT-3 writer saved the started invocation before it opened a broker attempt."""
    return {
        "legacy_pre_dispatch": True,
        "generation": slot["generation"],
        "dispatch": digest(slot),
        "window": 0,
        "in_window": 0,
        "attempts": 0,
        "charges": [],
    }


def reconcile(s: "WorkflowRuntime", team: str, run: dict[str, Any]) -> dict[str, Any]:
    """Only verified reads and generation may re-enter the graph. Never refund a lost attempt."""
    execution = run["_execution"]
    slot = execution.get("dispatch")
    if not slot or slot["intent"]["operation"]["effect"] not in ("read", "generate"):
        raise Denied("outcome_unknown", UNKNOWN_OUTCOME, 409)
    operation = authorize(s, team, run)
    node_id = run["next_node"]
    inputs = s.step_inputs(team, run, node_id)
    expected = identity(s, run, operation, digest(inputs))
    key = expected["intent"]["binding"]["call_id"]
    intent = s.get("broker_intent", key, team, required=False)
    ledger = s.get("broker_attempts", key, team, required=False)
    if intent and intent["operation"]["effect"] not in ("read", "generate"):
        raise Denied("outcome_unknown", UNKNOWN_OUTCOME, 409)
    started = run["steps"][-1]
    if (
        started["node_id"] != node_id
        or started["status"] != "started"
        or node_id in run["receipts"]
        or not 1 <= execution["node_attempts"][node_id] <= MAX_ATTEMPTS
        or not 0 < slot["epoch"] <= execution["epoch"]
        or (execution["phase"] == "dispatching" and slot["epoch"] != execution["epoch"])
        or slot != {**expected, "epoch": slot["epoch"]}
        or intent != expected["intent"]
        or not ledger
    ):
        raise invalid()
    if _first_legacy_read(execution, slot) and ledger == _unstarted(slot):
        return ledger
    if (
        ledger.get("dispatch") != digest(slot)
        or ledger.get("generation") != slot["generation"]
        or ledger.get("window") != slot["window"]
        or not 1 <= ledger["in_window"] <= MAX_ATTEMPTS
        or not ledger["in_window"] <= ledger["attempts"] <= MAX_ATTEMPTS * (slot["window"] + 1)
        or ledger.get("receipt_id") is not None
        or len(ledger["charges"]) != ledger["attempts"]
        or ledger["charges"][-1]["attempt"] != ledger["attempts"]
    ):
        raise invalid()
    s.broker_client.check_charges(slot, ledger)
    return ledger


def upgrade(s: "WorkflowRuntime", team: str, run: dict[str, Any]) -> None:
    """The earlier writer recorded intent and attempts separately, without a budget reservation."""
    execution = run["_execution"]
    operation = authorize(s, team, run)
    node_id = run["next_node"]
    slot = identity(s, run, operation, digest(s.step_inputs(team, run, node_id)))
    key = slot["intent"]["binding"]["call_id"]
    intent = s.get("broker_intent", key, team, required=False)
    ledger = s.get("broker_attempts", key, team, required=False)
    if intent is None and ledger is None and _first_legacy_read(execution, slot):
        # Only a first read can use this migration. A partial pair, a model call or
        # evidence of an earlier window cannot prove an unused attempt allowance.
        execution.update(version=2, dispatch=slot)
        s.put("broker_intent", key, team, slot["intent"])
        s.put("broker_attempts", key, team, _unstarted(slot))
        reconcile(s, team, run)
        return
    if intent != slot["intent"] or not ledger or set(ledger) != {"attempts"}:
        raise Denied("outcome_unknown", UNKNOWN_OUTCOME, 409)
    count = ledger["attempts"]
    if type(count) is not int or not 1 <= count <= MAX_ATTEMPTS * (slot["window"] + 1):
        raise invalid()
    ledger.update(
        generation=slot["generation"],
        dispatch=digest(slot),
        window=slot["window"],
        in_window=min(count, MAX_ATTEMPTS),
        charges=s.broker_client.legacy_charges(slot, count),
    )
    execution.update(version=2, dispatch=slot)
    s.put("broker_attempts", key, team, ledger)
    reconcile(s, team, run)
