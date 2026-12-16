"""Versioned review contracts. A decision acknowledges an immutable packet digest."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .contracts import Name, Wire, digest, encoded

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ReviewId = Annotated[str, Field(pattern=r"^rev_[a-f0-9]{24}$")]
# A person: a local demo name, or a hosted sign-in's canonical object ID. Only actor
# fields accept object IDs; workflow and node IDs keep the Name grammar.
Actor = Annotated[
    str,
    Field(
        pattern=r"^(?:[a-z][a-z0-9_.-]{0,63}"
        r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
    ),
]


class DecisionRequest(Wire):
    packet_digest: Digest
    decision: Literal["approve", "reject"]
    reason: Annotated[str, Field(min_length=1, max_length=500)]
    idempotency_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,80}$")]

    @model_validator(mode="after")
    def meaningful(self) -> "DecisionRequest":
        if not self.reason.strip():
            raise ValueError("A decision reason is required.")
        return self


class ReviewPacket(Wire):
    schema_version: Literal[1] = 1
    id: ReviewId
    run_id: Annotated[str, Field(pattern=r"^run_[a-f0-9]{24}$")]
    workflow_id: Name
    release_id: Annotated[str, Field(pattern=r"^rel_[a-f0-9]{24}$")]
    release_digest: Digest
    node_id: Name
    submitter: Actor
    fields: dict[str, Any]
    origins: dict[str, str]
    receipt_digests: dict[Annotated[str, Field(pattern=r"^rcp_[a-f0-9]{24}$")], Digest]
    created_at: str
    expires_at: str
    evidence_max_age_seconds: Annotated[int, Field(ge=60, le=86400)]

    @model_validator(mode="after")
    def bounded(self) -> "ReviewPacket":
        if len(encoded(self.fields).encode()) > 16000 or set(self.fields) != set(self.origins):
            raise ValueError("Invalid review fields.")
        created, expires = (
            datetime.fromisoformat(self.created_at),
            datetime.fromisoformat(self.expires_at),
        )
        if (
            created.tzinfo is None
            or expires.tzinfo is None
            or not 60 <= (expires - created).total_seconds() <= 86400
        ):
            raise ValueError("Invalid review lifetime.")
        return self


class ReviewDecision(Wire):
    id: Annotated[str, Field(pattern=r"^dec_[a-f0-9]{24}$")]
    reviewer: Actor
    role: Literal["reviewer"]
    packet_digest: Digest
    decision: Literal["approve", "reject"]
    reason: Annotated[str, Field(min_length=1, max_length=500)]
    decided_at: str
    idempotency_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,80}$")]


class ReviewRecord(Wire):
    packet: ReviewPacket
    packet_digest: Digest
    status: Literal["pending", "approved", "rejected", "expired"]
    decision: ReviewDecision | None

    @model_validator(mode="after")
    def consistent(self) -> "ReviewRecord":
        if digest(self.packet) != self.packet_digest:
            raise ValueError("Review packet digest mismatch.")
        if (self.status in ("approved", "rejected")) != (self.decision is not None):
            raise ValueError("Inconsistent review decision.")
        if self.decision and (
            self.decision.packet_digest != self.packet_digest
            or self.status != ("approved" if self.decision.decision == "approve" else "rejected")
            or self.decision.reviewer == self.packet.submitter
        ):
            raise ValueError("Invalid review decision binding.")
        if self.decision:
            decided = datetime.fromisoformat(self.decision.decided_at)
            if (
                not self.decision.reason.strip()
                or decided.tzinfo is None
                or not datetime.fromisoformat(self.packet.created_at)
                <= decided
                < datetime.fromisoformat(self.packet.expires_at)
            ):
                raise ValueError("Invalid review decision time or reason.")
        return self


class ReviewSummary(Wire):
    review_id: ReviewId
    packet_digest: Digest
    status: Literal["pending", "approved", "rejected", "expired"]
