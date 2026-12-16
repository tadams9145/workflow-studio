"""Generate static wire types from a validated, data-only workflow bundle."""

import json
from typing import TYPE_CHECKING, Literal

from .bundles import BundleContent, WorkflowBundle
from .contracts import FieldSpec, ValueSchema
from .release_contract import ReleaseContract

if TYPE_CHECKING:
    from .capabilities import ReleaseCapabilities

TypeLanguage = Literal["python", "typescript"]

_TYPES: dict[TypeLanguage, dict[str, str]] = {
    "python": {"string": "str", "number": "float", "integer": "int", "boolean": "bool"},
    "typescript": {
        "string": "string",
        "number": "number",
        "integer": "number",
        "boolean": "boolean",
    },
}


def _validated_bundle(bundle: WorkflowBundle) -> WorkflowBundle:
    # In-memory bundle models are mutable, including their nested lists and mappings.
    try:
        return WorkflowBundle.load(bundle.dumps())
    except (ValueError, TypeError, RecursionError):
        raise ValueError(
            "Invalid workflow bundle. Check the contracts, tests and digest."
        ) from None


def _published_fields(content: BundleContent) -> dict[str, list[FieldSpec]]:
    """Use the approved projection, including dedicated admission pipelines."""
    from .capabilities import for_bundle

    return for_bundle(content).result_fields


class _TypeWriter:
    def __init__(self, language: TypeLanguage) -> None:
        self.language = language
        self.declarations: list[str] = []
        self.nested_count = 0
        self.imports = {"TypedDict"}
        self.floating_enum = False

    def value(self, schema: ValueSchema) -> str:
        if schema.type == "object":
            self.nested_count += 1
            result = f"WorkflowObject{self.nested_count}"
            self.object(result, schema.properties)
        elif schema.type == "array":
            assert schema.items is not None
            item = self.value(schema.items)
            result = f"list[{item}]" if self.language == "python" else f"Array<{item}>"
        else:
            result = _TYPES[self.language][schema.type]
            if schema.enum:
                if self.language == "typescript":
                    result = " | ".join(
                        json.dumps(value, ensure_ascii=True) for value in schema.enum
                    )
                elif any(type(value) is float for value in schema.enum):
                    self.floating_enum = True
                else:
                    self.imports.add("Literal")
                    result = f"Literal[{', '.join(repr(value) for value in schema.enum)}]"
        if schema.nullable:
            result += " | None" if self.language == "python" else " | null"
        return result

    def object(
        self,
        name: str,
        fields: list[FieldSpec],
        comment: str = "",
        other_branch_fields: tuple[str, ...] = (),
    ) -> None:
        lines: list[str] = []
        for field in fields:
            annotation = self.value(field)
            if self.language == "python":
                if not field.required:
                    self.imports.add("NotRequired")
                    annotation = f"NotRequired[{annotation}]"
                lines.append(f"        {field.name!r}: {annotation},")
            else:
                optional = "" if field.required else "?"
                lines.append(f"  {json.dumps(field.name)}{optional}: {annotation};")
        # TypeScript otherwise accepts object literals that combine keys from distinct union members.
        lines.extend(f"  {json.dumps(field)}?: never;" for field in other_branch_fields)
        if self.language == "python":
            declaration = [f"{name} = TypedDict(", f'    "{name}",', "    {", *lines, "    },", ")"]
        elif fields:
            declaration = [f"export interface {name} {{", *lines, "}"]
        else:
            declaration = [f"export type {name} = Record<string, never>;"]
        if comment:
            declaration.insert(0, comment)
        self.declarations.append("\n".join(declaration))


def generate_types(bundle: WorkflowBundle, language: TypeLanguage) -> str:
    """Return Python 3.12 or TypeScript types for inputs and completed result fields."""
    if language not in _TYPES:
        raise ValueError("Choose python or typescript for type generation.")
    from .capabilities import for_bundle

    content = _validated_bundle(bundle).content
    capability = for_bundle(content)
    capability.require_codegen(language)
    return _generate_types(content, language, capability.result_fields)


