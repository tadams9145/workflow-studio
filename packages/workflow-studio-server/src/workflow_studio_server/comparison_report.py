"""Report only synthetic observations and public definition details, never review packets."""

from typing import Any, Literal

from pydantic import Field
from workflow_studio_sdk.contracts import FieldSpec, ReleaseMaterial, ValueSchema, json_schema
from workflow_studio_sdk.release_comparison import ReleaseComparison, published_fields

from . import finance, guidelines, type_packs
from .contracts import Wire, digest
from .pricing_v2 import case_runner
from .pricing_v2.models import SavedResult
from .type_case_runner import Decision, Outcome, StepStatus
from .type_packs import ExampleCase, TypePack
from .type_summary import Hex


class Definition(Wire):
    type_id: str
    type_version: int
    roles: dict[str, str]
    reviewers: dict[str, dict[str, Any]]
    origins: dict[str, str]
    saved_schema: dict[str, dict[str, Any]] = Field(serialization_alias="schema")
    rules: dict[str, dict[str, str]]
    caller_issues: list[str]


class Expectation(Wire):
    expected: dict[str, str]
    expected_outcome: Outcome
    action: Decision

    @classmethod
    def of(cls, case: ExampleCase) -> "Expectation":
        return cls(
            expected=case.expected, expected_outcome=case.expected_outcome, action=case.action
        )


class Observation(Wire):
    steps: list[StepStatus]
    observed: dict[str, str | None]
    outcome: Outcome | None
    business: dict[str, Any] | None
    origins: dict[str, str]
    source_digest: Hex | None
    metadata: dict[str, str | int]
    findings: list[dict[str, Any]] = Field(default_factory=list)
    approval_level: str | None = None
    blocked: str | None = None
    passed_submitted: bool | None = None
    passed_draft: bool | None = None

    def meets(self, expected: Expectation) -> bool:
        return self.outcome == expected.expected_outcome and self.observed == expected.expected


class ComparedCase(Wire):
    name: str
    membership: Literal["matched", "added", "missing", "input_changed", "action_changed"]
    comparable: bool = False
    reason: str | None = None
    action: Decision | None = None
    facts: dict[str, dict[str, Any]] = Field(default_factory=dict)
    submitted_expectation: Expectation | None = None
    draft_expectation: Expectation | None = None
    expectation_changed: bool = False
    active: Observation | None = None
    draft: Observation | None = None
    changes: list[str] = Field(default_factory=list)
    metadata_changes: list[str] = Field(default_factory=list)
    first_difference: str | None = None


class Comparison(Wire):
    mode: Literal["synthetic/offline"] = "synthetic/offline"
    workflow_id: str
    revision: int
    draft_digest: Hex
    active_release_id: str
    active_version: int
    active_digest: Hex
    active: Definition
    draft: Definition
    reviewer_changed: bool
    schema_changed: bool
    origins_changed: bool
    compatibility: ReleaseComparison
    cases: list[ComparedCase]


def _pricing_schema() -> dict[str, Any]:
    # The installed decision model is authoritative even for versions whose
    # generated caller still describes the old Save bindings. Resolve nested
    # findings here so the report doesn't expose a dangling OpenAPI reference.
    schema = SavedResult.model_json_schema()
    fields: dict[str, Any] = schema["properties"]
    for name, field in fields.items():
        ref = field.get("items", {}).get("$ref")
        if ref:
            field["items"] = schema["$defs"][ref.split("/")[-1]]
        field["required"] = name in schema["required"]
    return fields


def _projection_issues(role: str, actual: dict[str, Any], fields: list[FieldSpec]) -> list[str]:
    """Check the closed result, including the shape of each saved finding."""
    issues = []

    def value(path: str, saved: dict[str, Any], caller: ValueSchema) -> None:
        if caller.type != saved["type"] or caller.nullable:
            issues.append(f"{path} has a different type in the caller.")
        elif caller.type == "array" and caller.items:
            value(f"{path}[]", saved["items"], caller.items)
        elif caller.type == "object":
            check(path, saved["properties"], saved["required"], caller.properties)
        elif set(caller.enum) != set(saved.get("enum", [])):
            issues.append(f"{path} allows different values in the caller.")

    def check(
        path: str, saved: dict[str, Any], required: list[str], expected: list[FieldSpec]
    ) -> None:
        caller = {field.name: field for field in expected}
        for name in sorted(saved.keys() | caller.keys()):
            key = f"{path}.{name}"
            if name not in saved:
                issues.append(f"{key} is promised by the caller but never saved.")
            elif name not in caller:
                issues.append(f"{key} is saved but missing from the caller.")
            else:
                if caller[name].required != (name in required):
                    issues.append(f"{key} has a different presence requirement in the caller.")
                value(key, saved[name], caller[name])

    check(role, actual, [key for key, field in actual.items() if field["required"]], fields)
    return issues


