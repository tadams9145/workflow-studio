"""Directional release wire compatibility and separate behavioral review."""

from typing import Literal

from .bundles import BundleContent
from .capabilities import ReleaseCapabilities, for_bundle
from .contracts import FieldSpec, ValueSchema, Wire, comparison_key, digest, fields_map
from .release_contract import ReleaseContract, ReleaseMaterial

ChangeKind = Literal["breaking", "review_required"]
ComparisonStatus = Literal["compatible", "breaking", "review_required"]
_REMEDIATION = {
    "breaking": "Keep the pinned release or update and test the consumer before adopting this release.",
    "review_required": "Review the behavior and rehearse the affected paths before adopting this release.",
}


class ReleaseChange(Wire):
    kind: ChangeKind
    code: str
    path: str
    remediation: str


class ReleaseComparison(Wire):
    schema_version: Literal[1] = 1
    status: ComparisonStatus
    changes: list[ReleaseChange]


class _Changes:
    def __init__(self) -> None:
        self.items: list[ReleaseChange] = []

    def add(self, kind: ChangeKind, code: str, path: str) -> None:
        self.items.append(
            ReleaseChange(kind=kind, code=code, path=path, remediation=_REMEDIATION[kind])
        )

    def breaking(self, code: str, path: str) -> None:
        self.add("breaking", code, path)

    def review(self, code: str, path: str) -> None:
        self.add("review_required", code, path)

    def report(self) -> ReleaseComparison:
        changes = sorted(self.items, key=lambda item: (item.kind, item.path, item.code))
        status: ComparisonStatus = "compatible"
        if changes:
            status = changes[0].kind
        return ReleaseComparison(status=status, changes=changes)

    def fields(
        self, old: list[FieldSpec], new: list[FieldSpec], path: str, *, output: bool
    ) -> None:
        before, after = fields_map(old), fields_map(new)
        for name in before.keys() - after.keys():
            self.breaking("field_removed", f"{path}/{name}")
        for name in after.keys() - before.keys():
            if output or after[name].required:
                self.breaking("field_added", f"{path}/{name}")
        for name in before.keys() & after.keys():
            previous, current = before[name], after[name]
            field_path = f"{path}/{name}"
            source, target = (current, previous) if output else (previous, current)
            if target.required and not source.required:
                self.breaking("field_presence_changed", field_path)
            self.value(previous, current, field_path, output=output)

    def value(self, old: ValueSchema, new: ValueSchema, path: str, *, output: bool) -> None:
        source, target = (new, old) if output else (old, new)
        if source.type != target.type and (source.type, target.type) != ("integer", "number"):
            self.breaking("type_changed", path)
        if source.nullable and not target.nullable:
            self.breaking("nullability_changed", path)
        if target.format is not None and source.format != target.format:
            self.breaking("format_changed", path)
        if target.enum and (
            not source.enum
            or not set(map(comparison_key, source.enum)) <= set(map(comparison_key, target.enum))
        ):
            self.breaking("enum_changed", path)
        if old.type == new.type == "object":
            self.fields(old.properties, new.properties, f"{path}/properties", output=output)
        if old.items is not None and new.items is not None:
            if source.max_items > target.max_items:
                self.breaking("array_limit_changed", path)
            self.value(old.items, new.items, f"{path}/items", output=output)