def _generate_types(
    content: BundleContent, language: TypeLanguage, published: dict[str, list[FieldSpec]]
) -> str:
    writer = _TypeWriter(language)
    workflow = content.workflow
    comment = "#" if language == "python" else "//"
    writer.object("WorkflowInput", workflow.inputs)
    outputs = []
    published_names = {field.name for fields in published.values() for field in fields}
    for index, (node_id, fields) in enumerate(published.items(), start=1):
        name = "WorkflowOutput" if len(published) == 1 else f"WorkflowOutputBranch{index}"
        other_fields = (
            tuple(sorted(published_names - {field.name for field in fields}))
            if language == "typescript"
            else ()
        )
        writer.object(
            name, fields, f"{comment} Completed result.fields from {node_id}", other_fields
        )
        outputs.append(name)
    if len(outputs) > 1:
        prefix = "" if language == "python" else "export type "
        suffix = "" if language == "python" else ";"
        writer.declarations.append(f"{prefix}WorkflowOutput = {' | '.join(outputs)}{suffix}")
    header = [
        f"{comment} Generated from workflow {workflow.id}.",
        f"{comment} Runtime validation enforces exact keys, formats, enum membership and bounds.",
        f"{comment} Date and decimal wire values are strings. Types grant no execution or approval authority.",
    ]
    if language == "typescript":
        header.append(
            f"{comment} Enable strict and exactOptionalPropertyTypes for the closest match."
        )
    if writer.floating_enum:
        header.append(f"{comment} Python represents floating-point enums as float.")
    if language == "python":
        header.extend(["", f"from typing import {', '.join(sorted(writer.imports))}"])
    return "\n".join(header) + "\n\n\n" + "\n\n\n".join(writer.declarations) + "\n"


def generate_client(contract: ReleaseContract, language: TypeLanguage) -> str:
    """Generate a standalone module pinned to one immutable release."""
    if language not in _TYPES:
        raise ValueError("Choose python or typescript for client generation.")
    contract = ReleaseContract.load(contract.dumps())
    from .capabilities import for_release

    capability = for_release(contract)
    capability.require_codegen(language)
    return _client_source(contract, language, capability)


def _client_source(
    contract: ReleaseContract,
    language: TypeLanguage,
    capability: "ReleaseCapabilities",
) -> str:
    from . import __version__

    document = contract.dumps()
    manifest = contract.manifest(__version__)
    if capability.admission_mode not in ("pricing", "generic"):
        raise ValueError("Upgrade the SDK to support this admission protocol.")
    pricing = capability.admission_mode == "pricing"
    declarations = _generate_types(contract.bundle(), language, capability.result_fields)
    if language == "python":
        binding = "PricingWorkflow" if pricing else "BoundWorkflow"
        annotation = f"{binding}[WorkflowInput, WorkflowOutput]"
        return (
            "# Generated Workflow Studio release client. Regenerate from the immutable release contract.\n"
            f"from workflow_studio_sdk import Client, ReleaseContract, ReleaseManifest, {binding}\n"
            + declarations
            + f"\nrelease_contract_json = {document!r}\n"
            + f"manifest: ReleaseManifest = {manifest!r}\n\n\n"
            + f"def bind(client: Client) -> {annotation}:\n"
            + f"    return {binding}(client, ReleaseContract.load(release_contract_json))\n"
        )
    if pricing:
        schema = json.dumps(capability.result_schema, sort_keys=True)
        declarations += f"\nexport const resultSchema = {schema} as const;\n"
    binding = "bindPricingWorkflow" if pricing else "bindWorkflow"
    call = binding if pricing else "bindWorkflow<WorkflowInput, WorkflowOutput>"
    return (
        "// Generated Workflow Studio release client. Regenerate from the immutable release contract.\n"
        f'import {{ {binding} }} from "@workflow-studio/client";\n'
        'import type { Client, ReleaseManifest } from "@workflow-studio/client";\n\n'
        + declarations
        + f"\nexport const releaseContractJson = {json.dumps(document)};\n"
        + f"export const manifest: ReleaseManifest = {json.dumps(manifest, sort_keys=True)};\n\n"
        + "export function bind(client: Client) {\n"
        + f"  return {call}(client, releaseContractJson);\n"
        + "}\n"
    )
