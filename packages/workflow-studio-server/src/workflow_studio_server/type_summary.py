"""Plain-language summary of a certified workflow, written by code and never by a model.

Every block and every setting appears. Canvas positions and node identifiers do not, so moving
a block leaves the summary unchanged while any behavioural setting changes it.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field
from workflow_studio_sdk import capabilities, pricing_result
from workflow_studio_sdk.certified_types import TypeUnavailable
from workflow_studio_sdk.contracts import ReleaseRecord

from . import type_packs
from .contracts import Binding, Denied, Node, Operation, Wire, Workflow, digest
from .type_packs import TypePack

if TYPE_CHECKING:
    from .type_cases import TypeReleaseEvidence

_KIND = {
    "condition": "Condition",
    "operation": "Approved operation",
    "review": "Review",
    "publish": "Save result",
    "logic": "Custom logic",
}
Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_PORT = {"next": "then", "yes": "when yes", "no": "when no", "approved": "when approved"}


class SummaryBlock(Wire):
    label: str
    kind: str
    settings: list[str]


class TypeSummary(Wire):
    name: str
    description: str
    reads: list[str]
    ai_drafts: list[str]
    rules: list[str]
    decides: list[str]
    saves: list[str]
    access: list[str]
    blocks: list[SummaryBlock]
    connections: list[str]
    digest: Hex

    def text(self) -> list[str]:
        lines = [self.name, self.description]
        for title, part in (
            ("What it reads", self.reads),
            ("What AI drafts", self.ai_drafts),
            ("Which rules apply", self.rules),
            ("Who decides", self.decides),
            ("What is saved", self.saves),
            ("Access it needs", self.access),
            ("Connections", self.connections),
        ):
            lines += [title, *part]
        for block in self.blocks:
            lines += [f"{_KIND.get(block.kind, block.kind)}: {block.label}", *block.settings]
        return lines


def _is_ai(operation: Operation | None) -> bool:
    return operation is not None and operation.connection == "scripted-model"


def _source(binding: Binding, labels: Mapping[str, str]) -> str:
    where = "the request" if binding.source == "input" else f"“{labels.get(binding.source, '?')}”"
    field = ".".join([binding.field, *binding.path])
    return f"{field} from {where}"


def _settings(
    node: Node, ops: Mapping[str, Operation], labels: Mapping[str, str], *, ai: bool, legacy: bool
) -> list[str]:
    lines = []
    op = ops.get(node.operation or "")
    if node.operation:
        named = f"“{op.label}” ({node.operation})" if op else node.operation
        lines.append(f"Runs {named}" + (", which writes an AI draft" if ai else ""))
    if node.kind == "condition":
        lines.append(f"Asks whether the value equals {node.equals!r}")
    for name, binding in sorted(node.bindings.items()):
        lines.append(f"{name} ← {_source(binding, labels)}")
    if node.review is not None:
        lines.append(f"Expires after {node.review.expires_after_seconds} seconds")
        lines.append(f"Refuses evidence older than {node.review.evidence_max_age_seconds} seconds")
    if node.logic is not None:
        if not legacy:
            lines.append(f"Applies the rule {node.logic.id}, version {node.logic.version}")
            lines.append(f"Pinned dependency {node.logic.digest}")
        else:
            lines.append(f"Pinned dependency {digest(node.logic)}")
    return lines


def _names(spec: Workflow) -> dict[str, str]:
    """Plain names; a repeated label gets its block number so every line stays unambiguous."""
    counts: dict[str, int] = {}
    for node in spec.nodes:
        counts[node.label] = counts.get(node.label, 0) + 1
    return {
        node.id: node.label if counts[node.label] == 1 else f"{node.label} (block {index})"
        for index, node in enumerate(spec.nodes, start=1)
    }


def _pricing_approval() -> list[str]:
    """Describe the actual saved projection separately from the fields under review."""
    fields = pricing_result.result_fields()
    business = [f"{f.name} ({f.type})" for f in fields if f.name not in pricing_result.TRACE_FIELDS]
    trace = [f"{f.name} ({f.type})" for f in fields if f.name in pricing_result.TRACE_FIELDS]
    findings = next(f for f in fields if f.name == "findings")
    assert findings.items is not None
    version, label = findings.items.properties
    return [
        f"Approval saves {', '.join(business)}.",
        f"Each finding contains only {version.name} and {label.name} "
        f"({' or '.join(map(str, label.enum))}). No extracted value or draft text is saved.",
        f"For traceability it also saves {' and '.join(trace)}.",
        "Returning the request saves no result.",
    ]


def summarize(
    spec: Workflow, operations: Mapping[str, Operation], pack: TypePack | None = None
) -> TypeSummary:
    if spec.certified_type is not None:
        resolved = pack if pack is not None else type_packs.pinned(spec.certified_type)
        if resolved is None or resolved.descriptor.pin() != spec.certified_type:
            raise TypeUnavailable("Use the certified pack pinned by this workflow.")
        # The original pricing case panel passed no pack, including for explicitly
        # pinned v1 drafts. Its formatter is part of the confirmation digest.
        if (spec.certified_type.id, spec.certified_type.version) != ("pricing-review", 1):
            pack = resolved
    legacy = pack is None
    protocol = pack.capabilities if pack is not None else None
    pricing = protocol is not None and protocol.result_projection == pricing_result.PROJECTION
    ai_operations = (
        {role.operation for role in pack.descriptor.roles if role.ai_draft} if pack else set()
    )
    labels = _names(spec)
    ops = {
        n.operation: operations[n.operation]
        for n in spec.nodes
        if n.operation and n.operation in operations
    }
    ai = [
        n
        for n in spec.nodes
        if n.operation in ops
        and (_is_ai(ops[n.operation]) if legacy else n.operation in ai_operations)
    ]
    ai_ids = {n.id for n in ai}
    if not legacy:
        for node in ai:
            labels[node.id] += " (draft)"
    reviews = [n for n in spec.nodes if n.kind == "review"]
    saves = [n for n in spec.nodes if n.kind == "publish"]
    rules = [
        f"“{labels[n.id]}” checks whether the value equals {n.equals!r}"
        for n in spec.nodes
        if n.kind == "condition"
    ] + [
        f"“{labels[n.id]}” applies “{ops[n.operation].label}”"
        for n in spec.nodes
        if n.kind == "operation" and n.operation in ops and n.id not in ai_ids
    ]
    if not legacy:
        rules.extend(
            f"“{labels[n.id]}” applies “{n.logic.id}”, version {n.logic.version}"
            for n in spec.nodes
            if n.logic
        )
    decides = [
        f"“{labels[n.id]}”: a person with review permission, who did not submit the request, "
        f"approves or returns it. It expires after {n.review.expires_after_seconds} seconds "
        f"and refuses evidence older than {n.review.evidence_max_age_seconds} seconds."
        for n in reviews
        if n.review is not None
    ] + [f"“{labels[n.id]}”: a person approves or returns it." for n in reviews if n.review is None]
    saved = [
        f"“{labels[n.id]}” saves {', '.join(sorted(n.bindings)) or 'nothing'} after approval."
        for n in saves
    ]
    if pricing:
        assert protocol is not None
        saved = _pricing_approval()
        if protocol.export_blocker:
            saved.insert(0, protocol.export_blocker)
        rules.append("An open change recommends return to the preparer. A person still decides.")
        decides.append(
            "The reviewer must also be independent of the person who raised the request."
        )
    ai_lines = [
        f"“{labels[n.id]}” writes an AI draft with “{ops[n.operation or ''].label}” from "
        + ", ".join(_source(b, labels) for _, b in sorted(n.bindings.items()))
        + ". The draft is shown to the reviewer only; it never sets the route, "
        "the decision or the saved result."
        for n in ai
    ] or ["No step drafts text with AI."]
    if pricing and pack is not None:
        extract = next(role for role in pack.descriptor.roles if role.role == "extract")
        if extract.operation in ops:
            where = "broker service" if pack.descriptor.version == 3 else "in-process broker"
            ai_lines.append(f"The {where} may propose values from the attached documents.")
            ai_lines.append(
                "AI-proposed document values can add a finding. A missing proposal is unverified "
                "and cannot clear a source finding."
            )
    access = [
        f"“{op.label}” reads {', '.join(f.name for f in op.inputs)} "
        f"through the {op.connection} connection"
        for op in sorted(ops.values(), key=lambda item: item.id)
    ] + (
        list(pack.access_notes)
        if pack
        else ["Reviewers need the review permission and the pricing approval level."]
    )
    body = {
        "name": spec.name,
        "description": spec.description,
        "reads": [
            f"{f.name} ({f.type}{', required' if f.required else ', optional'})"
            for f in spec.inputs
        ],
        "ai_drafts": ai_lines,
        "rules": rules or ["No rules apply."],
        "decides": decides or ["Nobody reviews this workflow."],
        "saves": saved or ["Nothing is saved."],
        "access": access,
        "blocks": [
            {
                "label": labels[n.id],
                "kind": n.kind,
                "settings": (
                    saved
                    if pricing and n.kind == "publish"
                    else _settings(n, ops, labels, ai=n.id in ai_ids, legacy=legacy)
                ),
            }
            for n in spec.nodes
        ],
        "connections": sorted(
            f"“{labels.get(e.source, '?')}” {_PORT[e.port]} → “{labels.get(e.target, '?')}”"
            for e in spec.edges
        ),
    }
    return TypeSummary.model_validate({**body, "digest": digest(body)})


def require_confirmed_projection(
    release: ReleaseRecord | Mapping[str, Any], evidence: "TypeReleaseEvidence"
) -> None:
    """Gate a pricing activation or export without rewriting the submission evidence."""
    try:
        record = ReleaseRecord.model_validate(release)
        material = record.material
        pin = material.spec.certified_type
        pack = type_packs.pinned(pin) if pin else None
        if pack is None or pack.capabilities.admission_mode != "pricing":
            raise ValueError
        capabilities.verify_operations(pack.capabilities, material.operations)
        current = summarize(material.spec, material.operations, pack)
        proof = evidence.confirmation
        run = evidence.run
        tested = run.model_dump(
            include={"revision", "spec_digest", "operations_digest", "cases_digest", "results"}
        )
        if (
            evidence.release_id == record.id
            and evidence.release_digest == record.digest
            and evidence.workflow_id == record.workflow_id
            and evidence.version == record.version
            and evidence.revision == run.revision == proof.revision
            and proof.confirmed_by
            and run.spec_digest == digest(material.spec)
            and run.operations_digest
            == digest({key: op.model_dump() for key, op in material.operations.items()})
            and run.cases_digest == digest([case.model_dump() for case in evidence.cases])
            and proof.results_digest == run.results_digest == digest(tested)
            and proof.summary_digest == current.digest
            and evidence.summary == current
        ):
            return
    except (TypeError, ValueError):
        pass
    raise Denied(
        "type_summary_changed",
        "The confirmed summary or cases differ from this release. "
        "Confirm the corrected summary and submit a new version for independent activation.",
        409,
    )
