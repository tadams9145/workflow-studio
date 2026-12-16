"""Versioned, deterministic ACR evaluator for the fictional DEMO division."""

import re
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

from workflow_studio_sdk.contracts import (
    Binding,
    Edge,
    FieldSpec,
    Node,
    Operation,
    Position,
    ReviewPolicy,
    ValueSchema,
    Workflow,
    check_payload,
    check_value,
    digest,
)

WORKFLOW_ID = "finance-acr-business-v1"
ASSESS_OPERATION = "finance.acr.business.assess.v1"
OPA_OPERATION = "finance.acr.business.opa-in-flight.v1"
EVALUATOR_ID = "finance-acr-evaluator-v1"
EVALUATOR_DIGEST = sha256(Path(__file__).read_bytes()).hexdigest()

_POLICY_ID = "demo-machine-v1"
_DIVISION = "DEMO"
_CURRENCY = "USD"
_UNIT = "each"
_MAX_AGE = 1800
_DELTA_SCALE = 2
_APPROVAL_LEVEL = "DEMO-ZCAF-1"
_ROUTE_ROLE = "Demo COE approver"
_RETURN_ROLE = "Demo sales admin"
_PRICE_RULE = "demo-price-reference-v1"
_OPA_RULE = "demo-opa-hold-v1"
_CHANGE_KINDS = ("machine_price", "simple_add")
_OPA_STATUSES = ("none", "in_flight")
_OPA_HELD_KIND = "machine_price"
_MAX_DOCUMENTS = 4
_MAX_CHANGES = 8
_EXAMPLE_SOURCE_TIME = "2026-11-16T12:00:00Z"

_ACR_ID = re.compile(r"ACR-[0-9]{1,24}")
_AGREEMENT_ID = re.compile(r"AGR-[0-9]{1,24}")
_SOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_UTC_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)"
)
_DOCUMENT_TEXT = re.compile(r"[!-~]+(?:\n[!-~]+)*\n?")

POLICY_DISCLAIMER = "Fictional demonstration configuration. Finance policy approval is pending."


def demo_policy() -> dict[str, Any]:
    """Expose the demonstration policy as a fresh JSON document."""
    return {
        "id": _POLICY_ID,
        "synthetic": True,
        "disclaimer": POLICY_DISCLAIMER,
        "division": _DIVISION,
        "currency": _CURRENCY,
        "unit": _UNIT,
        "freshness_max_age_seconds": _MAX_AGE,
        "delta_scale": _DELTA_SCALE,
        "rounding": ROUND_HALF_EVEN,
        "approval_level": _APPROVAL_LEVEL,
        "route_role": _ROUTE_ROLE,
        "return_role": _RETURN_ROLE,
        "price_rule_id": _PRICE_RULE,
        "reference_comparison": "requested_gte_pc1_and_preferred",
        "opa_rule_id": _OPA_RULE,
        "opa_held_kind": _OPA_HELD_KIND,
        "change_kinds": list(_CHANGE_KINDS),
        "opa_statuses": list(_OPA_STATUSES),
        "owner_decisions": ["C03", "C04", "C05", "C06", "C08", "C10", "C11", "C12"],
    }


POLICY = demo_policy()
POLICY_DIGEST = digest(POLICY)

ErrorCode = Literal[
    "invalid_dossier",
    "invalid_source_time",
    "incomplete_source",
    "stale_source",
    "future_source",
    "missing_facts",
    "conflicting_source",
    "unsupported_document",
    "unsupported_policy",
    "unsupported_change",
    "unsupported_unit",
    "unsupported_currency",
    "unsupported_opa",
    "unsupported_amount",
]


