"""Lane 7C's one path for writing authority records with their audit record.

Scope grants, calling-application registrations, blocks, the rights a sign-in stores and the
deployment's own rights all change who may do what, so each change is an authority record
written together with its audit record, in the caller's transaction. They are written here
and nowhere else in the lane. Lane 7E's recording code is the only writer of authority
records (AR-03), so this function hands the change to it: the audit record joins the chain,
carries the actor's kind, and is written in the same transaction as the rows.
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from . import recording
from .contracts import digest

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

ActorKind = recording.ActorKind
Row = tuple[str, str, dict[str, Any]]  # kind, key, body


def record(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    action: str,
    kind: str,
    key: str,
    body: dict[str, Any],
    *,
    also: Iterable[Row] = (),
    actor_kind: ActorKind = "person",
) -> None:
    """Write one authority record, and any rows the same change makes, with one audit record.

    Call inside a write transaction. `actor_kind` names who acted, for the audit record.
    """
    rows = [recording.Change(kind, key, body)]
    rows += [recording.Change(row_kind, row_key, row_body) for row_kind, row_key, row_body in also]
    recording.change(
        service, team, actor, action, kind, key, digest(body), *rows, actor_kind=actor_kind
    )
