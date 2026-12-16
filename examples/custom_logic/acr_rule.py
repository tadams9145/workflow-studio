"""Logic proposal for one fictional demo-machine-v1 machine price line."""

from typing import Any

RULE_ID = "demo-machine-price-line-v1"
POLICY_ID = "demo-machine-v1"
AMOUNTS = ("current", "requested", "pc1", "preferred")
LINE_FIELDS = ("kind", "currency", "unit", *AMOUNTS)
SCOPE = {"kind": "machine_price", "currency": "USD", "unit": "each"}


def line_inputs(dossier: dict[str, Any], line: dict[str, Any]) -> dict[str, Any]:
    """Project facts from a caller-validated dossier within the example scope."""
    if dossier.get("division") != "DEMO" or dossier.get("policy_id") != POLICY_ID:
        raise ValueError("Unsupported demo policy or division.")
    changes = dossier.get("changes")
    if type(changes) is not list or len(changes) != 1 or changes[0] != line:
        raise ValueError("The demo rule requires exactly the cited dossier line.")
    if line.get("kind") != SCOPE["kind"]:
        raise ValueError("The demo rule requires a machine_price line.")
    values = {name: line[name] for name in LINE_FIELDS if name in line}
    if "opa_status" in dossier:
        values["opa_status"] = dossier["opa_status"]
    return values


def _ref(clause_id: str, name: str) -> dict[str, Any]:
    return {"id": clause_id, "op": "ref", "name": name}


def _literal(clause_id: str, kind: str, value: str | None) -> dict[str, Any]:
    return {"id": clause_id, "op": "literal", "type": kind, "value": value}


def _op(clause_id: str, operation: str, *args: dict[str, Any], **attrs: Any) -> dict[str, Any]:
    return {"id": clause_id, "op": operation, "args": list(args), **attrs}


def _gte(clause_id: str, reference: str) -> dict[str, Any]:
    return _op(
        clause_id,
        "ge",
        _ref(f"{clause_id}.requested", "requested"),
        _ref(f"{clause_id}.reference", reference),
    )


def _case(
    case_id: str,
    *,
    status: str,
    amounts: tuple[str, str, str, str],
    outcome: str,
    delta: str | None,
    meets_pc1: bool | None,
    meets_preferred: bool | None,
) -> dict[str, Any]:
    return {
        "id": case_id,
        "inputs": {"opa_status": status, **SCOPE, **dict(zip(AMOUNTS, amounts, strict=True))},
        "expect": {
            "kind": "output",
            "outputs": {
                "outcome": outcome,
                "delta": delta,
                "meets_pc1": meets_pc1,
                "meets_preferred": meets_preferred,
            },
        },
    }


def _cases() -> list[dict[str, Any]]:
    oracle = [
        _case(
            "above-both",
            status="none",
            amounts=("100.00", "120.00", "110.00", "115.00"),
            outcome="passes",
            delta="20.00",
            meets_pc1=True,
            meets_preferred=True,
        ),
        _case(
            "below-both",
            status="none",
            amounts=("100.00", "105.00", "110.00", "115.00"),
            outcome="below_reference",
            delta="5.00",
            meets_pc1=False,
            meets_preferred=False,
        ),
        _case(
            "only-pc1",
            status="none",
            amounts=("109.00", "110.00", "110.00", "115.00"),
            outcome="below_reference",
            delta="1.00",
            meets_pc1=True,
            meets_preferred=False,
        ),
        _case(
            "only-preferred",
            status="none",
            amounts=("116.00", "114.00", "115.00", "114.00"),
            outcome="below_reference",
            delta="-2.00",
            meets_pc1=False,
            meets_preferred=True,
        ),
        _case(
            "zero-is-present",
            status="none",
            amounts=("0.00", "0.00", "0.00", "0.00"),
            outcome="passes",
            delta="0.00",
            meets_pc1=True,
            meets_preferred=True,
        ),
        _case(
            "in-flight",
            status="in_flight",
            amounts=("100.00", "105.00", "110.00", "115.00"),
            outcome="opa_in_flight",
            delta=None,
            meets_pc1=None,
            meets_preferred=None,
        ),
    ]
    approved = oracle[0]["inputs"]
    return [
        *oracle,
        {
            "id": "current-missing",
            "inputs": {name: value for name, value in approved.items() if name != "current"},
            "expect": {"kind": "input_error", "code": "missing_required", "field": "current"},
        },
        {
            "id": "held-missing-price",
            "inputs": {**oracle[-1]["inputs"], "preferred": None},
            "expect": {"kind": "input_error", "code": "invalid_input", "field": "preferred"},
        },
    ]


def rule_definition() -> dict[str, Any]:
    """Return an editable example definition ready for normal Studio qualification."""
    return {
        "id": RULE_ID,
        "label": "Demo ACR machine price comparison",
        "description": "Fictional demo-machine-v1 comparison for one DEMO/USD/each machine price line.",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [
            {"name": "opa_status", "type": "string", "enum": ["none", "in_flight"]},
            *[{"name": name, "type": "string", "enum": [value]} for name, value in SCOPE.items()],
            *[{"name": name, "type": "string", "format": "decimal"} for name in AMOUNTS],
        ],
        "output_fields": [
            {
                "name": "outcome",
                "type": "string",
                "enum": ["passes", "below_reference", "opa_in_flight"],
            },
            {"name": "delta", "type": "string", "format": "decimal", "nullable": True},
            {"name": "meets_pc1", "type": "boolean", "nullable": True},
            {"name": "meets_preferred", "type": "boolean", "nullable": True},
        ],
        "constraints": {},
        "derived": [],
        "table": {
            "rows": [
                {
                    "id": "in-flight-machine-price",
                    "when": _op(
                        "explicit-opa-hold",
                        "eq",
                        _ref("opa-status", "opa_status"),
                        _literal("in-flight-literal", "string", "in_flight"),
                    ),
                    "outputs": {
                        "outcome": _literal("held-outcome", "string", "opa_in_flight"),
                        "delta": _literal("held-delta", "null", None),
                        "meets_pc1": _literal("held-pc1", "null", None),
                        "meets_preferred": _literal("held-preferred", "null", None),
                    },
                }
            ],
            "otherwise": {
                "outcome": _op(
                    "price-outcome",
                    "if",
                    _op(
                        "meets-both",
                        "and",
                        _gte("outcome-pc1", "pc1"),
                        _gte("outcome-preferred", "preferred"),
                    ),
                    _literal("passes", "string", "passes"),
                    _literal("below-reference", "string", "below_reference"),
                ),
                "delta": _op(
                    "price-delta",
                    "round",
                    _op(
                        "exact-difference",
                        "sub",
                        _ref("delta-requested", "requested"),
                        _ref("delta-current", "current"),
                    ),
                    scale=2,
                    rounding="half_even",
                ),
                "meets_pc1": _gte("pc1-result", "pc1"),
                "meets_preferred": _gte("preferred-result", "preferred"),
            },
        },
        "outputs": {},
        "cases": _cases(),
    }