class FinanceDomainError(ValueError):
    """A refusal with a bounded public code and no raw source data."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code)


class _Document(TypedDict):
    id: str
    text: str


class _Change(TypedDict):
    id: str
    kind: str
    current: str | None
    requested: str | None
    pc1: str | None
    preferred: str | None
    currency: str
    unit: str
    document_id: str


class _Dossier(TypedDict):
    acr_id: str
    revision: int
    agreement_id: str
    division: str
    source_as_of: str
    effective_on: str
    opa_status: str
    policy_id: str
    documents: list[_Document]
    changes: list[_Change]
    coverage_complete: bool


class _Citation(TypedDict):
    document_id: str
    document_digest: str
    line: int


def _amount(name: str, *, nullable: bool = False) -> FieldSpec:
    return FieldSpec(name=name, format="decimal", nullable=nullable)


def _objects(name: str, properties: list[FieldSpec], limit: int) -> FieldSpec:
    return FieldSpec(
        name=name,
        type="array",
        items=ValueSchema(type="object", properties=properties),
        max_items=limit,
    )


def _strings(name: str, limit: int) -> FieldSpec:
    return FieldSpec(name=name, type="array", items=ValueSchema(type="string"), max_items=limit)


def dossier_fields() -> list[FieldSpec]:
    """Return the closed schema of the explicitly submitted source snapshot."""
    return [
        FieldSpec(name="acr_id"),
        FieldSpec(name="revision", type="integer"),
        FieldSpec(name="agreement_id"),
        FieldSpec(name="division"),
        FieldSpec(name="source_as_of"),
        FieldSpec(name="effective_on", format="date"),
        FieldSpec(name="opa_status"),
        FieldSpec(name="policy_id"),
        _objects("documents", [FieldSpec(name="id"), FieldSpec(name="text")], _MAX_DOCUMENTS),
        _objects(
            "changes",
            [
                FieldSpec(name="id"),
                FieldSpec(name="kind"),
                *[
                    _amount(name, nullable=True)
                    for name in ("current", "requested", "pc1", "preferred")
                ],
                FieldSpec(name="currency"),
                FieldSpec(name="unit"),
                FieldSpec(name="document_id"),
            ],
            _MAX_CHANGES,
        ),
        FieldSpec(name="coverage_complete", type="boolean"),
    ]


def _dossier_field() -> FieldSpec:
    return FieldSpec(name="dossier", type="object", properties=dossier_fields())


def input_fields() -> list[FieldSpec]:
    """The generated workflow input binds an immutable snapshot to its generation."""
    return [FieldSpec(name="generation", type="integer"), _dossier_field()]


def result_fields() -> list[FieldSpec]:
    """Return the exact fields used for both independent review and publication."""
    return [
        FieldSpec(name="acr_id"),
        FieldSpec(name="revision", type="integer"),
        FieldSpec(name="agreement_id"),
        FieldSpec(name="policy_id", enum=[_POLICY_ID]),
        FieldSpec(name="policy_digest"),
        FieldSpec(name="recommendation", enum=["continue", "return"]),
        _objects(
            "findings",
            [
                FieldSpec(name="id"),
                FieldSpec(name="kind", enum=list(_CHANGE_KINDS)),
                FieldSpec(name="outcome", enum=["passes", "below_reference", "opa_in_flight"]),
                FieldSpec(name="rule_id", enum=[_PRICE_RULE, _OPA_RULE]),
                FieldSpec(
                    name="citation",
                    type="object",
                    properties=[
                        FieldSpec(name="document_id"),
                        FieldSpec(name="document_digest"),
                        FieldSpec(name="line", type="integer"),
                    ],
                ),
                FieldSpec(
                    name="comparison",
                    type="object",
                    nullable=True,
                    properties=[
                        *[_amount(name) for name in ("current", "requested", "pc1", "preferred")],
                        FieldSpec(name="currency", enum=[_CURRENCY]),
                        FieldSpec(name="unit", enum=[_UNIT]),
                        _amount("delta"),
                        FieldSpec(name="meets_pc1", type="boolean"),
                        FieldSpec(name="meets_preferred", type="boolean"),
                    ],
                ),
            ],
            _MAX_CHANGES,
        ),
        FieldSpec(
            name="route",
            type="object",
            properties=[
                FieldSpec(name="action", enum=["route", "return"]),
                FieldSpec(name="change_type", enum=[*_CHANGE_KINDS, "mixed"]),
                FieldSpec(name="approval_level", nullable=True, enum=[_APPROVAL_LEVEL]),
                FieldSpec(name="recipient_role", enum=[_ROUTE_ROLE, _RETURN_ROLE]),
                _strings("corrections", _MAX_CHANGES),
            ],
        ),
        FieldSpec(name="note"),
        FieldSpec(name="source_as_of"),
        FieldSpec(name="synthetic", type="boolean", enum=[True]),
        FieldSpec(
            name="context",
            type="object",
            properties=[
                FieldSpec(name="division", enum=[_DIVISION]),
                FieldSpec(name="effective_on", format="date"),
                FieldSpec(name="opa_status", enum=list(_OPA_STATUSES)),
            ],
        ),
    ]


def _dossier_payload(value: dict[str, Any]) -> _Dossier:
    try:
        check_payload(dossier_fields(), value)
    except ValueError:
        raise FinanceDomainError("invalid_dossier") from None
    return cast(_Dossier, value)


def _source_time(value: str) -> datetime:
    if type(value) is not str or not _UTC_TIME.fullmatch(value):
        raise FinanceDomainError("invalid_source_time")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise FinanceDomainError("invalid_source_time") from None


def validate_freshness(dossier: dict[str, Any], now_iso: str) -> None:
    """Validate the source watermark against the injected trusted UTC clock."""
    snapshot = _dossier_payload(dossier)
    if not snapshot["coverage_complete"]:
        raise FinanceDomainError("incomplete_source")
    age = _source_time(now_iso) - _source_time(snapshot["source_as_of"])
    if age < timedelta(0):
        raise FinanceDomainError("future_source")
    if age > timedelta(seconds=_MAX_AGE):
        raise FinanceDomainError("stale_source")


def _assessment_dossier(value: dict[str, Any]) -> _Dossier:
    dossier = _dossier_payload(value)
    if not dossier["coverage_complete"]:
        raise FinanceDomainError("incomplete_source")
    if not all(
        [dossier["acr_id"], dossier["agreement_id"], dossier["documents"], dossier["changes"]]
    ):
        raise FinanceDomainError("missing_facts")
    if (
        dossier["revision"] < 1
        or not _ACR_ID.fullmatch(dossier["acr_id"])
        or not _AGREEMENT_ID.fullmatch(dossier["agreement_id"])
    ):
        raise FinanceDomainError("invalid_dossier")
    _source_time(dossier["source_as_of"])
    if dossier["policy_id"] != _POLICY_ID or dossier["division"] != _DIVISION:
        raise FinanceDomainError("unsupported_policy")
    if dossier["opa_status"] not in _OPA_STATUSES:
        raise FinanceDomainError("unsupported_opa")
    return dossier


def _document_header(dossier: _Dossier) -> str:
    return "|".join(
        (
            "ACR",
            dossier["acr_id"],
            str(dossier["revision"]),
            dossier["agreement_id"],
            dossier["division"],
            dossier["source_as_of"],
            dossier["effective_on"],
            dossier["opa_status"],
        )
    )


def _change_tokens(change: _Change) -> tuple[str, ...]:
    return (
        "CHANGE",
        change["id"],
        change["kind"],
        change["current"] if change["current"] is not None else "MISSING",
        change["requested"] if change["requested"] is not None else "MISSING",
        change["pc1"] if change["pc1"] is not None else "MISSING",
        change["preferred"] if change["preferred"] is not None else "MISSING",
        change["currency"],
        change["unit"],
    )


def _document_citations(dossier: _Dossier) -> dict[str, _Citation]:
    changes = {line["id"]: line for line in dossier["changes"]}
    documents = {doc["id"]: doc["text"] for doc in dossier["documents"]}
    if len(changes) != len(dossier["changes"]) or len(documents) != len(dossier["documents"]):
        raise FinanceDomainError("conflicting_source")
    if not all(map(_SOURCE_ID.fullmatch, [*changes, *documents])):
        raise FinanceDomainError("invalid_dossier")
    if any(change["document_id"] not in documents for change in changes.values()):
        raise FinanceDomainError("missing_facts")

    citations: dict[str, _Citation] = {}
    for doc_id, document in documents.items():
        lines = document.removesuffix("\n").split("\n")
        if not _DOCUMENT_TEXT.fullmatch(document) or not 2 <= len(lines) <= _MAX_CHANGES + 1:
            raise FinanceDomainError("unsupported_document")
        header = lines[0].split("|")
        if len(header) != 8 or header[0] != "ACR":
            raise FinanceDomainError("unsupported_document")
        if lines[0] != _document_header(dossier):
            raise FinanceDomainError("conflicting_source")

        document_digest = sha256(document.encode("utf-8")).hexdigest()
        for line_number, line in enumerate(lines[1:], start=2):
            tokens = tuple(line.split("|"))
            if len(tokens) != 9 or tokens[0] != "CHANGE":
                raise FinanceDomainError("unsupported_document")
            line_id = tokens[1]
            change = changes.get(line_id)
            if (
                change is None
                or change["document_id"] != doc_id
                or line_id in citations
                or tokens != _change_tokens(change)
            ):
                raise FinanceDomainError("conflicting_source")
            citations[line_id] = {
                "document_id": doc_id,
                "document_digest": document_digest,
                "line": line_number,
            }
    if changes.keys() != citations.keys():
        raise FinanceDomainError("missing_facts")
    return citations


def _opa_holds(change: _Change, status: str) -> bool:
    return status == "in_flight" and change["kind"] == _OPA_HELD_KIND


def check_in_flight_opa(value: dict[str, Any]) -> dict[str, Any]:
    """Validate cited OPA facts and record the affected change IDs on the in-flight path."""
    dossier = _assessment_dossier(value)
    if dossier["opa_status"] != "in_flight":
        raise FinanceDomainError("unsupported_opa")
    _document_citations(dossier)
    return {
        "opa_status": "in_flight",
        "held_change_ids": [
            line["id"] for line in dossier["changes"] if _opa_holds(line, dossier["opa_status"])
        ],
    }


def _assess_line(
    change: _Change,
    citation: _Citation,
    opa_status: str,
) -> tuple[dict[str, Any], str | None]:
    if change["kind"] not in _CHANGE_KINDS:
        raise FinanceDomainError("unsupported_change")
    if not change["currency"] or not change["unit"]:
        raise FinanceDomainError("missing_facts")
    if change["currency"] != _CURRENCY:
        raise FinanceDomainError("unsupported_currency")
    if change["unit"] != _UNIT:
        raise FinanceDomainError("unsupported_unit")
    current, requested, pc1, preferred = (
        change["current"],
        change["requested"],
        change["pc1"],
        change["preferred"],
    )
    if current is None or requested is None or pc1 is None or preferred is None:
        raise FinanceDomainError("missing_facts")

    line_id = change["id"]
    finding = {"id": line_id, "kind": change["kind"], "citation": citation}
    if _opa_holds(change, opa_status):
        return (
            {**finding, "outcome": "opa_in_flight", "rule_id": _OPA_RULE, "comparison": None},
            f"For {line_id}, resolve the in-flight demo OPA and submit a fresh source snapshot.",
        )

    requested_value = Decimal(requested)
    meets_pc1 = requested_value >= Decimal(pc1)
    meets_preferred = requested_value >= Decimal(preferred)
    with localcontext(Context(prec=28, rounding=ROUND_HALF_EVEN)):
        delta = (requested_value - Decimal(current)).quantize(Decimal(f"1e-{_DELTA_SCALE}"))
    delta_text = format(delta.copy_abs() if delta.is_zero() else delta, "f")
    try:
        check_value(_amount("delta"), delta_text)
    except ValueError:
        raise FinanceDomainError("unsupported_amount") from None
    passes = meets_pc1 and meets_preferred
    return (
        {
            **finding,
            "outcome": "passes" if passes else "below_reference",
            "rule_id": _PRICE_RULE,
            "comparison": {
                "current": current,
                "requested": requested,
                "pc1": pc1,
                "preferred": preferred,
                "currency": change["currency"],
                "unit": change["unit"],
                "delta": delta_text,
                "meets_pc1": meets_pc1,
                "meets_preferred": meets_preferred,
            },
        },
        None
        if passes
        else f"For {line_id}, set the requested value to at least both demo references.",
    )


def evaluate(dossier: dict[str, Any]) -> dict[str, Any]:
    """Reconcile one snapshot and propose a versioned fictional route or return."""
    snapshot = _assessment_dossier(dossier)
    citations = _document_citations(snapshot)
    findings: list[dict[str, Any]] = []
    corrections = []
    for line in snapshot["changes"]:
        finding, correction = _assess_line(line, citations[line["id"]], snapshot["opa_status"])
        findings.append(finding)
        if correction is not None:
            corrections.append(correction)
    kinds = {line["kind"] for line in snapshot["changes"]}
    change_type = next(iter(kinds)) if len(kinds) == 1 else "mixed"
    count = len(findings)
    lines = f"{count} assessed change {'line' if count == 1 else 'lines'}"
    summary = (
        f"Request corrections for {len(corrections)} of {lines}."
        if corrections
        else f"Route the assessment with {lines} to {_APPROVAL_LEVEL}."
    )
    return {
        "acr_id": snapshot["acr_id"],
        "revision": snapshot["revision"],
        "agreement_id": snapshot["agreement_id"],
        "policy_id": _POLICY_ID,
        "policy_digest": POLICY_DIGEST,
        "recommendation": "return" if corrections else "continue",
        "findings": findings,
        "route": {
            "action": "return" if corrections else "route",
            "change_type": change_type,
            "approval_level": None if corrections else _APPROVAL_LEVEL,
            "recipient_role": _RETURN_ROLE if corrections else _ROUTE_ROLE,
            "corrections": corrections,
        },
        "note": f"Fictional ACR {snapshot['acr_id']} revision {snapshot['revision']}. {summary}",
        "source_as_of": snapshot["source_as_of"],
        "synthetic": True,
        "context": {
            "division": snapshot["division"],
            "effective_on": snapshot["effective_on"],
            "opa_status": snapshot["opa_status"],
        },
    }


def example_dossier(now_iso: str | None = None) -> dict[str, Any]:
    """Construct the demo input with a fixed timestamp or one from the caller's clock."""
    source_as_of = _EXAMPLE_SOURCE_TIME if now_iso is None else now_iso
    effective_on = _source_time(source_as_of).date().isoformat()
    dossier: _Dossier = {
        "acr_id": "ACR-5101",
        "revision": 1,
        "agreement_id": "AGR-8101",
        "division": _DIVISION,
        "source_as_of": source_as_of,
        "effective_on": effective_on,
        "opa_status": "none",
        "policy_id": _POLICY_ID,
        "documents": [],
        "changes": [
            {
                "id": "LINE-1",
                "kind": "machine_price",
                "current": "100.00",
                "requested": "120.00",
                "pc1": "110.00",
                "preferred": "115.00",
                "currency": _CURRENCY,
                "unit": _UNIT,
                "document_id": "DOC-1",
            }
        ],
        "coverage_complete": True,
    }
    dossier["documents"] = [
        {
            "id": "DOC-1",
            "text": "\n".join(
                (_document_header(dossier), "|".join(_change_tokens(dossier["changes"][0])))
            ),
        }
    ]
    return dict(dossier)