def describe(material: ReleaseMaterial, pack: TypePack) -> Definition:
    spec = material.spec
    kind = pack.descriptor
    pricing = type_packs.requires_case_runner(kind)
    original_pricing = kind.id == "pricing-review" and kind.version == 1
    roles = {role.key(): role.role for role in kind.roles}
    ids = {
        node.id: roles[(node.kind, node.logic.id if node.logic else node.operation)]
        for node in spec.nodes
    }
    reviewers = {}
    origins = {}
    saved = {}
    issues = []
    rules = {}
    generated = published_fields(material)
    if pricing:
        table = case_runner.guideline_pin(spec, kind)
        rules = {
            row["rule_id"]: row
            for row in guidelines.rows(spec.logic_definitions[table.digest].definition)
        }
    for node in spec.nodes:
        role = ids[node.id]
        if node.review is not None:
            reviewers[role] = {
                **node.review.model_dump(),
                "permission": "review",
                "independent_of_submitter": True,
                "independent_of_raiser": pricing,
                "scope": "division" if pricing or original_pricing else "type grants",
                **({"approval_level": finance.APPROVAL_LEVEL} if original_pricing else {}),
            }
        if node.kind == "publish":
            fields = generated[node.id]
            if pricing:
                actual = _pricing_schema()
                saved[role] = actual
                issues.extend(_projection_issues(role, actual, fields))
                for name, origin in {
                    "request_id": "input.request_id",
                    "resubmission": "read-request.resubmission",
                    "route": "check.route",
                    "approval_level": "check.approval_level",
                    "findings": "check.findings",
                    "packet_digest": "review.packet_digest",
                }.items():
                    origins[f"{role}.{name}"] = origin
                continue
            schema = json_schema(fields)["properties"]
            saved[role] = {f.name: {**schema[f.name], "required": f.required} for f in fields}
        for field, binding in node.bindings.items():
            source = ids.get(binding.source, binding.source)
            origins[f"{role}.{field}"] = ".".join((source, binding.field, *binding.path))
    return Definition(
        type_id=kind.id,
        type_version=kind.version,
        roles=ids,
        reviewers=reviewers,
        origins=origins,
        saved_schema=saved,
        rules=rules,
        caller_issues=issues,
    )


def _first_step(before: list[StepStatus], after: list[StepStatus]) -> str | None:
    # A pricing refusal can identify just the step that blocked. Its missing
    # prefix is not evidence that the other version skipped those earlier steps.
    for short, other in ((after, before), (before, after)):
        if len(short) == 1 and short[0].status == "blocked" and len(other) > 1:
            return short[0].node_id
    for index, new in enumerate(after):
        if index >= len(before):
            return new.node_id
        old = before[index]
        if old != new:
            # Removing an optional step should highlight its vacant role.
            if old.node_id != new.node_id and all(s.node_id != old.node_id for s in after[index:]):
                return old.node_id
            return new.node_id
    return before[len(after)].node_id if len(before) > len(after) else None


def explain(row: ComparedCase, active: Definition, draft: Definition) -> None:
    """Judge the two observations against each applicable expectation independently."""
    old, new = row.active, row.draft
    if not old or not new or not row.draft_expectation:
        return
    blocked = old.blocked or new.blocked
    source_changed = old.source_digest != new.source_digest and (
        not blocked or (old.source_digest is not None and new.source_digest is not None)
    )
    if source_changed:
        row.reason = "The two rehearsals read different source facts."
        if not blocked:
            return
    row.comparable = not blocked
    for observation in (old, new):
        observation.passed_draft = observation.meets(row.draft_expectation)
        if row.submitted_expectation and row.membership == "matched":
            observation.passed_submitted = observation.meets(row.submitted_expectation)
    # Work in execution order, so an earlier finding wins over a later refusal.
    differing = set()
    step = _first_step(old.steps, new.steps)
    if step:
        row.changes.append("steps")
        differing.add(step)
    if blocked:
        row.reason = row.reason or blocked
        if blocked == "pricing_case_unrecorded":
            row.reason = "Choose a recorded synthetic pricing request (pricing_case_unrecorded)."
        if old.outcome != new.outcome:
            row.changes.append("decision")
        if old.blocked != new.blocked:
            row.changes.append("refusal")
            if not step and old.steps and old.steps[-1].status == "blocked":
                # The same step can refuse both runs for different reasons.
                step = old.steps[-1].node_id
                differing.add(step)
        # A refused pricing review still has the complete, checked source packet.
        # Compare its findings only when both sides read the same verified facts.
        if source_changed or not old.source_digest or not new.source_digest:
            row.first_difference = step
            return
    else:
        row.metadata_changes = [
            key
            for key in sorted(old.metadata.keys() | new.metadata.keys())
            if old.metadata.get(key) != new.metadata.get(key)
        ]
    for key in sorted(old.observed.keys() | new.observed.keys()):
        if old.observed.get(key) != new.observed.get(key) or (key in old.observed) != (
            key in new.observed
        ):
            row.changes.append(key)
            origin = draft.origins.get(f"review.{key}", "")
            differing.add(origin.split(".")[0] or "check")
    for key in ("findings", "approval_level"):
        if getattr(old, key) != getattr(new, key):
            row.changes.append(key)
            differing.add("check")
    if active.reviewers != draft.reviewers:
        row.changes.append("reviewer")
        differing.add("review")
    if not blocked and old.outcome != new.outcome:
        row.changes.append("decision")
        differing.add("review")
    if not blocked and digest(old.business) != digest(new.business):
        row.changes.append("business")
        differing.add("save")
    if not blocked and old.origins != new.origins:
        row.changes.append("origins")
        differing.add("save")
    # Union the two paths without moving a removed block to the end.
    path = [s.node_id for s in new.steps]
    for index, item in enumerate(old.steps):
        if item.node_id not in path:
            path.insert(index, item.node_id)
    row.first_difference = next((role for role in path if role in differing), step)
