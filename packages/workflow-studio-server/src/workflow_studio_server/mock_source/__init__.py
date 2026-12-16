"""Synthetic pricing source backed by the existing 43-case corpus."""

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

import httpx
from pydantic import AwareDatetime, TypeAdapter
from workflow_studio_synthetic.cases import build_corpus
from workflow_studio_synthetic.cases.contracts import AttachmentMaterial
from workflow_studio_synthetic.cases.corpus import LATER_EDITION, SOURCE_VERSION, SUPPORTED_DIVISION

from ..broker.pricing_source import AS_OF_HEADER, DATA_HEADER, READS, VERSION_HEADER

REGION = "SYN-REGION"
OUTSIDE_REGION = "SYN-OUTSIDE-REGION"
INITIAL_AT = "2026-11-29T00:00:00Z"
RESUBMITTED_AT = "2026-11-30T00:00:00Z"
SYNTHETIC_RAISER = "synthetic-raiser"
REVIEWER_RAISER = "reviewer"
_timestamp = TypeAdapter(AwareDatetime)
_REFERENCE = re.compile(r"Reference: SYN-NOTE-[A-Z0-9]{2,16}")


def attachment_metadata(material: AttachmentMaterial) -> dict[str, Any]:
    """Project the classification the synthetic source can read from its record."""
    lines = material.normalized_text.splitlines()
    restricted = "Handling: restricted" in lines
    references = [line for line in lines if line.startswith("Reference:")]
    if restricted:
        document_type = "restricted"
    elif any(line.startswith("Proposed:") for line in lines):
        document_type = "price-proposal"
    elif len(references) == 1 and _REFERENCE.fullmatch(references[0]):
        document_type = "reference"
    else:
        document_type = "note"
    data = material.normalized_text.encode()
    return {
        "attachment_id": material.attachment.artifact_ref,
        "name": material.filename,
        "media_type": "text/plain",
        "size": len(data),
        "document_type": document_type,
        "restricted": restricted,
        "bytes_digest": sha256(data).hexdigest(),
    }


