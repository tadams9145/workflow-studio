"""Closed SDK models for custom logic authoring and test responses."""

from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .contracts import Name, Wire, encoded
from .logic_contract import (
    EvaluatorVersion,
    LogicDigest,
    ReleaseNumber,
    definition_digest,
    validate_definition_shape,
)
from .models import LogicExplanation

Visibility = Literal["private", "shared"]
SourceFormat = Literal["csv_table", "json_table", "spreadsheet_formula"]
CaseReason = Annotated[str, Field(min_length=1, max_length=1000)]


class LogicDraftWrite(Wire):
    revision: Annotated[int, Field(ge=0, le=2**53 - 1)]
    visibility: Visibility
    workflow_id: Name | None
    definition: dict[str, Any]
    case_reasons: Annotated[dict[Name, CaseReason], Field(max_length=100)]

    @model_validator(mode="after")
    def bounded_draft(self) -> "LogicDraftWrite":
        validate_definition_shape(self.definition)
        if (self.visibility == "private") != (self.workflow_id is not None):
            raise ValueError("Private logic requires a workflow scope.")
        return self


class LogicDraft(LogicDraftWrite):
    id: Name
    digest: LogicDigest

    @model_validator(mode="after")
    def valid_record(self) -> "LogicDraft":
        if self.id != self.definition["id"] or self.digest != definition_digest(self.definition):
            raise ValueError("The draft identity or digest does not match.")
        if self.revision < 1:
            raise ValueError("Expected a saved logic revision.")
        return self


class LogicSharedSummary(Wire):
    id: Name
    visibility: Literal["shared"]
    workflow_id: None
    digest: LogicDigest
    version: ReleaseNumber
    label: Annotated[str, Field(min_length=1, max_length=60)]


class RuleApproval(Wire):
    logic_id: Name
    version: ReleaseNumber
    digest: LogicDigest
    status: Literal["approved", "unapproved"]
    approved_by: str | None
    approved_at: str | None


class LogicAcknowledgement(Wire):
    digest: LogicDigest
    analyzer: Literal["unique/1"]


class LogicRevision(Wire):
    revision: ReleaseNumber
    digest: LogicDigest


class LogicTestRequest(LogicRevision):
    cases: Annotated[list[dict[str, Any]], Field(max_length=100)] | None = None

    @model_validator(mode="after")
    def bounded_batch(self) -> "LogicTestRequest":
        if self.cases is not None and len(encoded(self.cases).encode()) > 1024 * 1024:
            raise ValueError("The test batch is too large.")
        return self


class LogicBudget(Wire):
    operations: Annotated[int, Field(ge=0, le=10000)]


class _Output(Wire):
    kind: Literal["output"]
    outputs: dict[str, Any]


class _Failure(Wire):
    kind: Literal["input_error", "evaluation_error"]
    code: Name
    field: Name | None = None
    clause_id: Name | None = None


class _ActualOutput(_Output):
    explanation: LogicExplanation
    budget: LogicBudget


class _ActualFailure(_Failure):
    explanation: LogicExplanation
    budget: LogicBudget


class _Case(Wire):
    id: Name
    passed: bool
    expect: Annotated[_Output | _Failure, Field(discriminator="kind")]
    actual: Annotated[_ActualOutput | _ActualFailure, Field(discriminator="kind")]


class _Coverage(Wire):
    rows: Annotated[list[Name], Field(max_length=50)]
    otherwise: bool


class _LogicIssue(Wire):
    code: Name
    message: str
    field: Name | None = None
    clause_id: Name | None = None


class _Analysis(Wire):
    status: Literal["proven", "defect", "inconclusive"]
    analyzer: Literal["unique/1"]
    issues: list[_LogicIssue]
    otherwise_reachable: bool | None


class LogicBatchReport(Wire):
    passed: bool
    cases: Annotated[list[_Case], Field(max_length=100)]
    coverage: _Coverage
    analysis: _Analysis

    @model_validator(mode="after")
    def bounded_report(self) -> "LogicBatchReport":
        if len(encoded(self).encode()) > 2 * 1024 * 1024:
            raise ValueError("The test report is too large.")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Expected unique test report cases.")
        return self


class LogicTestReport(LogicBatchReport, LogicRevision):
    evaluator: EvaluatorVersion


class LogicProposalReport(Wire):
    base_digest: LogicDigest
    source_digest: LogicDigest
    status: Literal["ready", "needs_mapping", "unsupported", "conflict"]
    diagnostics: list[_LogicIssue]
    questions: list[str]
    proposal: dict[str, Any] | None
    summary: str
    provider: Literal["offline-fixture/1"] | None

    @model_validator(mode="after")
    def proposal_integrity(self) -> "LogicProposalReport":
        if (self.status == "ready") != (self.proposal is not None):
            raise ValueError("The proposal report status is inconsistent.")
        if self.proposal is not None:
            validate_definition_shape(self.proposal)
            if self.proposal.get("provenance", {}).get("source_digest") != self.source_digest:
                raise ValueError("The proposal did not match its source provenance.")
        return self


class LogicUsage(Wire):
    workflow_id: Name
    node_id: Name
    version: ReleaseNumber
    digest: LogicDigest
    revision: ReleaseNumber | None = None
    release_id: Annotated[str, Field(pattern=r"^rel_[a-f0-9]{24}$")] | None = None

    @model_validator(mode="after")
    def location(self) -> "LogicUsage":
        if (self.revision is None) == (self.release_id is None):
            raise ValueError("Expected exactly one usage location.")
        return self


class ImportCaseChange(Wire):
    id: Name
    before: dict[str, Any]
    after: dict[str, Any] | None


class ImportVersionChange(Wire):
    id: Name
    version: ReleaseNumber
    digest: LogicDigest
    previous_version: ReleaseNumber
    previous_digest: LogicDigest
    cases: Annotated[list[ImportCaseChange], Field(max_length=100)]


class ImportComparisons(Wire):
    revision: ReleaseNumber
    comparisons: Annotated[list[ImportVersionChange], Field(max_length=20)]
