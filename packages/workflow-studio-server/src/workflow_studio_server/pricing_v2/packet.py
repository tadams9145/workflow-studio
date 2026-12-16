"""What the reviewer sees, and what is saved on approval (``06-SPECS.md`` section 8).

The packet sets each source value beside what was extracted from the documents, marks the
differences, and says where each extracted value was found. Extracted values are labelled
AI-proposed and the draft is labelled an AI draft. The saved result keeps the request ID,
route, approval level and findings, with the resubmission number and packet digest for
traceability. It contains no extracted value or AI text.
"""

from decimal import Decimal, InvalidOperation
from typing import Any

from workflow_studio_sdk.capabilities import historical_pricing_pin
from workflow_studio_sdk.contracts import TypePin
from workflow_studio_sdk.pricing_result import SavedResult

from ..contracts import digest
from . import guideline, pack
from .models import HistoricalStudioResult
from .rules import Evaluation, Facts, proposal_links

AI_PROPOSED = "AI-proposed"
AI_ORIGIN = "ai_proposed"
AI_DRAFT = "AI draft"


def _same(price: str, currency: str, stated: dict[str, Any]) -> bool:
    try:
        stated_currency = stated.get("currency")
        same_currency = stated_currency is None or currency == stated_currency
        return Decimal(price) == Decimal(str(stated.get("price"))) and same_currency
    except InvalidOperation:
        return False


def comparison(facts: Facts, extraction: dict[str, Any] | None) -> list[dict[str, Any]]:
    proposals = (extraction or {}).get("lines") or []
    links = proposal_links(facts, proposals)
    verified = extraction is not None and extraction.get("lines") is not None
    ambiguous_items = {proposals[index].get("item") for index in links.ambiguous}

    def display(proposal_id: int) -> dict[str, Any]:
        row = proposals[proposal_id]
        return {
            "proposal_id": proposal_id,
            "price": row.get("price"),
            "price_status": row.get("price_status", "value"),
            "currency": row.get("currency"),
            "where": row.get("where"),
            "label": AI_PROPOSED,
            # Never trusted: the shared origin check treats this origin as an AI draft.
            "origin": AI_ORIGIN,
        }

    rows: list[dict[str, Any]] = []
    for index, line in enumerate(facts.lines):
        price = facts.prices.get(line["item"], {})
        found = [display(proposal_id) for proposal_id in links.by_line.get(index, ())]
        if not verified:
            status = "not-verified"
        elif any(not _same(line["requested_price"], line["currency"], s) for s in found):
            status = "differs"
        elif line["item"] in ambiguous_items or any(not s["currency"] for s in found):
            status = "not-verified"
        else:
            status = "matches" if found else "not-stated"
        rows.append(
            {
                "line_id": line["line_id"],
                "item": line["item"],
                "change_type": line["change_type"],
                "source": {
                    "requested_price": line["requested_price"],
                    "currency": line["currency"],
                    "current_price": price.get("current_price", line.get("current_price")),
                    "floor_price": price.get("floor_price"),
                },
                "extracted": found,
                "status": status,
            }
        )
    # Keep unassigned locations visible without linking them to an invented request line.
    for status, unassigned in (("not-on-request", links.extra), ("not-verified", links.ambiguous)):
        for proposal_id in unassigned:
            rows.append(
                {
                    "line_id": None,
                    "item": proposals[proposal_id].get("item") or "Item not identified",
                    "change_type": None,
                    "source": None,
                    "extracted": [display(proposal_id)],
                    "status": status,
                }
            )
    return rows


def build(
    *,
    request_id: str,
    facts: Facts,
    evaluation: Evaluation,
    extraction: dict[str, Any] | None,
    draft: list[dict[str, str]] | None,
    notes: list[str],
    as_of: str,
    receipts: list[dict[str, Any]],
    source_digest: str,
    type_version: int = pack.VERSION,
) -> dict[str, Any]:
    files = {f["attachment_id"]: f for f in (extraction or {}).get("files", [])}
    summary_receipt = next((r for r in receipts if r["operation"] == pack.SUMMARY), {})
    draft_model = (summary_receipt.get("answered_by") or {}).get("served")
    draft_view = None if draft is None else {"label": AI_DRAFT, "sentences": draft}
    if draft_view is not None and draft_model:
        draft_view["model"] = draft_model
    body = {
        "type": {"id": pack.TYPE_ID, "version": type_version},
        "request": {
            "request_id": request_id,
            "resubmission": facts.request["resubmission"],
            "agreement_id": facts.request["agreement_id"],
            "customer_id": facts.agreement.get("customer_id"),
            "division": facts.agreement.get("division"),
            "region": facts.agreement.get("region"),
            "raiser_id": facts.request["raiser_id"],
            "raiser_directory_id": facts.raiser.get("directory_id"),
            "notes": facts.request.get("notes", ""),
        },
        "outcome": evaluation.outcome,
        "route": {"id": evaluation.route, "label": guideline.ROUTE_LABELS[evaluation.route]},
        "approval_level": evaluation.approval_level(),
        "findings": [f.wire() for f in evaluation.findings],
        "checks": list(evaluation.checks),
        "comparison": comparison(facts, extraction),
        "attachments": [
            {
                "attachment_id": a["attachment_id"],
                "name": a["name"],
                "media_type": a.get("media_type"),
                "size": a.get("size"),
                "document_type": a.get("document_type"),
                "read": bool(
                    files.get(a["attachment_id"], {}).get("read")
                    or files.get(a["attachment_id"], {}).get("text_digest")
                ),
                "bytes_digest": files.get(a["attachment_id"], {}).get("bytes_digest"),
            }
            for a in facts.attachments
        ],
        "notes": list(notes),
        "draft": draft_view,
        "evidence": {
            "as_of": as_of,
            "source_digest": source_digest,
            "synthetic": True,
            "receipts": [r["output_digest"] for r in receipts if r["output_digest"]],
        },
    }
    return {**body, "digest": digest(body)}


