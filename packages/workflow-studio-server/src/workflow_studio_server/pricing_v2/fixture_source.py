"""A synthetic, in-process pricing source built from the 43-case corpus.

It answers lane 9A's reads with lane 9A's shapes, mapping each case to source records the way
lane 9A's mock does, with two differences that version 2 needs and that are reported to that
lane as requests:

- every item's floor price is the corpus's synthetic floor, 100.00, where the mock repeats
  the current price; and
- each entry of the attachment list carries a ``document_type`` (read 4 returns "names and
  types"), which the source files from the document: ``reference``, ``price-proposal``,
  ``restricted`` or ``note``.

It also holds the records the admission tests need: one raised by the person who reviews it,
and one whose raiser has no directory identity. Every answer is marked synthetic.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from workflow_studio_synthetic.cases import Corpus, Request, build_corpus
from workflow_studio_synthetic.cases.corpus import (
    INITIAL_EDITION,
    LATER_EDITION,
    SOURCE_VERSION,
    SUPPORTED_DIVISION,
)

from ..mock_source import attachment_metadata
from . import source as contract

NAME = "synthetic-pricing-source"
AS_OF = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
REGION = "SYN-REGION"
OUTSIDE_REGION = "SYN-OUTSIDE-REGION"
EFFECTIVE_FROM = "2026-11-29T00:00:00Z"
FLOOR_PRICE = "100.00"
SYNTHETIC_RAISER = "synthetic-raiser"
# The extra records for the admission tests, apart from the 43.
SELF_REVIEW_REQUEST = "SYN-ACR-SELF-REVIEW"
NO_DIRECTORY_REQUEST = "SYN-ACR-NO-DIRECTORY"
UNDIRECTED_RAISER = "synthetic-raiser-no-directory"


def _resubmission(edition: str) -> int:
    return int(edition == LATER_EDITION)


class CorpusPricingSource:
    """Lane 9A's ``PricingSource`` over the corpus. ``pinned`` fixes one request's edition."""

    def __init__(
        self,
        corpus: Corpus | None = None,
        *,
        pinned: dict[str, str] | None = None,
        reviewer_raiser: str = "reviewer",
        clock: Callable[[], datetime] = lambda: AS_OF,
    ) -> None:
        self.clock = clock
        self.corpus = corpus or build_corpus()
        self.pinned = dict(pinned or {})
        self.requests: dict[tuple[str, str], Request] = {
            (case.request.acr_id, case.request.edition): case.request for case in self.corpus.cases
        }
        self.raisers: dict[tuple[str, str], str] = {key: SYNTHETIC_RAISER for key in self.requests}
        template = self.corpus.cases[0].request
        for request_id, raiser in (
            (SELF_REVIEW_REQUEST, reviewer_raiser),
            (NO_DIRECTORY_REQUEST, UNDIRECTED_RAISER),
        ):
            extra = Request(
                request_id,
                template.agreement_id,
                INITIAL_EDITION,
                template.division,
                template.lines,
                (),
            )
            self.requests[request_id, INITIAL_EDITION] = extra
            self.raisers[request_id, INITIAL_EDITION] = raiser
        self.directory = {
            SYNTHETIC_RAISER: SYNTHETIC_RAISER,
            reviewer_raiser: reviewer_raiser,
            UNDIRECTED_RAISER: None,
        }
        self.materials = {m.attachment.artifact_ref: m for m in self.corpus.attachments}
        self.agreements: dict[str, Request] = {}
        self.prices: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
        self.rates: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for request in self.requests.values():
            self.agreements.setdefault(request.agreement_id, request)
            for line in request.lines:
                self.prices[request.agreement_id, request.edition][line.item] = {
                    "item": line.item,
                    "current_price": line.reference_price,
                    "floor_price": FLOOR_PRICE,
                    "list_price": line.reference_price,
                }
                if line.category == "machine" and line.reference_price is not None:
                    self.rates[self._region(request.division)][line.item] = {
                        "item": line.item,
                        "rate": line.reference_price,
                        "minimum_term_months": 12,
                    }

    @staticmethod
    def _region(division: str) -> str:
        return REGION if division == SUPPORTED_DIVISION else OUTSIDE_REGION

    def _request(self, request_id: str, edition: str | None) -> Request:
        editions = {e: r for (key, e), r in self.requests.items() if key == request_id}
        if not editions:
            raise contract.SourceError("refused")
        chosen = edition or self.pinned.get(request_id) or max(editions)
        if chosen not in editions:
            raise contract.SourceError("refused")
        return editions[chosen]

    def _data(self, operation: str, params: dict[str, str]) -> tuple[Any, str]:
        if operation in (
            contract.REQUEST,
            contract.LINES,
            contract.ATTACHMENTS,
            contract.ATTACHMENT,
        ):
            request = self._request(params["request_id"], params.get("edition"))
            if operation == contract.REQUEST:
                return {
                    "agreement_id": request.agreement_id,
                    "change_type": "pricing",
                    "raiser_id": self.raisers[request.acr_id, request.edition],
                    "resubmission": _resubmission(request.edition),
                    "edition": request.edition,
                    "status": "submitted",
                    "notes": "",
                }, "application/json"
            if operation == contract.LINES:
                return [
                    {
                        "line_id": line.line_id,
                        "item": line.item,
                        "change_type": line.category,
                        "unit": "hour" if line.category == "machine" else "each",
                        "currency": line.currency,
                        "current_price": line.reference_price,
                        "requested_price": line.requested_price,
                        "effective_from": EFFECTIVE_FROM,
                        "effective_to": None,
                    }
                    for line in request.lines
                ], "application/json"
            if operation == contract.ATTACHMENTS:
                return [
                    attachment_metadata(self.materials[entry.artifact_ref])
                    for entry in request.attachments
                ], "application/json"
            attached = {entry.artifact_ref for entry in request.attachments}
            if params.get("attachment_id") not in attached:
                raise contract.SourceError("refused")
            return self.materials[params["attachment_id"]].normalized_text.encode(), "text/plain"
        if operation == contract.AGREEMENT:
            agreement = self.agreements.get(params["agreement_id"])
            if agreement is None:
                raise contract.SourceError("refused")
            return {
                "customer_id": f"SYN-CUSTOMER-{agreement.agreement_id.removeprefix('SYN-AGR-')}",
                "division": agreement.division,
                "region": self._region(agreement.division),
                "valid_from": EFFECTIVE_FROM,
                "valid_to": None,
            }, "application/json"
        if operation == contract.PRICES:
            agreement_id = params["agreement_id"]
            edition = params.get("edition") or INITIAL_EDITION
            return list(self.prices.get((agreement_id, edition), {}).values()), "application/json"
        if operation == contract.OPEN_CHANGES:
            agreement_id = params["agreement_id"]
            edition = params.get("edition") or INITIAL_EDITION
            return [
                {"change_id": change_id, "status": "open"}
                for change_id in self.corpus.open_change_ids(agreement_id, edition)
            ], "application/json"
        if operation == contract.MACHINE_RATES:
            return list(self.rates.get(params["region"], {}).values()), "application/json"
        if operation == contract.APPROVAL_LEVELS:
            return [
                {"level": "standard", "rank": 1},
                {"level": "senior", "rank": 2},
            ], "application/json"
        if operation == contract.RAISER:
            raiser = params["raiser_id"]
            if raiser not in self.directory:
                raise contract.SourceError("refused")
            return {
                "authorized": True,
                "divisions": [SUPPORTED_DIVISION],
                "directory_id": self.directory[raiser],
            }, "application/json"
        raise contract.SourceError("refused")

    def read(
        self, operation: str, *, time_limit: float | None = None, **params: str
    ) -> contract.SourceAnswer:
        if operation not in contract.USED_READS:
            raise contract.SourceError("unknown_read")
        data, media_type = self._data(operation, params)
        return contract.SourceAnswer(
            data, contract.Observation(NAME, SOURCE_VERSION, True, self.clock()), media_type
        )

    def request_ids(self) -> Iterable[str]:
        return sorted({key for key, _ in self.requests})
