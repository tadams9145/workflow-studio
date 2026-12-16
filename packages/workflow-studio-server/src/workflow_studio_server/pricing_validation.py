"""Server-side type check for the pricing review.

The original Finance workflow is pinned with its block IDs. The canvas creates random
IDs, so the demo's copy is pinned by structure instead: block kinds, operations, inputs
and connections must fit the type, whatever the blocks are called. Every refusal names
the block by its label, the rule it broke and one way to fix it.
"""

from typing import Any

from . import finance_domain, pricing_demo
from .contracts import Issue, Node, Workflow

# Role name -> the block's ID in the packaged blueprint.
_BLUEPRINT_IDS = {
    "condition": "opa",
    "in_flight": "opa-in-flight",
    "rules": "assess",
    "summary": "summary",
    "review": "review",
    "save": "publish",
}
_PLAIN = {
    "condition": "Condition",
    "in_flight": "In-flight check",
    "rules": "Finance rules",
    "summary": "AI summary",
    "review": "Review",
    "save": "Save result",
}
_OPERATION_ROLES = {
    finance_domain.OPA_OPERATION: "in_flight",
    finance_domain.ASSESS_OPERATION: "rules",
    pricing_demo.MODEL_OPERATION: "summary",
}
_KIND_ROLES = {"condition": "condition", "review": "review", "publish": "save"}
_REQUIRED = ("condition", "in_flight", "rules", "review", "save")
_CONNECT = {
    "condition": "Connect its Yes exit to the In-flight check and its No exit to the Finance rules.",
    "in_flight": "Connect it to the Finance rules only.",
    "rules": "Connect it to the AI summary, or straight to the Review when there is no AI summary.",
    "summary": "Connect it to the Review only.",
    "review": "Connect its Approved exit to the Save result only.",
    "save": "Remove the connections that leave it, because a saved result ends the workflow.",
}
_DRAFT_TARGET = {
    "condition": "decide a condition",
    "in_flight": "feed the in-flight check",
    "rules": "feed the Finance rules",
    "summary": "feed another AI summary",
    "review": "be mapped into the review as a fact",
    "save": "be saved in the result",
}


def applies(spec: Workflow) -> bool:
    return spec.id == pricing_demo.WORKFLOW_ID


def _role(node: Node) -> str | None:
    if node.kind == "operation":
        return _OPERATION_ROLES.get(node.operation or "")
    return _KIND_ROLES.get(node.kind)


