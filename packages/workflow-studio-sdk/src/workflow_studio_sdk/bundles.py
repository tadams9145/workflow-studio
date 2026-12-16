"""Portable data-only workflow packages. Digests detect changes, not publisher trust."""

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, field_serializer, model_validator
from pydantic_core import PydanticCustomError

from .certified_authoring import ExampleCase
from .certified_types import CertifiedType, applicable, builtin, carried, portable
from .contracts import (
    Name,
    Operation,
    Wire,
    Workflow,
    check_payload,
    digest,
    encoded,
    fields_assignable,
    loads_document,
)
from .logic_contract import LOGIC_ARTIFACT_MAX_BYTES
from .validation import validate

V1_MAX_BYTES = 64 * 1024


class ConnectorPack(Wire):
    id: Name
    version: Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")]
    operations: Annotated[list[Operation], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def unique_operations(self) -> "ConnectorPack":
        if len({op.id for op in self.operations}) != len(self.operations):
            raise ValueError("Connector operations must have unique versioned IDs.")
        if any(op.connection != "synthetic-fixture" for op in self.operations):
            raise ValueError("Connector extensions in this milestone are synthetic fixtures.")
        return self


class Scenario(Wire):
    name: Name
    inputs: dict[str, Any]
    status: Literal["completed", "blocked", "awaiting_review"]
    expected_fields: dict[str, Any] = Field(default_factory=dict)
    reason: (
        Literal["fixture_unavailable", "stale_source", "case_unavailable", "customer_unavailable"]
        | None
    ) = None

    @model_validator(mode="after")
    def outcome(self) -> "Scenario":
        if self.status == "blocked" and (not self.reason or self.expected_fields):
            raise ValueError("Blocked scenarios require a reason and no expected result.")
        if self.status == "completed" and (self.reason or not self.expected_fields):
            raise ValueError("Completed scenarios require expected result fields.")
        if self.status == "awaiting_review" and (self.reason or self.expected_fields):
            raise ValueError("Waiting scenarios do not contain a result or failure.")
        if len(encoded(self.expected_fields).encode()) > 16000:
            raise ValueError("Expected result is too large.")
        return self


def _absent(value: object) -> bool:
    return value is None


class BundleContent(Wire):
    workflow: Workflow
    operations: Annotated[list[Operation], Field(max_length=20)]
    tests: Annotated[list[Scenario], Field(max_length=12)] = Field(default_factory=list)
    # The full definition of the certified type the workflow is pinned to, and only then.
    # It is left out when there is none, so a bundle with no type keeps its digest.
    certified_type: CertifiedType | None = Field(default=None, exclude_if=_absent)
    cases: Annotated[list[ExampleCase], Field(min_length=3, max_length=12)] | None = Field(
        default=None, exclude_if=_absent
    )

    @field_serializer("certified_type")
    def exact_definition(self, kind: CertifiedType | None) -> dict[str, Any] | None:
        return None if kind is None else kind.document()

    @model_validator(mode="after")
    def closed_package(self) -> "BundleContent":
        catalog = {op.id: op for op in self.operations}
        used = {node.operation for node in self.workflow.nodes if node.operation}
        if len(catalog) != len(self.operations) or used != set(catalog):
            raise ValueError("Include exactly the unique operations used by this workflow.")
        issues = validate(self.workflow, catalog, types=carried(self.workflow, self.certified_type))
        if issues:
            issue = issues[0]
            raise PydanticCustomError(
                "bundle_workflow_invalid",
                "The bundled workflow is not valid.",
                {"node_id": issue.node_id, "field": issue.field},
            )
        if self.certified_type is not None:
            # A bundle that carries a type holds only numbers every client reads exactly,
            # an expected result included, which no schema holds to the range.
            # JSON serialization can turn a Python tuple into an array.
            portable([test.model_dump(mode="json")["expected_fields"] for test in self.tests])
        if len({test.name for test in self.tests}) != len(self.tests):
            raise ValueError("Scenario names must be unique.")
        for test in self.tests:
            check_payload(self.workflow.inputs, test.inputs)
        if self.cases is not None:
            if (
                applicable(
                    self.workflow, (*builtin(), *carried(self.workflow, self.certified_type))
                )
                is None
            ):
                raise ValueError("Only certified workflows carry example cases.")
            if len({case.name for case in self.cases}) != len(self.cases):
                raise ValueError("Example case names must be unique.")
            for case in self.cases:
                if case.inputs is not None:
                    check_payload(self.workflow.inputs, case.inputs)
        return self


def _one_form_for_a_type(content: dict[str, Any]) -> None:
    """Refuse a second way of writing the certified-type entries of a stored bundle.

    A version-1 bundle is verified against its content as validated, so without this two
    documents could carry one digest. Every bundle version keeps one wire form for these
    entries: none at all for a workflow with no type, and a carried definition written
    exactly as it is stored, so the recorded digest is the digest of the bytes in any client.
    """
    if "cases" in content and content["cases"] is None:
        raise ValueError("Leave out the cases of a bundle that has none.")
    workflow, carried = content.get("workflow"), content.get("certified_type")
    if ("certified_type" in content and carried is None) or (
        type(workflow) is dict
        and "certified_type" in workflow
        and workflow["certified_type"] is None
    ):
        raise ValueError("Leave out the certified type of a workflow that has none.")
    if type(carried) is dict and encoded(carried) != encoded(
        CertifiedType.model_validate(carried).document()
    ):
        raise ValueError("Write a carried certified type exactly as it is stored.")


class WorkflowBundle(Wire):
    format: Literal["workflow-studio.bundle"] = "workflow-studio.bundle"
    version: Literal[1, 2] = 1
    content: BundleContent
    digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="before")
    @classmethod
    def verify_wire_content(cls, value: Any) -> Any:
        if type(value) is dict and type(value.get("content")) is dict:
            _one_form_for_a_type(value["content"])
        if (
            type(value) is dict
            and value.get("version") == 2
            and type(value.get("content")) is dict
            and digest(value["content"]) != value.get("digest")
        ):
            raise PydanticCustomError(
                "bundle_digest_mismatch", "The bundle digest does not match its exact wire content."
            )
        return value

    @model_validator(mode="after")
    def verified(self) -> "WorkflowBundle":
        if (self.version == 2) != (self.content.workflow.schema_version == 4):
            raise ValueError("Workflow and bundle versions do not match.")
        if digest(self.content) != self.digest:
            raise PydanticCustomError(
                "bundle_digest_mismatch", "The bundle digest does not match its content."
            )
        # Scenario output and other free-form values also have to pass the loader.
        self._wire_text()
        return self

    def _wire_text(self) -> str:
        text = encoded(self)
        maximum = LOGIC_ARTIFACT_MAX_BYTES if self.version == 2 else V1_MAX_BYTES
        if len(text.encode("utf-8")) > maximum:
            raise ValueError("Bundle is too large.")
        document = loads_document(text, max_bytes=maximum, max_depth=64)
        if self.content.certified_type is not None:
            portable(document["content"]["tests"])
        if digest(document["content"]) != self.digest:
            raise ValueError("Bundle content changed. Build a new bundle before exporting.")
        return text

    @classmethod
    def build(
        cls,
        workflow: Workflow,
        operations: list[Operation],
        tests: list[Scenario] | None = None,
        *,
        certified_type: CertifiedType | None = None,
        cases: list[ExampleCase] | None = None,
    ) -> "WorkflowBundle":
        content = BundleContent(
            workflow=workflow,
            operations=operations,
            tests=tests or [],
            certified_type=certified_type,
            cases=cases,
        )
        return cls(
            version=2 if workflow.schema_version == 4 else 1,
            content=content,
            digest=digest(content),
        )

    @staticmethod
    def _decode(text: str | bytes) -> dict[str, Any]:
        document = loads_document(text, max_bytes=LOGIC_ARTIFACT_MAX_BYTES, max_depth=64)
        if (
            document.get("version") != 2
            and len(text if isinstance(text, bytes) else text.encode()) > V1_MAX_BYTES
        ):
            raise ValueError("Bundle is too large.")
        return document

    @classmethod
    def load(cls, text: str | bytes) -> "WorkflowBundle":
        try:
            return cls.model_validate(cls._decode(text))
        except (ValueError, TypeError, RecursionError):
            raise ValueError(
                "Invalid workflow bundle. Check the contracts, tests and digest."
            ) from None

    def write(self, path: Path) -> None:
        """Write a new file with the exact UTF-8 framing accepted by load on all platforms."""
        data = self.dumps().encode("utf-8")
        with path.open("xb") as stream:
            stream.write(data)

    def dumps(self) -> str:
        # Preserve historical v1 files whenever their optional line ending fits.
        text = self._wire_text()
        return text + ("\n" if self.version == 1 and len(text.encode()) < V1_MAX_BYTES else "")


def compatibility(before: Operation, after: Operation) -> dict[str, Any]:
    """Conservative contract comparison; execution and fixture changes always need review."""
    # Revalidate mutable operation objects at their declared depth and field count.
    before = Operation.model_validate(before)
    after = Operation.model_validate(after)
    reasons = []
    if not fields_assignable(before.inputs, after.inputs):
        reasons.append("input_contract")
    if not fields_assignable(after.outputs, before.outputs):
        reasons.append("output_contract")
    if before.connection != after.connection:
        reasons.append("connection_kind")
    changed = digest(before) != digest(after)
    return {
        "compatible": not reasons,
        "reasons": reasons,
        "changed": changed,
        "new_operation_id_required": changed and before.id == after.id,
        "review_required": changed,
    }
