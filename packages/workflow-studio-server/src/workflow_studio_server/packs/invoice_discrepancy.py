"""Synthetic invoice discrepancy review using the standard graph, policy and case runner."""

from collections.abc import Mapping
from typing import Any, Literal

from workflow_studio_sdk.certified_types import CertifiedType, TypeRole
from workflow_studio_sdk.contracts import Binding, Edge, Node, Position, ReviewPolicy, Workflow
from workflow_studio_sdk.logic_contract import LogicPin

from ..invoice.fixtures import DEPARTMENTS, INVOICE, ORDER, RECEIPT
from ..invoice.rule import FINDINGS, ROUTES, matching_rule
from ..type_packs import Choice, ExampleCase, FormField, ObservedField, TypePack
from ..type_policy import FixtureRecord, PackPolicy, ScopeKind

TYPE_ID = "invoice-discrepancy"
LABEL = "Synthetic invoice discrepancy review"
DESCRIPTION = (
    "Compare a synthetic invoice with its purchase order and goods receipt. "
    "A difference up to five US cents per unit is within tolerance. "
    "A different person approves or returns the review. No payment or external update."
)
READS = (INVOICE, ORDER, RECEIPT)
RULE = matching_rule()
POLICY = PackPolicy(
    admission="generic",
    scope=ScopeKind("department", DEPARTMENTS),
    record=FixtureRecord(INVOICE.id, "invoice_id", unique=True),
)
OBSERVED = (
    ObservedField(
        name="finding",
        label="Document comparison",
        path=["finding"],
        choices=[Choice(value=v, label=v.replace("_", " ").capitalize()) for v in FINDINGS],
    ),
    ObservedField(
        name="route",
        label="Recommended route",
        path=["route"],
        choices=[Choice(value=v, label=v.replace("_", " ").capitalize()) for v in ROUTES],
    ),
)


def _workflow() -> Workflow:
    fields = {"invoice_id": Binding(source="input", field="invoice_id")}
    nodes: list[Node] = []
    for name, operation in zip(("invoice", "order", "receipt"), READS, strict=True):
        nodes.append(
            Node(
                id=name,
                kind="operation",
                label=operation.label,
                operation=operation.id,
                bindings={item.name: fields[item.name] for item in operation.inputs},
                position=Position(x=60 + 290 * len(nodes), y=150),
            )
        )
        for item in operation.outputs:
            fields[item.name] = Binding(source=name, field=item.name)
    nodes.append(
        Node(
            id="match",
            kind="logic",
            label=RULE.definition["label"],
            logic=LogicPin(id=RULE.id, version=RULE.version, digest=RULE.digest),
            bindings={field["name"]: fields[field["name"]] for field in RULE.definition["inputs"]},
            position=Position(x=930, y=150),
        )
    )
    fields.update({key: Binding(source="match", field=key) for key in ("finding", "route")})
    nodes.extend(
        [
            Node(
                id="review",
                kind="review",
                label="Review the synthetic invoice",
                review=ReviewPolicy(),
                bindings=fields,
                position=Position(x=1220, y=150),
            ),
            Node(
                id="save",
                kind="publish",
                label="Save the reviewed comparison",
                bindings=fields,
                position=Position(x=1510, y=150),
            ),
        ]
    )
    edges = [
        Edge(source=left.id, target=right.id)
        for left, right in zip(nodes[:-2], nodes[1:-1], strict=True)
    ]
    return Workflow(
        schema_version=4,
        id=TYPE_ID,
        name=LABEL,
        description=DESCRIPTION,
        inputs=INVOICE.inputs,
        example_input=INVOICE.example_input,
        nodes=nodes,
        edges=[*edges, Edge(source="review", target="save", port="approved")],
        logic_definitions={RULE.digest: RULE},
    )


def _roles(spec: Workflow) -> tuple[TypeRole, ...]:
    details = [
        (
            "Read the department, order ID, units and USD unit price.",
            "Connect the invoice to the order.",
        ),
        ("Look up the order cited by the invoice.", "Connect the order to the receipt check."),
        (
            "Read units received or confirm that the receipt is missing.",
            "Connect the receipt to the comparison.",
        ),
        (RULE.definition["description"], "Connect the comparison to a human review."),
        (
            "Check the evidence before approving or returning it.",
            "Connect approval to the saved result.",
        ),
        ("Keep only the reviewed fields in Studio. No payment is made.", "Save only on approval."),
    ]
    return tuple(
        TypeRole(
            role=node.id,
            node=node.id,
            label=node.label,
            detail=detail,
            kind=node.kind,
            operation=node.operation,
            logic_id=node.logic.id if node.logic else None,
            connect=connect,
            draft_use="replace verified document evidence",
        )
        for node, (detail, connect) in zip(spec.nodes, details, strict=True)
    )


_GRAPH = _workflow()
DESCRIPTOR = CertifiedType(
    id=TYPE_ID,
    version=1,
    label=LABEL,
    noun="invoice discrepancy review",
    description=DESCRIPTION,
    code_prefix="invoice",
    roles=_roles(_GRAPH),
    variants=(_GRAPH,),
    policy_digest=POLICY.fingerprint(READS, OBSERVED),
)


def _case(
    name: str, invoice: str, finding: str, action: Literal["approve", "reject"], route: str
) -> ExampleCase:
    return ExampleCase(
        name=name,
        form={"invoice_id": invoice},
        action=action,
        expected_outcome="approved" if action == "approve" else "returned",
        expected={"finding": finding, "route": route},
    )


def _build_input(form: Mapping[str, str], now: str) -> dict[str, Any]:
    return {"invoice_id": form["invoice_id"]}


PACK = TypePack(
    descriptor=DESCRIPTOR,
    policy=POLICY,
    operations=READS,
    rules=(RULE,),
    form=(
        FormField(name="invoice_id", label="Synthetic invoice ID", kind="text", default="INV-100"),
    ),
    build_input=_build_input,
    observed=OBSERVED,
    cases=(
        _case("exact", "INV-100", "exact_match", "approve", "standard_review"),
        _case("upper-limit", "INV-101", "within_tolerance", "approve", "standard_review"),
        _case("lower-limit", "INV-102", "within_tolerance", "approve", "standard_review"),
        _case("above-limit", "INV-103", "price_variance", "reject", "return_to_preparer"),
        _case("below-limit", "INV-104", "price_variance", "reject", "return_to_preparer"),
        _case("over-order", "INV-105", "excess_quantity", "reject", "return_to_preparer"),
        _case("over-receipt", "INV-106", "excess_quantity", "reject", "return_to_preparer"),
        _case("missing-receipt", "INV-107", "missing_receipt", "reject", "return_to_preparer"),
        _case("second-department", "INV-108", "exact_match", "approve", "standard_review"),
        _case("inside-limit", "INV-109", "within_tolerance", "approve", "standard_review"),
    ),
    access_notes=(
        "Synthetic records only. Enter an invoice ID in your granted department.",
        "A different reviewer in the same department can approve or return the comparison.",
        "Approval records evidence in Studio only. It never initiates payment.",
    ),
)
