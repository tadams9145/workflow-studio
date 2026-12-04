"""Judge cases from real review packets and outcomes in a disposable rehearsal."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from eva_workflow_sdk import Client, DecisionRequest, Scenario, WorkflowBundle
from eva_workflow_sdk.errors import StudioRequestError
from eva_workflow_sdk.models import RunView

from .contracts import Denied, Operation, Wire, Workflow, check_payload
from .type_packs import ExampleCase, TypePack, build

Decision = Literal["approve", "reject"]
Outcome = Literal["approved", "returned"]


class Result(Wire):
    name: str
    passed: bool
    action: Decision
    expected_outcome: Outcome
    actual_outcome: Outcome | None
    status: str
    failures: list[str]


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
    result_model: type[R],
    pack: TypePack | None,
    *,
    prefix: str = "type",
) -> list[R]:
    from .developer import run_bundle_tests

    now = datetime.now(UTC).isoformat()
    scenarios = []
    for case in cases:
        if pack is None:
            assert case.inputs is not None
            inputs = case.inputs
        else:
            try:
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
        scenarios.append(Scenario(name=case.name, inputs=inputs, status="awaiting_review"))
    bundle = WorkflowBundle.build(
        spec,
        operations,
        scenarios,
        certified_type=pack.descriptor
        if pack is not None and spec.certified_type is not None
        else None,
    )
    by_name = {case.name: case for case in cases}

    def review(
        scenario: Scenario,
        run: RunView,
        reviewer: Client,
        submitter: Client,
        step: Callable[[], bool],
    ) -> dict[str, Any]:
        case = by_name[scenario.name]
        assert run.approval is not None
        record = reviewer.get_review(run.approval.review_id)
        fields = record.packet.fields
        try:
            reviewer.decide_review(
                record.packet.id,
                DecisionRequest(
                    packet_digest=record.packet_digest,
                    decision=case.action,
                    reason="Synthetic case decision in a disposable rehearsal.",
                    idempotency_key="case-" + uuid4().hex,
                ),
            )
        except StudioRequestError as error:
            return judge(case, Observation("refused", fields, False, error.code)).model_dump()
        for _ in range(20):
            if not step():
                break
        final = submitter.get_run(run.id)
        code = final.reason.code if final.reason is not None else None
        expected_decision = "approved" if case.action == "approve" else "rejected"
        decided = final.approval is not None and final.approval.status == expected_decision
        return judge(
            case, Observation(final.status, fields, final.result is not None, code, decided)
        ).model_dump()

    try:
        report = run_bundle_tests(bundle, review=review, inputs_prepared=pack is not None)
    except Denied as error:
        raise Denied(
            f"{prefix}_rehearsal_failed",
            f"The case rehearsal could not run this draft ({error.code}). Check the workflow.",
            409,
        ) from None
    results = []
    for case, line in zip(cases, report["cases"], strict=True):
        if "actual_outcome" in line:
            results.append(
                result_model.model_validate({k: line[k] for k in result_model.model_fields})
            )
        else:
            results.append(judge(case, Observation(str(line["status"]), {}, False, decided=False)))
    return results


def run_cases(
    spec: Workflow, operations: list[Operation], cases: list[ExampleCase], pack: TypePack
) -> list[TypeCaseResult]:
    known = {field.name for field in pack.observed}
    for case in cases:
        missing = known - case.expected.keys()
        if missing:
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
        )

    return rehearse(spec, operations, cases, judge, TypeCaseResult, pack)
