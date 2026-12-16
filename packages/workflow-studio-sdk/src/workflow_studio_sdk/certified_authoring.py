"""Wire data for a certified workflow's example cases and submission evidence."""

from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .contracts import Name, ReleaseId, Wire
from .models import Digest


class ExampleCase(Wire):
    """A made-up request, the reviewer's action, and what the workflow should then do.

    A case normally keeps form values, so it can be edited later and its request is built
    fresh each time it is rehearsed. A case written as a complete request keeps that
    request instead, and is re-stamped for rehearsal by the pack's `refresh_input`.
    """

    name: Name
    form: Annotated[dict[Name, str], Field(max_length=12)] | None = None
    inputs: dict[str, Any] | None = None
    action: Literal["approve", "reject"]
    expected_outcome: Literal["approved", "returned"]
    expected: Annotated[dict[Name, str], Field(max_length=8)] = Field(default_factory=dict)

    @model_validator(mode="after")
    def one_request(self) -> "ExampleCase":
        if (self.form is None) == (self.inputs is None):
            raise ValueError("A case keeps form values or a complete request, never both.")
        return self


class PricingCase(Wire):
    name: Name
    inputs: dict[str, Any]
    action: Literal["approve", "reject"]
    expected_route: Literal["route", "return"]
    expected_outcome: Literal["approved", "returned"]


class PricingCaseRunInput(Wire):
    revision: Annotated[int, Field(ge=1)]
    cases: Annotated[list[PricingCase], Field(min_length=3, max_length=12)]


class CreateTypeWorkflow(Wire):
    id: Name
    name: Annotated[str, Field(min_length=1, max_length=80)]
    optional: Annotated[list[Name], Field(max_length=12)]


class CaseRunInput(Wire):
    revision: Annotated[int, Field(ge=1)]
    cases: Annotated[list[ExampleCase], Field(min_length=3, max_length=12)]


class CaseConfirmInput(Wire):
    revision: Annotated[int, Field(ge=1)]
    results_digest: Digest
    summary_digest: Digest


class CaseRun(Wire):
    mode: str
    revision: int
    spec_digest: Digest
    operations_digest: Digest
    cases_digest: Digest
    results: list[dict[str, Any]]
    results_digest: Digest
    ran_by: str
    ran_at: str


class CaseConfirmation(Wire):
    revision: int
    results_digest: Digest
    summary_digest: Digest
    confirmed_by: str
    confirmed_at: str


class CasePanel(Wire):
    workflow_id: Name
    revision: int
    cases: list[dict[str, Any]]
    edited_by: str | None
    edited_at: str | None
    run: CaseRun | None
    confirmation: CaseConfirmation | None
    summary: dict[str, Any]
    can_confirm: bool
    ready: bool
    blockers: list[str]


class CaseEvidence(Wire):
    release_id: ReleaseId
    workflow_id: Name
    version: int
    release_digest: Digest
    revision: int
    cases: list[dict[str, Any]]
    run: CaseRun
    confirmation: CaseConfirmation
    summary: dict[str, Any]
    access: list[str]
    recorded_at: str
    export_blocker: str | None = Field(default=None, exclude_if=lambda value: value is None)
