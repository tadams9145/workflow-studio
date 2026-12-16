"""Run a selected set against two definitions without publishing or qualifying either."""

from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from workflow_studio_sdk import WorkflowBundle
from workflow_studio_sdk.contracts import ReleaseMaterial, comparison_key
from workflow_studio_sdk.release_comparison import ReleaseChange, compare_materials

from . import (
    authoring_surface,
    case_execution,
    custom_logic,
    pricing_cases,
    reviews,
    type_cases,
    type_packs,
    versions,
)
from .api_limits import charge_case_runs
from .comparison_report import (
    ComparedCase,
    Comparison,
    Definition,
    Expectation,
    Observation,
    describe,
    explain,
)
from .contracts import Denied, check_payload, digest
from .pricing_v2 import case_runner
from .pricing_v2.case_runner import PricingObservation
from .type_case_runner import Outcome, StepStatus, judge_outcome
from .type_packs import CaseEvaluator, ExampleCase, TypePack

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime


@dataclass(frozen=True)
class Snapshot:
    frozen: ReleaseMaterial
    proposed: ReleaseMaterial
    active_pack: TypePack
    draft_pack: TypePack
    submission: type_cases.TypeReleaseEvidence | pricing_cases.ReleaseEvidence


def _snapshot(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
    revision: int,
    *,
    surface: authoring_surface.Surface,
) -> Snapshot:
    with service.lock:
        reviews.authorize(service, team, actor, "read")
        records = (
            pricing_cases.RECORDS if pricing_cases.reserves(workflow_id) else type_cases.RECORDS
        )
        spec, pack = records._authorize(
            service, team, actor, workflow_id, revision, "author", surface=surface
        )
        type_cases._require_rehearsable(service, team, spec)
        operations = type_cases._operations(service, team, spec)
        current = versions.current(service, team, workflow_id)
        if current is None:
            raise Denied("release_inactive", "This workflow has no active version to compare.", 409)
        release = service.release(team, current["id"])
        evidence = type_cases.release_evidence(service, team, actor, release["id"])
        type_cases.verify_submission(release, evidence)
        service.certified_release_check(team, release)
        kind = service.release_type(release)
        active = type_packs.pinned(kind.pin()) if kind else None
        if (
            kind is not None
            and active is None
            and isinstance(evidence, type_cases.TypeReleaseEvidence)
            and evidence.export_blocker
        ):
            # Only the reviewed historical pricing adapters may inspect these pins.
            try:
                active = type_packs.for_frozen(kind)
            except KeyError:
                raise type_cases._replay_artifacts_unavailable() from None
        if active is None or active.descriptor.id != pack.descriptor.id:
            raise type_cases._replay_artifacts_unavailable()
        frozen = ReleaseMaterial.model_validate(release["material"])
        if frozen.spec.schema_version == 4:
            custom_logic.workflow_access(service, team, actor, frozen.spec)
        for operation in (*frozen.operations.values(), *operations.values()):
            service._assert_approved(team, operation)
        proposed = ReleaseMaterial(
            spec=spec,
            team=team,
            operations=operations,
            certified_type=pack.descriptor if spec.certified_type is not None else None,
        )
        return Snapshot(frozen, proposed, active, pack, evidence)


@dataclass(frozen=True)
class Selected:
    case: ExampleCase
    inputs: dict[str, Any]
    row: ComparedCase


