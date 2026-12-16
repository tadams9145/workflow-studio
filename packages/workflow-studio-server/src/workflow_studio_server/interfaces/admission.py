"""Admission by source request ID (``06-SPECS.md`` section 8; AR-06, ID-18, BU-19; lane 9B).

A request carries a source request ID and nothing else. ``studio`` records it under the
caller and key and answers at once with a reference. The worker then reads the request, its
raiser and its agreement, and either refuses with the one code ``request_not_available``,
answers with an open or approved run for the same record and resubmission, or admits and
queues a run. The code and its timing never show which refusal it was.

``M1`` already uses the name ``AdmissionRequest`` in ``m1_read_broker_types``; these names
are distinct on purpose.
"""

from dataclasses import dataclass
from typing import Final, Literal, Protocol

REQUEST_NOT_AVAILABLE: Final = "request_not_available"

AdmissionState = Literal["being_admitted", "admitted", "refused"]


@dataclass(frozen=True)
class PendingAdmission:
    reference: str
    workspace: str
    workflow_id: str
    submitter: str  # object ID
    request_key: str
    source_request_id: str


@dataclass(frozen=True)
class Admitted:
    run_id: str
    resubmission: int
    existing: bool  # True when an open or approved run for the record was returned


@dataclass(frozen=True)
class Refused:
    code: Literal["request_not_available"] = "request_not_available"


AdmissionOutcome = Admitted | Refused


class Admitter(Protocol):
    """Runs in the worker, never while a caller waits (AR-25)."""

    def admit(self, pending: PendingAdmission) -> AdmissionOutcome: ...


class RefusingAdmitter:
    """Fail closed until lane 9B builds admission: every request is not available."""

    def admit(self, pending: PendingAdmission) -> AdmissionOutcome:
        return Refused()
