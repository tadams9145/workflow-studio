"""A certified supplier intake with an independent review of synthetic registry evidence."""

import re
from collections.abc import Mapping
from typing import Any, Literal

from workflow_studio_sdk.certified_types import CertifiedType, TypeRole
from workflow_studio_sdk.contracts import (
    Binding,
    Edge,
    FieldSpec,
    FixtureCase,
    Node,
    Operation,
    Position,
    ReviewPolicy,
    Scalar,
    Workflow,
)
from workflow_studio_sdk.logic_contract import LogicPin

from ..supplier_onboarding_rule import REGIONS, RISK_TIERS, RULE_ID, routing_rule
from ..type_packs import Choice, ExampleCase, FormField, ObservedField, TypePack

DESCRIPTION = (
    "Check a fictional supplier's registry record and recommend a route. "
    "A person decides whether to approve or return the request."
)
_SAVE_LABEL = "Save the reviewed supplier"
_SUPPLIERS = {
    "SUP-DEMO-01": ("Demo Supplier One", "north", "standard", True),
    "SUP-DEMO-02": ("Demo Supplier Two", "north", "elevated", True),
    "SUP-DEMO-03": ("Demo Supplier Three", "south", "elevated", False),
    "SUP-DEMO-04": ("Demo Supplier Four", "south", "standard", True),
    "SUP-DEMO-05": ("Demo Supplier Five", "north", "standard", False),
}
_SUPPLIER_IDS: list[Scalar] = list(_SUPPLIERS)
_DEFAULT_SUPPLIER = next(iter(_SUPPLIERS))
_REGISTRY_CASES = [
    FixtureCase(
        inputs={"supplier_id": supplier},
        response={
            "supplier_name": name,
            "region": region,
            "risk_tier": risk,
            "documents_complete": complete,
        },
    )
    for supplier, (name, region, risk, complete) in _SUPPLIERS.items()
]
assert _REGISTRY_CASES[0].response is not None

REGISTRY = Operation(
    schema_version=2,
    id="supplier-onboarding.registry.v1",
    label="Read the supplier registry",
    description="Read a fictional supplier record with its region, risk and document status.",
    connection="synthetic-fixture",
    inputs=[FieldSpec(name="supplier_id", enum=_SUPPLIER_IDS)],
    outputs=[
        FieldSpec(name="supplier_name"),
        FieldSpec(name="region", enum=list(REGIONS)),
        FieldSpec(name="risk_tier", enum=list(RISK_TIERS)),
        FieldSpec(name="documents_complete", type="boolean"),
    ],
    example_input=_REGISTRY_CASES[0].inputs,
    fixture_response=_REGISTRY_CASES[0].response,
    fixture_cases=_REGISTRY_CASES,
)
DRAFT = Operation(
    id="model.supplier-onboarding-brief.v1",
    label="Draft a supplier brief",
    description="Return a fixed synthetic brief for the reviewer.",
    connection="scripted-model",
    inputs=[FieldSpec(name="supplier_name"), FieldSpec(name="route")],
    outputs=[FieldSpec(name="brief")],
    example_input={"supplier_name": "Demo Supplier One", "route": "standard_review"},
    fixture_response={
        "brief": "Synthetic draft. Check the supplier record and required documents."
    },
)
RULE = routing_rule()


def _build_input(form: Mapping[str, str], now: str) -> dict[str, Any]:
    spend = form["annual_spend"]
    if not re.fullmatch(r"[0-9]{1,9}", spend):
        raise ValueError("Enter up to nine digits for annual spend in whole US dollars.")
    return {"supplier_id": form["supplier_id"], "annual_spend": int(spend)}


def _workflow(*, include_draft: bool) -> Workflow:
    fields = {
        "supplier_id": Binding(source="input", field="supplier_id"),
        "annual_spend": Binding(source="input", field="annual_spend"),
        **{field.name: Binding(source="registry", field=field.name) for field in REGISTRY.outputs},
        "route": Binding(source="route", field="route"),
    }
    nodes = [
        Node(
            id="registry",
            kind="operation",
            label=REGISTRY.label,
            operation=REGISTRY.id,
            bindings={"supplier_id": fields["supplier_id"]},
            position=Position(x=60, y=150),
        ),
        Node(
            id="route",
            kind="logic",
            label="Choose a review route",
            logic=LogicPin(id=RULE.id, version=RULE.version, digest=RULE.digest),
            bindings={
                key: fields[key]
                for key in ("annual_spend", "risk_tier", "region", "documents_complete")
            },
            position=Position(x=350, y=150),
        ),
    ]
    if include_draft:
        nodes.append(
            Node(
                id="draft",
                kind="operation",
                label=DRAFT.label,
                operation=DRAFT.id,
                bindings={key: fields[key] for key in ("supplier_name", "route")},
                position=Position(x=640, y=150),
            )
        )
    review_x = 930 if include_draft else 640
    nodes.extend(
        [
            Node(
                id="review",
                kind="review",
                label="Review the supplier request",
                bindings=fields,
                review=ReviewPolicy(),
                position=Position(x=review_x, y=150),
            ),
            Node(
                id="save",
                kind="publish",
                label=_SAVE_LABEL,
                bindings=fields,
                position=Position(x=review_x + 290, y=150),
            ),
        ]
    )
    edges = [
        Edge(source=node.id, target=following.id)
        for node, following in zip(nodes[:-1], nodes[1:], strict=True)
    ]
    edges[-1] = Edge(source="review", target="save", port="approved")
    return Workflow(
        schema_version=4,
        id="supplier-onboarding",
        name="Supplier onboarding review",
        description=DESCRIPTION,
        inputs=[
            FieldSpec(name="supplier_id", enum=_SUPPLIER_IDS),
            FieldSpec(name="annual_spend", type="integer"),
        ],
        example_input={"supplier_id": _DEFAULT_SUPPLIER, "annual_spend": 1000},
        nodes=nodes,
        edges=edges,
        logic_definitions={RULE.digest: RULE},
    )