def _select(
    snap: Snapshot, cases: list[ExampleCase], now: str
) -> tuple[list[ComparedCase], list[Selected]]:
    submitted = {
        case.name: case
        for case in (
            [pricing_cases.full_case(c) for c in snap.submission.cases]
            if isinstance(snap.submission, pricing_cases.ReleaseEvidence)
            else snap.submission.cases
        )
    }
    rows = []
    selected = []
    for case in cases:
        match = submitted.pop(case.name, None)
        row = ComparedCase(
            name=case.name,
            membership="matched" if match else "added",
            action=case.action,
            submitted_expectation=Expectation.of(match) if match else None,
            draft_expectation=Expectation.of(case),
            expectation_changed=bool(
                match
                and (
                    case.expected != match.expected
                    or case.expected_outcome != match.expected_outcome
                )
            ),
        )
        rows.append(row)
        if case.expected.keys() != {field.name for field in snap.draft_pack.observed}:
            row.reason = "Supply the expected values for the draft's observed fields."
            continue
        try:
            # Both runs receive the same typed draft request. Normalize the submitted
            # example at the same instant solely to decide whether its verdict applies.
            inputs = type_packs.build(snap.draft_pack, case.model_copy(deep=True), now)
            check_payload(snap.proposed.spec.inputs, inputs)
            check_payload(snap.frozen.spec.inputs, inputs)
            if match:
                original = type_packs.build(snap.active_pack, match.model_copy(deep=True), now)
                check_payload(snap.frozen.spec.inputs, original)
                if comparison_key(inputs) != comparison_key(original):
                    row.membership = "input_changed"
                elif case.action != match.action:
                    row.membership = "action_changed"
        except (ValueError, TypeError, KeyError):
            row.reason = "Both versions need a valid request with the same starting fields."
            continue
        selected.append(Selected(case, inputs, row))
    rows.extend(
        ComparedCase(
            name=case.name,
            membership="missing",
            submitted_expectation=Expectation.of(case),
            reason="This submitted example is missing from the draft.",
        )
        for case in submitted.values()
    )
    return rows, selected


def _pricing(
    pack: TypePack,
    item: Selected,
    runtime: case_execution.CaseRuntime,
    evaluator: CaseEvaluator,
    definition: Definition,
) -> Observation:
    seen = evaluator(runtime, deepcopy(item.inputs), item.case.action)
    outcome, _ = judge_outcome(seen, item.case.expected_outcome)
    if not isinstance(seen, PricingObservation):
        return Observation(
            steps=list(seen.steps),
            observed=pack.observe(seen.fields),
            outcome=None,
            business=None,
            origins={},
            source_digest=None,
            metadata={},
            blocked=seen.code or "The case did not reach a decision.",
        )
    if not outcome and (not seen.code or seen.result is not None or seen.saved):
        raise Denied("case_result_invalid", "The synthetic decision failed verification.", 409)
    packet = seen.fields
    if packet["evidence"]["synthetic"] is not True:
        raise Denied("case_artifacts_unavailable", "Use only recorded synthetic examples.", 409)
    if not item.row.facts:
        item.row.facts = seen.facts
    trace: dict[str, str | int] = {"as_of": packet["evidence"]["as_of"]}
    business = None
    if seen.result:
        business = seen.result.model_dump()
        for key in ("resubmission", "packet_digest"):
            trace[key] = business.pop(key)
    # Never forward a whole packet or incidental fields from a private finding.
    finding_fields = (
        "id",
        "rule_version",
        "class",
        "label",
        "outcome",
        "route",
        "lines",
        "source_fields",
        "proposal_ids",
    )
    return Observation(
        steps=list(seen.steps),
        observed=pack.observe(packet),
        blocked=seen.code if not outcome else None,
        outcome=outcome,
        business=business,
        origins={
            key.removeprefix("save."): source
            for key, source in definition.origins.items()
            if key.startswith("save.") and business is not None
        },
        source_digest=packet["evidence"]["source_digest"],
        metadata=trace,
        approval_level=packet["approval_level"],
        findings=[
            {key: finding[key] for key in finding_fields if key in finding}
            for finding in packet["findings"]
        ],
    )


def _generic(
    pack: TypePack,
    item: Selected,
    runtime: case_execution.CaseRuntime,
    bundle: WorkflowBundle,
    definition: Definition,
) -> Observation:
    run, review = case_execution.evaluate_case(
        runtime, bundle, deepcopy(item.inputs), action=item.case.action
    )
    outcome: Outcome | None = None
    if review and not review.get("code") and run.approval:
        if run.status == "completed" and run.result and run.approval.status == "approved":
            outcome = "approved"
        if run.status == "rejected" and run.result is None and run.approval.status == "rejected":
            outcome = "returned"
    refusal = review.get("code") if review else None
    steps = [
        StepStatus(node_id=definition.roles[step.node_id], status=step.status) for step in run.steps
    ]
    if refusal and run.execution and run.execution.next_node:
        # The captured run still awaits the decision. Only the attempt in this
        # private rehearsal was refused, at the pending review's exact role.
        pending = definition.roles[run.execution.next_node]
        if pending in definition.reviewers:
            steps.append(StepStatus(node_id=pending, status="blocked"))
    blocked = None
    if not outcome:
        blocked = refusal or (
            run.reason.code if run.reason else "The synthetic request did not reach a decision."
        )
    return Observation(
        steps=steps,
        observed=pack.observe(review["fields"] if review else {}),
        outcome=outcome,
        business=run.result.fields if run.result else None,
        origins=run.result.origins if run.result else {},
        source_digest=None,
        metadata={"created_at": run.created_at},
        blocked=blocked,
    )


