"""Report workflow bundle changes without exposing payload or condition values."""

from collections.abc import Mapping
from typing import Literal

from .bundles import WorkflowBundle
from .codegen import _published_fields, _validated_bundle
from .contracts import FieldSpec, TypePin, ValueSchema, Wire, comparison_key, digest, fields_map

ChangeAction = Literal["added", "removed", "changed"]


class WorkflowChange(Wire):
    category: str
    action: ChangeAction
    path: str
    message: str


class WorkflowDiff(Wire):
    changed: bool
    changes: list[WorkflowChange]


class _Comparison:
    def __init__(self) -> None:
        self.changes: list[WorkflowChange] = []

    def add(self, category: str, path: str, message: str, action: ChangeAction = "changed") -> None:
        self.changes.append(
            WorkflowChange(category=category, path=path, message=message, action=action)
        )

    def shared(
        self, category: str, path: str, before: Mapping[str, object], after: Mapping[str, object]
    ) -> list[str]:
        for key in sorted(before.keys() - after.keys()):
            self.add(category, f"{path}/{key}", "Removed.", "removed")
        for key in sorted(after.keys() - before.keys()):
            self.add(category, f"{path}/{key}", "Added.", "added")
        return sorted(before.keys() & after.keys())

    def schema(self, category: str, path: str, before: ValueSchema, after: ValueSchema) -> None:
        for attr, message in (
            ("type", "Value type changed."),
            ("nullable", "Nullability changed."),
            ("format", "String format changed."),
            ("max_items", "Array size limit changed."),
        ):
            if getattr(before, attr) != getattr(after, attr):
                self.add(category, path, message)
        if {comparison_key(value) for value in before.enum} != {
            comparison_key(value) for value in after.enum
        }:
            self.add(category, path, "Allowed enum values changed.")
        if before.type == after.type == "object":
            self.fields(category, path + "/properties", before.properties, after.properties)
        if before.items is not None and after.items is not None:
            self.schema(category, path + "/items", before.items, after.items)

    def fields(
        self, category: str, path: str, before: list[FieldSpec], after: list[FieldSpec]
    ) -> None:
        old, new = fields_map(before), fields_map(after)
        for name in self.shared(category, path, old, new):
            field_path = f"{path}/{name}"
            if old[name].required != new[name].required:
                self.add(category, field_path, "Field presence requirement changed.")
            self.schema(category, field_path, old[name], new[name])


def compare_workflows(before: WorkflowBundle, after: WorkflowBundle) -> WorkflowDiff:
    """Compare two validated bundles using stable identifiers and field paths."""
    before = _validated_bundle(before)
    after = _validated_bundle(after)
    comparison = _Comparison()
    if before.digest == after.digest:
        return WorkflowDiff(changed=False, changes=[])

    old, new = before.content.workflow, after.content.workflow
    for attr, category, message in (
        ("id", "workflow", "Workflow ID changed."),
        ("schema_version", "workflow", "Workflow schema version changed."),
        ("name", "metadata", "Workflow name changed."),
        ("description", "metadata", "Workflow description changed."),
        ("example_input", "examples", "Workflow example inputs changed."),
    ):
        if comparison_key(getattr(old, attr)) != comparison_key(getattr(new, attr)):
            comparison.add(category, f"/workflow/{attr}", message)

    _compare_type(comparison, old.certified_type, new.certified_type)
    comparison.fields("input_schema", "/workflow/inputs", old.inputs, new.inputs)

    old_nodes = {node.id: node for node in old.nodes}
    new_nodes = {node.id: node for node in new.nodes}
    for node_id in comparison.shared("node", "/workflow/nodes", old_nodes, new_nodes):
        left, right = old_nodes[node_id], new_nodes[node_id]
        path = f"/workflow/nodes/{node_id}"
        if left.kind != right.kind:
            comparison.add(
                "node", path + "/kind", f"Step kind changed from {left.kind} to {right.kind}."
            )
        for key, label in (("logic", "custom logic"),):
            if getattr(left, key) != getattr(right, key):
                comparison.add("node", f"{path}/{key}", f"Pinned {label} changed.")
        if left.operation != right.operation:
            comparison.add(
                "operation",
                path + "/operation",
                f"Pinned operation changed from {left.operation or '(none)'} to "
                f"{right.operation or '(none)'}.",
            )
        if comparison_key(left.equals) != comparison_key(right.equals):
            comparison.add("condition", path + "/equals", "Condition comparison changed.")
        if left.review != right.review:
            for attr in ("expires_after_seconds", "evidence_max_age_seconds"):
                if getattr(left.review, attr, None) != getattr(right.review, attr, None):
                    comparison.add(
                        "review_policy", f"{path}/review/{attr}", "Review policy changed."
                    )
        if left.position != right.position or left.label != right.label:
            comparison.add("metadata", path, "Step label or canvas position changed.")
        binding_path = path + "/bindings"
        for field in comparison.shared("mapping", binding_path, left.bindings, right.bindings):
            if left.bindings[field] != right.bindings[field]:
                comparison.add(
                    "mapping", f"{binding_path}/{field}", "Source or nested path changed."
                )

    old_edges = {f"{edge.source}/{edge.port}": edge.target for edge in old.edges}
    new_edges = {f"{edge.source}/{edge.port}": edge.target for edge in new.edges}
    for edge_id in comparison.shared("edge", "/workflow/edges", old_edges, new_edges):
        if old_edges[edge_id] != new_edges[edge_id]:
            comparison.add(
                "edge",
                f"/workflow/edges/{edge_id}",
                f"Target changed from {old_edges[edge_id]} to {new_edges[edge_id]}.",
            )

    _compare_operations(comparison, before, after)
    _compare_published(comparison, before, after)

    old_tests = {test.name: test for test in before.content.tests}
    new_tests = {test.name: test for test in after.content.tests}
    for name in comparison.shared("scenario", "/tests", old_tests, new_tests):
        if digest(old_tests[name]) != digest(new_tests[name]):
            comparison.add("scenario", f"/tests/{name}", "Scenario data or expectation changed.")

    if not comparison.changes:
        comparison.add("bundle", "/", "Bundle ordering or wire representation changed.")
    return WorkflowDiff(changed=True, changes=comparison.changes)


