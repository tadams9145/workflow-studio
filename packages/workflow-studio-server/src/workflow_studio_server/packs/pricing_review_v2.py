"""Pricing change review, version 2, as an offered certified type (lane 9B; 06-SPECS section 8).

Same type ID as version 1, at version 2, reserving no workflow ID. A workflow of this type is
built in the typed builder, its cases run through the version 2 pipeline (lane 7J's installed
case runner), and it is activated by an independent release owner like any certified type.
Requests reach it only by source request ID through version 2's admission; the shared
submission entry refuses it.

The check block is the SDK's per-line guideline form: it pins an approved 9C guideline table
by ID, version and digest, takes no graph bindings and is never run by the generic runtime.
The extraction step returns AI-proposed values through the broker's configured model; the
type metadata has no kind for "AI-proposed values", so it is declared with a synthetic
connection and labelled for what it is. The summary is the type's one AI draft.
"""

import re
from collections.abc import Mapping
from typing import Any, Literal

from workflow_studio_sdk.capabilities import PRICING
from workflow_studio_sdk.certified_types import CertifiedType, TypeRole
from workflow_studio_sdk.contracts import (
    Binding,
    Edge,
    FieldSpec,
    GuidelineOperation,
    Node,
    Operation,
    Position,
    ReviewPolicy,
    Workflow,
)
from workflow_studio_sdk.logic_contract import FrozenLogic, LogicPin

from .. import guidelines
from ..contracts import Denied, digest
from ..pricing_v2 import case_runner, pack
from ..pricing_v2 import real as v2
from ..type_packs import Choice, ExampleCase, FormField, ObservedField, TypePack
from ..type_policy import PackPolicy, ScopeKind

DESCRIPTION = (
    "Review a synthetic source price request by its request ID. Rules from an approved "
    "guideline table recommend a route, and a person decides."
)
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
# The pack's example requests: synthetic source request IDs whose source answers are recorded
# with the type (``pricing_v2.case_examples``). The production server never generates them.
# They are the IDs of the evaluation corpus's cases named here, which a test outside the
# production image checks, so the pack's definition and its digest are what they were.
_EXAMPLES = {
    8: "SYN-ACR-2b72b98a9654df048283",  # eligible, standard review
    13: "SYN-ACR-ae3e49a9049c3d595c6f",  # below the minimum, senior review
    4: "SYN-ACR-2a883ed5ac2ce0a58927",  # an open change
    28: "SYN-ACR-dd397a1a6e2c69d50277",  # a document price differs
    25: "SYN-ACR-6cdac15e29ad935d48a7",  # a document is missing
    37: "SYN-ACR-650098a112f06797d0b7",  # outside the requester's division
}
_DEFAULT = _EXAMPLES[8]
_DEFAULT_AGREEMENT = "SYN-AGR-92cefecd0eeccf424512"
_DEFAULT_DIVISION = "SYN-MERCURY"
CHECK = GuidelineOperation(kind="per_line", trigger="check", context="pricing_line")


def _table() -> FrozenLogic:
    rows = guidelines.parse(v2.GUIDELINE_CSV)
    definition = guidelines._definition(
        pack.GUIDELINE_TABLE_ID,
        v2.GUIDELINE_LABEL,
        "Synthetic pricing guideline table",
        rows,
        v2._cases(rows),
    )
    return FrozenLogic(
        id=pack.GUIDELINE_TABLE_ID, version=1, digest=digest(definition), definition=definition
    )


TABLE = _table()

