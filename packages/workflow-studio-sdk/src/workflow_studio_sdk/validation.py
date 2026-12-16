"""Validate the same authoring contract at save, publish, and run admission."""

from collections.abc import Iterable, Mapping

from .certified_types import (
    AI_DRAFT_FIELD,
    CertifiedType,
    TypeRole,
    TypeUnavailable,
    _shipped,
    annotation_source,
    applicable,
    check_parts,
    saved_fields,
    structure,
)
from .contracts import (
    Edge,
    FieldSpec,
    Issue,
    Node,
    Operation,
    Workflow,
    assignable,
    bound_schema,
    check_payload,
    check_value,
    fields_map,
    safe_field,
)
from .logic_contract import logic_fields
from .origins import classify_origin

# The plain graph check keeps a draft out of the review and the saved result for this ID.
PRICING_REVIEW_ID = "finance-acr-demo-v1"
# The review packet field that carries the one labelled AI draft of a certified workflow.
AI_SUMMARY_FIELD = AI_DRAFT_FIELD


def _governing_type(spec: Workflow, types: Iterable[CertifiedType] = ()) -> CertifiedType | None:
    """Return the certified type that governs a workflow, or None for an uncertified one.

    The known definitions are the ones given, such as the one a bundle or a release carries,
    and the ones shipped with this package. A workflow naming a type that is none of them
    raises `TypeUnavailable`; it is never treated as uncertified. The shipped definitions
    are read once and used in place, so the result stays inside this module.
    """
    return applicable(spec, [*types, *_shipped()])


def review_annotation(spec: Workflow, *, types: Iterable[CertifiedType] = ()) -> str | None:
    """Name the block whose AI draft a certified workflow's review may show.

    The answer comes from the pinned graph and the governing type alone. A workflow that no
    type governs has no place for a draft.
    """
    kind = _governing_type(spec, types)
    return None if kind is None else annotation_source(spec, kind)


def approved_result[Value](
    spec: Workflow,
    fields: dict[str, Value],
    origins: dict[str, str],
    *,
    types: Iterable[CertifiedType] = (),
) -> tuple[dict[str, Value], dict[str, str]]:
    """Return what an approval of this packet lets a workflow save.

    A certified workflow saves what the reviewer saw less its one labelled AI draft. Whether
    a draft may be present comes from the pinned graph, never from the packet itself. A
    workflow that no type governs keeps the exact-packet rule.
    """
    kind = _governing_type(spec, types)
    if kind is None:
        return fields, origins
    return saved_fields(spec, kind, fields, origins)


def node_outputs(spec: Workflow, catalog: dict[str, Operation], node: Node) -> list[FieldSpec]:
    """Read a step's output schema from the same pinned dependencies as execution."""
    if node.guideline_operation is not None:
        return node.guideline_operation.output_fields()
    if node.logic:
        definition = spec.logic_definitions[node.logic.digest].definition
        return logic_fields(definition, "outputs")
    if node.operation is not None:
        return catalog[node.operation].outputs
    return [FieldSpec(name="outcome")]


def projection_fields(spec: Workflow, catalog: dict[str, Operation], node: Node) -> list[FieldSpec]:
    """Resolve projected field contracts from a validated workflow's pinned sources."""
    nodes = {source.id: source for source in spec.nodes}
    fields: list[FieldSpec] = []
    for name, binding in sorted(node.bindings.items()):
        source = (
            spec.inputs
            if binding.source == "input"
            else node_outputs(spec, catalog, nodes[binding.source])
        )
        field, required = bound_schema(fields_map(source), binding)
        fields.append(field.model_copy(update={"name": name, "required": required}))
    return fields


