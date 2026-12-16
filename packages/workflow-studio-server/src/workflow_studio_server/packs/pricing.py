"""The pricing review as a certified type: its blocks, accepted graphs, cases and request form.

Its two Finance operations accept one workflow ID only, so the type reserves that ID.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from workflow_studio_sdk.certified_types import CertifiedType, TypeRole

from .. import finance, pricing_demo, pricing_validation
from ..type_packs import Choice, ExampleCase, FormField, ObservedField, TypePack
from ..type_policy import PackPolicy, ScopeKind

if TYPE_CHECKING:
    from ..runtime import WorkflowRuntime

# One line of help beside each block in the palette. Every other word a refusal uses comes
# from the tables of the pricing check, so the type and that check cannot drift apart.
_DETAIL = {
    "condition": "Checks whether a price change is already in flight.",
    "in_flight": "Holds changes that overlap an open price change.",
    "rules": "Applies the pricing rules and proposes a route.",
    "summary": "Optional. Drafts a summary for the reviewer only.",
    "review": "A reviewer approves or returns the proposal.",
    "save": "Saves the approved proposal.",
}
_KINDS = {role: kind for kind, role in pricing_validation._KIND_ROLES.items()}
_OPERATIONS = {role: operation for operation, role in pricing_validation._OPERATION_ROLES.items()}

# Validated as data, so a block kind read from the tables is checked like any other field.
ROLES = tuple(
    TypeRole.model_validate(
        {
            "role": role,
            "node": node,
            "label": pricing_validation._PLAIN[role],
            "detail": _DETAIL[role],
            "kind": _KINDS.get(role, "operation"),
            "operation": _OPERATIONS.get(role),
            "required": role in pricing_validation._REQUIRED,
            "ai_draft": _OPERATIONS.get(role) == pricing_demo.MODEL_OPERATION,
            "connect": pricing_validation._CONNECT[role],
            "draft_use": pricing_validation._DRAFT_TARGET[role],
        }
    )
    for role, node in pricing_validation._BLUEPRINT_IDS.items()
)

DESCRIPTOR = CertifiedType(
    id="pricing-review",
    version=1,
    label="Pricing change review",
    noun="pricing review",
    description="Evaluate a synthetic price request and send the findings for independent review.",
    workflow_id=pricing_demo.WORKFLOW_ID,
    code_prefix="pricing",
    roles=ROLES,
    variants=(
        pricing_demo.workflow(include_summary=True),
        pricing_demo.workflow(include_summary=False),
    ),
)


def _read_form(inputs: dict[str, Any]) -> dict[str, str]:
    """The form values of a one-line request; a request the form cannot express is refused."""
    dossier = inputs["dossier"]
    if len(dossier["changes"]) != 1:
        raise ValueError("The request form describes a single price change.")
    return {"requested": dossier["changes"][0]["requested"], "opa_status": dossier["opa_status"]}


CASES = tuple(
    ExampleCase(
        name=case.name,
        form=_read_form(case.inputs),
        action=case.action,
        expected_outcome=case.expected_outcome,
        expected={"route": case.expected_route},
    )
    for case in pricing_demo.example_cases()
)


def _build_input(form: Mapping[str, str], now: str) -> dict[str, Any]:
    request = pricing_demo.RequestExample.model_validate(dict(form))
    return pricing_demo.fresh_input(now, requested=request.requested, opa_status=request.opa_status)


def _register_source(
    service: "WorkflowRuntime", team: str, actor: str, inputs: dict[str, Any]
) -> None:
    """Register a new request's cited source as its Finance case, as the requester."""
    from .. import finance
    from ..finance_models import CaseUpdate

    dossier = inputs["dossier"]
    finance.update_case(
        service,
        team,
        actor,
        dossier["acr_id"],
        CaseUpdate(dossier=dossier, expected_generation=0, request_key=f"src-{dossier['acr_id']}"),
    )


def _authorize(service: "WorkflowRuntime", team: str, actor: str, permission: str) -> None:
    """Cases and requests carry Finance dossiers, so the Finance grant applies as well."""
    from .. import finance

    finance.authorize(service, team, actor, permission)


PACK = TypePack(
    policy=PackPolicy("finance", ScopeKind("division", (finance.DIVISION,))),
    descriptor=DESCRIPTOR,
    scope_values=(finance.DIVISION,),
    operations=tuple(pricing_demo.operations()),
    cases=CASES,
    form=(
        FormField(name="requested", label="Requested price", kind="decimal", default="120.00"),
        FormField(
            name="opa_status",
            label="OPA in flight",
            kind="choice",
            default="none",
            choices=[Choice(value="none", label="No"), Choice(value="in_flight", label="Yes")],
        ),
    ),
    observed=(
        ObservedField(
            name="route",
            label="Rule route",
            path=["route", "action"],
            choices=[
                Choice(value="route", label="Send to review"),
                Choice(value="return", label="Return"),
            ],
        ),
    ),
    build_input=_build_input,
    read_form=_read_form,
    refresh_input=pricing_demo.refresh_test_input,
    before_submit=_register_source,
    authorize=_authorize,
    access_notes=("Reviewers need the review permission and the pricing approval level.",),
)
