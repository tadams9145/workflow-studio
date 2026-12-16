"""Strict metadata-only event envelopes shared by the SDK and runtime."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from .contracts import Wire
from .models import RunId
from .release_contract import ReleaseDigest, ReleaseId, WireTimestamp

EVENT_CURSOR_PATTERN = r"^[A-Za-z0-9_-]{1,128}$"
EventCursor = Annotated[str, Field(pattern=EVENT_CURSOR_PATTERN)]
EventLimit = Annotated[int, Field(ge=1, le=100)]
EventSequence = Annotated[int, Field(ge=1, le=2**53 - 1)]
EventType = Literal[
    "submitted",
    "worker_started",
    "recovery_queued",
    "retry_scheduled",
    "review_waiting",
    "review_decided",
    "review_rejected",
    "completed",
    "blocked",
    "run_blocked",
    "reconciled",
]
RunStatus = Literal[
    "queued", "running", "recovering", "awaiting_review", "completed", "blocked", "rejected"
]


class RunEvent(Wire):
    event_id: Annotated[str, Field(pattern=r"^evt_[a-f0-9]{24}$")]
    run_id: RunId
    release_id: ReleaseId
    release_digest: ReleaseDigest
    sequence: EventSequence
    time: WireTimestamp
    type: EventType
    status: RunStatus
    code: Literal["access_revoked"] | None = None

    @model_validator(mode="after")
    def valid_block_code(self) -> "RunEvent":
        if (self.type == "run_blocked") != (self.code == "access_revoked"):
            raise ValueError("The revocation event requires its bounded reason code.")
        if self.type == "run_blocked" and self.status != "blocked":
            raise ValueError("A revoked run must be blocked.")
        return self

    @field_validator("time")
    @classmethod
    def valid_timestamp(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value


class EventPage(Wire):
    schema_version: Literal[1]
    run_id: RunId
    release_id: ReleaseId
    release_digest: ReleaseDigest
    events: Annotated[list[RunEvent], Field(max_length=100)]
    next_cursor: EventCursor
    has_more: bool

    @model_validator(mode="after")
    def contiguous_page(self) -> "EventPage":
        if not self.events:
            if self.has_more:
                raise ValueError("An empty event page cannot have more events.")
            return self
        first = self.events[0]
        identity = (self.run_id, self.release_id, self.release_digest)
        seen: set[str] = set()
        for index, event in enumerate(self.events):
            if (
                (event.run_id, event.release_id, event.release_digest) != identity
                or event.sequence != first.sequence + index
                or event.event_id in seen
            ):
                raise ValueError("Event page identity or sequence is inconsistent.")
            seen.add(event.event_id)
        return self