READ_REQUEST = Operation(
    schema_version=2,
    id="pricing-v2.read-request.v1",
    label="Read the request",
    description="Read the source request, its lines, attachments, raiser and agreement.",
    connection="synthetic-fixture",
    inputs=[FieldSpec(name="request_id")],
    outputs=[
        FieldSpec(name="agreement_id"),
        FieldSpec(name="division"),
        FieldSpec(name="resubmission", type="integer"),
    ],
    example_input={"request_id": _DEFAULT},
    fixture_response={
        "agreement_id": _DEFAULT_AGREEMENT,
        "division": _DEFAULT_DIVISION,
        "resubmission": 0,
    },
)
READ_CONTEXT = Operation(
    schema_version=2,
    id="pricing-v2.read-context.v1",
    label="Read the context",
    description="Read prices, machine rates, open changes and approval levels.",
    connection="synthetic-fixture",
    inputs=[FieldSpec(name="agreement_id")],
    outputs=[FieldSpec(name="open_changes", type="integer")],
    example_input={"agreement_id": _DEFAULT_AGREEMENT},
    fixture_response={"open_changes": 0},
)
EXTRACT = Operation(
    schema_version=2,
    id=pack.EXTRACT,
    label="Extract from documents (AI-proposed)",
    description=(
        "The broker reads the attachments and the configured model proposes each line's "
        "item, price and currency, with where it was found. Labelled AI-proposed."
    ),
    connection="synthetic-fixture",
    inputs=[FieldSpec(name="request_id")],
    outputs=[FieldSpec(name="proposals", type="integer")],
    example_input={"request_id": _DEFAULT},
    fixture_response={"proposals": 0},
)
SUMMARY = Operation(
    id=pack.SUMMARY,
    label="Summarise the findings",
    description="Draft one sentence for each finding. Labelled an AI draft.",
    connection="scripted-model",
    inputs=[FieldSpec(name="route")],
    outputs=[FieldSpec(name="summary")],
    example_input={"route": "standard-review"},
    fixture_response={"summary": "Synthetic draft. No check raised a finding."},
)