def validate(
    spec: Workflow,
    catalog: dict[str, Operation],
    *,
    types: Iterable[CertifiedType] = (),
    approved_rules: Mapping[tuple[str, int], str] | None = None,
) -> list[Issue]:
    """Check a workflow as a graph and against the certified type that governs it.

    `types` are the definitions known here besides the built-in ones. `approved_rules` maps
    each (rule ID, version) approved in one workspace to its digest; None means approval is
    not checked here. A workflow that no type governs gets the plain graph check alone.
    """
    try:
        kind = _governing_type(spec, types)
    except TypeUnavailable as error:
        return [Issue(code="certified_type_unavailable", message=str(error))]
    roles = kind.roles if kind is not None and spec.certified_type == kind.pin() else ()
    shared = _validate_graph(spec, catalog, roles)
    if kind is None:
        return shared
    prefix = kind.code_prefix
    # An operation outside the approved catalog keeps its existing refusal until approved.
    unavailable = {issue.node_id for issue in shared if issue.code == "operation_unavailable"}
    local = [
        issue
        for issue in structure(spec, kind)
        if issue.code != f"{prefix}_operation_forbidden" or issue.node_id not in unavailable
    ]
    # A type with a prefix of its own names its operations by it, as the pricing review does.
    approved = (
        "an operation approved for this type"
        if prefix == CertifiedType.model_fields["code_prefix"].default
        else f"an approved {prefix} operation"
    )
    local.extend(
        Issue(
            code="operation_unavailable",
            message=(
                f"'{node.label}' uses an operation that has not been approved in this workspace. "
                f"Remove this block or choose {approved}."
            ),
            node_id=node.id,
        )
        for node in spec.nodes
        if node.id in unavailable
    )
    # Only the operations this workflow runs are held to the type's AI policy, so an
    # unrelated one elsewhere in the catalog cannot refuse it.
    used = {node.operation for node in spec.nodes if node.operation}
    local.extend(check_parts(kind, {key: op for key, op in catalog.items() if key in used}))
    if approved_rules is not None:
        local.extend(
            Issue(
                code="rule_unapproved",
                message=(
                    f"'{node.label}' uses a rule version that has not been approved. Ask a "
                    "second person to approve this version, or choose an approved version."
                ),
                node_id=node.id,
            )
            for node in spec.nodes
            if node.logic is not None
            and approved_rules.get((node.logic.id, node.logic.version)) != node.logic.digest
        )
    # A block-local message replaces the shared wording for the same refusal.
    restated = {(issue.code, issue.node_id, issue.field) for issue in local}
    restated |= {(issue.code, None, None) for issue in local if issue.code == "cycle"}
    reviews = {node.id for node in spec.nodes if node.kind == "review"}
    if any(i.code == f"{prefix}_block_duplicate" and i.node_id in reviews for i in local):
        restated.add(("review_count", None, None))
    return local + [
        issue for issue in shared if (issue.code, issue.node_id, issue.field) not in restated
    ]


def validate_graph(spec: Workflow, catalog: dict[str, Operation]) -> list[Issue]:
    """Check a workflow as a plain graph, without applying any certified type to it."""
    return _validate_graph(spec, catalog, ())


