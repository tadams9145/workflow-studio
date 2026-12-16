"""Version 1 of the read-only pricing source interface.

Each key in READS defines GET /v1/{key}, its full query and its success body.
JSON calls return the body directly; attachment returns the bytes with their MIME
type. X-Source-Version is required. X-Source-As-Of is an optional zoned ISO 8601
timestamp. The mock marks every response with X-Source-Data: synthetic.
"""

from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Annotated, Any, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

DATA_HEADER = "X-Source-Data"
VERSION_HEADER = "X-Source-Version"
AS_OF_HEADER = "X-Source-As-Of"
JSON_LIMIT = 1024 * 1024
FILE_LIMIT = 5 * 1024 * 1024
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
Amount = Annotated[str, StringConstraints(pattern=r"^[+-]?[0-9]{1,18}(\.[0-9]{1,6})?$")]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Resubmission = Annotated[int, Field(ge=0, le=2**53 - 1)]


def restricted_attachment(document_type: str | None, restricted: bool | None) -> bool:
    """Recognize both source representations, including old saved manifests."""
    return restricted is True or document_type == "restricted"


def attachment_digest(listed: str | None, fetched: str | None) -> str | None:
    """Keep a source or observed hash, provided that the two proofs agree."""
    if listed is not None and fetched is not None and listed != fetched:
        return None
    return listed or fetched


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Since(Fields):
    since: AwareDatetime


class RequestKey(Fields):
    request_id: Identifier
    edition: Identifier | None = None


class AttachmentKey(RequestKey):
    attachment_id: Identifier


class AgreementKey(Fields):
    agreement_id: Identifier


class AgreementEdition(AgreementKey):
    edition: Identifier | None = None


class Region(Fields):
    region: Identifier


class RaiserKey(Fields):
    raiser_id: Identifier


class Changed(Fields):
    request_id: Identifier
    edition: Identifier
    resubmission: Resubmission
    status: Identifier
    changed_at: AwareDatetime


class RequestDetails(Fields):
    agreement_id: Identifier
    change_type: Identifier
    raiser_id: Identifier
    edition: Identifier
    resubmission: Resubmission
    status: Identifier
    notes: str


class Line(Fields):
    line_id: Identifier
    item: Identifier
    change_type: Identifier
    unit: Identifier
    currency: Currency
    current_price: Amount | None
    requested_price: Amount
    effective_from: AwareDatetime
    effective_to: AwareDatetime | None


class AttachmentInfo(Fields):
    attachment_id: Identifier
    name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    media_type: str
    size: Annotated[int, Field(ge=0)]
    document_type: Identifier | None = None
    restricted: bool = False
    bytes_digest: Sha256 | None = None

    @property
    def is_restricted(self) -> bool:
        return restricted_attachment(self.document_type, self.restricted)


class StatusChange(Fields):
    status: Identifier
    changed_at: AwareDatetime
    role: Identifier


class ApprovalStep(Fields):
    step: Identifier
    level: Identifier
    approver_id: Identifier | None
    status: Identifier


class Posting(Fields):
    status: Identifier
    document_id: Identifier | None


class Agreement(Fields):
    customer_id: Identifier
    division: Identifier
    region: Identifier
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None


class Price(Fields):
    item: Identifier
    current_price: Amount | None
    floor_price: Amount | None
    list_price: Amount | None


class MachineRate(Fields):
    item: Identifier
    rate: Amount | None
    minimum_term_months: int


class OpenChange(Fields):
    change_id: Identifier
    status: Identifier


class ApprovalLevel(Fields):
    level: Identifier
    rank: int


class Raiser(Fields):
    authorized: bool
    divisions: list[Identifier]
    directory_id: Identifier | None


@dataclass(frozen=True)
class Read:
    query: type[Fields]
    output: TypeAdapter[Any] | None

    def parameters(self, **fields: str) -> dict[str, str]:
        # Query values arrive as strings. Round-trip through JSON to apply the
        # same strict validation on both ends while accepting ISO timestamps.
        import json

        return self.query.model_validate_json(json.dumps(fields)).model_dump(
            mode="json", exclude_none=True
        )


READS = MappingProxyType(
    {
        "requests-changed": Read(Since, TypeAdapter(list[Changed])),
        "request": Read(RequestKey, TypeAdapter(RequestDetails)),
        "lines": Read(RequestKey, TypeAdapter(list[Line])),
        "attachments": Read(RequestKey, TypeAdapter(list[AttachmentInfo])),
        "attachment": Read(AttachmentKey, None),
        "status-history": Read(RequestKey, TypeAdapter(list[StatusChange])),
        "approval-steps": Read(RequestKey, TypeAdapter(list[ApprovalStep])),
        "postings": Read(RequestKey, TypeAdapter(list[Posting])),
        "agreement": Read(AgreementKey, TypeAdapter(Agreement)),
        "agreement-prices": Read(AgreementEdition, TypeAdapter(list[Price])),
        "machine-rates": Read(Region, TypeAdapter(list[MachineRate])),
        "open-changes": Read(AgreementEdition, TypeAdapter(list[OpenChange])),
        "approval-levels": Read(Fields, TypeAdapter(list[ApprovalLevel])),
        "raiser": Read(RaiserKey, TypeAdapter(Raiser)),
    }
)


class SourceError(Exception):
    """A bounded adapter result with no source content in the exception."""

    def __init__(self, status: str):
        self.status = status
        super().__init__(status)


@dataclass(frozen=True)
class Observation:
    source: str
    version: str
    synthetic: bool
    as_of: datetime


@dataclass(frozen=True)
class SourceAnswer:
    data: Any = field(repr=False)
    observation: Observation
    media_type: str


class PricingSource(Protocol):
    def read(
        self, operation: str, *, time_limit: float | None = None, **params: str
    ) -> SourceAnswer:
        """Read a registered operation or raise SourceError."""
        ...
