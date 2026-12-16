"""The transactional writer for Studio authority and its audit records."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .contracts import Denied, digest
from .interfaces.access import CallerKind

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

ActorKind = CallerKind
PRICING_V2_RUN = "pricing_v2_run"
PRICING_V2_RESULT = "pricing_v2_result"
PRICING_V2_AUTHORITY = frozenset({PRICING_V2_RUN, PRICING_V2_RESULT})
AUTHORITY_KINDS = (
    frozenset(
        {
            "operation",
            "operation_governance",
            "release",
            "release_governance",
            "activation_replay",
            "activation_replay_index",
            "logic_version",
            "logic_sharing",
            "logic_approval",
            "principal",
            "finance_grant",
            "finance_disposition",
            "review",
            "run",
            "calling_application",
            "scope_grant",
            "caller_block",
            "certification",
            "audit_acknowledgment",
        }
    )
    | PRICING_V2_AUTHORITY
)
GENESIS = "0" * 64
# Authority rows retention may remove, each with a signed proof under its retention event.
RETENTION_AUTHORITY_KINDS = frozenset({"run", "review"}) | PRICING_V2_AUTHORITY
ACCESS_AUDIT_ACTIONS = frozenset({"change_roles", "grant_scope", "share_rule"})
ADMIN_ACTIONS = frozenset(
    {
        "add_key",
        "remove_key",
        "start_resign",
        "end_resign",
        "start_upgrade",
        "end_upgrade",
        "acknowledge_alert",
        "reconcile_restore",
        "retention",
    }
)


def needs_authority(entry: dict[str, Any]) -> bool:
    return (
        entry["action"] not in ADMIN_ACTIONS
        and entry["kind"] != "legacy_audit"
        and entry.get("reconciliation") is None
    )


def journal_kind(entry: dict[str, Any]) -> str:
    # The authority chain includes access events alongside governance records.
    return "audit_access" if entry["action"] in ACCESS_AUDIT_ACTIONS else "security_audit"


def entry_id(sequence: int) -> str:
    return f"seq_{sequence:019d}"


def journal_identity(kind: str, key: str, entry: dict[str, Any]) -> int:
    """Bind an indexed position to the canonical ID and kind in the signed record."""
    sequence = entry.get("sequence")
    if (
        type(sequence) is not int
        or not 1 <= sequence <= 2**63 - 1
        or key != entry_id(sequence)
        or not isinstance(entry.get("action"), str)
        or journal_kind(entry) != kind
    ):
        raise Denied("integrity_failed", "Invalid audit journal identity.", 409)
    return sequence


def journal_tail(s: "WorkflowRuntime", team: str) -> dict[str, Any] | None:
    head = s.store.journal_head(team)
    if head is None:
        return None
    kind, key = head
    entry = s.get(kind, key, team)
    journal_identity(kind, key, entry)
    return entry


@dataclass(frozen=True)
class Change:
    kind: str
    key: str
    body: dict[str, Any]
    insert: bool = False


def authority(kind: str, body: dict[str, Any]) -> bool:
    if kind == "review":
        return body.get("decision") is not None
    if kind == "run":
        return body.get("result") is not None
    if kind == PRICING_V2_RUN:
        return body.get("decision") is not None or body.get("status") in ("approved", "returned")
    return kind in AUTHORITY_KINDS


def authority_digest(kind: str, body: dict[str, Any]) -> str:
    # Execution metadata may change independently of an already recorded result.
    return digest(body["result"] if kind == "run" else body)


def retention_proof(kind: str, key: str, sequence: int, row_digest: str) -> str:
    return digest(["studio.retention.authority.v1", kind, key, sequence, row_digest])


def write_document(
    s: "WorkflowRuntime",
    kind: str,
    key: str,
    team: str,
    body: Any,
    *,
    insert: bool = False,
    sequence: int = 0,
) -> None:
    with s.store.write() as tx:
        if insert:
            tx.insert(kind, key, team, body, sequence=sequence)
        else:
            tx.put(kind, key, team, body, sequence=sequence)


def put(s: "WorkflowRuntime", kind: str, key: str, team: str, body: Any) -> None:
    if kind == "principal":
        principal(s, team, "studio", key, body)
    else:
        write_document(s, kind, key, team, body)


def replay(s: "WorkflowRuntime", team: str, entry: dict[str, Any]) -> None:
    s._insert(journal_kind(entry), entry_id(entry["sequence"]), team, entry)


def drop_legacy_entry(s: "WorkflowRuntime", team: str, key: str) -> None:
    with s.store.write() as tx:
        tx.delete("security_audit", key, team)


def change(
    s: "WorkflowRuntime",
    team: str,
    actor: str,
    action: str,
    kind: str,
    target: str,
    content: str,
    *rows: Change,
    actor_kind: ActorKind = "person",
    packet_digest: str | None = None,
    request_id: str | None = None,
    removed_right: str | None = None,
    reconciliation: int | None = None,
    restored_range: tuple[int, int] | None = None,
    retention_proofs: list[str] | None = None,
    time: str | None = None,
    allow_blocked: bool = False,
    retired_from: str | None = None,
) -> dict[str, Any]:
    with s.joined():
        if not allow_blocked:
            require_decisions(s, team)
        tail = s.audit_chain.tail(team, allow_anchored_tail=action == "acknowledge_alert")
        sequence = tail["sequence"] + 1 if tail else 1
        entry: dict[str, Any] = {
            "sequence": sequence,
            "actor": actor,
            "actor_kind": actor_kind,
            "action": action,
            "kind": kind,
            "target": target,
            "digest": content,
            "time": time or s.clock(),
            "previous_hash": tail["hash"] if tail else GENESIS,
            "changes": [
                {"kind": row.kind, "id": row.key, "digest": authority_digest(row.kind, row.body)}
                for row in rows
            ],
        }
        for field, value in {
            "packet_digest": packet_digest,
            "request_id": request_id,
            "removed_right": removed_right,
            "reconciliation": reconciliation,
            "restored_range": restored_range,
            # The state a version was retired from: whether its waiting requests keep 14 days.
            "retired_from": retired_from,
            "retention_proofs": retention_proofs,
        }.items():
            if value is not None:
                entry[field] = value
        if not rows and needs_authority(entry):
            raise ValueError("An authority audit action needs its authority record.")
        entry["hash"] = digest(["studio.audit.v1", s._store_id, team, entry])
        # Keep the same insert seam as the existing governance rollback protections.
        s._insert(journal_kind(entry), entry_id(sequence), team, entry)
        for row in rows:
            if not authority(row.kind, row.body):
                raise ValueError("Recording needs an authority record.")
            write_document(
                s, row.kind, row.key, team, row.body, insert=row.insert, sequence=sequence
            )
        s.audit_chain.pending.add(team)
        return entry


def principal(
    s: "WorkflowRuntime",
    team: str,
    actor: str,
    subject: str,
    body: dict[str, Any],
    *,
    action: str = "change_roles",
    actor_kind: ActorKind = "system",
    removed_right: str | None = None,
    reconciliation: int | None = None,
) -> None:
    with s.joined():
        if action == "change_roles" and body == s.get("principal", subject, team, required=False):
            return
        change(
            s,
            team,
            actor,
            action,
            "principal",
            subject,
            digest(body),
            Change("principal", subject, body),
            actor_kind=actor_kind,
            removed_right=removed_right,
            reconciliation=reconciliation,
            allow_blocked=reconciliation is not None,
        )


def require_decisions(s: "WorkflowRuntime", team: str) -> None:
    if s.audit_chain.status(team) == "restore_required":
        raise Denied(
            "restore_reconciliation_required", "Reconcile the restored database first.", 409
        )
