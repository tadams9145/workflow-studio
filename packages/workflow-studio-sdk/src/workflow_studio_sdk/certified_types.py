"""Certified workflow types: the patterns an analyst may build, as portable data.

A certified type names the blocks a workflow may contain (its roles) and the graphs it
accepts (its variants). `structure` reports every way a workflow departs from its type,
whatever its block IDs are.

Every certified type keeps the same policy, and a type that breaks it cannot be defined:
each variant is a valid graph in which exactly one review comes before every saved result,
the saved result carries exactly what the reviewer saw, and at most one block writes an AI
draft, which is the step just before the review and is read by no block. `check_parts`
then holds the actual operations to that policy: the block marked as the AI draft, and no
other, runs an operation that writes one.

A workflow belongs to a type through the pin it carries, or because the type reserves its
workflow ID. A block is matched to its role by its kind and, for an operation or a rule, by
which one it runs. A type therefore has at most one condition, one review, one saved result,
and one block for each operation or rule. A rule block accepts any version of its rule;
whether that version was approved by a second person is checked where approvals are kept.
"""

import json
import math
from collections.abc import Iterable
from functools import cache
from importlib.resources import files
from typing import Annotated, Any, Literal, Self

from pydantic import ConfigDict, Field, PrivateAttr, field_validator, model_validator

from .contracts import (
    GuidelineOperation,
    Issue,
    Name,
    Node,
    Operation,
    ReleaseDigest,
    TypePin,
    Wire,
    Workflow,
    comparison_key,
    digest,
    encoded,
    safe_field,
)
from .logic_contract import ReleaseNumber
from .origins import classify_origin

Label = Annotated[str, Field(min_length=1, max_length=40)]
Sentence = Annotated[str, Field(min_length=1, max_length=200)]

# The review packet field that carries the one labelled AI draft. No block may map into it.
AI_DRAFT_FIELD = "ai_summary"

# Refusals of the graph check that an unknown operation causes. A type does not carry its
# operations, so these are left to the check that has them; every other refusal stands.
_ON_AN_OPERATION = frozenset({"operation_unavailable", "bindings"})
_FROM_AN_OPERATION = frozenset({"binding_field", "binding_type", "condition_type"})


class TypeUnavailable(ValueError):
    """A workflow names a certified type that is unknown, ambiguous or not the pinned one."""


def portable(value: Any) -> None:
    """Refuse a number that no other client reads exactly, wherever it sits in plain JSON.

    A whole number beyond 2**53 - 1 changes when another client reads it, and each client
    writes a fraction that large differently, so a digest over either cannot be reproduced.
    A definition and the document that carries it are read by every client.
    """
    if type(value) in (int, float):
        # The size is tested first: a whole number too long for any fraction to hold
        # cannot be asked whether it is finite.
        if abs(value) > 2**53 - 1 or not math.isfinite(value):
            raise ValueError("Number is outside the portable JSON range.")
    elif type(value) is dict:
        for item in value.values():
            portable(item)
    elif type(value) is list:
        for item in value:
            portable(item)


class TypeRole(Wire):
    """One block a workflow of this type may contain."""

    model_config = ConfigDict(frozen=True)

    role: Name
    node: Name  # this block's ID in every variant
    label: Label  # the plain name a refusal uses, such as "Finance rules"
    detail: Sentence  # one line of help beside the block in the palette
    kind: Literal["condition", "operation", "review", "publish", "logic"]
    operation: Name | None = None
    logic_id: Name | None = None  # a rule block accepts any version of this rule
    guideline_operation: GuidelineOperation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    required: bool = True
    ai_draft: bool = False
    connect: Sentence  # one way to connect this block correctly
    draft_use: Sentence  # completes "An AI draft may not ...", such as "be saved in the result"

    @model_validator(mode="after")
    def coherent(self) -> "TypeRole":
        if (self.kind == "operation") != (self.operation is not None):
            raise ValueError("An operation role names its operation; no other role does.")
        if (self.kind == "logic") != (self.logic_id is not None):
            raise ValueError("A rule role names its rule; no other role does.")
        if "guideline_operation" in self.model_fields_set and (
            self.guideline_operation is None or self.kind != "logic"
        ):
            raise ValueError("Only a rule role may declare a guideline operation.")
        if self.ai_draft and self.kind != "operation":
            raise ValueError("Only an operation can write an AI draft.")
        if self.kind in ("review", "publish") and not self.required:
            raise ValueError("The review and the saved result are always required.")
        return self

    def key(self) -> tuple[str, str | None]:
        return (self.kind, self.operation if self.kind == "operation" else self.logic_id)


