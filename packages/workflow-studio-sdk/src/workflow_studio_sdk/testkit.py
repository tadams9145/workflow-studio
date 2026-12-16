"""Portable review rehearsal declarations for the optional local runtime."""

from collections.abc import Iterator
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .bundles import WorkflowBundle
from .contracts import Name, Wire, check_payload, encoded, loads_document
from .event_models import EventPage, RunEvent

ReviewExercise = Literal[
    "approve",
    "reject",
    "stale_evidence",
    "restart",
    "lost_response",
    "malformed_ack",
    "pre_dispatch_timeout",
    "post_dispatch_timeout",
    "expired_review",
    "unavailable_operation",
]


class ReviewCase(Wire):
    name: Name
    inputs: dict[str, Any]
    exercise: ReviewExercise
    expected_fields: dict[str, Any] = Field(default_factory=dict)
    expected_packet_fields: dict[str, Any] = Field(default_factory=dict, exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def result_shape(self) -> "ReviewCase":
        if (
            self.exercise in {"reject", "stale_evidence", "expired_review", "unavailable_operation"}
            and self.expected_fields
        ):
            raise ValueError("Blocked and rejected review cases cannot declare a result.")
        if self.exercise == "unavailable_operation" and self.expected_packet_fields:
            raise ValueError("An unavailable operation stops the run before review.")
        if len(encoded(self.expected_packet_fields).encode()) > 16000:
            raise ValueError("Expected review fields are too large.")
        if len(encoded(self.expected_fields).encode()) > 16000:
            raise ValueError("Expected result is too large.")
        return self


class ReviewSuite(Wire):
    version: Literal[1] = 1
    cases: Annotated[list[ReviewCase], Field(min_length=1, max_length=12)]

    @classmethod
    def load(cls, document: str | bytes, bundle: WorkflowBundle) -> "ReviewSuite":
        suite = cls.model_validate(loads_document(document))
        if len({case.name for case in suite.cases}) != len(suite.cases):
            raise ValueError("Review case names must be unique.")
        workflow = bundle.content.workflow
        review = next((node.review for node in workflow.nodes if node.kind == "review"), None)
        if review is None:
            raise ValueError("Review cases require a human-review workflow.")
        for case in suite.cases:
            check_payload(workflow.inputs, case.inputs)
            if case.exercise == "unavailable_operation" and not bundle.content.operations:
                raise ValueError("Unavailable-operation rehearsal requires a pinned operation.")
            if case.exercise == "stale_evidence" and (
                review.evidence_max_age_seconds + 1 >= review.expires_after_seconds
                or not bundle.content.operations
            ):
                raise ValueError(
                    "Stale evidence requires an operation and an earlier evidence limit."
                )
        return suite


class SimulatedEventDisconnect(ConnectionError):
    """A local delivery fault. The caller retains its last committed cursor."""


EventDeliveryFault = Literal["duplicate", "out_of_order", "disconnect"]


def simulate_event_delivery(page: EventPage, *, fault: EventDeliveryFault) -> Iterator[RunEvent]:
    """Deliver synthetic faults from a valid page without transport or checkpoint writes."""
    events = EventPage.model_validate(page).events
    if fault == "duplicate" and events:
        yield from [events[0], events[0].model_copy(), *events[1:]]
    elif fault == "out_of_order" and len(events) >= 2:
        yield from [events[1], events[0], *events[2:]]
    elif fault == "disconnect" and events:
        yield events[0]
        raise SimulatedEventDisconnect("Simulated interruption during event delivery.")
    else:
        raise ValueError("Choose a delivery fault supported by the supplied event count.")