def _run(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    material: ReleaseMaterial,
    pack: TypePack,
    definition: Definition,
    selected: list[Selected],
) -> list[Observation]:
    spec = material.spec
    operations = tuple(material.operations.values())
    evaluator = None
    bundle = None
    if type_packs.requires_case_runner(pack.descriptor):
        if spec.certified_type != pack.descriptor.pin():
            raise type_cases._replay_artifacts_unavailable()
        if pack.case_runner:
            evaluator = pack.case_runner(service, team, actor, spec, operations)
        elif pack.capabilities.export_blocker:
            evaluator = case_runner.prepare(
                service, team, actor, spec, operations, historical=pack.descriptor
            )
        else:
            raise type_cases._replay_artifacts_unavailable()
    elif pack.case_runner:
        # A future custom pipeline must expose a safe projection before it can be compared.
        raise type_cases._replay_artifacts_unavailable()
    else:
        bundle = WorkflowBundle.build(
            spec, list(operations), certified_type=material.certified_type
        )

    def evaluate(item: Selected) -> Observation:
        runtime = case_execution.CaseRuntime(pack)
        try:
            if evaluator is not None:
                return _pricing(pack, item, runtime, evaluator, definition)
            assert bundle is not None
            return _generic(pack, item, runtime, bundle, definition)
        finally:
            runtime.close()

    return case_execution.run_set(selected, evaluate)


def compare(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
    body: type_cases.TypeCaseRunRequest,
    *,
    surface: authoring_surface.Surface,
) -> Comparison:
    if len({case.name for case in body.cases}) != len(body.cases):
        raise Denied("type_invalid_cases", "Give every case its own name.")
    snap = _snapshot(service, team, actor, workflow_id, body.revision, surface=surface)
    evidence = snap.submission
    active = describe(snap.frozen, snap.active_pack)
    draft = describe(snap.proposed, snap.draft_pack)
    rows, selected = _select(snap, body.cases, service.clock())
    if selected:
        charge_case_runs(2 * len(selected))
        before = _run(service, team, actor, snap.frozen, snap.active_pack, active, selected)
        after = _run(service, team, actor, snap.proposed, snap.draft_pack, draft, selected)
        for item, old, new in zip(selected, before, after, strict=True):
            item.row.active, item.row.draft = old, new
            explain(item.row, active, draft)
    compatibility = compare_materials(snap.frozen, snap.proposed)
    # Two generators with the same incorrect contract can agree with one another.
    # Keep a breaking verdict and disclose each side that needs separate review.
    for name, definition in (("active", active), ("draft", draft)):
        if definition.caller_issues:
            if compatibility.status == "compatible":
                compatibility.status = "review_required"
            compatibility.changes.append(
                ReleaseChange(
                    kind="review_required",
                    code="result_projection_unverified",
                    path=f"/{name}/published",
                    remediation="Check the generated fields against the approved result before switching callers.",
                )
            )
    report = Comparison(
        workflow_id=workflow_id,
        revision=body.revision,
        draft_digest=digest(snap.proposed),
        active_release_id=evidence.release_id,
        active_version=evidence.version,
        active_digest=evidence.release_digest,
        active=active,
        draft=draft,
        reviewer_changed=active.reviewers != draft.reviewers,
        schema_changed=active.saved_schema != draft.saved_schema,
        origins_changed=active.origins != draft.origins,
        compatibility=compatibility,
        cases=rows,
    )
    # Never deliver a stale result or a result to someone whose access changed during execution.
    current = _snapshot(service, team, actor, workflow_id, body.revision, surface=surface)
    if current.submission != evidence or digest(current.proposed) != report.draft_digest:
        raise Denied(
            "comparison_changed", "The active release or draft changed. Compare again.", 409
        )
    return report
