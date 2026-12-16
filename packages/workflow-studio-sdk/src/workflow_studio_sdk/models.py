"""Typed read models. Extra response keys are rejected at the client boundary."""

from typing import Annotated, Any, Literal

from pydantic import (
    Field,
    RootModel,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from .contracts import RequestKey, Wire, digest, encoded
from .logic_contract import EvaluatorVersion, LogicPin
from .reviews import ReviewSummary

RunId = Annotated[str, Field(pattern=r"^run_[a-f0-9]{24}$")]
ReceiptId = Annotated[str, Field(pattern=r"^rcp_[a-f0-9]{24}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Reason(Wire):
    code: str
    message: str


class RunStep(Wire):
    sequence: Annotated[int, Field(ge=1)]
    node_id: str
    label: str
    status: Literal["started", "completed", "blocked"]
    time: str
    invocation_id: str | None = None
    receipt_id: ReceiptId | None = None
    outcome: str | None = None
    recommended_route: str | None = None
    code: str | None = None


class Result(Wire):
    fields: dict[str, Any]
    origins: dict[str, str]
    receipt_id: ReceiptId
    review: Literal["pending", "approved"]


class ExecutionEvent(Wire):
    sequence: Annotated[int, Field(ge=1)]
    code: Literal[
        "submitted",
        "worker_started",
        "recovery_queued",
        "retry_scheduled",
        "completed",
        "blocked",
        "review_waiting",
        "review_decided",
        "review_rejected",
    ]
    time: str


class Execution(Wire):
    mode: Literal["durable"]
    attempt: Annotated[int, Field(ge=0, le=6)]
    max_attempts: Literal[3, 6]
    next_node: str | None
    events: Annotated[list[ExecutionEvent], Field(max_length=100)]
    step_attempts: dict[str, Annotated[int, Field(ge=1, le=3)]]


RunStatus = Literal[
    "queued", "running", "recovering", "awaiting_review", "completed", "blocked", "rejected"
]


class GiveUpRequest(Wire):
    key: RequestKey


class AcceptedRequest(Wire):
    state: Literal["accepted"] = "accepted"
    run_id: RunId
    status: RunStatus


class UnacceptedRequest(Wire):
    state: Literal["unrecorded", "abandoned"]


class RequestStatus(
    RootModel[Annotated[AcceptedRequest | UnacceptedRequest, Field(discriminator="state")]]
):
    pass


class RunView(Wire):
    id: RunId
    workflow_name: str
    release_id: Annotated[str, Field(pattern=r"^rel_[a-f0-9]{24}$")]
    version: Annotated[int, Field(ge=1)]
    release_digest: Digest
    inputs: dict[str, Any]
    status: RunStatus
    steps: list[RunStep]
    receipts: dict[str, ReceiptId]
    result: Result | None
    reason: Reason | None
    created_at: str
    finished_at: str | None
    execution: Execution | None = None
    approval: ReviewSummary | None = None

    @model_validator(mode="after")
    def consistent(self) -> "RunView":
        encoded(self.inputs)
        if self.result:
            encoded(self.result.fields)
        if (self.status == "completed") != (self.result is not None):
            raise ValueError("Inconsistent result state.")
        if self.result and (
            self.result.receipt_id not in self.receipts.values()
            or set(self.result.fields) != set(self.result.origins)
        ):
            raise ValueError("Inconsistent result evidence.")
        if (self.status == "blocked") != (self.reason is not None):
            raise ValueError("Inconsistent failure state.")
        if (self.status in ("queued", "running", "recovering", "awaiting_review")) != (
            self.finished_at is None
        ):
            raise ValueError("Inconsistent run completion time.")
        if self.status in ("queued", "recovering") and self.execution is None:
            raise ValueError("Durable run state requires execution details.")
        if self.execution:
            if self.execution.attempt > self.execution.max_attempts:
                raise ValueError("Invalid worker attempt count.")
            if [e.sequence for e in self.execution.events] != list(
                range(1, len(self.execution.events) + 1)
            ):
                raise ValueError("Invalid execution event order.")
            if (
                self.status == "queued"
                and self.execution.attempt != 0
                and not (self.approval and self.approval.status in ("approved", "rejected"))
            ):
                raise ValueError("Invalid queued attempt.")
        if self.status == "awaiting_review" and (
            not self.approval or self.approval.status != "pending" or not self.execution
        ):
            raise ValueError("Missing pending review.")
        if self.status == "rejected" and (
            not self.approval or self.approval.status != "rejected" or not self.execution
        ):
            raise ValueError("Missing rejection decision.")
        if (
            self.result
            and self.result.review == "approved"
            and (not self.approval or self.approval.status != "approved")
        ):
            raise ValueError("Missing approval decision.")
        if (
            self.result
            and self.approval
            and (self.approval.status != "approved" or self.result.review != "approved")
        ):
            raise ValueError("Completed review requires an approved result.")
        return self


class Lineage(Wire):
    receipt_id: ReceiptId | None
    source: str
    field: str
    path: list[str] = Field(default_factory=list)
    value_digest: Digest
    origin: str


class LogicErrorDetail(Wire):
    kind: Literal["input_error", "evaluation_error"]
    code: str
    field: str | None = None
    clause_id: str | None = None

    @model_serializer(mode="wrap")
    def portable(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return {key: value for key, value in handler(self).items() if value is not None}


class LogicExplanation(Wire):
    entries: Annotated[list[dict[str, Any]], Field(max_length=200)]
    selected_row: str | None
    truncated: bool

    @model_validator(mode="after")
    def bounded(self) -> "LogicExplanation":
        if len(encoded(self).encode()) > 65536:
            raise ValueError("The explanation exceeds its size limit.")
        return self


class LogicEvidence(Wire):
    pin: LogicPin
    evaluator: EvaluatorVersion
    explanation: LogicExplanation
    error: LogicErrorDetail | None = None

    @model_serializer(mode="wrap")
    def portable(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        if self.error is None:
            result.pop("error", None)
        return result


ModelName = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[ -~]+$")]


class ModelEvidence(Wire):
    """What the configured model adapter answered. It never decides anything."""

    status: Literal["candidate", "refused", "unavailable"]
    requested_model: ModelName
    served_model: ModelName


class Evidence(Wire):
    id: ReceiptId
    run_id: RunId
    node_id: str
    invocation_id: str
    operation_id: str
    release_digest: Digest
    request_digest: Digest
    content_digest: Digest
    origin: str
    payload: dict[str, Any]
    lineage: dict[str, Lineage]
    captured_at: str
    integrity: Literal["verified"]
    logic: LogicEvidence | None = None
    model: ModelEvidence | None = None

    @model_serializer(mode="wrap")
    def portable(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        if self.model is None:
            result.pop("model", None)
        if self.logic is None:
            result.pop("logic", None)
        return result

    @model_validator(mode="after")
    def payload_digest(self) -> "Evidence":
        if digest(self.payload) != self.content_digest:
            raise ValueError("Evidence content does not match its digest.")
        if self.model and (
            self.origin != "ai_draft" or self.model.status != "candidate" and self.payload
        ):
            raise ValueError("Model evidence does not match its draft.")
        return self