def _compare_type(comparison: _Comparison, old: TypePin | None, new: TypePin | None) -> None:
    """Name a certified type that was added, removed or replaced, by its ID and version."""
    if old == new:
        return
    path = "/workflow/certified_type"
    if old is None:
        assert new is not None
        added = f"Certified type {new.id} version {new.version} added."
        comparison.add("certified_type", path, added, "added")
    elif new is None:
        removed = f"Certified type {old.id} version {old.version} removed."
        comparison.add("certified_type", path, removed, "removed")
    elif (old.id, old.version) == (new.id, new.version):
        changed = f"The definition of certified type {old.id} version {old.version} changed."
        comparison.add("certified_type", path, changed)
    else:
        comparison.add(
            "certified_type",
            path,
            f"Certified type changed from {old.id} version {old.version} to "
            f"{new.id} version {new.version}.",
        )


def _compare_operations(
    comparison: _Comparison, before: WorkflowBundle, after: WorkflowBundle
) -> None:
    old = {operation.id: operation for operation in before.content.operations}
    new = {operation.id: operation for operation in after.content.operations}
    for op_id in comparison.shared("operation", "/operations", old, new):
        left, right = old[op_id], new[op_id]
        path = f"/operations/{op_id}"
        if digest(left) != digest(right):
            comparison.add(
                "operation",
                path,
                "Pinned operation content changed under the same ID. Use a new versioned ID.",
            )
        comparison.fields("operation_input_schema", path + "/inputs", left.inputs, right.inputs)
        comparison.fields("operation_output_schema", path + "/outputs", left.outputs, right.outputs)
        if left.connection != right.connection:
            comparison.add("operation", path + "/connection", "Connection kind changed.")


def _compare_published(
    comparison: _Comparison, before: WorkflowBundle, after: WorkflowBundle
) -> None:
    old, new = _published_fields(before.content), _published_fields(after.content)
    left_nodes = {node.id: node for node in before.content.workflow.nodes}
    right_nodes = {node.id: node for node in after.content.workflow.nodes}
    left_review = next((node for node in left_nodes.values() if node.kind == "review"), None)
    right_review = next((node for node in right_nodes.values() if node.kind == "review"), None)
    if (left_review is None) != (right_review is None):
        comparison.add("review_policy", "/workflow/review", "Review gate changed.")
    for node_id in comparison.shared("published_result", "/published", old, new):
        path = f"/published/{node_id}"
        comparison.fields("output_schema", path + "/fields", old[node_id], new[node_id])
        left = left_nodes[node_id].bindings
        right = right_nodes[node_id].bindings
        for field in sorted(left.keys() & right.keys()):
            if left[field] != right[field]:
                comparison.add(
                    "published_result",
                    f"{path}/fields/{field}",
                    "Published value source or nested path changed.",
                )
            elif left[field].source != "input":
                source = left[field].source
                if left_nodes[source].operation != right_nodes[source].operation:
                    comparison.add(
                        "published_result",
                        f"{path}/fields/{field}",
                        "Published value uses a different pinned operation.",
                    )


def format_workflow_diff(diff: WorkflowDiff) -> str:
    """Render a stable line per change for terminal review."""
    if not diff.changed:
        return "No workflow changes."
    return "\n".join(
        f"{item.action} {item.category} {item.path}  {item.message}" for item in diff.changes
    )