def _workflow(*, extract: bool, summarise: bool) -> Workflow:
    request = {"request_id": Binding(source="input", field="request_id")}
    reviewed = {
        **request,
        "agreement_id": Binding(source="read-request", field="agreement_id"),
        "division": Binding(source="read-request", field="division"),
        "open_changes": Binding(source="read-context", field="open_changes"),
        "route": Binding(source="check", field="route"),
        "outcome": Binding(source="check", field="outcome"),
        "approval_level": Binding(source="check", field="approval_level"),
    }
    nodes = [
        Node(
            id="read-request",
            kind="operation",
            label=READ_REQUEST.label,
            operation=READ_REQUEST.id,
            bindings=request,
            position=Position(x=60, y=150),
        ),
        Node(
            id="read-context",
            kind="operation",
            label=READ_CONTEXT.label,
            operation=READ_CONTEXT.id,
            bindings={"agreement_id": Binding(source="read-request", field="agreement_id")},
            position=Position(x=330, y=150),
        ),
    ]
    if extract:
        nodes.append(
            Node(
                id="extract",
                kind="operation",
                label=EXTRACT.label,
                operation=EXTRACT.id,
                bindings=request,
                position=Position(x=600, y=150),
            )
        )
    x = 870 if extract else 600
    nodes.append(
        Node(
            id="check",
            kind="logic",
            label="Check against the guideline",
            logic=LogicPin(id=TABLE.id, version=TABLE.version, digest=TABLE.digest),
            guideline_operation=CHECK,
            position=Position(x=x, y=150),
        )
    )
    if summarise:
        x += 270
        nodes.append(
            Node(
                id="summarise",
                kind="operation",
                label=SUMMARY.label,
                operation=SUMMARY.id,
                bindings={"route": Binding(source="check", field="route")},
                position=Position(x=x, y=150),
            )
        )
    nodes.extend(
        [
            Node(
                id="review",
                kind="review",
                label="Review the pricing request",
                bindings=reviewed,
                review=ReviewPolicy(),
                position=Position(x=x + 270, y=150),
            ),
            Node(
                id="save",
                kind="publish",
                label="Save the reviewed request",
                bindings=reviewed,
                position=Position(x=x + 540, y=150),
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
        id="pricing-review-v2",
        name="Pricing change review (version 2)",
        description=DESCRIPTION,
        inputs=[FieldSpec(name="request_id")],
        example_input={"request_id": _DEFAULT},
        nodes=nodes,
        edges=edges,
        logic_definitions={TABLE.digest: TABLE},
    )


def _role(role: str, label: str, detail: str, kind: Any, **extra: Any) -> TypeRole:
    return TypeRole(
        role=role,
        node=role,
        label=label,
        detail=detail,
        kind=kind,
        connect=extra.pop("connect", "Connect this block to the next step."),
        draft_use=extra.pop("draft_use", "feed another block"),
        **extra,
    )


DESCRIPTOR = CertifiedType(
    id=pack.TYPE_ID,
    version=pack.VERSION,
    label="Pricing change review (version 2)",
    noun="pricing review",
    description=DESCRIPTION,
    workflow_id=None,
    code_prefix="pricing_v2",
    capabilities=PRICING,
    roles=(
        _role(
            "read-request",
            READ_REQUEST.label,
            "Read the source request, its raiser and its agreement.",
            "operation",
            operation=READ_REQUEST.id,
        ),
        _role(
            "read-context",
            READ_CONTEXT.label,
            "Read prices, machine rates, open changes and approval levels.",
            "operation",
            operation=READ_CONTEXT.id,
        ),
        _role(
            "extract",
            EXTRACT.label,
            "Optional. Propose each line's price from the documents, labelled AI-proposed.",
            "operation",
            operation=EXTRACT.id,
            required=False,
        ),
        _role(
            "check",
            "Check against the guideline",
            "Check each line against an approved guideline table and recommend a route.",
            "logic",
            logic_id=pack.GUIDELINE_TABLE_ID,
            guideline_operation=CHECK,
        ),
        _role(
            "summarise",
            SUMMARY.label,
            "Optional. Draft a summary of the findings for the reviewer only.",
            "operation",
            operation=SUMMARY.id,
            required=False,
            ai_draft=True,
            connect="Connect the check to the summary and the summary to the review.",
        ),
        _role(
            "review",
            "Review the pricing request",
            "A reviewer who neither sent nor raised the request approves or returns it.",
            "review",
            connect="Connect approval to the saved result.",
            draft_use="be added to the fields under review",
        ),
        _role(
            "save",
            "Save the reviewed request",
            "Save the request ID, route, approval level and findings if approved.",
            "publish",
            connect="Connect this block only to the reviewer's approval.",
            draft_use="be saved in the result",
        ),
    ),
    variants=(
        _workflow(extract=True, summarise=True),
        _workflow(extract=True, summarise=False),
        _workflow(extract=False, summarise=True),
        _workflow(extract=False, summarise=False),
    ),
)


def _build_input(form: Mapping[str, str], now: str) -> dict[str, Any]:
    request_id = form["request_id"].strip()
    if not _ID.fullmatch(request_id):
        raise ValueError("Enter a source request ID of letters, digits and . _ : -")
    return {"request_id": request_id}


def _admission_only(service: Any, team: str, actor: str, inputs: dict[str, Any]) -> None:
    raise Denied(
        "pricing_v2_admission_only",
        "Send a version 2 pricing review request by its source request ID.",
        409,
    )


def _case(
    name: str,
    ordinal: int,
    route: str,
    outcome: str,
    action: Literal["approve", "reject"],
) -> ExampleCase:
    return ExampleCase(
        name=name,
        form={"request_id": _EXAMPLES[ordinal]},
        action=action,
        expected_outcome="approved" if action == "approve" else "returned",
        expected={"route": route, "outcome": outcome},
    )


_ROUTES = [
    Choice(value="standard-review", label="Standard review"),
    Choice(value="senior-review", label="Senior review"),
    Choice(value="return-to-preparer", label="Return to the preparer"),
]
_OUTCOMES = [
    Choice(value=value, label=value.replace("_", " ").capitalize())
    for value in ("eligible", "additional_review", "open_change", "insufficient", "outside_scope")
]

PACK = TypePack(
    policy=PackPolicy("source", ScopeKind("division", pack.DIVISIONS)),
    descriptor=DESCRIPTOR,
    operations=(READ_REQUEST, READ_CONTEXT, EXTRACT, SUMMARY),
    rules=(TABLE,),
    cases=(
        _case("eligible-standard", 8, "standard-review", "eligible", "approve"),
        _case("below-minimum-senior", 13, "senior-review", "additional_review", "approve"),
        _case("open-change-returned", 4, "return-to-preparer", "open_change", "reject"),
        _case("document-price-differs", 28, "return-to-preparer", "insufficient", "reject"),
        _case("missing-document", 25, "return-to-preparer", "insufficient", "reject"),
        _case("outside-scope", 37, "return-to-preparer", "outside_scope", "reject"),
    ),
    form=(FormField(name="request_id", label="Source request ID", kind="text", default=_DEFAULT),),
    observed=(
        ObservedField(
            name="route", label="Recommended route", path=["route", "id"], choices=_ROUTES
        ),
        ObservedField(name="outcome", label="Pricing outcome", path=["outcome"], choices=_OUTCOMES),
    ),
    build_input=_build_input,
    before_submit=_admission_only,
    case_runner=case_runner.prepare,
    scope_values=pack.DIVISIONS,
    access_notes=(
        "Requesters send a source request ID; the source and its documents are synthetic.",
        "A reviewer needs review permission and the request's division in scope, and must "
        "be neither the requester nor the person who raised the record.",
        "Each run uses the guideline table its version pins, and only once it is approved.",
    ),
)