def _compare_behavior(changes: _Changes, old: ReleaseMaterial, new: ReleaseMaterial) -> None:
    if old.spec.certified_type != new.spec.certified_type:
        # The type decides which checks a release passed and whether an approval saves the
        # reviewed packet exactly or less its AI draft. The wire shapes stay the same.
        changes.review("certified_type_changed", "/workflow/certified_type")
    previous_nodes = {node.id: node for node in old.spec.nodes}
    current_nodes = {node.id: node for node in new.spec.nodes}
    for node_id in previous_nodes.keys() ^ current_nodes.keys():
        changes.review("step_changed", f"/workflow/nodes/{node_id}")
    for node_id in previous_nodes.keys() & current_nodes.keys():
        previous, current = previous_nodes[node_id], current_nodes[node_id]
        path = f"/workflow/nodes/{node_id}"
        if previous.kind != current.kind:
            changes.review("step_changed", path)
        for kind in ("logic",):
            if getattr(previous, kind) != getattr(current, kind):
                changes.review(f"{kind}_changed", f"{path}/{kind}")
        if previous.operation != current.operation:
            changes.review("operation_changed", f"{path}/operation")
        if comparison_key(previous.equals) != comparison_key(current.equals):
            changes.review("condition_changed", f"{path}/equals")
        if previous.review != current.review:
            changes.review("review_policy_changed", f"{path}/review")
        for field in previous.bindings.keys() | current.bindings.keys():
            if previous.bindings.get(field) != current.bindings.get(field):
                changes.review("mapping_changed", f"{path}/bindings/{field}")

    previous_edges = {(edge.source, edge.port): edge.target for edge in old.spec.edges}
    current_edges = {(edge.source, edge.port): edge.target for edge in new.spec.edges}
    for source, port in previous_edges.keys() | current_edges.keys():
        key = (source, port)
        if previous_edges.get(key) != current_edges.get(key):
            changes.review("route_changed", f"/workflow/edges/{source}/{port}")

    previous_ops = {key: digest(operation) for key, operation in old.operations.items()}
    current_ops = {key: digest(operation) for key, operation in new.operations.items()}
    for operation_id in previous_ops.keys() | current_ops.keys():
        if previous_ops.get(operation_id) != current_ops.get(operation_id):
            changes.review("operation_content_changed", f"/operations/{operation_id}")


def compare_releases(before: ReleaseContract, after: ReleaseContract) -> ReleaseComparison:
    """Compare whether existing consumers can use the candidate's closed wire shapes."""
    before = ReleaseContract.load(before.dumps())
    after = ReleaseContract.load(after.dumps())
    return _compare_materials(before.release.material, after.release.material)


def _projection(material: ReleaseMaterial) -> ReleaseCapabilities:
    return for_bundle(
        BundleContent(
            workflow=material.spec,
            operations=list(material.operations.values()),
            certified_type=material.certified_type,
        )
    )


def published_fields(material: ReleaseMaterial) -> dict[str, list[FieldSpec]]:
    """Use the same projection as generated callers, without creating a release record."""
    return _projection(material).result_fields


def compare_materials(before: ReleaseMaterial, after: ReleaseMaterial) -> ReleaseComparison:
    """Check a saved draft against an active release without inventing a version or ID."""
    return _compare_materials(
        ReleaseMaterial.model_validate(before.model_dump()),
        ReleaseMaterial.model_validate(after.model_dump()),
    )


def _compare_materials(before: ReleaseMaterial, after: ReleaseMaterial) -> ReleaseComparison:
    changes = _Changes()
    if before.spec.id != after.spec.id:
        changes.breaking("workflow_identity_changed", "/workflow/id")
    if before.team != after.team:
        changes.breaking("workspace_changed", "/workspace")
    if changes.items:
        return changes.report()
    old, new = _projection(before), _projection(after)
    for side, protocol in (("before", old), ("after", new)):
        if protocol.export_blocker:
            changes.items.append(
                ReleaseChange(
                    kind="review_required",
                    code="historical_result_discrepancy",
                    path=f"/{side}/summary/saves",
                    remediation=protocol.export_blocker,
                )
            )
    if digest(before) == digest(after):
        return changes.report()

    changes.fields(
        before.spec.inputs,
        after.spec.inputs,
        "/workflow/inputs",
        output=False,
    )
    # Compare verified historical shapes even when the original evidence prevents export.
    previous, current = old.result_fields, new.result_fields
    for node_id in previous.keys() - current.keys():
        changes.breaking("branch_removed", f"/published/{node_id}")
    for node_id in current.keys() - previous.keys():
        changes.breaking("branch_added", f"/published/{node_id}")
    for node_id in previous.keys() & current.keys():
        changes.fields(
            previous[node_id], current[node_id], f"/published/{node_id}/fields", output=True
        )

    _compare_behavior(changes, before, after)
    return changes.report()