def _in_flight_example() -> dict[str, Any]:
    dossier = example_dossier()
    dossier["opa_status"] = "in_flight"
    dossier["documents"][0]["text"] = dossier["documents"][0]["text"].replace(
        "|none\n", "|in_flight\n"
    )
    return dossier


def business_operations() -> list[Operation]:
    """Return the canonical catalog entries for the two installed business operations."""
    no_opa = example_dossier()
    in_flight = _in_flight_example()
    return [
        Operation(
            schema_version=2,
            id=OPA_OPERATION,
            label="Check in-flight OPA",
            description="Verify the cited demo OPA snapshot and identify affected machine-price changes.",
            connection="synthetic-fixture",
            inputs=[_dossier_field()],
            outputs=[
                FieldSpec(name="opa_status", enum=["in_flight"]),
                _strings("held_change_ids", _MAX_CHANGES),
            ],
            example_input={"dossier": in_flight},
            fixture_response=check_in_flight_opa(in_flight),
        ),
        Operation(
            schema_version=2,
            id=ASSESS_OPERATION,
            label="Evaluate cited changes",
            description="Apply the pinned fictional OPA and price rules to every cited change line.",
            connection="synthetic-fixture",
            inputs=[_dossier_field()],
            outputs=result_fields(),
            example_input={"dossier": no_opa},
            fixture_response=evaluate(no_opa),
        ),
    ]


