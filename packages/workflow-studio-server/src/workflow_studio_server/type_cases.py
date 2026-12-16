"""Revision-bound certified cases, confirmation, and immutable release evidence."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field
from workflow_studio_sdk import capabilities
from workflow_studio_sdk.contracts import TypePin
from workflow_studio_sdk.errors import StudioRequestError

from . import authoring_surface, custom_logic, finance, reviews, type_packs, type_summary
from .api_limits import charge_case_runs
from .contracts import Denied, Issue, Operation, Wire, Workflow, check_payload, digest
from .type_case_runner import Result, TypeCaseResult, run_cases
from .type_packs import ExampleCase, ObservedField, TypePack
from .type_summary import Hex, TypeSummary
from .validation import validate

if TYPE_CHECKING:
    from . import pricing_cases
    from .runtime import WorkflowRuntime

KIND = "type_cases"
EVIDENCE = "type_release_evidence"
CASE_REPLAY = "case_replay"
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
    # Computed at read time. The recorded submission retains its original bytes.
    export_blocker: str | None = Field(default=None, exclude_if=lambda value: value is None)


class CaseReplay(Wire):
    """Executable case data that travels with a release when it needs no pack hooks."""

    release_digest: Hex
    cases_digest: Hex
    pin: TypePin
    inputs: dict[str, dict[str, Any]]
    observed: list[ObservedField]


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
    if len(passing) != len(run.results):
        blockers.append("Every example case must pass.")
    if len(passing) < 3:
        blockers.append("At least three cases must pass.")
    if not any(r.actual_outcome == "approved" for r in passing):
        blockers.append("At least one passing case must end in approval.")
    if not any(r.actual_outcome == "returned" for r in passing):
        blockers.append("At least one passing case must end in a return.")
    return blockers


def _key(workflow_id: str, revision: int) -> str:
    return f"{workflow_id}@{revision}"


def _operations(s: WorkflowRuntime, team: str, spec: Workflow) -> dict[str, Operation]:
    catalog = s.catalog(team)
    used = sorted({n.operation for n in spec.nodes if n.operation})
    if any(op not in catalog for op in used):
        raise Denied("invalid_workflow", "Use only approved operations before running cases.")
    return {op: catalog[op] for op in used}


def _issues(s: WorkflowRuntime, team: str, spec: Workflow) -> list[Issue]:
    return validate(spec, s.catalog(team), **s._draft_checks(team, spec))


def _require_rehearsable(s: WorkflowRuntime, team: str, spec: Workflow) -> None:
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
    s: WorkflowRuntime,
    team: str,
    workflow_id: str,
    revision: int,
    *,
    pricing: bool = False,
    actor: str | None = None,
    permission: str = "read",
    surface: authoring_surface.Surface = "python",
) -> tuple[Workflow, TypePack]:
    draft = s.get("draft", workflow_id, team)
    if pricing:
        _require_revision(draft, revision)
    try:
        spec = Workflow.model_validate(draft["spec"])
    except (KeyError, ValueError, TypeError):
        raise Denied("integrity_failed", "The stored draft failed verification.", 409) from None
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
            if spec.schema_version == 4:
                custom_logic.workflow_access(s, team, actor, spec)
        _require_revision(draft, revision)
    # Use the same authorized draft at the start of a run and at its commit.
    if permission == "author":
        authoring_surface.require(draft, surface)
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
        try:
            return [self.case_model.model_validate(case) for case in record["cases"]]
        except (KeyError, ValueError, TypeError):
            raise Denied(
                "integrity_failed", "The stored case definitions failed verification.", 409
            ) from None

    def initialize(
        self,
        s: WorkflowRuntime,
        team: str,
        workflow_id: str,
        pack: TypePack,
        cases: list[CaseT] | None = None,
    ) -> None:
        s._insert(
            self.kind,
            _key(workflow_id, 1),
            team,
            {
                "workflow_id": workflow_id,
                "revision": 1,
                "cases": [
                    case.model_dump() for case in (self.starters(pack) if cases is None else cases)
                ],
                "edited_by": None,
                "edited_at": None,
                "run": None,
                "confirmation": None,
            },
        )

    def _current_cases(
        self,
        s: WorkflowRuntime,
        team: str,
        workflow_id: str,
        revision: int,
        pack: TypePack,
        record: dict[str, Any] | None,
    ) -> list[CaseT]:
        if record is not None:
            return self._cases(record)
        earlier = [
            item
            for item in s.items(self.kind, team, -1)
            if item["workflow_id"] == workflow_id and item["revision"] < revision
        ]
        return (
            self._cases(max(earlier, key=lambda item: item["revision"]))
            if earlier
            else self.starters(pack)
        )

    def _state(
        self, s: WorkflowRuntime, team: str, workflow_id: str, revision: int
    ) -> tuple[State[CaseT, ResultT, SummaryT], dict[str, Any] | None]:
        spec, pack = draft_pack(s, team, workflow_id, revision, pricing=self.prefix == "pricing")
        key = _key(workflow_id, revision)
        record = s.get(self.kind, key, team, required=False)
        ops = _operations(s, team, spec)
        run = None
        confirmation = None
        if record and record.get("run"):
            try:
                recorded = self.run_model.model_validate(record["run"])
            except (ValueError, TypeError):
                raise Denied(
                    "integrity_failed", "The stored case results failed verification.", 409
                ) from None
            if (
                recorded.revision == revision
                and recorded.spec_digest == digest(spec)
                and recorded.operations_digest == operations_digest(ops)
                and recorded.cases_digest == digest(record["cases"])
            ):
                run = recorded
                if record.get("confirmation"):
                    try:
                        confirmation = Confirmation.model_validate(record["confirmation"])
                    except (ValueError, TypeError):
                        raise Denied(
                            "integrity_failed",
                            "The stored case confirmation failed verification.",
                            409,
                        ) from None
        cases = self._current_cases(s, team, workflow_id, revision, pack, record)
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
        s: WorkflowRuntime,
        team: str,
        actor: str,
        workflow_id: str,
        revision: int,
        permission: str,
        *,
        surface: authoring_surface.Surface = "python",
    ) -> tuple[Workflow, TypePack]:
        if permission == "author":
            reviews.authorize(s, team, actor, permission)
        if self.prefix == "pricing":
            # Check the Finance grant before loading the legacy draft or its cases.
            finance.authorize(s, team, actor, permission)
        return draft_pack(
            s,
            team,
            workflow_id,
            revision,
            pricing=self.prefix == "pricing",
            actor=actor,
            permission=permission,
            surface=surface,
        )

    def state(
        self, s: WorkflowRuntime, team: str, actor: str, workflow_id: str, revision: int
    ) -> State[CaseT, ResultT, SummaryT]:
        with s.lock:
            self._authorize(s, team, actor, workflow_id, revision, "read")
            return self._state(s, team, workflow_id, revision)[0]

    def run_tests(
        self,
        s: WorkflowRuntime,
        team: str,
        actor: str,
        workflow_id: str,
        revision: int,
        cases: list[CaseT],
        runner: Callable[[Workflow, list[Operation], list[CaseT], TypePack], list[ResultT]],
        *,
        surface: authoring_surface.Surface = "python",
    ) -> State[CaseT, ResultT, SummaryT]:
        key = _key(workflow_id, revision)
        with s.lock:
            spec, pack = self._authorize(
                s, team, actor, workflow_id, revision, "author", surface=surface
            )
            ops = _operations(s, team, spec)
            _require_rehearsable(s, team, spec)
            started_from = s.get(self.kind, key, team, required=False)
        submitted = [case.model_dump() for case in cases]
        if len({case["name"] for case in submitted}) != len(cases):
            raise Denied(self.invalid_cases, "Give every case its own name.")
        charge_case_runs(len(cases))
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
            current, _ = self._authorize(
                s, team, actor, workflow_id, revision, "author", surface=surface
            )
            if digest(current) != material["spec_digest"]:
                raise Denied(
                    "draft_conflict", "Reload the latest draft before working with cases.", 409
                )
            if operations_digest(_operations(s, team, current)) != material["operations_digest"]:
                raise Denied(
                    "operation_revoked", "An operation changed during the run. Run again.", 409
                )
            _require_rehearsable(s, team, current)
            old = s.get(self.kind, key, team, required=False)
            if old != started_from:
                raise Denied(
                    f"{self.prefix}_results_changed",
                    "Saved case results changed while this rehearsal was running. Check them and run again.",
                    409,
                )
            run = self.run_model.model_validate(
                {
                    **material,
                    "results_digest": digest(material),
                    "ran_by": actor,
                    "ran_at": s.clock(),
                }
            )
            kept = old.get("confirmation") if old else None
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
        self,
        s: WorkflowRuntime,
        team: str,
        actor: str,
        workflow_id: str,
        body: ConfirmRequest,
        *,
        surface: authoring_surface.Surface = "python",
    ) -> State[CaseT, ResultT, SummaryT]:
        with finance.transaction(s):
            self._authorize(s, team, actor, workflow_id, body.revision, "author", surface=surface)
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
        self, s: WorkflowRuntime, team: str, workflow_id: str, revision: int
    ) -> Confirmation:
        view, _ = self._state(s, team, workflow_id, revision)
        if not view.ready or view.confirmation is None:
            raise Denied(f"{self.prefix}_cases_required", " ".join(view.blockers), 409)
        return view.confirmation

    def snapshot_release(
        self, s: WorkflowRuntime, team: str, record: dict[str, Any], revision: int
    ) -> None:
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
        self, s: WorkflowRuntime, team: str, release: dict[str, Any], actor: str
    ) -> Evidence[CaseT, ResultT, SummaryT]:
        if self.prefix == "pricing":
            finance.authorize(s, team, actor, "read")
        else:
            s.type_read_check(team, actor, release)
        raw = s.get(self.evidence_kind, release["id"], team, required=False)
        try:
            evidence = self.evidence_model.model_validate(raw) if raw is not None else None
        except (ValueError, TypeError):
            raise Denied(
                "integrity_failed", "The stored case evidence failed verification.", 409
            ) from None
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
    from . import pricing_cases

    workflow_id = pack.descriptor.workflow_id
    return workflow_id is not None and pricing_cases.reserves(workflow_id)


def initialize(
    s: WorkflowRuntime,
    team: str,
    workflow_id: str,
    pack: TypePack,
    cases: list[ExampleCase] | None = None,
) -> None:
    from . import pricing_cases

    if not is_pricing(pack):
        RECORDS.initialize(s, team, workflow_id, pack, cases)
        return
    try:
        legacy = None if cases is None else [pricing_cases.pricing_case(case) for case in cases]
    except ValueError:
        raise Denied(
            "invalid_cases", "Pricing cases need complete requests and expected routes."
        ) from None
    pricing_cases.RECORDS.initialize(s, team, workflow_id, pack, legacy)


def bundle_cases(
    s: WorkflowRuntime,
    team: str,
    actor: str,
    workflow_id: str,
    revision: int,
    pack: TypePack,
) -> list[ExampleCase]:
    from . import pricing_cases

    key = _key(workflow_id, revision)
    if is_pricing(pack):
        records = pricing_cases.RECORDS
        records._authorize(s, team, actor, workflow_id, revision, "read")
        record = s.get(records.kind, key, team, required=False)
        return [
            pricing_cases.full_case(case)
            for case in records._current_cases(s, team, workflow_id, revision, pack, record)
        ]
    RECORDS._authorize(s, team, actor, workflow_id, revision, "read")
    record = s.get(RECORDS.kind, key, team, required=False)
    return RECORDS._current_cases(s, team, workflow_id, revision, pack, record)


def require_submission(
    s: WorkflowRuntime, team: str, workflow_id: str, revision: int, pack: TypePack
) -> Confirmation:
    from . import pricing_cases

    if is_pricing(pack):
        return pricing_cases.RECORDS.require_submission(s, team, workflow_id, revision)
    return RECORDS.require_submission(s, team, workflow_id, revision)


def snapshot_release(
    s: WorkflowRuntime, team: str, record: dict[str, Any], revision: int, pack: TypePack
) -> None:
    from . import pricing_cases

    if is_pricing(pack):
        pricing_cases.RECORDS.snapshot_release(s, team, record, revision)
    else:
        RECORDS.snapshot_release(s, team, record, revision)
        if type_packs.can_freeze_case_inputs(pack):
            _snapshot_replay(s, team, record, pack)


def _snapshot_replay(
    s: WorkflowRuntime, team: str, release: dict[str, Any], pack: TypePack
) -> None:
    evidence = TypeReleaseEvidence.model_validate(s.get(EVIDENCE, release["id"], team))
    spec = Workflow.model_validate(release["material"]["spec"])
    now = s.clock()
    try:
        inputs = {case.name: type_packs.build(pack, case, now) for case in evidence.cases}
        for value in inputs.values():
            check_payload(spec.inputs, value)
    except (TypeError, ValueError, KeyError):
        raise Denied(
            "type_cases_required", "The inputs for the frozen cases could not be prepared.", 409
        ) from None
    replay = CaseReplay(
        release_digest=release["digest"],
        cases_digest=evidence.run.cases_digest,
        pin=pack.descriptor.pin(),
        inputs=inputs,
        observed=list(pack.observed),
    )
    s._insert(CASE_REPLAY, release["id"], team, replay.model_dump())


def release_evidence(
    s: WorkflowRuntime, team: str, actor: str, release_id: str
) -> TypeReleaseEvidence | pricing_cases.ReleaseEvidence:
    from . import pricing_cases

    with s.lock:
        record = s.get("release", release_id, team)
        if pricing_cases.reserves(record["workflow_id"]):
            return pricing_cases.release_evidence(s, team, actor, release_id)
        release = s.release(team, release_id)
        kind = s.release_type(release)
        if kind is None:
            raise Denied(
                "type_evidence_unavailable",
                "This release has no case evidence. Submit it again from the case panel.",
                404,
            )
        recorded = RECORDS.release_evidence(s, team, release, actor)
        blocker = capabilities.for_release(release).export_blocker if kind.id == PRICING else None
        return TypeReleaseEvidence.model_validate(
            {**recorded.model_dump(), "export_blocker": blocker}
        )


def run_installed_cases(
    s: WorkflowRuntime,
    team: str,
    spec: Workflow,
    operations: list[Operation],
    cases: list[ExampleCase],
    pack: TypePack,
    *,
    actor: str | None = None,
) -> list[TypeCaseResult]:
    """Resolve installed case code by the certified pin, then enter the shared case runner."""
    if not type_packs.requires_case_runner(pack.descriptor) and pack.case_runner is None:
        return run_cases(spec, operations, cases, pack)
    pin = pack.descriptor.pin()
    if actor is None or spec.certified_type != pin:
        raise _replay_artifacts_unavailable()
    installed = type_packs.pinned(pin)
    if installed is not pack or not callable(installed.case_runner):
        raise _replay_artifacts_unavailable()
    evaluator = installed.case_runner(s, team, actor, spec, tuple(operations))
    if not callable(evaluator):
        raise _replay_artifacts_unavailable()
    return run_cases(spec, operations, cases, installed, evaluator=evaluator)


def run_type_cases(
    s: WorkflowRuntime,
    team: str,
    actor: str,
    workflow_id: str,
    body: TypeCaseRunRequest,
    *,
    surface: authoring_surface.Surface = "python",
) -> TypeCaseState:
    def runner(
        spec: Workflow, operations: list[Operation], cases: list[ExampleCase], pack: TypePack
    ) -> list[TypeCaseResult]:
        return run_installed_cases(s, team, spec, operations, cases, pack, actor=actor)

    return TypeCaseState.model_validate(
        RECORDS.run_tests(
            s, team, actor, workflow_id, body.revision, body.cases, runner, surface=surface
        ).model_dump()
    )


def _replay_artifacts_unavailable() -> Denied:
    return Denied(
        "case_artifacts_unavailable",
        "The executable cases for this frozen type version are unavailable.",
        409,
    )


def _frozen_only(_form: Mapping[str, str], _now: str) -> dict[str, Any]:
    raise _replay_artifacts_unavailable()


def verify_submission(
    release: dict[str, Any], evidence: TypeReleaseEvidence | pricing_cases.ReleaseEvidence
) -> None:
    """Check recorded evidence against its own frozen bytes, never today's summarizer."""
    run, confirmation = evidence.run, evidence.confirmation
    material = release["material"]
    results = run.model_dump(
        include={"revision", "spec_digest", "operations_digest", "cases_digest", "results"}
    )
    if (
        evidence.release_id != release["id"]
        or evidence.workflow_id != release["workflow_id"]
        or evidence.version != release["version"]
        or evidence.release_digest != release["digest"]
        or run.mode != "synthetic/offline"
        or not (run.revision == evidence.revision == confirmation.revision)
        or run.spec_digest != digest(material["spec"])
        or run.operations_digest != operations_digest(material["operations"])
        or run.cases_digest != digest([case.model_dump() for case in evidence.cases])
        or not (digest(results) == run.results_digest == confirmation.results_digest)
        or not (
            digest(evidence.summary.model_dump(exclude={"digest"}))
            == evidence.summary.digest
            == confirmation.summary_digest
        )
        or evidence.access != evidence.summary.access
        or not 3 <= len(evidence.cases) <= 12
        or len({case.name for case in evidence.cases}) != len(evidence.cases)
        or not _complete(evidence, list(run.results))
        or {row.actual_outcome for row in run.results} != {"approved", "returned"}
    ):
        raise Denied(
            "integrity_failed", "The submission evidence does not match this version.", 409
        )