DESCRIPTOR = CertifiedType(
    id="supplier-onboarding",
    version=1,
    label="Supplier onboarding review",
    noun="supplier onboarding review",
    description=DESCRIPTION,
    code_prefix="supplier",
    roles=(
        TypeRole(
            role="registry",
            node="registry",
            label=REGISTRY.label,
            detail="Find the supplier's document status, region, and risk tier.",
            kind="operation",
            operation=REGISTRY.id,
            connect="Connect the registry to the review route rule.",
            draft_use="query the registry",
        ),
        TypeRole(
            role="route",
            node="route",
            label="Choose a review route",
            detail="Recommend standard review, enhanced review, or return for missing documents.",
            kind="logic",
            logic_id=RULE_ID,
            connect="Connect the rule to the optional brief or directly to the review.",
            draft_use="set the review route",
        ),
        TypeRole(
            role="draft",
            node="draft",
            label=DRAFT.label,
            detail="Give the reviewer an optional draft based on the supplier name and route.",
            kind="operation",
            operation=DRAFT.id,
            required=False,
            ai_draft=True,
            connect="Connect the rule to the draft and the draft to the review.",
            draft_use="feed another block",
        ),
        TypeRole(
            role="review",
            node="review",
            label="Review the supplier request",
            detail=(
                "The reviewer can choose a different outcome from the recommended route "
                "after checking the record."
            ),
            kind="review",
            connect="Connect approval to the saved result.",
            draft_use="be added to the fields under review",
        ),
        TypeRole(
            role="save",
            node="save",
            label=_SAVE_LABEL,
            detail="Save the reviewed request and registry fields if the reviewer approves.",
            kind="publish",
            connect="Connect this block only to the reviewer's approval.",
            draft_use="be saved in the result",
        ),
    ),
    variants=(_workflow(include_draft=True), _workflow(include_draft=False)),
)


def _case(
    name: str,
    supplier: str,
    spend: str,
    route: str,
    action: Literal["approve", "reject"] = "approve",
) -> ExampleCase:
    return ExampleCase(
        name=name,
        form={"supplier_id": supplier, "annual_spend": spend},
        action=action,
        expected_outcome="approved" if action == "approve" else "returned",
        expected={"route": route},
    )


PACK = TypePack(
    descriptor=DESCRIPTOR,
    operations=(REGISTRY, DRAFT),
    rules=(RULE,),
    cases=(
        _case("standard-below-threshold", "SUP-DEMO-01", "24999", "standard_review"),
        _case("enhanced-by-spend", "SUP-DEMO-01", "25000", "enhanced_review"),
        _case("enhanced-by-risk", "SUP-DEMO-02", "1000", "enhanced_review"),
        _case("enhanced-by-region", "SUP-DEMO-04", "1000", "enhanced_review"),
        _case(
            "return-missing-documents", "SUP-DEMO-03", "30000", "return_missing_documents", "reject"
        ),
        _case(
            "return-missing-documents-standard",
            "SUP-DEMO-05",
            "1000",
            "return_missing_documents",
            "reject",
        ),
    ),
    form=(
        FormField(
            name="supplier_id",
            label="Supplier record",
            kind="choice",
            default=_DEFAULT_SUPPLIER,
            choices=[
                Choice(value=supplier, label=record[0]) for supplier, record in _SUPPLIERS.items()
            ],
        ),
        FormField(
            name="annual_spend", label="Annual spend (whole USD)", kind="text", default="1000"
        ),
    ),
    observed=(
        ObservedField(
            name="route",
            label="Recommended route",
            path=["route"],
            choices=[
                Choice(value="standard_review", label="Standard review"),
                Choice(value="enhanced_review", label="Enhanced review"),
                Choice(value="return_missing_documents", label="Return for missing documents"),
            ],
        ),
    ),
    build_input=_build_input,
    access_notes=(
        "Requesters choose a fictional registry record. No supplier account is needed.",
        "The rule recommends a route. The reviewer can choose a different outcome.",
        "A reviewer needs review permission and must be someone other than the requester.",
    ),
)
