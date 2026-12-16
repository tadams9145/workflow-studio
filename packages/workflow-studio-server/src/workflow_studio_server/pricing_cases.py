"""Compatibility models, words and storage for the original pricing case panel."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field

from . import finance, pricing_demo, type_cases
from .contracts import Denied, Operation, Wire, Workflow
from .pricing_case_runner import CaseResult
from .pricing_case_runner import run_cases as run_cases
from .pricing_demo import PricingCase
from .pricing_summary import PricingSummary, summarize
from .type_cases import Confirmation as Confirmation
from .type_cases import ConfirmRequest as ConfirmRequest
from .type_cases import operations_digest as operations_digest
from .type_cases import result_blockers as result_blockers
from .type_packs import ExampleCase, TypePack

if TYPE_CHECKING:
    from .authoring_surface import Surface
    from .runtime import WorkflowRuntime

KIND = "pricing_cases"
EVIDENCE = "pricing_release_evidence"
Runner = Callable[[Workflow, list[Operation], list[PricingCase]], list[CaseResult]]
Cases = Annotated[list[PricingCase], Field(min_length=3, max_length=12)]


class CaseRunRequest(Wire):
    revision: Annotated[int, Field(ge=1)]
    cases: Cases


class CaseRun(type_cases.RunRecord[CaseResult]):
    pass


class CaseState(type_cases.State[PricingCase, CaseResult, PricingSummary]):
    run: CaseRun | None


class ReleaseEvidence(type_cases.Evidence[PricingCase, CaseResult, PricingSummary]):
    run: CaseRun


RECORDS = type_cases.CaseRecords(
    KIND,
    EVIDENCE,
    "pricing",
    PricingCase,
    CaseRun,
    CaseState,
    ReleaseEvidence,
    lambda _: pricing_demo.example_cases(),
    lambda spec, ops, _: summarize(spec, ops),
)


def reserves(workflow_id: str) -> bool:
    return workflow_id == pricing_demo.WORKFLOW_ID


def pricing_case(case: ExampleCase) -> PricingCase:
    if case.inputs is None or set(case.expected) != {"route"}:
        raise ValueError("A pricing case needs a complete request and expected route.")
    return PricingCase.model_validate(
        {
            "name": case.name,
            "inputs": case.inputs,
            "action": case.action,
            "expected_outcome": case.expected_outcome,
            "expected_route": case.expected["route"],
        }
    )


def full_case(case: PricingCase) -> ExampleCase:
    return ExampleCase(
        name=case.name,
        inputs=case.inputs,
        action=case.action,
        expected_outcome=case.expected_outcome,
        expected={"route": case.expected_route},
    )


def state(
    s: "WorkflowRuntime", team: str, actor: str, workflow_id: str, revision: int
) -> CaseState:
    return CaseState.model_validate(
        RECORDS.state(s, team, actor, workflow_id, revision).model_dump()
    )


def run_tests(
    s: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
    body: CaseRunRequest,
    runner: Runner = run_cases,
    *,
    surface: "Surface" = "python",
) -> CaseState:
    def run(
        spec: Workflow, ops: list[Operation], cases: list[PricingCase], pack: TypePack
    ) -> list[CaseResult]:
        for case in cases:
            try:
                pricing_demo.PricingInput.model_validate(case.inputs)
            except ValueError:
                raise Denied(
                    "invalid_cases", f"Case “{case.name}” needs a complete request."
                ) from None
        return runner(spec, ops, cases)

    return CaseState.model_validate(
        RECORDS.run_tests(
            s, team, actor, workflow_id, body.revision, body.cases, run, surface=surface
        ).model_dump()
    )


def confirm(
    s: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
    body: ConfirmRequest,
    *,
    surface: "Surface" = "python",
) -> CaseState:
    return CaseState.model_validate(
        RECORDS.confirm(s, team, actor, workflow_id, body, surface=surface).model_dump()
    )


def require_submission(
    s: "WorkflowRuntime", team: str, workflow_id: str, revision: int
) -> Confirmation | None:
    if not reserves(workflow_id):
        return None
    return RECORDS.require_submission(s, team, workflow_id, revision)


def snapshot_release(
    s: "WorkflowRuntime", team: str, record: dict[str, Any], revision: int
) -> None:
    if reserves(record["workflow_id"]):
        RECORDS.snapshot_release(s, team, record, revision)


def release_evidence(
    s: "WorkflowRuntime", team: str, actor: str, release_id: str
) -> ReleaseEvidence:
    with s.lock:
        finance.authorize(s, team, actor, "read")
        release = s.release(team, release_id)
        return ReleaseEvidence.model_validate(
            RECORDS.release_evidence(s, team, release, actor).model_dump()
        )
