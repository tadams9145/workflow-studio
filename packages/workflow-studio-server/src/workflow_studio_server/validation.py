"""The SDK and service share the same workflow validator.

The service passes the certified types it trusts at each entry point, and the rule versions
approved in the workspace, so every type refusal is made by the SDK and nowhere else.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.contracts import Denied, Issue, Node, Operation, Workflow, check_payload
from workflow_studio_sdk.validation import projection_fields
from workflow_studio_sdk.validation import validate as _validate


def validate(
    spec: Workflow,
    catalog: dict[str, Operation],
    *,
    types: Iterable[CertifiedType] = (),
    approved_rules: Mapping[tuple[str, int], str] | None = None,
) -> list[Issue]:
    """Validate a workflow as a graph and against the certified type that governs it."""
    return _validate(spec, catalog, types=types, approved_rules=approved_rules)


def check_projection(
    spec: Workflow, pinned: dict[str, Any], node: Node, fields: dict[str, Any]
) -> None:
    """Check the entire projected result before committing a receipt or review packet."""
    try:
        sources = {binding.source for binding in node.bindings.values()}
        catalog = {
            source.operation: Operation.model_validate(pinned[source.operation])
            for source in spec.nodes
            if source.id in sources and source.operation
        }
        check_payload(projection_fields(spec, catalog, node), fields)
    except (KeyError, ValueError):
        raise Denied(
            "invalid_projection", "The mapped result exceeds its schema or payload bounds.", 422
        ) from None