def business_workflow() -> Workflow:
    """Build the graph with a native OPA branch and a single exact-packet review."""
    proposal = {f.name: Binding(source="assess", field=f.name) for f in result_fields()}
    return Workflow(
        schema_version=3,
        id=WORKFLOW_ID,
        name="ACR Business Assessment",
        description=(
            "Review a fictional price or simple-add proposal using cited source facts, "
            "a demo OPA branch and independent approval for a local handoff."
        ),
        inputs=input_fields(),
        example_input={"generation": 1, "dossier": example_dossier()},
        nodes=[
            Node(
                id="opa",
                kind="condition",
                label="Is an OPA in flight?",
                bindings={"value": Binding(source="input", field="dossier", path=["opa_status"])},
                equals="in_flight",
                position=Position(x=60, y=250),
            ),
            Node(
                id="opa-in-flight",
                kind="operation",
                label="Check in-flight OPA",
                operation=OPA_OPERATION,
                bindings={"dossier": Binding(source="input", field="dossier")},
                position=Position(x=350, y=60),
            ),
            Node(
                id="assess",
                kind="operation",
                label="Evaluate cited changes",
                operation=ASSESS_OPERATION,
                bindings={"dossier": Binding(source="input", field="dossier")},
                position=Position(x=640, y=250),
            ),
            Node(
                id="review",
                kind="review",
                label="Review the exact proposal",
                bindings=proposal,
                review=ReviewPolicy(expires_after_seconds=3600, evidence_max_age_seconds=_MAX_AGE),
                position=Position(x=930, y=250),
            ),
            Node(
                id="publish",
                kind="publish",
                label="Publish the approved proposal",
                bindings=proposal,
                position=Position(x=1220, y=250),
            ),
        ],
        edges=[
            Edge(source="opa", port="yes", target="opa-in-flight"),
            Edge(source="opa", port="no", target="assess"),
            Edge(source="opa-in-flight", target="assess"),
            Edge(source="assess", target="review"),
            Edge(source="review", port="approved", target="publish"),
        ],
    )


def workflow_execution_digest(spec: Workflow) -> str:
    """Pin graph execution semantics while allowing names, labels and positions to change."""
    return digest(
        spec.model_dump(
            mode="json",
            exclude={
                "name": True,
                "description": True,
                "nodes": {"__all__": {"label", "position"}},
            },
        )
    )


def operation_digests() -> dict[str, str]:
    """Return the pins for the exact canonical operation documents."""
    return {op.id: digest(op) for op in business_operations()}
