"""Revision-bound certified cases, confirmation, and immutable release evidence."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any

from eva_workflow_sdk.errors import StudioRequestError
from pydantic import Field

from . import custom_logic, finance, reviews, type_summary
from .contracts import Denied, Issue, Operation, Wire, Workflow, digest
from .type_case_runner import Result, TypeCaseResult, run_cases
from .type_packs import ExampleCase, TypePack
from .type_summary import Hex, TypeSummary
from .validation import validate

if TYPE_CHECKING:
    from . import pricing_cases
    from .runtime import Studio

KIND = "type_cases"
EVIDENCE = "type_release_evidence"
PRICING = "pricing-review"


class TypeCaseRunRequest(Wire):
    revision: Annotated[int, Field(ge=1)]
    cases: Annotated[list[ExampleCase], Field(min_length=3, max_length=12)]


class ConfirmRequest(Wire):
    revision: Annotated[int, Field(ge=1)]
    results_digest: Hex
    summary_digest: Hex


class RunRecord[ResultT: Result](Wire):
    mode: str = "synthetic/offline"
    revision: int
    spec_digest: Hex
    operations_digest: Hex
    cases_digest: Hex
    results: list[ResultT]
    results_digest: Hex
    ran_by: str
    ran_at: str


class Confirmation(Wire):
    revision: int
    results_digest: Hex
    summary_digest: Hex
    confirmed_by: str
    confirmed_at: str


class State[CaseT: Wire, ResultT: Result, SummaryT: TypeSummary](Wire):
    workflow_id: str
    revision: int
    cases: list[CaseT]
    edited_by: str | None
    edited_at: str | None
    run: RunRecord[ResultT] | None
    confirmation: Confirmation | None
    summary: SummaryT
    can_confirm: bool
    ready: bool
    blockers: list[str]


class Evidence[CaseT: Wire, ResultT: Result, SummaryT: TypeSummary](Wire):
    release_id: str
    workflow_id: str
    version: int
    release_digest: Hex
    revision: int
    cases: list[CaseT]
    run: RunRecord[ResultT]
    confirmation: Confirmation
    summary: SummaryT
    access: list[str]
    recorded_at: str


class TypeCaseState(State[ExampleCase, TypeCaseResult, TypeSummary]):
    pass


class TypeReleaseEvidence(Evidence[ExampleCase, TypeCaseResult, TypeSummary]):
    pass


def operations_digest(operations: Mapping[str, Any]) -> str:
    """Use the exact operation models in the same shape as pinned release material."""
    return digest(
        {
            key: op.model_dump() if isinstance(op, Operation) else op
            for key, op in operations.items()
        }
    )


def result_blockers[ResultT: Result](run: RunRecord[ResultT] | None) -> list[str]:
    if run is None:
        return ["Run the example cases for this version of the draft."]
    passing = [r for r in run.results if r.passed]
    blockers = []
    if len(passing) < 3:
        blockers.append("At least three cases must pass.")
    if not any(r.actual_outcome == "approved" for r in passing):
        blockers.append("At least one passing case must end in approval.")
    if not any(r.actual_outcome == "returned" for r in passing):
        blockers.append("At least one passing case must end in a return.")
    return blockers


def _key(workflow_id: str, revision: int) -> str:
    return f"{workflow_id}@{revision}"


def _operations(s: Studio, team: str, spec: Workflow) -> dict[str, Operation]:
    catalog = s.catalog(team)
    used = sorted({n.operation for n in spec.nodes if n.operation})
    if any(op not in catalog for op in used):
        raise Denied("invalid_workflow", "Use only approved operations before running cases.")
    return {op: catalog[op] for op in used}


def _issues(s: Studio, team: str, spec: Workflow) -> list[Issue]:
    return validate(spec, s.catalog(team), **s._draft_checks(team, spec))


def _require_rehearsable(s: Studio, team: str, spec: Workflow) -> None:
    issues = _issues(s, team, spec)
    unapproved = next((issue for issue in issues if issue.code == "rule_unapproved"), None)
    if unapproved is not None:
        raise Denied("rule_unapproved", unapproved.message, 409)
    if issues:
        raise Denied("invalid_workflow", "Fix the workflow's errors before running cases.")


def _require_revision(draft: dict[str, Any], revision: int) -> None:
    if draft["revision"] != revision:
        raise Denied("draft_conflict", "Reload the latest draft before working with cases.", 409)


def draft_pack(
    s: Studio,
    team: str,
    workflow_id: str,
    revision: int,
    *,
    pricing: bool = False,
    actor: str | None = None,
    permission: str = "read",
) -> tuple[Workflow, TypePack]:
    draft = s.get("draft", workflow_id, team)
    if pricing:
        _require_revision(draft, revision)
    spec = Workflow.model_validate(draft["spec"])
    pack = s.draft_pack(spec)
    if pricing and (pack is None or pack.descriptor.id != PRICING):
        raise Denied("pricing_cases_unavailable", "Cases apply to the pricing review only.", 404)
    if pack is None:
        raise Denied("type_cases_unavailable", "Cases apply to certified workflows only.", 404)
    if not pricing:
        if actor is not None:
            try:
                pack.authorize(s, team, actor, permission)
            except Denied as error:
                if error.status != 403:
                    raise
                raise Denied(
                    "unavailable", "This item is not available in your workspace.", 404
                ) from None
        _require_revision(draft, revision)
    return spec, pack


@dataclass(frozen=True)
class CaseRecords[CaseT: Wire, ResultT: Result, SummaryT: TypeSummary]:
    """The wire representation, starter cases and wording for one case record family."""

    kind: str
    evidence_kind: str
    prefix: str
    case_model: type[CaseT]
    run_model: type[RunRecord[ResultT]]
    state_model: type[State[CaseT, ResultT, SummaryT]]
    evidence_model: type[Evidence[CaseT, ResultT, SummaryT]]
    starters: Callable[[TypePack], list[CaseT]]
    summarize: Callable[[Workflow, Mapping[str, Operation], TypePack], SummaryT]

    def _cases(self, record: dict[str, Any]) -> list[CaseT]:
        return [self.case_model.model_validate(case) for case in record["cases"]]

    def initialize(self, s: Studio, team: str, workflow_id: str, pack: TypePack) -> None:
        s._insert(
            self.kind,
            _key(workflow_id, 1),
            team,
            {
                "workflow_id": workflow_id,
                "revision": 1,
                "cases": [case.model_dump() for case in self.starters(pack)],
                "edited_by": None,
                "edited_at": None,
                "run": None,
                "confirmation": None,
            },
        )

    def _state(
        self, s: Studio, team: str, workflow_id: str, revision: int
    ) -> tuple[State[CaseT, ResultT, SummaryT], dict[str, Any] | None]:
        spec, pack = draft_pack(s, team, workflow_id, revision, pricing=self.prefix == "pricing")
        key = _key(workflow_id, revision)
        record = s.get(self.kind, key, team, required=False)
        ops = _operations(s, team, spec)
        run = None
        confirmation = None
        if record and record.get("run"):
            recorded = self.run_model.model_validate(record["run"])
            if (
                recorded.revision == revision
                and recorded.spec_digest == digest(spec)
                and recorded.operations_digest == operations_digest(ops)
                and recorded.cases_digest == digest(record["cases"])
            ):
                run = recorded
                if record.get("confirmation"):
                    confirmation = Confirmation.model_validate(record["confirmation"])
        if record is None:
            earlier = [
                item
                for item in s.items(self.kind, team, -1)
                if item["workflow_id"] == workflow_id and item["revision"] < revision
            ]
            cases = (
                self._cases(max(earlier, key=lambda item: item["revision"]))
                if earlier
                else self.starters(pack)
            )
        else:
            cases = self._cases(record)
        summary = self.summarize(spec, ops, pack)
        thresholds = result_blockers(run)
        blockers = [issue.message for issue in _issues(s, team, spec)] + thresholds
        if (
            confirmation is None
            or run is None
            or confirmation.results_digest != run.results_digest
            or confirmation.summary_digest != summary.digest
            or confirmation.revision != run.revision
        ):
            blockers.append("Read and confirm the summary for these results.")
        return self.state_model(
            workflow_id=workflow_id,
            revision=revision,
            cases=cases,
            edited_by=record["edited_by"] if record else None,
            edited_at=record["edited_at"] if record else None,
            run=run,
            confirmation=confirmation,
            summary=summary,
            can_confirm=not thresholds,
            ready=not blockers,
            blockers=blockers,
        ), record

    def _authorize(
        self,
        s: Studio,
        team: str,
        actor: str,
        workflow_id: str,
        revision: int,
        permission: str,
    ) -> tuple[Workflow, TypePack]:
        if permission == "author":
            reviews.authorize(s, team, actor, permission)
        if self.prefix == "pricing":
            # Check the Finance grant before loading the legacy draft or its cases.
            finance.authorize(s, team, actor, permission)
        spec, pack = draft_pack(
            s,
            team,
            workflow_id,
            revision,
            pricing=self.prefix == "pricing",
            actor=actor,
            permission=permission,
        )
        if self.prefix != "pricing" and spec.schema_version == 4:
            custom_logic.workflow_access(s, team, actor, spec)
        return spec, pack

    def state(
        self, s: Studio, team: str, actor: str, workflow_id: str, revision: int
    ) -> State[CaseT, ResultT, SummaryT]:
        with s.lock:
            self._authorize(s, team, actor, workflow_id, revision, "read")
            return self._state(s, team, workflow_id, revision)[0]

    def run_tests(
        self,
        s: Studio,
        team: str,
        actor: str,
        workflow_id: str,
        revision: int,
        cases: list[CaseT],
        runner: Callable[[Workflow, list[Operation], list[CaseT], TypePack], list[ResultT]],
    ) -> State[CaseT, ResultT, SummaryT]:
        with s.lock:
            spec, pack = self._authorize(s, team, actor, workflow_id, revision, "author")
            ops = _operations(s, team, spec)
            _require_rehearsable(s, team, spec)
        submitted = [case.model_dump() for case in cases]
        if len({case["name"] for case in submitted}) != len(cases):
            raise Denied(self.invalid_cases, "Give every case its own name.")
        try:
            results = runner(spec, list(ops.values()), cases, pack)
        except StudioRequestError as error:
            raise Denied(
                f"{self.prefix}_rehearsal_failed",
                f"The case rehearsal could not run this draft ({error.code}). Check the workflow.",
                409,
            ) from None
        material = {
            "revision": revision,
            "spec_digest": digest(spec),
            "operations_digest": operations_digest(ops),
            "cases_digest": digest(submitted),
            "results": [result.model_dump() for result in results],
        }
        with finance.transaction(s):
            current, _ = self._authorize(s, team, actor, workflow_id, revision, "author")
            if digest(current) != material["spec_digest"]:
                raise Denied(
                    "draft_conflict", "Reload the latest draft before working with cases.", 409
                )
            if operations_digest(_operations(s, team, current)) != material["operations_digest"]:
                raise Denied(
                    "operation_revoked", "An operation changed during the run. Run again.", 409
                )
            _require_rehearsable(s, team, current)
            key = _key(workflow_id, revision)
            old = s.get(self.kind, key, team, required=False) or {}
            run = self.run_model.model_validate(
                {
                    **material,
                    "results_digest": digest(material),
                    "ran_by": actor,
                    "ran_at": s.clock(),
                }
            )
            kept = old.get("confirmation")
            if not kept or kept["results_digest"] != run.results_digest:
                kept = None
            finance.write(
                s,
                team,
                self.kind,
                key,
                {
                    "workflow_id": workflow_id,
                    "revision": revision,
                    "cases": submitted,
                    "edited_by": actor,
                    "edited_at": s.clock(),
                    "run": run.model_dump(),
                    "confirmation": kept,
                },
            )
            return self._state(s, team, workflow_id, revision)[0]

    @property
    def invalid_cases(self) -> str:
        return "invalid_cases" if self.prefix == "pricing" else "type_invalid_cases"

    def confirm(
        self, s: Studio, team: str, actor: str, workflow_id: str, body: ConfirmRequest
    ) -> State[CaseT, ResultT, SummaryT]:
        with finance.transaction(s):
            self._authorize(s, team, actor, workflow_id, body.revision, "author")
            view, record = self._state(s, team, workflow_id, body.revision)
            if view.run is None or view.run.results_digest != body.results_digest:
                raise Denied(
                    f"{self.prefix}_results_changed",
                    "The case results changed. Review them again.",
                    409,
                )
            if view.summary.digest != body.summary_digest:
                raise Denied(
                    f"{self.prefix}_summary_changed", "The summary changed. Read it again.", 409
                )
            if not view.can_confirm:
                raise Denied(
                    f"{self.prefix}_cases_failing", " ".join(result_blockers(view.run)), 409
                )
            assert record is not None
            record["confirmation"] = Confirmation(
                revision=body.revision,
                results_digest=body.results_digest,
                summary_digest=body.summary_digest,
                confirmed_by=actor,
                confirmed_at=s.clock(),
            ).model_dump()
            finance.write(s, team, self.kind, _key(workflow_id, body.revision), record)
            return self._state(s, team, workflow_id, body.revision)[0]

    def require_submission(
        self, s: Studio, team: str, workflow_id: str, revision: int
    ) -> Confirmation:
        view, _ = self._state(s, team, workflow_id, revision)
        if not view.ready or view.confirmation is None:
            raise Denied(f"{self.prefix}_cases_required", " ".join(view.blockers), 409)
        return view.confirmation

    def snapshot_release(self, s: Studio, team: str, record: dict[str, Any], revision: int) -> None:
        view, _ = self._state(s, team, record["workflow_id"], revision)
        if not view.ready or view.run is None or view.confirmation is None:
            raise Denied(f"{self.prefix}_cases_required", " ".join(view.blockers), 409)
        material = record["material"]
        if view.run.spec_digest != digest(Workflow.model_validate(material["spec"])) or (
            view.run.operations_digest != operations_digest(material["operations"])
        ):
            raise Denied(
                f"{self.prefix}_cases_required",
                "The cases were run against different steps or operations. Run them again.",
                409,
            )
        s._insert(
            self.evidence_kind,
            record["id"],
            team,
            self.evidence_model(
                release_id=record["id"],
                workflow_id=record["workflow_id"],
                version=record["version"],
                release_digest=record["digest"],
                revision=revision,
                cases=view.cases,
                run=view.run,
                confirmation=view.confirmation,
                summary=view.summary,
                access=view.summary.access,
                recorded_at=s.clock(),
            ).model_dump(),
        )

    def release_evidence(
        self, s: Studio, team: str, release: dict[str, Any], actor: str
    ) -> Evidence[CaseT, ResultT, SummaryT]:
        if self.prefix == "pricing":
            finance.authorize(s, team, actor, "read")
        else:
            pack = s.release_pack(release)
            if pack is not None:
                pack.authorize(s, team, actor, "read")
        raw = s.get(self.evidence_kind, release["id"], team, required=False)
        evidence = self.evidence_model.model_validate(raw) if raw else None
        if evidence is None or evidence.release_digest != release["digest"]:
            raise Denied(
                f"{self.prefix}_evidence_unavailable",
                "This release has no case evidence. Submit it again from the case panel.",
                404,
            )
        return evidence


RECORDS = CaseRecords(
    KIND,
    EVIDENCE,
    "type",
    ExampleCase,
    RunRecord[TypeCaseResult],
    TypeCaseState,
    TypeReleaseEvidence,
    lambda pack: list(pack.cases),
    type_summary.summarize,
)


def evidence_kind(pack: TypePack) -> str:
    from .pricing_cases import EVIDENCE as pricing_evidence

    return pricing_evidence if is_pricing(pack) else EVIDENCE


def is_pricing(pack: TypePack) -> bool:
    return pack.descriptor.id == PRICING


def initialize(s: Studio, team: str, workflow_id: str, pack: TypePack) -> None:
    from . import pricing_cases

    if is_pricing(pack):
        pricing_cases.RECORDS.initialize(s, team, workflow_id, pack)
    else:
        RECORDS.initialize(s, team, workflow_id, pack)


def require_submission(
    s: Studio, team: str, workflow_id: str, revision: int, pack: TypePack
) -> Confirmation:
    from . import pricing_cases

    if is_pricing(pack):
        return pricing_cases.RECORDS.require_submission(s, team, workflow_id, revision)
    return RECORDS.require_submission(s, team, workflow_id, revision)


def snapshot_release(
    s: Studio, team: str, record: dict[str, Any], revision: int, pack: TypePack
) -> None:
    from . import pricing_cases

    if is_pricing(pack):
        pricing_cases.RECORDS.snapshot_release(s, team, record, revision)
    else:
        RECORDS.snapshot_release(s, team, record, revision)


def release_evidence(
    s: Studio, team: str, actor: str, release_id: str
) -> TypeReleaseEvidence | pricing_cases.ReleaseEvidence:
    from . import pricing_cases

    with s.lock:
        record = s.get("release", release_id, team)
        if pricing_cases.reserves(record["workflow_id"]):
            return pricing_cases.release_evidence(s, team, actor, release_id)
        release = s.release(team, release_id)
        if s.release_type(release) is None:
            raise Denied(
                "type_evidence_unavailable",
                "This release has no case evidence. Submit it again from the case panel.",
                404,
            )
        return TypeReleaseEvidence.model_validate(
            RECORDS.release_evidence(s, team, release, actor).model_dump()
        )


def run_type_cases(
    s: Studio, team: str, actor: str, workflow_id: str, body: TypeCaseRunRequest
) -> TypeCaseState:
    return TypeCaseState.model_validate(
        RECORDS.run_tests(
            s, team, actor, workflow_id, body.revision, body.cases, run_cases
        ).model_dump()
    )
