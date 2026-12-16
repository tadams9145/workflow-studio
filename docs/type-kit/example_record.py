"""Copy this module into packages/workflow-studio-server/src/workflow_studio_server/packs to start a synthetic record-review type."""

import argparse
from collections.abc import Mapping
from pathlib import Path

from workflow_studio_sdk import Scenario, WorkflowBundle
from workflow_studio_sdk.certified_types import CertifiedType, TypeRole
from workflow_studio_sdk.contracts import (
    Binding,
    Edge,
    FieldSpec,
    Node,
    Position,
    ReviewPolicy,
    Workflow,
)
from workflow_studio_sdk.testkit import ReviewCase, ReviewSuite
from workflow_studio_server.type_packs import (
    Choice,
    ExampleCase,
    FormField,
    ObservedField,
    TypePack,
    build,
    check,
)

TYPE_ID = "example-record"
RECORD_IDS = ("DEMO-001", "DEMO-002", "DEMO-003", "DEMO-004")
INPUT = {"record_id": Binding(source="input", field="record_id")}
DESCRIPTION = "Independently review and save a fictional record ID."
REVIEW = "Review the record ID"
SAVE = "Save the reviewed ID"


def build_input(form: Mapping[str, str], _now: str) -> dict[str, str]:
    record_id = form["record_id"]
    if record_id not in RECORD_IDS:
        raise ValueError("Choose one of the example record IDs.")
    return {"record_id": record_id}


def case(name: str, record_id: str, *, approve: bool) -> ExampleCase:
    return ExampleCase(
        name=name,
        form={"record_id": record_id},
        action="approve" if approve else "reject",
        expected_outcome="approved" if approve else "returned",
        expected={"record-id": record_id},
    )


PACK = TypePack(
    descriptor=CertifiedType(
        id=TYPE_ID,
        version=1,
        label="Example record review",
        noun="example record review",
        description=DESCRIPTION,
        code_prefix=TYPE_ID,
        roles=(
            TypeRole(
                role="review",
                node="review",
                kind="review",
                label=REVIEW,
                detail="The reviewer decides whether to approve the record.",
                connect="Connect approval to the saved result.",
                draft_use="be shown as a record ID",
            ),
            TypeRole(
                role="save",
                node="save",
                kind="publish",
                label=SAVE,
                detail="Save the reviewed record ID after approval.",
                connect="Connect this block only to the reviewer's approval.",
                draft_use="be saved in the result",
            ),
        ),
        variants=(
            Workflow(
                schema_version=3,
                id=TYPE_ID,
                name="Example record review",
                description=DESCRIPTION,
                inputs=[FieldSpec(name="record_id", enum=list(RECORD_IDS))],
                example_input={"record_id": RECORD_IDS[0]},
                nodes=[
                    Node(
                        id="review",
                        kind="review",
                        label=REVIEW,
                        bindings=INPUT,
                        review=ReviewPolicy(),
                        position=Position(x=60, y=150),
                    ),
                    Node(
                        id="save",
                        kind="publish",
                        label=SAVE,
                        bindings=INPUT,
                        position=Position(x=350, y=150),
                    ),
                ],
                edges=[Edge(source="review", target="save", port="approved")],
            ),
        ),
    ),
    operations=(),
    cases=(
        case("approve-first", RECORD_IDS[1], approve=True),
        case("return-record", RECORD_IDS[2], approve=False),
        case("approve-last", RECORD_IDS[3], approve=True),
    ),
    form=(
        FormField(
            name="record_id",
            label="Record ID",
            kind="choice",
            default=RECORD_IDS[0],
            choices=[Choice(value=value, label=value) for value in RECORD_IDS],
        ),
    ),
    observed=(ObservedField(name="record-id", label="Record ID", path=["record_id"]),),
    build_input=build_input,
    access_notes=("Only fictional sample records are offered for independent review.",),
)


def starter_documents() -> tuple[WorkflowBundle, ReviewSuite]:
    """Build the portable starter and its cases from this module's pack."""
    check(PACK)
    kind = PACK.descriptor
    workflow = kind.templates()[0].model_copy(update={"certified_type": kind.pin()})
    cases = [
        ReviewCase(
            name=example.name,
            inputs=build(PACK, example, "2026-01-01T00:00:00+00:00"),
            exercise=example.action,
            expected_fields=(
                {
                    field.path[0]: example.expected[field.name]
                    for field in PACK.observed
                    if field.name in example.expected
                }
                if example.action == "approve"
                else {}
            ),
        )
        for example in PACK.cases
    ]
    bundle = WorkflowBundle.build(
        workflow,
        list(PACK.operations),
        [Scenario(name=item.name, inputs=item.inputs, status="awaiting_review") for item in cases],
        certified_type=kind,
    )
    return bundle, ReviewSuite(cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--starter", type=Path, required=True, help="New SDK starter directory")
    destination = parser.parse_args().starter
    bundle, suite = starter_documents()
    destination.mkdir(parents=True)
    (destination / "workflow.bundle.json").write_bytes(bundle.dumps().encode("utf-8"))
    (destination / "review-cases.json").write_text(
        suite.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
