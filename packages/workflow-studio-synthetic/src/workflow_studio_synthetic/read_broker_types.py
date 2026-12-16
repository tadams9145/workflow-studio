"""Closed contracts for the disconnected M1 ACR read simulation."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from types import MappingProxyType
from typing import Literal, Protocol

GET_ACR = "sap.get_acr@1"
OPEN_PRICE_CHANGE = "sap.open_price_change@1"
FIXTURE_ADAPTER = "fixture-acr@1"
ENVIRONMENT = "synthetic-sandbox@1"
WORKFLOW = "finance.acr-review"
POPULATION = "admitted-finance-case@1"
DATA_CLASS = "internal-financial"
SOURCE_OWNER = "fixture-source-owner-delegate"
REGISTRANT = "fixture-product-registrant"
FRESHNESS = timedelta(hours=1)
FIXTURE_NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)
EXITS = (
    ("review-packet@1", "acr-review-detail@1"),
    ("saved-result@1", "acr-approved-route@1"),
)

GrantStatus = Literal["proposed", "approved", "suspended", "revoked"]


@dataclass(frozen=True)
class Product:
    product: str
    parameter_contract: str
    projection_schema: str
    step_id: str
    field_labels: tuple[tuple[str, str], ...]
    registration: str
    schema_version: str = "0.1"
    owner: str = "fixture-source-owner"
    adapter: str = FIXTURE_ADAPTER
    population: str = POPULATION
    data_class: str = DATA_CLASS
    provenance: str = "generated_fixture"
    run_as: tuple[str, ...] = ("agent",)
    exits: tuple[tuple[str, str], ...] = EXITS
    dependencies: tuple[str, ...] = ()
    freshness: str = "acr-source-hour@1"
    policy_binding: str = "local-safeguards@1"


REGISTERED_PRODUCTS: Mapping[str, Product] = MappingProxyType(
    {
        GET_ACR: Product(
            GET_ACR,
            "acr-request-params@1",
            "acr-request-projection@1",
            "read_acr",
            tuple(
                (path, DATA_CLASS)
                for path in (
                    "acr_id",
                    "agreement_id",
                    "edition",
                    "division",
                    "lines",
                    "lines.line_id",
                    "lines.item",
                    "lines.currency",
                    "lines.requested_price",
                    "lines.reference_price",
                    "lines.category",
                    "attachments",
                    "attachments.artifact_ref",
                    "attachments.kind",
                    "attachments.source_version",
                )
            ),
            "reg_fixture_acr",
        ),
        OPEN_PRICE_CHANGE: Product(
            OPEN_PRICE_CHANGE,
            "acr-agreement-params@1",
            "acr-open-changes@1",
            "read_open",
            tuple((path, DATA_CLASS) for path in ("agreement_id", "open_changes")),
            "reg_fixture_open_changes",
        ),
    }
)


@dataclass(frozen=True)
class Registration:
    product: str
    product_digest: str
    proposer: str
    independent_owner_delegate: str
    status: GrantStatus
    approved_at: datetime | None


@dataclass(frozen=True)
class ConsumerGrant:
    product: str
    workflow: str
    environment: str
    scope: str
    modes: tuple[str, ...]
    exits: tuple[tuple[str, str], ...]
    issuer: str
    decision: str
    status: GrantStatus


@dataclass(frozen=True)
class FixtureRelease:
    release_digest: str
    team: str
    application: str
    product_digests: tuple[tuple[str, str], ...]
    workflow: str = WORKFLOW
    environment: str = ENVIRONMENT
    allowed_adapters: tuple[str, ...] = (FIXTURE_ADAPTER,)


@dataclass(frozen=True)
class FixtureCaseBinding:
    acr_id: str
    scope: str
    edition: str


@dataclass(frozen=True)
class AdmissionRequest:
    run: str
    team: str
    application: str
    release_digest: str
    acr_id: str
    scope: str
    edition: str
    worker_id: str


@dataclass(frozen=True)
class FixtureQuery:
    product: str
    parameters: Mapping[str, str]
    scope: str
    edition: str
    intent_ref: str | None = None


@dataclass(frozen=True)
class SourceResponse:
    status: Literal[
        "ok", "missing", "source_unavailable", "masked_required_field", "outcome_unknown"
    ]
    source_version: str | None = None
    edition: str | None = None
    source_as_of: datetime | None = None
    population: str | None = None
    complete: bool | None = None
    projection: Mapping[str, object] | None = field(default=None, repr=False)
    report_date: date | None = None
    data_through_date: date | None = None
    watermark_quality: str = "complete"


class FixtureReadSource(Protocol):
    """A synchronous generated-fixture adapter. All dispatches are read-only."""

    pin: str

    def authorize(self, query: FixtureQuery) -> bool:
        """Check current fixture-side scope without dispatching a read."""
        ...

    def read(self, query: FixtureQuery) -> SourceResponse:
        """Dispatch the positively scoped read for an existing fixture intent."""
        ...


@dataclass(frozen=True)
class SourceHandle:
    ref: str
    run: str
    release_digest: str
    step_id: str
    kind: Literal["source_receipt"] = "source_receipt"


@dataclass(frozen=True)
class ReadDenial:
    code: str
    step_id: str | None = None
    effect: Literal["not_sent", "rejected", "unknown"] = "not_sent"
    retry: Literal["never", "after_clearance"] = "never"
