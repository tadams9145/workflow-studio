"""A bounded, deterministic match. A finding recommends a route and never decides."""

from typing import Any

from workflow_studio_sdk.logic_contract import FrozenLogic, definition_digest

FINDINGS = (
    "exact_match",
    "within_tolerance",
    "price_variance",
    "excess_quantity",
    "missing_receipt",
)
ROUTES = ("standard_review", "return_to_preparer")
_FIELDS = (
    "invoice_units",
    "ordered_units",
    "received_units",
    "invoice_unit_cents",
    "po_unit_cents",
)


def matching_rule() -> FrozenLogic:
    count = 0

    def expr(op: str, **fields: Any) -> dict[str, Any]:
        nonlocal count
        count += 1
        return {"id": f"expr-{count}", "op": op, **fields}

    def ref(name: str) -> dict[str, Any]:
        return expr("ref", name=name)

    def number(value: int) -> dict[str, Any]:
        return expr("literal", type="integer", value=value)

    def op(name: str, *args: dict[str, Any]) -> dict[str, Any]:
        return expr(name, args=list(args))

    def text(value: str) -> dict[str, Any]:
        return expr("literal", type="string", value=value)

    def example(
        name: str,
        billed: int,
        ordered: int,
        received: int | None,
        price: int,
        finding: str,
        route: str,
    ) -> dict[str, Any]:
        return {
            "id": name,
            "inputs": dict(
                invoice_units=billed,
                ordered_units=ordered,
                received_units=received or 0,
                invoice_unit_cents=price,
                po_unit_cents=500,
                receipt_present=received is not None,
            ),
            "expect": {"kind": "output", "outputs": {"finding": finding, "route": route}},
        }

    definition = {
        "id": "compare-invoice-documents",
        "label": "Compare the three documents",
        "description": (
            "Recommend return for a missing receipt, units above the order or receipt, "
            "or a difference over five US cents per unit in either direction."
        ),
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [{"name": field, "type": "integer"} for field in _FIELDS]
        + [{"name": "receipt_present", "type": "boolean"}],
        "output_fields": [
            {"name": "finding", "type": "string", "enum": list(FINDINGS)},
            {"name": "route", "type": "string", "enum": list(ROUTES)},
        ],
        "constraints": {field: {"minimum": 0} for field in _FIELDS},
        "derived": [
            {
                "id": "delta",
                "name": "delta",
                "expr": op("sub", ref("invoice_unit_cents"), ref("po_unit_cents")),
            },
            {
                "id": "excess",
                "name": "excess",
                "expr": op(
                    "or",
                    op("gt", ref("invoice_units"), ref("ordered_units")),
                    op("gt", ref("invoice_units"), ref("received_units")),
                ),
            },
            {
                "id": "outside",
                "name": "outside",
                "expr": op(
                    "or", op("gt", ref("delta"), number(5)), op("lt", ref("delta"), number(-5))
                ),
            },
        ],
        # Mutually exclusive by construction. The first applicable finding wins.
        "table": None,
        "outputs": {
            "finding": op(
                "if",
                op("not", ref("receipt_present")),
                text("missing_receipt"),
                op(
                    "if",
                    ref("excess"),
                    text("excess_quantity"),
                    op(
                        "if",
                        ref("outside"),
                        text("price_variance"),
                        op(
                            "if",
                            op("eq", ref("delta"), number(0)),
                            text("exact_match"),
                            text("within_tolerance"),
                        ),
                    ),
                ),
            ),
            "route": op(
                "if",
                op("or", op("not", ref("receipt_present")), ref("excess"), ref("outside")),
                text("return_to_preparer"),
                text("standard_review"),
            ),
        },
        "cases": [
            example("exact", 3, 3, 3, 500, "exact_match", "standard_review"),
            example("upper", 3, 3, 3, 505, "within_tolerance", "standard_review"),
            example("lower", 3, 3, 3, 495, "within_tolerance", "standard_review"),
            example("above", 3, 3, 3, 506, "price_variance", "return_to_preparer"),
            example("below", 3, 3, 3, 494, "price_variance", "return_to_preparer"),
            example("over-order", 4, 3, 4, 500, "excess_quantity", "return_to_preparer"),
            example("over-receipt", 4, 4, 3, 500, "excess_quantity", "return_to_preparer"),
            example("missing", 3, 3, None, 509, "missing_receipt", "return_to_preparer"),
        ],
    }
    return FrozenLogic(
        id="compare-invoice-documents",
        version=1,
        digest=definition_digest(definition),
        definition=definition,
    )