class SyntheticPricingSource:
    def __init__(self, clock: Callable[[], str] | None = None) -> None:
        self.clock = clock or (lambda: datetime.now(UTC).isoformat())
        self.corpus = build_corpus()
        self.requests = {
            (record.request.acr_id, record.request.edition): record.request
            for record in self.corpus.cases
        }
        self.self_review_request = self.corpus.cases[0].request.acr_id
        self.agreements = {request.agreement_id: request for request in self.requests.values()}
        self.attachments = {
            material.attachment.artifact_ref: material for material in self.corpus.attachments
        }
        self.prices: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
        self.rates: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for request in self.requests.values():
            for line in request.lines:
                price = line.reference_price
                self.prices[request.agreement_id, request.edition][line.item] = {
                    "item": line.item,
                    "current_price": price,
                    "floor_price": price,
                    "list_price": price,
                }
                if line.category == "machine" and price is not None:
                    self.rates[self._region(request.division)][line.item] = {
                        "item": line.item,
                        "rate": price,
                        "minimum_term_months": 12,
                    }

    @staticmethod
    def _region(division: str) -> str:
        return REGION if division == SUPPORTED_DIVISION else OUTSIDE_REGION

    def _editions(self, request_id: str) -> dict[str, Any]:
        editions = {
            edition: request
            for (key, edition), request in self.requests.items()
            if key == request_id
        }
        if not editions:
            raise KeyError(request_id)
        return editions

    def _data(self, name: str, query: dict[str, str]) -> Any:
        if "request_id" in query:
            request_id = query["request_id"]
            editions = self._editions(request_id)
            edition = query.get("edition", max(editions))
            request = editions[edition]
            if name == "request":
                return {
                    "agreement_id": request.agreement_id,
                    "change_type": "pricing",
                    "raiser_id": REVIEWER_RAISER
                    if request_id == self.self_review_request
                    else SYNTHETIC_RAISER,
                    "resubmission": int(edition == LATER_EDITION),
                    "edition": edition,
                    "status": "submitted",
                    "notes": "",
                }
            if name == "lines":
                return [
                    {
                        "line_id": line.line_id,
                        "item": line.item,
                        "change_type": line.category,
                        "unit": "hour" if line.category == "machine" else "each",
                        "currency": line.currency,
                        "current_price": line.reference_price,
                        "requested_price": line.requested_price,
                        "effective_from": INITIAL_AT,
                        "effective_to": None,
                    }
                    for line in request.lines
                ]
            if name == "attachments":
                return [
                    attachment_metadata(self.attachments[entry.artifact_ref])
                    for entry in request.attachments
                ]
            if name == "attachment":
                attachment = query["attachment_id"]
                if attachment not in {entry.artifact_ref for entry in request.attachments}:
                    raise KeyError(attachment)
                return self.attachments[attachment].normalized_text.encode()
            if name == "status-history":
                return [
                    {"status": "submitted", "changed_at": timestamp, "role": "raiser"}
                    for timestamp in (INITIAL_AT, RESUBMITTED_AT)[: 1 + (edition == LATER_EDITION)]
                ]
            if name == "approval-steps":
                return [
                    {
                        "step": "review",
                        "level": "independent",
                        "approver_id": None,
                        "status": "pending",
                    }
                ]
            if name == "postings":
                return []

        if "agreement_id" in query:
            agreement_id = query["agreement_id"]
            agreement = self.agreements[agreement_id]
            edition = query.get("edition", agreement.edition)
            if name == "agreement":
                return {
                    "customer_id": f"SYN-CUSTOMER-{agreement_id.removeprefix('SYN-AGR-')}",
                    "division": agreement.division,
                    "region": self._region(agreement.division),
                    "valid_from": INITIAL_AT,
                    "valid_to": None,
                }
            if name == "agreement-prices":
                return list(self.prices.get((agreement_id, edition), {}).values())
            if name == "open-changes":
                return [
                    {"change_id": change_id, "status": "open"}
                    for change_id in self.corpus.open_change_ids(agreement_id, edition)
                ]

        if name == "requests-changed":
            since = _timestamp.validate_python(query["since"])
            changed = [
                {
                    "request_id": request_id,
                    "edition": edition,
                    "resubmission": int(edition == LATER_EDITION),
                    "status": "submitted",
                    "changed_at": RESUBMITTED_AT if edition == LATER_EDITION else INITIAL_AT,
                }
                for request_id, edition in self.requests
            ]
            return [row for row in changed if _timestamp.validate_python(row["changed_at"]) > since]
        if name == "machine-rates":
            return list(self.rates.get(query["region"], {}).values())
        if name == "approval-levels":
            return [{"level": "independent", "rank": 1}]
        if name == "raiser":
            raiser = query["raiser_id"]
            if raiser in {SYNTHETIC_RAISER, REVIEWER_RAISER}:
                return {
                    "authorized": True,
                    "divisions": [SUPPORTED_DIVISION],
                    "directory_id": raiser,
                }
            raise KeyError(raiser)
        raise AssertionError("registered read has no mock handler")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        # The same dispatcher powers both the loopback server and its contract tests.
        headers = {
            DATA_HEADER: "synthetic",
            VERSION_HEADER: SOURCE_VERSION,
            AS_OF_HEADER: self.clock(),
        }
        if request.method != "GET":
            return httpx.Response(405, headers={**headers, "Allow": "GET"})
        if request.url.path == "/healthz" and not request.url.query:
            return httpx.Response(200, headers=headers, json={"status": "ok"})
        name = request.url.path.removeprefix("/v1/")
        contract = READS.get(name) if request.url.path.startswith("/v1/") else None
        if contract is None:
            return httpx.Response(404, headers=headers)
        items = request.url.params.multi_items()
        params = dict(items)
        try:
            if len(items) != len(params):
                raise ValueError("duplicate query")
            query = contract.parameters(**params)
        except ValueError:
            return httpx.Response(400, headers=headers)
        try:
            data = self._data(name, query)
        except KeyError:
            return httpx.Response(404, headers=headers)
        if contract.output is None:
            return httpx.Response(
                200, headers={**headers, "Content-Type": "text/plain"}, content=data
            )
        headers["Content-Type"] = "application/json"
        value = contract.output.validate_json(httpx.Response(200, json=data).content, strict=True)
        return httpx.Response(200, headers=headers, content=contract.output.dump_json(value))