def _validate_graph(
    spec: Workflow, catalog: dict[str, Operation], roles: tuple[TypeRole, ...]
) -> list[Issue]:
    guideline_roles = {role.logic_id: role.guideline_operation for role in roles}
    issues: list[Issue] = []

    def add(code: str, message: str, node: str | None = None, field: str | None = None) -> None:
        issues.append(Issue(code=code, message=message, node_id=node, field=field))

    try:
        check_payload(spec.inputs, spec.example_input)
    except ValueError:
        add("input_schema", "Example inputs must match the workflow input fields.")
        return issues
    nodes = {n.id: n for n in spec.nodes}
    if len(nodes) != len(spec.nodes) or "input" in nodes:
        add("node_identity", "Use unique step IDs; 'input' is reserved.")
        return issues
    parents: dict[str, set[str]] = {n: set() for n in nodes}
    outgoing: dict[str, list[Edge]] = {n: [] for n in nodes}
    for edge in spec.edges:
        if edge.source not in nodes or edge.target not in nodes or edge.source == edge.target:
            add(
                "edge_target",
                "Connect two different steps that exist in this workflow.",
                edge.source,
            )
            continue
        parents[edge.target].add(edge.source)
        outgoing[edge.source].append(edge)
    roots = [n for n in nodes if not parents[n]]
    if len(roots) != 1:
        add("entry_count", "Connect every step into one workflow with a single starting step.")
    order: list[str] = []
    ready = roots[:]
    while ready:
        ready_node = ready.pop(0)
        if ready_node in order:
            continue
        order.append(ready_node)
        ready.extend(n for n in nodes if n not in order and parents[n] and parents[n] <= set(order))
    if len(order) != len(nodes):
        add("cycle", "Loops are not supported in this demo. Remove the circular connection.")
    dominators: dict[str, set[str]] = {}
    outputs: dict[str, dict[str, FieldSpec]] = {"input": fields_map(spec.inputs)}
    draft_nodes = {
        n.id
        for n in spec.nodes
        if n.operation in catalog and classify_origin(catalog[n.operation].connection) == "ai_draft"
    }
    derived_drafts: set[str] = set()
    # In a pricing review an AI draft reaches the reviewer as a labelled annotation only.
    annotation_only = spec.id == PRICING_REVIEW_ID
    for key in order:
        node = nodes[key]
        predecessors = parents[key]
        dominators[key] = (
            {"input"}
            if not predecessors
            else set.intersection(*(dominators[p] | {p} for p in predecessors))
        )
        expected: dict[str, FieldSpec | None] = {}
        required_fields: set[str] = set()
        if node.kind == "operation":
            op = catalog.get(node.operation or "")
            if op is None:
                add(
                    "operation_unavailable",
                    "Choose an approved operation from this team's catalog.",
                    key,
                )
                expected = {}
            else:
                expected = dict(fields_map(op.inputs))
                required_fields = {f.name for f in op.inputs if f.required}
                outputs[key] = fields_map(op.outputs)
        elif node.kind == "logic":
            inputs = []
            try:
                if node.logic:
                    frozen = spec.logic_definitions[node.logic.digest]
                    inputs = logic_fields(frozen.definition, "inputs")
                    if node.guideline_operation is not None:
                        table = frozen.definition.get("references", {}).get("pricing_guidelines")
                        if (
                            guideline_roles.get(node.logic.id) == node.guideline_operation
                            and table is not None
                            and table["version"] == 1
                            and frozen.definition["evaluator"] == "workflow-studio.eval/1"
                        ):
                            inputs = []
                        else:
                            add(
                                "guideline_operation",
                                "Use a certified per-line check with a compatible guideline table.",
                                key,
                            )
                    if any(
                        b.source in draft_nodes | derived_drafts for b in node.bindings.values()
                    ):
                        derived_drafts.add(key)
                else:
                    raise ValueError("Missing dependency pin.")
                outputs[key] = fields_map(node_outputs(spec, catalog, node))
            except (ValueError, KeyError):
                add(
                    "dependency_schema",
                    "Choose pinned content with compatible input and output schemas.",
                    key,
                )
            expected = dict(fields_map(inputs))
            required_fields = {field.name for field in inputs if field.required}
        elif node.kind == "condition":
            expected = {"value": None}
            required_fields = {"value"}
            outputs[key] = {"outcome": FieldSpec(name="outcome")}
            if node.equals is None:
                add("condition_value", "Enter the value this condition should match.", key)
        else:
            expected = dict.fromkeys(node.bindings)
            outputs[key] = {}
            if not node.bindings:
                add("empty_result", "Map at least one field into the saved result.", key)
        if node.kind != "operation" and node.operation is not None:
            add("unexpected_operation", "Only operation steps may name an operation.", key)
        if node.kind != "condition" and node.equals is not None:
            add("unexpected_condition", "Only a condition may declare a comparison.", key)
        if set(node.bindings) - set(expected) or required_fields - set(node.bindings):
            add("bindings", "Map every required input, and remove undeclared fields.", key)
        for field, binding in node.bindings.items():
            if node.kind in ("publish", "review") and not safe_field(field):
                add("field_name", "Use a simple field name.", key, field)
            if binding.source not in dominators.get(key, set()):
                add(
                    "binding_order",
                    "The source must finish before this step on every possible path.",
                    key,
                    field,
                )
            try:
                source_schema, source_required = bound_schema(
                    outputs.get(binding.source, {}), binding
                )
            except (KeyError, ValueError):
                add("binding_field", "Choose an existing output field.", key, field)
            else:
                target = expected.get(field)
                if target and (
                    not assignable(source_schema, target) or target.required and not source_required
                ):
                    add(
                        "binding_type",
                        "Use a compatible source that supplies every required value.",
                        key,
                        field,
                    )
                if node.kind == "condition":
                    try:
                        if (
                            not source_required
                            or source_schema.nullable
                            or source_schema.type in ("array", "object")
                        ):
                            raise ValueError("Conditions require a present scalar.")
                        check_value(source_schema, node.equals)
                    except ValueError:
                        add(
                            "condition_type",
                            "Compare a required scalar with a matching value.",
                            key,
                            field,
                        )
            if (
                binding.source in draft_nodes
                and (annotation_only or node.kind not in ("publish", "review", "logic"))
                or binding.source in derived_drafts
                and (annotation_only or node.kind not in ("publish", "logic"))
            ):
                add(
                    "draft_authority",
                    "AI drafts can only be saved as annotations, not used as facts or decisions.",
                    key,
                    field,
                )
        ports = [e.port for e in outgoing[key]]
        required = (
            ["yes", "no"]
            if node.kind == "condition"
            else []
            if node.kind == "publish"
            else ["approved"]
            if node.kind == "review"
            else ["next"]
        )
        if sorted(ports) != sorted(required):
            add(
                "connections",
                "Conditions need Yes and No exits; operations need one Next exit; saved results are terminal.",
                key,
            )
    reviews = [n for n in spec.nodes if n.kind == "review"]
    if len(reviews) > 1:
        add("review_count", "This version supports one review step per workflow.")
    for node in spec.nodes:
        if (node.kind == "review") != (node.review is not None):
            add("review_policy", "Only review steps require a review policy.", node.id)
    if len(reviews) == 1:
        review = reviews[0]
        targets = outgoing[review.id]
        if len(targets) != 1 or nodes.get(targets[0].target, review).kind != "publish":
            add(
                "review_exit",
                "Approval must lead directly to a saved result; rejection ends the run.",
                review.id,
            )
        for node in spec.nodes:
            if node.kind == "publish" and (
                review.id not in dominators.get(node.id, set()) or node.bindings != review.bindings
            ):
                add(
                    "review_binding",
                    "Every result must use the exact reviewed fields and follow review.",
                    node.id,
                )
    return issues