class PackDeclaration(Wire):
    """Reviewed, data-only protocol selectors. No code or deployment state travels here."""

    model_config = ConfigDict(frozen=True)

    schema_version: Literal[1]
    admission_mode: Literal["pricing", "generic"]
    scope: Name | None
    scope_resolver: Name | None
    reviewer: Name
    result_projection: Name
    result_digest: ReleaseDigest
    caller_targets: Annotated[tuple[Name, ...], Field(min_length=1, max_length=4)]

    @field_validator("caller_targets", mode="before")
    @classmethod
    def ordered_targets(cls, value: Any) -> Any:
        return tuple(value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (self.scope is None) != (self.scope_resolver is None):
            raise ValueError("A scope must name the reviewed resolver for its records.")
        if len(set(self.caller_targets)) != len(self.caller_targets):
            raise ValueError("Declare each caller target once.")
        return self


class CertifiedType(Wire):
    model_config = ConfigDict(frozen=True)

    schema_version: Literal[1] = 1
    id: Name
    version: ReleaseNumber
    label: Label
    noun: Label  # how a refusal names a workflow of this type, such as "pricing review"
    description: Annotated[str, Field(max_length=400)] = ""
    workflow_id: Name | None = None  # set when the type accepts exactly one workflow ID
    code_prefix: Name = "type"  # refusal codes are "<prefix>_block_missing" and so on
    # Optional for historical pins. New policies are data digests, never executable hooks.
    policy_digest: ReleaseDigest | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    roles: Annotated[tuple[TypeRole, ...], Field(min_length=2, max_length=12)]
    variants: Annotated[tuple[Workflow, ...], Field(min_length=1, max_length=4)]
    # Missing on the original wire format. Omitting the field preserves its exact digest.
    capabilities: PackDeclaration | None = Field(default=None, exclude_if=lambda v: v is None)
    # The definition as validated. The pin and every check read these, never the fields,
    # so nothing done to a field afterwards can change what the type accepts.
    _snapshot: str = PrivateAttr(default="")
    _pin: TypePin | None = PrivateAttr(default=None)
    _templates: tuple[Workflow, ...] = PrivateAttr(default=())

    @model_validator(mode="wrap")
    @classmethod
    def from_the_definition(cls, value: Any, handler: Any) -> Any:
        """Read an existing type from its definition as validated, never from its fields."""
        return handler(value.document() if isinstance(value, CertifiedType) else value)

    @field_validator("roles", "variants", mode="before")
    @classmethod
    def ordered(cls, value: Any) -> Any:
        if not isinstance(value, (list, tuple)):
            raise ValueError("Give the roles and the variants in a fixed order.")
        return tuple(value)

    @model_validator(mode="after")
    def coherent(self) -> "CertifiedType":
        if "capabilities" in self.model_fields_set and self.capabilities is None:
            raise ValueError("Omit capabilities on a definition with no declaration.")
        if "policy_digest" in self.model_fields_set and self.policy_digest is None:
            raise ValueError("Omit the policy digest when it is absent.")
        for values in (
            [role.role for role in self.roles],
            [role.node for role in self.roles],
            [role.key() for role in self.roles],
        ):
            if len(set(values)) != len(values):
                raise ValueError("Each role needs its own name, block ID and kind or operation.")
        kinds = [role.kind for role in self.roles]
        if kinds.count("review") != 1 or kinds.count("publish") != 1:
            raise ValueError("A certified type has exactly one review and one saved result.")
        if sum(role.ai_draft for role in self.roles) > 1:
            raise ValueError("A certified type has at most one AI draft.")
        by_node = {role.node: role for role in self.roles}
        review = next(role for role in self.roles if role.kind == "review")
        draft = next((role for role in self.roles if role.ai_draft), None)
        optional = {role.node for role in self.roles if not role.required}
        seen: set[str] = set()
        optional_sets = []
        for variant in self.variants:
            if self.workflow_id is not None and variant.id != self.workflow_id:
                raise ValueError("Every variant uses the reserved workflow ID.")
            if (variant.inputs, variant.schema_version) != (
                self.variants[0].inputs,
                self.variants[0].schema_version,
            ):
                raise ValueError("Every variant has the same request fields.")
            faults = _graph_faults(variant, self.roles)
            if faults:
                # One review before every saved result, exact reviewed fields, no loop.
                raise ValueError(f"A variant is not a valid reviewed workflow: {sorted(faults)}.")
            present = {node.id for node in variant.nodes}
            if not present <= set(by_node) or any(
                role.required and role.node not in present for role in self.roles
            ):
                raise ValueError("A variant contains exactly the type's blocks.")
            for node in variant.nodes:
                if _key(node) != by_node[node.id].key():
                    raise ValueError("A variant block does not match its role.")
                if node.guideline_operation != by_node[node.id].guideline_operation:
                    raise ValueError("A variant's guideline_operation must match its role.")
                if node.kind == "review" and AI_DRAFT_FIELD in node.bindings:
                    raise ValueError("The AI draft's place in the review packet is reserved.")
            if draft is not None and draft.node in present:
                if [e.source for e in variant.edges if e.target == review.node] != [draft.node]:
                    raise ValueError("The AI draft is the step just before the review.")
                if any(
                    binding.source == draft.node
                    for node in variant.nodes
                    for binding in node.bindings.values()
                ):
                    raise ValueError("No block may read the AI draft.")
            seen |= present
            optional_sets.append(frozenset(present & optional))
        if len(set(optional_sets)) != len(optional_sets):
            raise ValueError("Each variant has a different set of optional blocks.")
        if not optional <= seen:
            raise ValueError("Every optional block appears in at least one variant.")
        everywhere = set.intersection(*({node.id for node in v.nodes} for v in self.variants))
        if everywhere & optional:
            raise ValueError("A block that every variant contains is required, not optional.")
        self._snapshot = encoded(self)
        # A graph may compare with a value before the operation that returns it is known,
        # so nothing else has held that value to the range yet.
        portable(json.loads(self._snapshot))
        self._pin = TypePin(id=self.id, version=self.version, digest=digest(self))
        self._templates = tuple(
            Workflow.model_validate(item) for item in json.loads(self._snapshot)["variants"]
        )
        return self

    def pin(self) -> TypePin:
        """The pin a workflow of this type carries. It changes with any part of the type."""
        assert self._pin is not None
        return self._pin

    def optional_variants(self) -> tuple[tuple[str, ...], ...]:
        """Optional role IDs in certified order, independent of canvas IDs and layout."""
        optional = [role for role in self.roles if not role.required]
        return tuple(
            tuple(role.role for role in optional if role.node in present)
            for present in ({node.id for node in variant.nodes} for variant in self._templates)
        )

    def templates(self) -> tuple[Workflow, ...]:
        """Fresh copies of the accepted graphs exactly as they were validated."""
        return tuple(
            Workflow.model_validate(item) for item in json.loads(self._snapshot)["variants"]
        )

    def document(self) -> dict[str, Any]:
        """The definition exactly as it was validated, to carry with a pinned workflow."""
        document: dict[str, Any] = json.loads(self._snapshot)
        return document

    def model_copy(self, *, update: Any = None, deep: bool = False) -> Self:
        """A copy is validated again from the definition, so a changed one gets its own pin."""
        if not update and not deep:
            return self
        return type(self).model_validate({**self.document(), **(update or {})})


def _graph_faults(variant: Workflow, roles: tuple[TypeRole, ...]) -> list[str]:
    """What is wrong with a variant as a plain workflow, apart from its unknown operations."""
    from .validation import _validate_graph

    operations = {node.id for node in variant.nodes if node.kind == "operation"}
    nodes = {node.id: node for node in variant.nodes}
    faults = set()
    for node in variant.nodes:
        for name, binding in node.bindings.items():
            # No operation can declare such a field, whatever the catalog says.
            if not all(safe_field(part) for part in (name, binding.field, *binding.path)):
                faults.add("field_name")
    for issue in _validate_graph(variant, {}, roles):
        found = nodes.get(issue.node_id or "")
        bound = found.bindings.get(issue.field or "") if found is not None else None
        if issue.code in _ON_AN_OPERATION and issue.node_id in operations:
            continue
        if issue.code in _FROM_AN_OPERATION and bound and bound.source in operations:
            continue
        faults.add(issue.code)
    return sorted(faults)


@cache
def _shipped() -> tuple[CertifiedType, ...]:
    """The shipped definitions, read and validated once for this package's own checks.

    These objects are never handed to a caller, so nothing outside can alter them.
    """
    package = files("workflow_studio_sdk")
    shipped = package.joinpath("certified_types.json").read_text(encoding="utf-8")
    return tuple(CertifiedType.model_validate(item) for item in json.loads(shipped)["types"])


def builtin() -> tuple[CertifiedType, ...]:
    """Every certified type that reserves a workflow ID, as shipped with this package.

    A workflow with a reserved ID is governed by its type wherever it is checked, with or
    without a Studio to offer the definition. The shipped file is generated from the
    Studio's type packs by `scripts/build_certified_types.py`. Each call returns objects of
    its own, built again from the definitions, so what one caller does to them reaches
    neither the next caller nor the checks.
    """
    return tuple(kind.model_copy(deep=True) for kind in _shipped())


def applicable(spec: Workflow, known: Iterable[CertifiedType]) -> CertifiedType | None:
    """Return the certified type a workflow belongs to, or None for an uncertified workflow.

    A pin that names an unknown type, a different version of a known one, or a type other
    than the one that reserves this workflow's ID is refused, never ignored. So are two
    types that reserve the same workflow ID.
    """
    types = list({kind.pin(): kind for kind in known}.values())  # one definition, given twice
    reserving = [kind for kind in types if kind.workflow_id == spec.id]
    if len(reserving) > 1:
        raise TypeUnavailable("More than one certified type reserves this workflow ID.")
    reserved = reserving[0] if reserving else None
    pin = spec.certified_type
    if pin is None:
        return reserved
    pinned = next((kind for kind in types if kind.pin() == pin), None)
    if pinned is None or reserved not in (None, pinned):
        raise TypeUnavailable("This workflow's certified type is not available here.")
    if pinned.workflow_id not in (None, spec.id):
        raise TypeUnavailable("This certified type accepts a different workflow ID.")
    return pinned


def carried(spec: Workflow, kind: CertifiedType | None) -> tuple[CertifiedType, ...]:
    """Return the definition carried with a workflow as the types known for checking it.

    A pinned workflow travels with exactly the definition its pin names, and a workflow
    with no pin with none, so a bundle or a release can be checked wherever it is opened.
    A workflow that belongs to a type through a reserved ID carries nothing.
    """
    pin = spec.certified_type
    if (pin is None) != (kind is None) or (kind is not None and kind.pin() != pin):
        raise ValueError("Carry exactly the certified type this workflow is pinned to.")
    return () if kind is None else (kind,)


def draft_output(operation: Operation) -> str:
    """Name the one text field an AI draft operation returns; the reviewer sees its value."""
    fields = operation.outputs
    if len(fields) != 1 or (fields[0].type, fields[0].nullable, fields[0].required) != (
        "string",
        False,
        True,
    ):
        raise ValueError("An AI draft operation always returns exactly one text field.")
    return fields[0].name


def check_parts(kind: CertifiedType, catalog: dict[str, Operation]) -> list[Issue]:
    """Hold the operations a workflow would run to the type's AI policy.

    The block marked as the AI draft, and no other, must run an operation that writes a
    draft. An operation missing from the catalog is reported by the ordinary check.
    """
    issues: list[Issue] = []
    for role in kind.roles:
        operation = catalog.get(role.operation or "")
        if operation is None:
            continue
        drafts = classify_origin(operation.connection) == "ai_draft"
        fault = None
        if drafts != role.ai_draft:
            fault = (
                "writes an AI draft, which this block may not"
                if drafts
                else "does not write an AI draft, which this block must"
            )
        elif drafts:
            try:
                draft_output(operation)
            except ValueError:
                fault = "must return exactly one text field as its AI draft"
        if fault:
            issues.append(
                Issue(
                    code=f"{kind.code_prefix}_part_origin",
                    message=(
                        f"The operation behind the {role.label} block {fault}. "
                        f"Ask the owner of the {kind.noun.replace(' ', '-')} type to correct it."
                    ),
                )
            )
    return issues


def _key(node: Node) -> tuple[str, str | None]:
    if node.kind == "operation":
        return ("operation", node.operation)
    if node.kind == "logic":
        return ("logic", node.logic.id if node.logic is not None else None)
    return (node.kind, None)


def _a(noun: str) -> str:
    return f"{'an' if noun[:1].lower() in 'aeiou' else 'a'} {noun}"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _listed(items: list[str], last: str) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {last} {items[-1]}"


def _accepted(kind: CertifiedType) -> str:
    names: list[str] = []
    for role in kind.roles:
        name = {"operation": "the approved operations", "logic": "the approved rules"}.get(
            role.kind, f"the {role.label}"
        )
        if name not in names:
            names.append(name)
    return _listed(names, "and")


def _settings(node: Node, names: dict[str, str]) -> dict[str, Any]:
    """The part of a block that decides what it reads and does, with sources renamed."""
    return {
        "kind": node.kind,
        "operation": node.operation,
        # As the engine compares it: 1 and 1.0 are one value, and true is not the number 1.
        "equals": comparison_key(node.equals),
        "reviewed": node.review is not None,
        # Child and extension pins no longer exist (BU-06); their places keep these digests.
        "pins": [node.logic is not None, False, False],
        **(
            {"guideline_operation": node.guideline_operation.model_dump()}
            if node.guideline_operation is not None
            else {}
        ),
        "bindings": {
            field: {**binding.model_dump(), "source": names.get(binding.source, binding.source)}
            for field, binding in sorted(node.bindings.items())
        },
    }


def _exits(spec: Workflow, node_id: str, names: dict[str, str]) -> list[tuple[str, str]]:
    return sorted(
        (edge.port, names.get(edge.target, edge.target))
        for edge in spec.edges
        if edge.source == node_id
    )


def _reaches(spec: Workflow, start: str, goal: str) -> bool:
    seen: set[str] = set()
    pending = [start]
    while pending:
        current = pending.pop()
        if current == goal:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(edge.target for edge in spec.edges if edge.source == current)
    return False


def _assigned(spec: Workflow, kind: CertifiedType) -> tuple[dict[str, Node], list[Issue]]:
    by_key = {role.key(): role for role in kind.roles}
    prefix, noun = kind.code_prefix, kind.noun
    roles: dict[str, Node] = {}
    issues: list[Issue] = []
    for node in spec.nodes:
        role = by_key.get(_key(node))
        if node.kind == "logic" and role is None:
            issues.append(
                Issue(
                    code=f"{prefix}_block_forbidden",
                    message=(
                        f"'{node.label}' is a custom block. {_capital(_a(noun))} accepts only "
                        f"{_accepted(kind)}. Remove this block."
                    ),
                    node_id=node.id,
                )
            )
        elif role is None and node.kind == "operation":
            choices = [f"the {r.label}" for r in kind.roles if r.kind == "operation"]
            fix = f"Replace it with {_listed(choices, 'or')}." if choices else "Remove this block."
            issues.append(
                Issue(
                    code=f"{prefix}_operation_forbidden",
                    message=(
                        f"'{node.label}' uses an operation that is not part of {_a(noun)}. {fix}"
                    ),
                    node_id=node.id,
                )
            )
        elif role is None:
            issues.append(
                Issue(
                    code=f"{prefix}_block_forbidden",
                    message=(
                        f"'{node.label}' is a block that is not part of {_a(noun)}. "
                        f"{_capital(_a(noun))} accepts only {_accepted(kind)}. "
                        "Remove this block."
                    ),
                    node_id=node.id,
                )
            )
        elif role.role in roles:
            issues.append(
                Issue(
                    code=f"{prefix}_block_duplicate",
                    message=(
                        f"'{node.label}' is a second {role.label} block. "
                        f"{_capital(_a(noun))} has exactly one. Remove this block."
                    ),
                    node_id=node.id,
                )
            )
        else:
            roles[role.role] = node
    for role in kind.roles:
        if role.required and role.role not in roles:
            issues.append(
                Issue(
                    code=f"{prefix}_block_missing",
                    message=(
                        f"This {noun} has no {role.label} block. Every {noun} needs one. "
                        f"Add the {role.label} block and connect it."
                    ),
                )
            )
    return roles, issues


def role_nodes(spec: Workflow, kind: CertifiedType) -> dict[str, Node]:
    """Map stable role IDs to the actual nodes of a validated variant, even after renames."""
    roles, issues = _assigned(spec, kind)
    if issues or not _variant(kind, roles)[1]:
        raise TypeUnavailable("The workflow does not match a certified variant.")
    return roles


def _variant(kind: CertifiedType, roles: dict[str, Node]) -> tuple[Workflow, bool]:
    """The accepted graph with the same optional blocks; failing that, the fullest one."""
    optional = {role.node for role in kind.roles if not role.required}
    present = {role.node for role in kind.roles if role.role in roles} & optional
    for variant in kind._templates:
        if {node.id for node in variant.nodes} & optional == present:
            return variant, True
    return max(kind._templates, key=lambda variant: len(variant.nodes)), False


def _combinations(kind: CertifiedType) -> str:
    """The sets of optional blocks the type accepts, in words."""
    labels = {role.node: role.label for role in kind.roles if not role.required}
    described = []
    for variant in kind._templates:
        present = [f"the {labels[node.id]}" for node in variant.nodes if node.id in labels]
        described.append(_listed(present, "with") if present else "no optional block")
    return _listed(described, "or")


def canonical(spec: Workflow, kind: CertifiedType) -> dict[str, Any]:
    """Describe a workflow independently of block IDs, order, labels, positions and timing."""
    roles, _ = _assigned(spec, kind)
    nodes = {role.role: role.node for role in kind.roles}
    names = {node.id: nodes[role] for role, node in roles.items()}
    described = [(names.get(node.id, node.id), _settings(node, names)) for node in spec.nodes]
    return {
        "id": spec.id if kind.workflow_id is not None else None,
        "schema_version": spec.schema_version,
        "inputs": [field.model_dump() for field in spec.inputs],
        "dependencies": [
            sorted(frozen.id for frozen in spec.logic_definitions.values()),
            [],  # child releases, removed (BU-06)
            [],  # extensions, removed (BU-06)
        ],
        "nodes": sorted(described, key=lambda item: (item[0], encoded(item[1]))),
        "edges": sorted(
            (names.get(edge.source, edge.source), edge.port, names.get(edge.target, edge.target))
            for edge in spec.edges
        ),
    }


def structure(spec: Workflow, kind: CertifiedType) -> list[Issue]:
    """Return every way this workflow departs from its certified type.

    Each refusal names the block by its label, the rule it broke and one way to fix it,
    and shows no internal identifier. An empty result means the graph fits the type; the
    operations and rule versions behind its blocks are checked separately.
    """
    roles, issues = _assigned(spec, kind)
    prefix, noun = kind.code_prefix, kind.noun
    hyphenated = noun.replace(" ", "-")
    by_role = {role.role: role for role in kind.roles}
    expected, offered = _variant(kind, roles)
    if not offered:
        issues.append(
            Issue(
                code=f"{prefix}_block_combination",
                message=(
                    f"{_capital(_a(noun))} cannot use this combination of optional blocks. "
                    f"It accepts {_combinations(kind)}. Add or remove a block to match one."
                ),
            )
        )
    blueprint = {node.id: node for node in expected.nodes}
    names = {node.id: by_role[role].node for role, node in roles.items()}
    draft_role = next((role for role in kind.roles if role.ai_draft), None)
    review_role = next(role for role in kind.roles if role.kind == "review")
    draft = roles.get(draft_role.role) if draft_role is not None else None
    if spec.inputs != expected.inputs or spec.schema_version != expected.schema_version:
        issues.append(
            Issue(
                code=f"{prefix}_inputs",
                message=(
                    f"The request fields of this workflow are not the {hyphenated} request "
                    f"fields. Choose the {hyphenated} type again to restore them."
                ),
            )
        )
    for node in spec.nodes:
        role = next((by_role[name] for name, owner in roles.items() if owner is node), None)
        drafted = [
            field
            for field, binding in node.bindings.items()
            if draft is not None and binding.source == draft.id
        ]
        for field in drafted:
            assert draft_role is not None
            use = role.draft_use if role is not None else "feed another block"
            issues.append(
                Issue(
                    code="draft_authority",
                    message=(
                        f"'{node.label}' reads the {draft_role.label}. An AI draft is shown to "
                        f"the reviewer as a labelled draft and may not {use}. "
                        f"Disconnect the {draft_role.label} from this block."
                    ),
                    node_id=node.id,
                    field=field,
                )
            )
        if role is None or role.node not in blueprint:
            continue
        model = blueprint[role.node]
        if not drafted and _settings(node, names) != _settings(model, {}):
            issues.append(
                Issue(
                    code=f"{prefix}_block_settings",
                    message=(
                        f"'{node.label}' does not use the {hyphenated} settings of the "
                        f"{role.label} block. Replace it with a new {role.label} block "
                        "from the palette."
                    ),
                    node_id=node.id,
                )
            )
        wanted = _exits(expected, model.id, {})
        actual = _exits(spec, node.id, names)
        if actual != wanted:
            loops = any(
                (edge.port, names.get(edge.target, edge.target)) not in wanted
                and _reaches(spec, edge.target, node.id)
                for edge in spec.edges
                if edge.source == node.id
            )
            if loops:
                message = (
                    f"'{node.label}' connects back to an earlier block. "
                    f"{_capital(_a(noun))} runs each block once, so loops are not allowed. "
                    "Remove that connection."
                )
            else:
                message = (
                    f"'{node.label}' is not connected the way {_a(noun)} requires. {role.connect}"
                )
            if role.ai_draft:
                message += (
                    " Only the reviewer may see the AI draft. It cannot decide a route "
                    f"or enter the saved result. Connect the {role.label} to {review_role.label}."
                )
            issues.append(
                Issue(
                    code="cycle" if loops else f"{prefix}_connection",
                    message=message,
                    node_id=node.id,
                )
            )
    if not issues and canonical(spec, kind) != canonical(expected, kind):
        issues.append(
            Issue(
                code=f"{prefix}_structure",
                message=(
                    f"This workflow does not match the {hyphenated} type. Choose the "
                    f"{hyphenated} type again and rebuild it from the palette."
                ),
            )
        )
    return issues


def annotation_source(spec: Workflow, kind: CertifiedType) -> str | None:
    """Name the block whose AI draft the reviewer may see, from the pinned graph alone."""
    draft_role = next((role for role in kind.roles if role.ai_draft), None)
    reviews = [node for node in spec.nodes if node.kind == "review"]
    if draft_role is None or len(reviews) != 1:
        return None
    before = [edge.source for edge in spec.edges if edge.target == reviews[0].id]
    models = [
        node
        for node in spec.nodes
        if node.kind == "operation" and node.operation == draft_role.operation
    ]
    if len(models) != 1 or before != [models[0].id]:
        return None
    return models[0].id


def saved_fields[Value](
    spec: Workflow, kind: CertifiedType, fields: dict[str, Value], origins: dict[str, str]
) -> tuple[dict[str, Value], dict[str, str]]:
    """Return what an approval of this packet lets a certified workflow save.

    The save carries what the reviewer saw less the one labelled AI draft. Whether a draft
    may be present comes from the pinned graph, never from the packet itself. Every field
    that is kept carries an origin the shared policy admits as not written by AI; a producer
    that policy has never admitted is refused like a draft. Whether each reviewed field is
    present and well formed is checked where the packet is projected.
    """
    review = next((node for node in spec.nodes if node.kind == "review"), None)
    extra = set(fields) - set(review.bindings if review else ())
    allowed = {AI_DRAFT_FIELD} if annotation_source(spec, kind) else set()
    if (
        set(fields) != set(origins)
        or extra - allowed
        or any(origins[name] != "ai_draft" or not isinstance(fields[name], str) for name in extra)
        or any(
            classify_origin(origins=[origins[name]]) == "ai_draft" for name in set(fields) - extra
        )
    ):
        raise ValueError(f"The reviewed fields do not match the pinned {kind.noun}.")
    return (
        {name: value for name, value in fields.items() if name not in extra},
        {name: origin for name, origin in origins.items() if name not in extra},
    )
