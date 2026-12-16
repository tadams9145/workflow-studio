"""Compatibility judging and wire results for pricing rehearsals."""

from dataclasses import dataclass
from typing import Literal

from . import type_case_runner, type_packs
from .contracts import Operation, Workflow
from .pricing_demo import PricingCase
from .type_case_runner import Observation, Result, StepStatus
from .type_packs import ExampleCase


class CaseResult(Result):
    expected_route: Literal["route", "return"]
    actual_route: Literal["route", "return"] | None


@dataclass(frozen=True)
class Observed:
    status: str
    route: str | None
    saved: bool
    code: str | None = None
    decided: bool = True
    steps: tuple[StepStatus, ...] = ()


def judge(case: PricingCase, seen: Observed) -> CaseResult:
    outcome, failures = type_case_runner.judge_outcome(
        Observation(seen.status, {}, seen.saved, seen.code, seen.decided), case.expected_outcome
    )
    route: Literal["route", "return"] | None = None
    if seen.route == "route":
        route = "route"
    elif seen.route == "return":
        route = "return"
    if route is None and outcome is not None:
        failures.append("The rules did not record a route.")
    elif route is not None and route != case.expected_route:
        failures.append(f"Expected the rules to {case.expected_route}, but they chose {route}.")
    return CaseResult(
        name=case.name,
        passed=not failures,
        action=case.action,
        expected_route=case.expected_route,
        expected_outcome=case.expected_outcome,
        actual_route=route,
        actual_outcome=outcome,
        status=seen.status,
        failures=failures,
        steps=list(seen.steps),
    )


def run_cases(
    spec: Workflow,
    operations: list[Operation],
    cases: list[PricingCase],
    *,
    frozen_pack: type_packs.TypePack | None = None,
) -> list[CaseResult]:
    from .pricing_cases import full_case

    pack = frozen_pack or type_packs.for_workflow(spec)
    pricing = frozen_pack or type_packs.get("pricing-review")
    by_name = {case.name: case for case in cases}

    def judge_example(case: ExampleCase, seen: Observation) -> CaseResult:
        route = pricing.observe(seen.fields)["route"]
        return judge(
            by_name[case.name],
            Observed(seen.status, route, seen.saved, seen.code, seen.decided, seen.steps),
        )

    return type_case_runner.rehearse(
        spec,
        operations,
        [full_case(case) for case in cases],
        judge_example,
        pack,
        prefix="pricing",
    )
