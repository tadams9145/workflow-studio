"""Who sees a request's content (``06-SPECS.md`` section 14, ID-14; lane 9H).

Content is request content, a review packet, evidence, an AI draft, an attachment or a saved
result. It is allowed for the submitter, a holder of ``review`` and a holder of
``read_evidence``, and only within the reader's scope for that type. Everyone else with
``read`` gets the run without content. Every allowed read writes an access record.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from .access import Caller, ScopeGrant, scope_covers

ContentKind = Literal["request", "packet", "evidence", "draft", "attachment", "result"]

CONTENT_NOT_PERMITTED = "content_not_permitted"


@dataclass(frozen=True)
class RequestOwnership:
    type_id: str
    submitter: str  # object ID of the person or application that submitted
    scope_value: str | None  # None for a type with no scope kind


def may_read_content(
    caller: Caller, request: RequestOwnership, grants: Iterable[ScopeGrant]
) -> bool:
    entitled = (
        caller.object_id == request.submitter
        or "review" in caller.rights
        or "read_evidence" in caller.rights
    )
    if not entitled:
        return False
    if request.scope_value is None:
        return True
    return scope_covers(grants, caller.object_id, request.type_id, request.scope_value)


@dataclass(frozen=True)
class AccessRecord:
    """A business record, not an audit-chain record (OBS-6)."""

    reader: str
    request_id: str
    content: ContentKind
    read_at: str
