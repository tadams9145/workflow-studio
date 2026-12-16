"""Audited migration and re-signing tasks for the Studio writer."""

from typing import TYPE_CHECKING

from . import recording
from .contracts import digest

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime


def bootstrap(s: "WorkflowRuntime") -> None:
    if s.get("audit_format", "root", "_store", required=False):
        return
    if s.audit_chain.anchors.teams(s._store_id):
        # A backup from before the migration cannot seed fresh authority over existing anchors.
        return
    with s.joined():
        old_audit = [(kind, key, team) for kind, key, team, _ in s.store.rows("security_audit")]
        authority = [
            (kind, key, team)
            for kind, key, team, _ in s.store.rows()
            # Older pricing v2 outcomes lack contemporaneous audit records.
            if kind in recording.AUTHORITY_KINDS - recording.PRICING_V2_AUTHORITY
        ]
        teams = {team for _, _, team in old_audit + authority}
        for _, identity, team in old_audit:
            old = s.get("security_audit", identity, team)
            recording.change(
                s,
                team,
                old["actor"],
                old["action"],
                "legacy_audit",
                old["target"],
                old["digest"],
                time=old["time"],
            )
            recording.drop_legacy_entry(s, team, identity)
        for team in sorted(teams):
            recording.change(
                s,
                team,
                "studio",
                "start_upgrade",
                "store",
                "audit_format",
                digest(1),
                actor_kind="system",
            )
        for kind, key, team in authority:
            body = s.get(kind, key, team)
            if not recording.authority(kind, body):
                continue
            action, request_id, packet_digest = "upgrade_authority", None, None
            if kind == "review":
                action = "review_decision"
                request_id = body["packet"]["run_id"]
                packet_digest = body["packet_digest"]
            elif kind == "run":
                action, request_id = "save_result", key
            recording.change(
                s,
                team,
                "studio",
                action,
                kind,
                key,
                recording.authority_digest(kind, body),
                recording.Change(kind, key, body),
                actor_kind="system",
                request_id=request_id,
                packet_digest=packet_digest,
            )
        recording.write_document(s, "audit_format", "root", "_store", {"version": 1})
        for team in sorted(teams):
            recording.change(
                s,
                team,
                "studio",
                "end_upgrade",
                "store",
                "audit_format",
                digest(1),
                actor_kind="system",
            )


def resign(s: "WorkflowRuntime", batch_size: int) -> int:
    if not 1 <= batch_size <= 1000:
        raise ValueError("The re-sign batch must contain 1 to 1000 rows.")
    with s.lock:
        if any(s.audit_chain.status(team) != "ok" for team in s.audit_chain.teams()):
            return 0
        current = s._ring.current
        known = frozenset(s._ring.keys)
        previous = s.get("signing_ring", "root", "_store", required=False)
        prior_keys = set(previous["keys"]) if previous else known
        zero_since = dict(previous.get("zero_since", {})) if previous else {}
        running = bool(previous and previous.get("resigning"))
        same_ring = previous and previous["current"] == current and prior_keys == known
        if same_ring and not running:
            return 0
        active = f"hmac-sha256-v2:{current}:"
        older = [
            (kind, key, team)
            for kind, key, team, signature in s.store.rows()
            if signature.startswith(("hmac-sha256-v1:", "hmac-sha256-v2:"))
            and not signature.startswith(active)
        ]
        needs_resign = bool(older)
        team = "lab"
        with s.joined():
            for action, keys in (
                ("add_key", known - prior_keys),
                ("remove_key", prior_keys - known),
            ):
                for key in sorted(keys):
                    recording.change(
                        s, team, "studio", action, "key_ring", key, digest(key), actor_kind="system"
                    )
            if not running and needs_resign:
                recording.change(
                    s,
                    team,
                    "studio",
                    "start_resign",
                    "key_ring",
                    current,
                    digest(sorted(known)),
                    actor_kind="system",
                )
            recording.write_document(
                s,
                "signing_ring",
                "root",
                "_store",
                {
                    "keys": sorted(known),
                    "current": current,
                    "zero_since": {
                        key: time
                        for key, time in zero_since.items()
                        if key in known and key != current
                    },
                    "resigning": bool(needs_resign or running),
                },
            )
        count = 0
        for offset in range(0, len(older), batch_size):
            with s.store.write() as tx:
                for kind, key, team in older[offset : offset + batch_size]:
                    signed = s.store.signed(kind, key, team)
                    if signed is not None:
                        body, _, sequence = signed
                        tx.put(kind, key, team, body, sequence=sequence)
                        count += 1
        with s.joined():
            record = s.get("signing_ring", "root", "_store")
            for key in known - {current}:
                record["zero_since"].setdefault(key, s.clock())
            if record["resigning"]:
                recording.change(
                    s,
                    team,
                    "studio",
                    "end_resign",
                    "key_ring",
                    current,
                    digest(sorted(known)),
                    actor_kind="system",
                )
                record["resigning"] = False
            recording.write_document(s, "signing_ring", "root", "_store", record)
        return count
