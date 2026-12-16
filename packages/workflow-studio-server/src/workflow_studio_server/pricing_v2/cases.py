"""The 43 synthetic cases, run through version 2 and judged against the unchanged key.

A case run is a run of kind ``case``: its source is the corpus's synthetic source pinned to
the case's edition, and its model is the scripted one (section 4.2 rule 2). The run never
sees the key. ``judge`` compares afterwards, through the pack's mapping table.
"""

from dataclasses import dataclass
from typing import Any

from workflow_studio_synthetic.cases import FixtureCase, build_corpus

from . import pack
from .broker import InProcessPricingBroker, ModelSetting
from .fixture_source import CorpusPricingSource
from .pipeline import Calls, admission_reads, read_facts, run_review
from .rules import Facts


@dataclass(frozen=True)
class CaseOutcome:
    case_id: str
    ordinal: int
    outcome: str
    route: str
    source_findings: tuple[str, ...]
    ai_checks: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    ordinal: int
    expected: tuple[str, str]
    observed: tuple[str, str]

    @property
    def passed(self) -> bool:
        return self.expected == self.observed


def _calls(source: CorpusPricingSource, model: ModelSetting, case_id: str) -> Calls:
    return Calls(InProcessPricingBroker(source, model=model), "cases", f"case-{case_id}", "case")


def facts_for(fixture: FixtureCase, source: CorpusPricingSource | None = None) -> Facts:
    source = source or CorpusPricingSource()
    request = fixture.request
    calls = _calls(source, "none", fixture.case_id)
    admitted = admission_reads(calls, request.acr_id, request.edition)
    return read_facts(calls, request.acr_id, admitted, request.edition)


def run_case(
    fixture: FixtureCase,
    ordinal: int,
    *,
    model: ModelSetting = "scripted",
    source: CorpusPricingSource | None = None,
) -> CaseOutcome:
    source = source or CorpusPricingSource()
    request = fixture.request
    result = run_review(
        _calls(source, model, fixture.case_id), request.acr_id, edition=request.edition
    )
    if result.evaluation is None:
        raise RuntimeError(f"Case {ordinal} was held on {result.held_on}.")
    evaluation = result.evaluation
    return CaseOutcome(
        fixture.case_id,
        ordinal,
        evaluation.outcome,
        evaluation.route,
        tuple(f.rule_id for f in evaluation.source_findings()),
        tuple(c for c in evaluation.checks if c["class"] == "ai-assisted"),
    )


def run_corpus(*, model: ModelSetting = "scripted") -> list[CaseOutcome]:
    corpus = build_corpus()
    source = CorpusPricingSource(corpus)
    return [
        run_case(fixture, ordinal, model=model, source=source)
        for ordinal, fixture in enumerate(corpus.cases, start=1)
    ]


def judge(outcomes: list[CaseOutcome], key: dict[str, Any]) -> list[CaseResult]:
    answers = {case["case_id"]: case for case in key["cases"]}
    if len(answers) != len(key["cases"]):
        raise ValueError("The key names a case twice.")
    results = []
    for outcome in outcomes:
        answer = answers[outcome.case_id]
        expected = pack.expected_from_key(answer["disposition"], answer["route"])
        results.append(
            CaseResult(
                outcome.case_id,
                outcome.ordinal,
                (expected.outcome, expected.route),
                (outcome.outcome, outcome.route),
            )
        )
    if {r.case_id for r in results} != set(answers):
        raise ValueError("The run and the key do not name the same cases.")
    return results


def run_release(s: Any, team: str, actor: str, workflow_id: str) -> list[CaseOutcome]:
    """The 43 cases as case runs on a workflow's active version 2 release (PC-21).

    The release is resolved exactly as admission resolves it; each case uses the release's
    pinned, approved table (9C's loader, with the release's workflow), the release's optional
    steps, lane 9A's source pinned to the case's edition and lane 9I's extraction."""
    from workflow_studio_sdk.logic_contract import LogicPin

    from . import real, releases
    from .broker import InProcessPricingBroker

    release = releases.resolve(s, team, workflow_id)
    pin = LogicPin.model_validate(release["guideline"])
    steps = set(release["nodes"])
    source = real.mock_source()
    extract = real.extractor(real.attachment_broker(source)) if "extract" in steps else None
    check = real.checker(s, team, actor, pin, workflow_id=workflow_id)
    outcomes = []
    for ordinal, fixture in enumerate(build_corpus().cases, start=1):
        request = fixture.request
        result = run_review(
            Calls(InProcessPricingBroker(source), team, f"case-{fixture.case_id}", "case"),
            request.acr_id,
            edition=request.edition,
            extract=extract is not None,
            extractor=extract,
            checker=check,
            summarise="summarise" in steps,
        )
        if result.evaluation is None:
            raise RuntimeError(f"Case {ordinal} was held on {result.held_on}.")
        evaluation = result.evaluation
        outcomes.append(
            CaseOutcome(
                fixture.case_id,
                ordinal,
                evaluation.outcome,
                evaluation.route,
                tuple(f.rule_id for f in evaluation.source_findings()),
                tuple(c for c in evaluation.checks if c["class"] == "ai-assisted"),
            )
        )
    return outcomes