def _settings(node: Node, names: dict[str, str]) -> dict[str, Any]:
    """The part of a block that decides what it reads and does, with sources renamed."""
    return {
        "kind": node.kind,
        "operation": node.operation,
        "equals": node.equals,
        "reviewed": node.review is not None,
        # Child and extension pins no longer exist (BU-06); their places keep these digests.
        "pins": [node.logic is not None, False, False],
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
    seen, pending = set(), [start]
    while pending:
        current = pending.pop()
        if current == goal:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(edge.target for edge in spec.edges if edge.source == current)
    return False


def _assigned(spec: Workflow) -> tuple[dict[str, Node], list[Issue]]:
    roles: dict[str, Node] = {}
    issues: list[Issue] = []
    for node in spec.nodes:
        role = _role(node)
        if node.kind == "logic":
            issues.append(
                Issue(
                    code="pricing_block_forbidden",
                    message=(
                        f"'{node.label}' is a custom block. A pricing review accepts only the "
                        "Condition, the approved operations, the Review and the Save result. "
                        "Remove this block."
                    ),
                    node_id=node.id,
                )
            )
        elif role is None:
            issues.append(
                Issue(
                    code="pricing_operation_forbidden",
                    message=(
                        f"'{node.label}' uses an operation that is not part of a pricing review. "
                        "Replace it with the In-flight check, the Finance rules or the AI summary."
                    ),
                    node_id=node.id,
                )
            )
        elif role in roles:
            issues.append(
                Issue(
                    code="pricing_block_duplicate",
                    message=(
                        f"'{node.label}' is a second {_PLAIN[role]} block. A pricing review has "
                        "exactly one. Remove this block."
                    ),
                    node_id=node.id,
                )
            )
        else:
            roles[role] = node
    for role in _REQUIRED:
        if role not in roles:
            issues.append(
                Issue(
                    code="pricing_block_missing",
                    message=(
                        f"This pricing review has no {_PLAIN[role]} block. Every pricing review "
                        f"needs one. Add the {_PLAIN[role]} block and connect it."
                    ),
                )
            )
    return roles, issues


def _blueprint(with_summary: bool) -> Workflow:
    return pricing_demo.workflow(include_summary=with_summary)


def canonical(spec: Workflow) -> dict[str, Any]:
    """Describe the review independently of block IDs, order, labels, positions and timing."""
    roles, _ = _assigned(spec)
    names = {node.id: _BLUEPRINT_IDS[role] for role, node in roles.items()}
    return {
        "id": spec.id,
        "schema_version": spec.schema_version,
        "inputs": [field.model_dump() for field in spec.inputs],
        "dependencies": [
            sorted(spec.logic_definitions),
            [],  # child releases, removed (BU-06)
            [],  # extensions, removed (BU-06)
        ],
        "nodes": sorted(
            (names.get(node.id, node.id), _settings(node, names)) for node in spec.nodes
        ),
        "edges": sorted(
            (names.get(edge.source, edge.source), edge.port, names.get(edge.target, edge.target))
            for edge in spec.edges
        ),
    }


def structure(spec: Workflow) -> list[Issue]:
    """Return every way this workflow departs from the pricing-review type."""
    roles, issues = _assigned(spec)
    expected = _blueprint("summary" in roles)
    blueprint = {node.id: node for node in expected.nodes}
    names = {node.id: _BLUEPRINT_IDS[role] for role, node in roles.items()}
    summary = roles.get("summary")
    if spec.inputs != expected.inputs or spec.schema_version != expected.schema_version:
        issues.append(
            Issue(
                code="pricing_inputs",
                message=(
                    "The request fields of this workflow are not the pricing-review request "
                    "fields. Choose the pricing-review type again to restore them."
                ),
            )
        )
    for node in spec.nodes:
        role = next((name for name, owner in roles.items() if owner is node), None)
        drafted = [
            field
            for field, binding in node.bindings.items()
            if summary is not None and binding.source == summary.id
        ]
        for field in drafted:
            issues.append(
                Issue(
                    code="draft_authority",
                    message=(
                        f"'{node.label}' reads the AI summary. An AI draft is shown to the "
                        f"reviewer as a labelled draft and may not "
                        f"{_DRAFT_TARGET.get(role or '', 'feed another block')}. "
                        "Disconnect the AI summary from this block."
                    ),
                    node_id=node.id,
                    field=field,
                )
            )
        if role is None:
            continue
        model = blueprint[_BLUEPRINT_IDS[role]]
        if not drafted and _settings(node, names) != _settings(model, {}):
            issues.append(
                Issue(
                    code="pricing_block_settings",
                    message=(
                        f"'{node.label}' does not use the pricing-review settings of the "
                        f"{_PLAIN[role]} block. Replace it with a new {_PLAIN[role]} block "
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
                    f"'{node.label}' connects back to an earlier block. A pricing review runs "
                    "each block once, so loops are not allowed. Remove that connection."
                )
            else:
                message = (
                    f"'{node.label}' is not connected the way a pricing review requires. "
                    f"{_CONNECT[role]}"
                )
            if role == "summary":
                message += (
                    " Only the reviewer may see the AI draft. It cannot decide a route "
                    "or enter the saved result. Connect the AI summary to Review."
                )
            issues.append(
                Issue(
                    code="cycle" if loops else "pricing_connection",
                    message=message,
                    node_id=node.id,
                )
            )
    if not issues and canonical(spec) != canonical(expected):
        issues.append(
            Issue(
                code="pricing_structure",
                message=(
                    "This workflow does not match the pricing-review type. Choose the "
                    "pricing-review type again and rebuild it from the palette."
                ),
            )
        )
    return issues


def pinned(spec: Workflow) -> bool:
    """True only for a structurally exact pricing review, with or without its AI summary."""
    return applies(spec) and not structure(spec)
