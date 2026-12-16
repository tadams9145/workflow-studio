"""Versioned routing policy for the synthetic supplier registry."""

from typing import Any

from workflow_studio_sdk.logic_contract import FrozenLogic, definition_digest

RULE_ID = "choose-supplier-route"
RISK_TIERS = ("standard", "elevated")
REGIONS = ("north", "south")
ROUTES = ("standard_review", "enhanced_review", "return_missing_documents")


def routing_rule() -> FrozenLogic:
    """Recommend a route from registry evidence and proposed annual spend."""
    expression_count = 0

    def expression(op: str, **fields: Any) -> dict[str, Any]:
        nonlocal expression_count
        expression_count += 1
        return {"id": f"expr-{expression_count}", "op": op, **fields}

    def ref(name: str) -> dict[str, Any]:
        return expression("ref", name=name)

    def literal(kind: str, value: str | int | bool) -> dict[str, Any]:
        return expression("literal", type=kind, value=value)

    def apply(op: str, *args: dict[str, Any]) -> dict[str, Any]:
        return expression(op, args=list(args))

    def outputs(route: str) -> dict[str, Any]:
        return {"route": literal("string", route)}

    def documents(complete: bool) -> dict[str, Any]:
        return apply("eq", ref("documents_complete"), literal("boolean", complete))

    def case(
        case_id: str, risk: str, region: str, spend: int, complete: bool, route: str
    ) -> dict[str, Any]:
        return {
            "id": case_id,
            "inputs": {
                "risk_tier": risk,
                "region": region,
                "annual_spend": spend,
                "documents_complete": complete,
            },
            "expect": {"kind": "output", "outputs": {"route": route}},
        }

    definition = {
        "id": RULE_ID,
        "label": "Choose a review route",
        "description": (
            "Recommend return for missing documents. With complete documents, recommend "
            "enhanced review for elevated risk, the south region, or annual spend of "
            "25,000 dollars or more. Otherwise recommend standard review."
        ),
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [
            {"name": "risk_tier", "type": "string", "enum": list(RISK_TIERS)},
            {"name": "region", "type": "string", "enum": list(REGIONS)},
            {"name": "annual_spend", "type": "integer"},
            {"name": "documents_complete", "type": "boolean"},
        ],
        "output_fields": [{"name": "route", "type": "string", "enum": list(ROUTES)}],
        "constraints": {"annual_spend": {"minimum": 0}},
        "derived": [],
        "table": {
            "rows": [
                {
                    "id": "missing-documents",
                    "when": documents(False),
                    "outputs": outputs("return_missing_documents"),
                },
                {
                    "id": "enhanced-review",
                    "when": apply(
                        "and",
                        documents(True),
                        apply(
                            "or",
                            apply("eq", ref("risk_tier"), literal("string", "elevated")),
                            apply("eq", ref("region"), literal("string", "south")),
                            apply("ge", ref("annual_spend"), literal("integer", 25000)),
                        ),
                    ),
                    "outputs": outputs("enhanced_review"),
                },
            ],
            "otherwise": outputs("standard_review"),
        },
        "outputs": {},
        "cases": [
            case("below-threshold", "standard", "north", 24999, True, "standard_review"),
            case("at-threshold", "standard", "north", 25000, True, "enhanced_review"),
            case("elevated-risk", "elevated", "north", 1000, True, "enhanced_review"),
            case("south-region", "standard", "south", 1000, True, "enhanced_review"),
            case(
                "missing-standard-risk",
                "standard",
                "north",
                1000,
                False,
                "return_missing_documents",
            ),
            case(
                "missing-takes-priority",
                "elevated",
                "south",
                30000,
                False,
                "return_missing_documents",
            ),
        ],
    }
    return FrozenLogic(
        id=RULE_ID, version=1, digest=definition_digest(definition), definition=definition
    )
