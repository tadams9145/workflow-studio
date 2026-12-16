"""Pricing v2's installed case evaluator, backed by the real per-line pipeline.

Each case runs the same pipeline a real run does, on a private case store, against the type's
recorded examples (``case_source``; 06-SPECS section 16, item 3). The case's own inputs select
the recorded request; the route, outcome and saved result are worked out from its answers and
the release's pinned guideline table, and only then compared with what the case expects. A
case naming a request with no recorded example is not run: it ends blocked with the code
``pricing_case_unrecorded``, and so fails, whatever it expects.
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.logic_contract import FrozenLogic, LogicPin

from .. import custom_logic, guidelines
from ..case_execution import CASE_TEAM, REQUESTER, REVIEWER, CaseRuntime
from ..contracts import Denied, Operation, Workflow, digest
from ..type_case_runner import Observation, StepStatus
from ..type_packs import CaseEvaluator
from . import admission, case_source, pack, real
from .broker import InProcessPricingBroker
from .models import SavedResult
from .packet import saved_result
from .pipeline import Calls, run_review

if TYPE_CHECKING:
    from ..runtime import WorkflowRuntime


@dataclass(frozen=True)
class PricingObservation(Observation):
    """The actual result of the private decision. Never part of historical case records."""

    result: SavedResult | None = None
    facts: dict[str, dict[str, Any]] = field(default_factory=dict)


def _unavailable() -> Denied:
    return Denied(
        "case_artifacts_unavailable", "The frozen pricing case pipeline is unavailable.", 409
    )


def guideline_pin(spec: Workflow, kind: CertifiedType) -> LogicPin:
    """Resolve the certified pricing operation without relying on a canvas node ID."""
    roles = [role for role in kind.roles if getattr(role, "guideline_operation", None) is not None]
    nodes = [node for node in spec.nodes if getattr(node, "guideline_operation", None) is not None]
    if len(roles) != 1 or len(nodes) != 1:
        raise _unavailable()
    role, node = roles[0], nodes[0]
    pin = node.logic
    if (
        pin is None
        or pin.id != role.logic_id
        or pin.id != pack.GUIDELINE_TABLE_ID
        or node.guideline_operation != role.guideline_operation
    ):
        raise _unavailable()
    return pin


def _frozen_table(
    service: "WorkflowRuntime", team: str, actor: str, spec: Workflow, kind: CertifiedType
) -> FrozenLogic:
    pin = guideline_pin(spec, kind)
    table = spec.logic_definitions.get(pin.digest)
    if table is None or (table.id, table.version, table.digest) != (
        pin.id,
        pin.version,
        pin.digest,
    ):
        raise _unavailable()
    guidelines.load_approved_table(service, team, actor, pin, workflow_id=spec.id)
    return FrozenLogic.model_validate(table.model_dump())


def prepare(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    spec: Workflow,
    operations: tuple[Operation, ...],
    *,
    historical: CertifiedType | None = None,
) -> CaseEvaluator:
    """Resolve the frozen graph and table before handing each case its private store."""
    from ..type_packs import historical_pricing_hooks, pinned

    pin = spec.certified_type
    if pin is None or pin.id != pack.TYPE_ID or pin.version not in pack.VERSIONS:
        raise _unavailable()
    installed = pinned(pin)
    if historical is not None:
        if historical.pin() != pin or installed is not None:
            raise _unavailable()
        try:
            installed = historical_pricing_hooks(historical)
        except KeyError:
            raise _unavailable() from None
    if installed is None or installed.case_runner is not prepare:
        raise _unavailable()
    operation_ids = {node.operation for node in spec.nodes if node.operation is not None}
    if operation_ids != {op.id for op in operations}:
        raise _unavailable()
    expected_operations = {op.id: digest(op) for op in installed.operations}
    with service.lock:
        table = _frozen_table(service, team, actor, spec, historical or installed.descriptor)
        for operation in operations:
            if expected_operations.get(operation.id) != digest(operation):
                raise _unavailable()
            service._assert_approved(team, operation)

    extract = pack.EXTRACT in operation_ids
    summarise = pack.SUMMARY in operation_ids

    def evaluate(
        runtime: CaseRuntime,
        inputs: dict[str, Any],
        action: Literal["approve", "reject"],
    ) -> Observation:
        return _evaluate(
            runtime,
            table,
            spec.id,
            inputs,
            action,
            extract=extract,
            summarise=summarise,
            type_version=pin.version,
        )

    return evaluate


def _evaluate(
    runtime: CaseRuntime,
    table: FrozenLogic,
    workflow_id: str,
    inputs: dict[str, Any],
    action: Literal["approve", "reject"],
    *,
    extract: bool,
    summarise: bool,
    type_version: int = pack.VERSION,
    source: Any = None,
    recorded_only: bool = True,
) -> Observation:
    """Run one case. ``source`` and ``recorded_only`` exist for the recording tool alone, which
    runs the pack's examples in front of the synthetic source to record them."""
    from .. import scope_grants

    request_id = inputs.get("request_id")
    edition = inputs.get("edition")
    if (
        not isinstance(request_id, str)
        or not request_id
        or (edition is not None and (not isinstance(edition, str) or not edition))
    ):
        raise Denied("type_invalid_cases", "Use a synthetic request and edition for this case.")
    if recorded_only and not case_source.supports(request_id, edition):
        # Nothing is read for it: the case's request is not one of the type's examples.
        return Observation(
            "blocked",
            {},
            False,
            case_source.UNRECORDED,
            decided=False,
            steps=(StepStatus(node_id="read-request", status="blocked"),),
        )
    pin = LogicPin(id=table.id, version=table.version, digest=table.digest)
    custom_logic.install_version(runtime, CASE_TEAM, table, author=REQUESTER, approver=REVIEWER)
    if source is None:
        source = case_source.RecordedPricingSource()
    run_id = "case-" + uuid4().hex
    calls = Calls(InProcessPricingBroker(source), CASE_TEAM, run_id, "case")
    result = run_review(
        calls,
        request_id,
        edition=edition,
        type_version=type_version,
        extract=extract,
        summarise=summarise,
        extractor=real.extractor(real.attachment_broker(source)) if extract else None,
        checker=real.checker(runtime, CASE_TEAM, REQUESTER, pin, workflow_id=workflow_id),
    )
    if result.status != "in_review" or result.packet is None:
        last = "check" if result.held_on == "guideline_unapproved" else "read-request"
        return Observation(
            "blocked",
            {},
            False,
            result.held_on,
            decided=False,
            steps=(StepStatus(node_id=last, status="blocked"),),
        )

    packet = result.packet
    request = packet["request"]
    scope_grants.change(runtime, CASE_TEAM, REVIEWER, pack.TYPE_ID, REVIEWER, ["*"])
    runtime.put(
        admission.RUNS,
        run_id,
        CASE_TEAM,
        {
            "id": run_id,
            "submitter": REQUESTER,
            "status": "in_review",
            "request_id": request_id,
            "resubmission": request["resubmission"],
            "division": request["division"],
            "raiser_directory_id": request["raiser_directory_id"],
            "packet": packet,
        },
    )
    refusal = None
    try:
        decision = admission.decide(
            runtime,
            CASE_TEAM,
            REVIEWER,
            run_id,
            "approve" if action == "approve" else "return",
            not_raiser_confirmed=request["raiser_directory_id"] is None,
            reason="Returned by the synthetic case." if action == "reject" else None,
        )
    except Denied as error:
        # Only these simulated reviewer policy outcomes belong to this case.
        # Authority, storage, and integrity failures still stop the whole operation.
        if not runtime._private_case or (error.code, error.status) not in {
            ("reviewer_not_independent", 403),
            ("raiser_confirmation_required", 409),
        }:
            raise
        refusal = error.code
        decision = None

    # A missing reply cannot establish that no result was saved. Verify the
    # private run and the reviewed packet before reporting a refusal or decision.
    stored = runtime.get(admission.RESULTS, run_id, CASE_TEAM, required=False)
    try:
        if request["request_id"] != request_id or packet["digest"] != digest(
            {k: v for k, v in packet.items() if k != "digest"}
        ):
            raise ValueError
        if decision is None:
            pending = runtime.get(admission.RUNS, run_id, CASE_TEAM)
            if (
                not refusal
                or stored is not None
                or pending["status"] != "in_review"
                or pending.get("decision") is not None
                or pending["packet"] != packet
            ):
                raise ValueError
            validated = None
            status = "blocked"
        else:
            approved = action == "approve"
            expected = saved_result(packet) if approved else None
            validated = (
                SavedResult.model_validate(decision["result"], strict=True) if approved else None
            )
            if (
                decision["run_id"] != run_id
                or decision["status"] != ("approved" if approved else "returned")
                or decision["result"] != expected
                or digest(stored) != digest(expected)
            ):
                raise ValueError
            status = "completed" if approved else "rejected"
    except (KeyError, TypeError, ValueError):
        raise Denied(
            "case_result_invalid", "The synthetic decision failed verification.", 409
        ) from None
    completed = ["read-request", "read-context", "in-flight"]
    if extract:
        completed.append("extract")
    completed.append("check")
    if summarise:
        completed.append("summarise")
    steps = [StepStatus(node_id=node, status="completed") for node in completed]
    steps.append(StepStatus(node_id="review", status="blocked" if refusal else "completed"))
    if validated is not None:
        steps.append(StepStatus(node_id="save", status="completed"))
    # Only the recorded, typed source facts used by the rules leave this case.
    # The raw request, identities, files, model proposals and draft stay private.
    facts = result.facts
    if facts is None:
        raise _unavailable()
    source_lines = {line["line_id"]: real.line_facts(facts, line) for line in facts.lines}
    source_lines["request"] = {
        "request_id": request_id,
        "open_changes": sum(change.get("status") == "open" for change in facts.open_changes),
    }
    return PricingObservation(
        status,
        packet,
        saved=validated is not None,
        code=refusal,
        decided=refusal is None,
        result=validated,
        facts=source_lines,
        steps=tuple(steps),
    )
