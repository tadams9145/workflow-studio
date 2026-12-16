"""Judge cases from real review packets and outcomes in a disposable rehearsal."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field
from workflow_studio_sdk import WorkflowBundle

from . import case_execution, type_packs
from .contracts import Denied, Operation, Wire, Workflow, check_payload
from .type_packs import CaseEvaluator, ExampleCase, TypePack, build

Decision = Literal["approve", "reject"]
Outcome = Literal["approved", "returned"]


class StepStatus(Wire):
    node_id: str
    status: Literal["started", "completed", "blocked"]


class Result(Wire):
    name: str
    passed: bool
    action: Decision
    expected_outcome: Outcome
    actual_outcome: Outcome | None
    status: str
    failures: list[str]
    steps: list[StepStatus] = Field(default_factory=list)


class TypeCaseResult(Result):
    expected: dict[str, str]
    observed: dict[str, str | None]


@dataclass(frozen=True)
class Observation:
    status: str
    fields: Mapping[str, Any]
    saved: bool
    code: str | None = None
    decided: bool = True
    steps: tuple[StepStatus, ...] = ()


def judge_outcome(seen: Observation, expected: Outcome) -> tuple[Outcome | None, list[str]]:
    outcome: Outcome | None = None
    failures = []
    if seen.decided and seen.status == "completed" and seen.saved:
        outcome = "approved"
    elif seen.decided and seen.status == "rejected" and not seen.saved:
        outcome = "returned"
    if outcome is None:
        why = f" ({seen.code})" if seen.code else ""
        failures.append(f"The run ended as {seen.status}{why} before a decision was recorded.")
    elif outcome != expected:
        failures.append(f"Expected the request to be {expected}, but it was {outcome}.")
    return outcome, failures


def rehearse[R: Result](
    spec: Workflow,
    operations: list[Operation],
    cases: list[ExampleCase],
    judge: Callable[[ExampleCase, Observation], R],
    pack: TypePack | None,
    *,
    prefix: str = "type",
    evaluator: CaseEvaluator | None = None,
) -> list[R]:
    type_packs.validate()
    if (
        evaluator is None
        and pack is not None
        and (type_packs.requires_case_runner(pack.descriptor) or pack.case_runner is not None)
    ):
        raise Denied(
            "case_artifacts_unavailable", "The installed case evaluator is unavailable.", 409
        )
    bundle = None
    if evaluator is None:
        bundle = WorkflowBundle.build(
            spec,
            operations,
            certified_type=pack.descriptor
            if pack is not None and spec.certified_type is not None
            else None,
        )
    now = datetime.now(UTC).isoformat()

    def evaluate(case: ExampleCase) -> R:
        try:
            if pack is None:
                assert case.inputs is not None
                inputs = case.inputs
            else:
                inputs = build(pack, case, now)
                check_payload(spec.inputs, inputs)
        except (TypeError, ValueError, KeyError):
            if prefix == "pricing":
                raise Denied(
                    "invalid_cases", f"Case “{case.name}” needs a complete request."
                ) from None
            raise Denied(
                "type_invalid_cases", f"Case “{case.name}” needs a valid request."
            ) from None

        runtime = case_execution.CaseRuntime(pack)
        try:
            if evaluator is not None:
                return judge(case, evaluator(runtime, inputs, case.action))
            assert bundle is not None
            run, review = case_execution.evaluate_case(runtime, bundle, inputs, action=case.action)
        except Denied as error:
            raise Denied(
                f"{prefix}_rehearsal_failed",
                f"The case rehearsal could not run this draft ({error.code}). Check the workflow.",
                409,
            ) from None
        finally:
            runtime.close()
        steps = tuple(StepStatus(node_id=step.node_id, status=step.status) for step in run.steps)
        if review is None:
            return judge(case, Observation(run.status, {}, False, decided=False, steps=steps))
        if review.get("code"):
            return judge(
                case, Observation("refused", review["fields"], False, review["code"], steps=steps)
            )
        expected_decision = "approved" if case.action == "approve" else "rejected"
        decided = run.approval is not None and run.approval.status == expected_decision
        return judge(
            case,
            Observation(
                run.status,
                review["fields"],
                run.result is not None,
                run.reason.code if run.reason else None,
                decided,
                steps,
            ),
        )

    return case_execution.run_set(cases, evaluate)


def run_cases(
    spec: Workflow,
    operations: list[Operation],
    cases: list[ExampleCase],
    pack: TypePack,
    *,
    evaluator: CaseEvaluator | None = None,
    allow_partial: bool = False,
) -> list[TypeCaseResult]:
    known = {field.name for field in pack.observed}
    for case in cases:
        missing = known - case.expected.keys()
        if missing and not (allow_partial and case.expected):
            fields = ", ".join(sorted(missing))
            raise Denied(
                "type_invalid_cases", f"Case “{case.name}” needs expected values for {fields}."
            )
        if not case.expected.keys() <= known:
            raise Denied(
                "type_invalid_cases", f"Case “{case.name}” names an unknown observed field."
            )

    def judge(case: ExampleCase, seen: Observation) -> TypeCaseResult:
        outcome, failures = judge_outcome(seen, case.expected_outcome)
        observed = pack.observe(seen.fields)
        for key, expected in case.expected.items():
            actual = observed[key]
            if actual != expected:
                failures.append(f"Expected {key} to be {expected}, but it was {actual}.")
        return TypeCaseResult(
            name=case.name,
            passed=not failures,
            action=case.action,
            expected_outcome=case.expected_outcome,
            actual_outcome=outcome,
            expected=case.expected,
            observed=observed,
            status=seen.status,
            failures=failures,
            steps=list(seen.steps),
        )

    return rehearse(spec, operations, cases, judge, pack, evaluator=evaluator)