def _complete(
    evidence: TypeReleaseEvidence | pricing_cases.ReleaseEvidence, results: list[Result]
) -> bool:
    from . import pricing_cases
    from .pricing_case_runner import CaseResult

    cases = (
        [pricing_cases.full_case(case) for case in evidence.cases]
        if isinstance(evidence, pricing_cases.ReleaseEvidence)
        else evidence.cases
    )
    if len(results) != len(cases):
        return False
    for case, result in zip(cases, results, strict=True):
        if (
            not result.passed
            or result.failures
            or result.name != case.name
            or result.action != case.action
            or not (result.expected_outcome == result.actual_outcome == case.expected_outcome)
            or result.status != ("completed" if case.action == "approve" else "rejected")
        ):
            return False
        if isinstance(evidence, TypeReleaseEvidence):
            if not isinstance(result, TypeCaseResult) or not (
                result.expected == result.observed == case.expected
            ):
                return False
        elif not isinstance(result, CaseResult) or not (
            result.expected_route == result.actual_route == case.expected.get("route")
        ):
            return False
    return True


def check_activation(
    s: WorkflowRuntime,
    release: dict[str, Any],
    evidence: TypeReleaseEvidence | pricing_cases.ReleaseEvidence,
    *,
    actor: str | None = None,
) -> list[Result]:
    """Re-run the cases frozen with this release before putting it into service."""
    from . import pricing_cases

    verify_submission(release, evidence)
    charge_case_runs(len(evidence.cases))
    material = release["material"]
    spec = Workflow.model_validate(material["spec"])
    operations = [Operation.model_validate(op) for op in material["operations"].values()]
    frozen = s.release_type(release)
    if frozen is None:
        raise _replay_artifacts_unavailable()
    exact = type_packs.pinned(frozen.pin())
    if frozen.capabilities is not None and frozen.capabilities.admission_mode == "pricing":
        if not isinstance(evidence, TypeReleaseEvidence):
            raise _replay_artifacts_unavailable()
        type_summary.require_confirmed_projection(release, evidence)

    if isinstance(evidence, pricing_cases.ReleaseEvidence):
        if exact is None:
            raise _replay_artifacts_unavailable()
        results: list[Result] = list(
            pricing_cases.run_cases(spec, operations, evidence.cases, frozen_pack=exact)
        )
        prefix = "pricing"
    elif exact is None and frozen.id == PRICING:
        # A pre-correction pin may only resume work after a previous passing
        # activation. Its confirmed summary remains frozen, including the known
        # discrepancy. Neither new admissions nor exports use this replay path.
        from . import versions
        from .pricing_v2 import case_runner

        previous = versions.activation_cases(s, material["team"], release["id"])
        if (
            actor is None
            or previous is None
            or previous["release_id"] != release["id"]
            or not previous["rerun"]
            or not (previous["passed"] == previous["total"] == len(evidence.cases))
        ):
            raise _replay_artifacts_unavailable()
        evaluator = case_runner.prepare(
            s, material["team"], actor, spec, tuple(operations), historical=frozen
        )
        pack = type_packs.for_frozen(frozen)
        results = list(run_cases(spec, operations, evidence.cases, pack, evaluator=evaluator))
        prefix = "type"
    else:
        cases = evidence.cases
        raw = s.get(CASE_REPLAY, release["id"], material["team"], required=False)
        needs_runner = type_packs.requires_case_runner(frozen) or (
            exact is not None and exact.case_runner is not None
        )
        if raw is None or needs_runner:
            if exact is None:
                raise _replay_artifacts_unavailable()
            pack = exact
        else:
            try:
                replay = CaseReplay.model_validate(raw)
            except ValueError:
                raise _replay_artifacts_unavailable() from None
            if (
                replay.pin != frozen.pin()
                or replay.release_digest != release["digest"]
                or replay.cases_digest != evidence.run.cases_digest
                or replay.inputs.keys() != {case.name for case in cases}
            ):
                raise _replay_artifacts_unavailable()
            cases = [
                case.model_copy(update={"form": None, "inputs": replay.inputs[case.name]})
                for case in cases
            ]
            pack = TypePack(
                descriptor=frozen,
                operations=(),
                cases=(),
                form=(),
                observed=tuple(replay.observed),
                build_input=_frozen_only,
            )
        results = list(
            run_installed_cases(s, material["team"], spec, operations, cases, pack, actor=actor)
        )
        prefix = "type"
    if not _complete(evidence, results):
        raise Denied(
            f"{prefix}_cases_failing",
            "The frozen cases no longer pass. Review the workflow and submit it again.",
            409,
        )
    return results