def source_changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, str | None]]:
    """Compare only validated source fields in the two packets' request lines."""

    def lines(built: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {row["line_id"]: row for row in built["comparison"] if row["source"] is not None}

    def price(row: dict[str, Any], field: str) -> str | None:
        source = row["source"]
        value = source[field]
        return f"{value} {source['currency']}" if value is not None else None

    previous, current = lines(before), lines(after)
    changes: list[dict[str, str | None]] = []
    for line_id in sorted(previous.keys() | current.keys()):
        old_row, new_row = previous.get(line_id), current.get(line_id)
        if old_row is None and new_row is not None:
            changes.append(
                {"item": new_row["item"], "field": "Request line", "before": None, "after": "Added"}
            )
        elif new_row is None and old_row is not None:
            changes.append(
                {
                    "item": old_row["item"],
                    "field": "Request line",
                    "before": "Present",
                    "after": None,
                }
            )
        elif old_row is not None and new_row is not None:
            fields = [
                ("Item", old_row["item"], new_row["item"]),
                ("Change type", old_row["change_type"], new_row["change_type"]),
                *[
                    (label, price(old_row, key), price(new_row, key))
                    for key, label in (
                        ("requested_price", "Requested price"),
                        ("current_price", "Current price"),
                        ("floor_price", "Floor price"),
                    )
                ],
            ]
            changes.extend(
                {"item": new_row["item"], "field": field, "before": old, "after": new}
                for field, old, new in fields
                if old != new
            )
    return changes


def saved_result(packet_body: dict[str, Any]) -> dict[str, Any]:
    """New approvals always use today's exact output contract."""
    return _project(packet_body, SavedResult)


def _project(packet_body: dict[str, Any], schema: type[SavedResult]) -> dict[str, Any]:
    """Project the exact reviewed packet. Never infer a source label for an unknown class."""
    try:
        if digest({k: v for k, v in packet_body.items() if k != "digest"}) != packet_body["digest"]:
            raise ValueError
        labels = {"source": "source", "ai-assisted": "AI-assisted"}
        if type(packet_body["findings"]) is not list:
            raise ValueError
        result = schema.model_validate(
            {
                "request_id": packet_body["request"]["request_id"],
                "resubmission": packet_body["request"]["resubmission"],
                "route": packet_body["route"]["id"],
                "approval_level": packet_body["approval_level"],
                "findings": [
                    {"rule_version": f["rule_version"], "label": labels[f["class"]]}
                    for f in packet_body["findings"]
                ],
                "packet_digest": packet_body["digest"],
            }
        )
        return result.model_dump(mode="json")
    except (KeyError, TypeError, ValueError):
        raise ValueError("The reviewed pricing packet failed verification.") from None


def _approved(run: dict[str, Any], value: object, schema: type[SavedResult]) -> dict[str, Any]:
    decision = run["decision"]
    if run["status"] != "approved" or decision["action"] != "approve" or type(value) is not dict:
        raise ValueError
    checked = schema.model_validate(value)
    if not checked.matches_approval(
        run["request_id"], run["resubmission"], decision["packet_digest"]
    ):
        raise ValueError
    return checked.model_dump(mode="json")


def approval_result(run: dict[str, Any]) -> dict[str, Any]:
    """Project the reviewed packet once and bind the prospective result to this decision."""
    return _approved(run, saved_result(run["packet"]), SavedResult)


def verified_result(run: dict[str, Any], value: object) -> dict[str, Any]:
    """Application results always obey the current contract."""
    return _verified_result(run, value, SavedResult)


def verified_studio_result(run: dict[str, Any], value: object) -> dict[str, Any]:
    """Only the original Studio route can read approvals with UAT-3's integer bounds."""
    frozen = run["release"].get("type_pin")
    if frozen is not None:
        pin = TypePin.model_validate(frozen)
        if historical_pricing_pin(pin):
            if run.get("type_id") != pin.id or run.get("version") != pin.version:
                raise ValueError("The pricing run does not match its historical type.")
            return _verified_result(run, value, HistoricalStudioResult)
    return verified_result(run, value)


def _verified_result(
    run: dict[str, Any], value: object, schema: type[SavedResult]
) -> dict[str, Any]:
    """After authorization, check the stored record against the exact approved packet."""
    try:
        checked = _approved(run, value, schema)
        if checked != _project(run["packet"], schema):
            raise ValueError
        return checked
    except (KeyError, TypeError, ValueError):
        raise ValueError("The stored pricing result failed verification.") from None
