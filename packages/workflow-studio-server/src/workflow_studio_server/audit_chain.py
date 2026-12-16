"""Verify the audit journal, maintain anchors and recover restrictions after restore."""

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING, Any

from . import recording
from .contracts import Denied, digest
from .store import StoreError
from .store.audit import AnchorConflict, AnchorStream, Entry, JournalReadError
from .store.journal import AuditRevision, JournalQueries

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

log = logging.getLogger(__name__)
Identity = tuple[str, str]
Authority = dict[Identity, tuple[Entry, str]]
JOURNAL_PAGE = 100
VERIFY_SECONDS = 3600
RETRY_SECONDS = 30
ANCHOR_ERRORS = (OSError, StoreError, AnchorConflict)
RESTRICTIONS = frozenset(
    {
        "quarantine",
        "suspend",
        "decline",
        "retire",
        "application_removed",
        "scope_removed",
        "caller_blocked",
        "revoke",
        "revoke_operation",
    }
)
OUTCOMES = frozenset({"review_decision", "save_result"})
GRANTS = frozenset(
    {
        "activate",
        "approve",
        "approve_rule",
        "register_operation",
        "register_rule",
        "publish",
        "restore",
        "application_registered",
        "application_changed",
        "scope_granted",
        "grant",
        "caller_unblocked",
        "certify",
        "share_rule",
    }
)
ACCESS_ACTION_ALIASES = {
    "remove_application": "application_removed",
    "remove_scope": "scope_removed",
    "block": "caller_blocked",
    "register_application": "application_registered",
    "change_application": "application_changed",
    "grant_scope": "scope_granted",
    "unblock": "caller_unblocked",
}
STATUS_BY_ACTION = {
    "quarantine": "quarantined",
    "suspend": "quarantined",
    "decline": "declined",
    "retire": "retired",
}


def _restore_action(entry: Entry) -> str:
    action: str = entry["action"]
    return ACCESS_ACTION_ALIASES.get(action, action)


class AuditFailure(ValueError):
    def __init__(self, reason: str, sequence: int = 0):
        self.reason = reason
        self.sequence = sequence


@dataclass
class _Projection:
    """Latest authority bindings and the still-consumable proofs of their deletion."""

    expected: Authority = field(default_factory=dict)
    removed: set[Identity] = field(default_factory=set)
    proofs: dict[str, Identity] = field(default_factory=dict)

    def copy(self) -> "_Projection":
        return _Projection(self.expected.copy(), self.removed.copy(), self.proofs.copy())

    def apply(self, entry: Entry) -> None:
        sequence = entry["sequence"]
        for row in entry["changes"]:
            identity = (row["kind"], row["id"])
            if identity in self.removed:
                raise AuditFailure("removed_authority_present", sequence)
            if row["kind"] in recording.RETENTION_AUTHORITY_KINDS:
                # A proof names exactly one signed revision. A superseded revision
                # can no longer authorize a deletion, even for the same object.
                if identity in self.expected:
                    old, old_digest = self.expected[identity]
                    del self.proofs[
                        recording.retention_proof(*identity, old["sequence"], old_digest)
                    ]
                token = recording.retention_proof(*identity, sequence, row["digest"])
                self.proofs[token] = identity
            self.expected[identity] = (entry, row["digest"])
        if "retention_proofs" in entry:
            self._retire(entry)

    def _retire(self, entry: Entry) -> None:
        proofs = entry["retention_proofs"]
        sequence = entry["sequence"]
        if (
            entry["action"] != "retention"
            or entry["kind"] != "retention"
            or entry["actor_kind"] != "system"
            or entry["actor"] != "studio"
            or entry["changes"]
            or not isinstance(proofs, list)
            or any(not isinstance(proof, str) for proof in proofs)
            or len(set(proofs)) != len(proofs)
        ):
            raise AuditFailure("retention_proof", sequence)
        for proof in proofs:
            identity = self.proofs.pop(proof, None)
            if identity is None:
                raise AuditFailure("retention_proof", sequence)
            del self.expected[identity]
            self.removed.add(identity)


_Checkpoint = tuple[int, str, _Projection]


@dataclass
class _Scan:
    """A private verification attempt. No report or checkpoint is public until fenced."""

    revision: AuditRevision
    observed: Entry | None
    previous: tuple[AuditRevision, _Checkpoint] | None = None
    checkpoint: _Checkpoint | None = None
    report: Entry | None = None


class AuditChain:
    def __init__(self, studio: "WorkflowRuntime", anchors: AnchorStream):
        self.studio = studio
        self.anchors = anchors
        self.pending: set[str] = set()
        self._retry_discovery = False
        self._heartbeats: set[str] = set()
        self._wake = threading.Event()
        self._delivery = threading.Lock()
        self.reports: dict[str, Entry] = {}
        self.anchor_failures = 0
        self._checkpoints: dict[str, _Checkpoint] = {}
        self._checkpoint_revisions: dict[str, AuditRevision] = {}
        self.retention_revisions: dict[str, tuple[AuditRevision, bool]] = {}
        self._retry_verification = False

    def teams(self) -> set[str]:
        s = self.studio
        teams = set(s.store.journal_teams())
        try:
            return teams | set(self.anchors.teams(s._store_id))
        except (OSError, StoreError):
            self._anchor_failed()
            return teams

    def tail(self, team: str, *, allow_anchored_tail: bool = False) -> Entry | None:
        s = self.studio
        try:
            return recording.journal_tail(s, team)
        except Denied:
            if allow_anchored_tail:
                head = s.store.journal_head(team)
                anchored = self.anchors.head(s._store_id, team)
                if head and anchored and recording.entry_id(anchored["sequence"]) == head[1]:
                    return anchored
            raise

    def iter_entries(self, team: str, after: int = 0, limit: int = -1) -> Iterator[Entry]:
        """Stream verified journal pages, exclusive of the caller's sequence cursor."""
        while limit:
            size = JOURNAL_PAGE if limit < 0 else min(limit, JOURNAL_PAGE)
            try:
                rows = self.studio.store.journal_range(
                    team, after=recording.entry_id(after), limit=size
                )
            except JournalReadError as error:
                raise AuditFailure("audit_record", error.sequence or after + 1) from None
            except Denied:
                raise AuditFailure("audit_record", after + 1) from None
            for kind, key, entry in rows:
                try:
                    number = recording.journal_identity(kind, key, entry)
                except Denied:
                    raise AuditFailure("audit_identity", after + 1) from None
                if number != after + 1:
                    raise AuditFailure("audit_link", after + 1)
                yield entry
                after = number
            if len(rows) < size:
                return
            if limit > 0:
                limit -= size

    def entries(self, team: str, after: int = 0, limit: int = -1) -> list[Entry]:
        """Compatibility list for bounded reads and callers explicitly asking for history."""
        return list(self.iter_entries(team, after, limit))

    def reverse_entries(self, team: str, before: int | None) -> Iterator[Entry]:
        ceiling = recording.entry_id(before) if before is not None else "seq`"
        while True:
            rows = self.studio.store.journal_range(
                team, before=ceiling, reverse=True, limit=JOURNAL_PAGE
            )
            for kind, key, entry in rows:
                recording.journal_identity(kind, key, entry)
                yield entry
                ceiling = key
            if len(rows) < JOURNAL_PAGE:
                return

    def _anchor_failed(self) -> None:
        self.anchor_failures += 1
        log.warning("studio.audit.anchor_delivery_failed", extra={"count": self.anchor_failures})

    def notify(self) -> None:
        """Wake the outward delivery worker after the store's outer commit."""
        if self.pending:
            self._wake.set()

    def flush(self, *, heartbeat: bool = False) -> None:
        """Deliver committed anchors in order, isolating a failure to its workspace."""
        s = self.studio
        with self._delivery:
            with s.lock:
                targets = set(self.pending)
                if heartbeat:
                    targets.update(s.store.journal_teams())
                    self._heartbeats.update(targets)
            if heartbeat or self._retry_discovery:
                try:
                    discovered = self.anchors.teams(s._store_id)
                    targets.update(discovered)
                    self._heartbeats.update(discovered)
                    self._retry_discovery = False
                except (Denied, KeyError, TypeError, ValueError, *ANCHOR_ERRORS):
                    self._retry_discovery = True
                    self._anchor_failed()
            for team in sorted(targets):
                if self.status(team) == "restore_required":
                    continue
                try:
                    self._deliver(team, heartbeat=team in self._heartbeats)
                except (Denied, KeyError, TypeError, ValueError, *ANCHOR_ERRORS):
                    # Startup discovers a committed outbox without any local notifications.
                    # Preserve both catch-up and heartbeat work for the 30-second retry.
                    with s.lock:
                        self.pending.add(team)
                    self._anchor_failed()
                else:
                    self._heartbeats.discard(team)

    def _deliver(self, team: str, *, heartbeat: bool) -> None:
        s = self.studio
        head = self.anchors.head(s._store_id, team)
        position = head["sequence"] if head else 0
        previous = head["hash"] if head else recording.GENESIS
        while True:
            with s.lock:
                batch = self.entries(team, position, JOURNAL_PAGE)
                if not batch:
                    # Remove only under the same lock as the empty read. A subsequent
                    # commit during the outward heartbeat will enqueue the team again.
                    self.pending.discard(team)
                    break
            for entry in batch:
                self._check_entry(team, entry, position + 1, previous)
                self.anchors.send(s._store_id, team, entry, s.clock())
                position, previous = entry["sequence"], entry["hash"]
        if heartbeat and head and position == head["sequence"]:
            self.anchors.send(s._store_id, team, head, s.clock())

    def _check_entry(self, team: str, entry: Entry, sequence: int, previous: str) -> None:
        content = {key: value for key, value in entry.items() if key != "hash"}
        if (
            entry["sequence"] != sequence
            or entry["previous_hash"] != previous
            or entry["hash"] != digest(["studio.audit.v1", self.studio._store_id, team, content])
            or (recording.needs_authority(entry) and not entry["changes"])
        ):
            raise AuditFailure("audit_link", sequence)

    def _check_projection(self, team: str, entry: Entry, body: Entry) -> None:
        if entry["action"] != "review_decision":
            return
        s = self.studio
        packet = body["packet"]
        if (
            entry["packet_digest"] != body["packet_digest"]
            or digest(packet) != entry["packet_digest"]
        ):
            raise AuditFailure("review_packet", entry["sequence"])
        for receipt, expected in packet["receipt_digests"].items():
            try:
                actual = digest(s.receipt(team, packet["run_id"], receipt))
            except Denied:
                raise AuditFailure("review_receipt", entry["sequence"]) from None
            if actual != expected:
                raise AuditFailure("review_receipt", entry["sequence"])

    def _check_pricing_v2(self, team: str, kind: str, key: str, entry: Entry, body: Entry) -> None:
        from .pricing_v2.packet import saved_result

        sequence = entry["sequence"]
        result_entry = kind == recording.PRICING_V2_RESULT
        try:
            run = (
                self.studio.get(recording.PRICING_V2_RUN, key, team, required=False)
                if result_entry
                else body
            )
            if run is None:
                raise AuditFailure("pricing_v2_decision", sequence)
            decision = run["decision"]
            packet = run["packet"]
            packet_digest = digest(
                {field: value for field, value in packet.items() if field != "digest"}
            )
            action = decision["action"]
            status = {"approve": "approved", "return": "returned"}[action]
            if (
                entry["kind"] != kind
                or entry["target"] != key
                or entry["request_id"] != key
                or run["id"] != key
                or entry["actor_kind"] != "person"
                or entry["actor"] != decision["reviewer"]
                or entry["time"] != decision["at"]
                or run["status"] != status
                or packet_digest != packet["digest"]
                or packet_digest != decision["packet_digest"]
                or packet_digest != entry["packet_digest"]
            ):
                raise AuditFailure("pricing_v2_decision", sequence)
            if result_entry:
                if (
                    entry["action"] != "save_result"
                    or action != "approve"
                    or entry["digest"] != digest(body)
                    or body != saved_result(packet)
                ):
                    raise AuditFailure("pricing_v2_result", sequence)
            else:
                if entry["action"] != "review_decision" or entry["digest"] != digest(decision):
                    raise AuditFailure("pricing_v2_decision", sequence)
                present = self.studio.get(recording.PRICING_V2_RESULT, key, team, required=False)
                if (present is not None) != (action == "approve"):
                    raise AuditFailure("pricing_v2_result", sequence)
        except (Denied, AttributeError, KeyError, TypeError):
            raise AuditFailure("pricing_v2_projection", sequence) from None

    def _authority_keys(self, team: str) -> Iterator[tuple[str, str]]:
        for kind in sorted(recording.AUTHORITY_KINDS):
            cursor = None
            while True:
                page = self.studio.store.list_page(kind, team, cursor=cursor)
                for key in page.keys:
                    yield kind, key
                cursor = page.cursor
                if cursor is None:
                    break

    def _authority_rows(
        self,
        team: str,
        expected: Authority,
        removed: set[tuple[str, str]],
    ) -> None:
        s = self.studio
        for kind, key in self._authority_keys(team):
            identity = (kind, key)
            if identity in removed:
                raise AuditFailure("removed_authority_present")
            pair = expected.pop(identity, None)
            try:
                signed = s.store.signed(kind, key, team)
                if signed is None:
                    raise AuditFailure(
                        "audit_without_authority", pair[0]["sequence"] if pair else 0
                    )
            except Denied:
                if pair is None and kind in {"run", "review"}:
                    # An unreadable draft is refused by normal reads. Published authority
                    # is independently identified by its journal entry.
                    continue
                raise AuditFailure(
                    "authority_signature", pair[0]["sequence"] if pair else 0
                ) from None
            body, _, audit_sequence = signed
            if pair is None:
                if recording.authority(kind, body):
                    if kind in recording.PRICING_V2_AUTHORITY and audit_sequence == 0:
                        raise AuditFailure("pricing_v2_unattested")
                    raise AuditFailure("authority_without_audit")
                continue
            entry, expected_digest = pair
            if audit_sequence != entry["sequence"] or expected_digest != recording.authority_digest(
                kind, body
            ):
                raise AuditFailure("authority_digest", entry["sequence"])
            if kind == "review":
                self._check_projection(team, entry, body)
            elif kind in recording.PRICING_V2_AUTHORITY:
                self._check_pricing_v2(team, kind, key, entry, body)
        if expected:
            raise AuditFailure(
                "audit_without_authority", next(iter(expected.values()))[0]["sequence"]
            )

    def retention_anchor_current(self, team: str) -> bool:
        """Recheck the independent head even if the local store has not changed."""
        try:
            head = self.anchors.head(self.studio._store_id, team)
            return head is None or self.entries(team, head["sequence"] - 1, 1) == [head]
        except (Denied, KeyError, TypeError, ValueError, *ANCHOR_ERRORS):
            return False

    def _revision(self, team: str) -> AuditRevision:
        store = self.studio.store
        if isinstance(store, JournalQueries):
            with self.studio.lock:
                current = store.retention_revision(team)
                if current is not None:
                    return current
        raise Denied("retention_writer_unavailable", "Verification needs its own transaction.", 409)

    def scans(
        self,
        team: str,
        *,
        incremental: bool = False,
        continuation: bool = False,
        requests: bool = False,
    ) -> Iterator[_Scan]:
        """Yield a checked view for the caller to fence under the writer lock.

        A concurrent append can reuse the verified prefix on the next attempt.
        A rewrite, deletion or external SQLite commit always discards that prefix.
        Never retry in a locked section or spin endlessly on a busy workspace.
        """
        previous = None
        with self.studio.lock:
            if incremental and team in self._checkpoint_revisions and self.status(team) == "ok":
                previous = (self._checkpoint_revisions[team], self._checkpoints[team])
        for _ in range(3):
            revision = self._revision(team)
            with self.studio.lock:
                cached = (
                    continuation
                    and self.status(team) == "ok"
                    and self.retention_revisions.get(team) == (revision, requests)
                )
                scan = _Scan(revision, self.reports.get(team), previous)
            if not (cached and self.retention_anchor_current(team)):
                scan.report = self.verify(team, cache=False, deferred=scan)
                if scan.checkpoint is not None:
                    previous = (scan.revision, scan.checkpoint)
            yield scan

    def scan_current(self, team: str, scan: _Scan) -> bool:
        # A concurrent verification can see a newer external restore hold
        # without any change to the local database. Never overwrite that report.
        return self.reports.get(team) == scan.observed and scan.revision == self._revision(team)

    def verify_current(
        self,
        team: str,
        *,
        incremental: bool = False,
        reauthorize: Callable[[], None] | None = None,
    ) -> Entry | None:
        """Publish a coherent report or defer after repeated concurrent changes.

        Operator requests always start from the beginning. Recheck the reader
        after each unlocked scan, before retrying or releasing any result.
        """
        for scan in self.scans(team, incremental=incremental):
            with self.studio.lock:
                if reauthorize is not None:
                    reauthorize()
                if not self.scan_current(team, scan):
                    continue
                assert scan.report is not None
                if scan.report["status"] == "ok" and scan.checkpoint is not None:
                    self._checkpoints[team] = scan.checkpoint
                    self._checkpoint_revisions[team] = scan.revision
                return self._report(team, scan.report)
        return None

    def verify(
        self,
        team: str,
        *,
        incremental: bool = False,
        cache: bool = True,
        deferred: _Scan | None = None,
    ) -> Entry:
        """Check the chain, reciprocal authority links, and its external checkpoint."""
        if deferred is not None:
            return self._verify(team, incremental=False, cache=False, scan=deferred)
        with self.studio.lock:
            return self._report(team, self._verify(team, incremental=incremental, cache=cache))

    def _verify(
        self, team: str, *, incremental: bool, cache: bool, scan: _Scan | None = None
    ) -> Entry:
        s = self.studio
        sequence = 0
        try:
            head = self.anchors.head(s._store_id, team)
            clean = (
                self._checkpoints.get(team) if incremental and self.status(team) == "ok" else None
            )
            if scan is not None:
                # Start the local check *after* the network wait. An unrelated
                # commit while monitoring replies cannot invalidate local work.
                scan.revision = self._revision(team)
                if scan.previous and scan.revision.extends(scan.previous[0]):
                    marker, clean = scan.previous
                    count = clean[0] + scan.revision.journal - marker.journal
                else:
                    count = s.store.journal_count(team)
                    after = self._revision(team)
                    if not after.extends(scan.revision) or after.journal != scan.revision.journal:
                        # The row count does not describe the original cut. The
                        # caller will discard this mixed attempt at its fence.
                        raise AuditFailure("audit_identity")
            else:
                count = s.store.journal_count(team)
            position, previous, verified = clean or (0, recording.GENESIS, _Projection())
            if count < position:
                raise AuditFailure("audit_identity")
            if position and scan is None:
                if s.store.journal_prefix_length(team, recording.entry_id(position)) != position:
                    raise AuditFailure("audit_identity", position)
                boundary = self.entries(team, position - 1, 1)
                if not boundary or boundary[0]["hash"] != previous:
                    raise AuditFailure("checkpoint_changed", position)
            projection = verified.copy()
            lost: list[tuple[int, int]] = []
            sequence = position
            anchored = head["sequence"] if head else 0
            local = None
            last_entry = None
            # Keep a small suffix in one read. Large journals are consumed one
            # bounded page at a time, retaining only the latest authority bindings.
            # Bound an optimistic pass to its starting sequence. A producer
            # continuously appending entries cannot make this traversal unbounded.
            limit = count - position if scan is not None else -1
            entries = (
                self.entries(team, position, limit)
                if count - position <= JOURNAL_PAGE
                else self.iter_entries(team, position, limit)
            )
            for sequence, entry in enumerate(entries, position + 1):
                self._check_entry(team, entry, sequence, previous)
                previous = entry["hash"]
                last_entry = entry
                if sequence == anchored:
                    local = entry
                if interval := entry.get("restored_range"):
                    if position:
                        if scan is not None:
                            scan.previous = None
                        return self._verify(team, incremental=False, cache=cache, scan=scan)
                    first, last = interval
                    if not 1 <= first <= last == sequence - 1:
                        raise AuditFailure("restore_range", sequence)
                    # A later restore can include an earlier reconciliation.
                    while lost and first <= lost[-1][1]:
                        first = min(first, lost.pop()[0])
                    lost.append((first, last))
                if not lost:
                    projection.apply(entry)
            if count != sequence:
                raise AuditFailure("audit_identity")
            if lost:
                # Replayed records are historical witnesses, not new authority.
                # Rebuild only after a restore, skipping compact intervals instead
                # of allocating one element for every sequence that was lost.
                projection = _Projection()
                intervals = iter(lost)
                span = next(intervals, None)
                history = (
                    entries if isinstance(entries, list) else self.iter_entries(team, limit=limit)
                )
                for change in history:
                    if span and change["sequence"] > span[1]:
                        span = next(intervals, None)
                    if span is None or change["sequence"] < span[0]:
                        projection.apply(change)
            if scan is not None:
                # This prefix is private until the authority round-trip and the
                # external anchor agree at the same revision. It can be extended
                # cheaply if an append races the authority reads below.
                scan.checkpoint = (sequence, previous, projection)
            self._authority_rows(team, projection.expected.copy(), projection.removed)
            if head:
                # Compare the common head even if a restore cut the tail.
                shared = min(sequence, anchored)
                if shared:
                    witness = (
                        head
                        if shared == anchored
                        else self.anchors.after(s._store_id, team, shared - 1, 1)[0]
                    )
                    if shared <= position:
                        local = next(iter(self.entries(team, shared - 1, 1)), None)
                    elif shared == sequence:
                        local = last_entry
                    if local is None or witness != local:
                        raise AuditFailure("anchor_conflict", shared)
                if anchored > sequence:
                    result = {
                        "status": "restore_required",
                        "sequence": sequence,
                        "anchored": anchored,
                    }
                    return result
            if cache:
                self._checkpoints[team] = (sequence, previous, projection)
                self._checkpoint_revisions.pop(team, None)
            result = {"status": "ok", "sequence": sequence}
        except AuditFailure as error:
            result = {
                "status": "integrity_failed",
                "sequence": error.sequence,
                "reason": error.reason,
            }
        except AnchorConflict:
            result = {
                "status": "integrity_failed",
                "sequence": sequence,
                "reason": "anchor_conflict",
            }
        except (OSError, StoreError):
            result = {"status": "anchor_unavailable", "sequence": sequence}
        except (Denied, KeyError, ValueError, TypeError, IndexError, RecursionError):
            result = {
                "status": "integrity_failed",
                "sequence": sequence,
                "reason": "unreadable_record",
            }
        return result

    def confirm_retention(self, team: str, result: Entry) -> None:
        """Publish only a report known to describe the current store revision."""
        self._report(team, result)
        if result["status"] != "ok":
            raise Denied(
                "retention_audit_unverified", "Retention requires a verified audit chain.", 409
            )

    def _report(self, team: str, result: Entry) -> Entry:
        if result["status"] != "ok" and self.reports.get(team) != result:
            log.warning(
                "studio.audit.%s", result["status"], extra={"audit_sequence": result["sequence"]}
            )
        self.reports[team] = result
        if result["status"] != "ok":
            self._checkpoints.pop(team, None)
            self._checkpoint_revisions.pop(team, None)
            self.retention_revisions.pop(team, None)
        return result

    def status(self, team: str) -> str:
        return str(self.reports.get(team, {}).get("status", "ok"))

    def _acknowledged(self, team: str) -> bool:
        if self.status(team) != "integrity_failed":
            return False
        try:
            acknowledgment = self.studio.get("audit_acknowledgment", "head", team, required=False)
            return bool(acknowledgment and acknowledgment["digest"] == digest(self.reports[team]))
        except (Denied, KeyError):
            return False

    def require_writer(self, team: str) -> None:
        recording.require_decisions(self.studio, team)
        if self.status(team) == "integrity_failed" and not self._acknowledged(team):
            raise Denied(
                "audit_alert_pending", "A release owner must acknowledge the audit alert.", 409
            )

    def acknowledge(self, team: str, actor: str, *, authorized: bool = False) -> Entry:
        from . import reviews

        s = self.studio
        with s.joined():
            if not authorized:
                reviews.authorize(s, team, actor, "manage_releases")
            result = self.verify(team)
            if result["status"] != "integrity_failed":
                raise Denied(
                    "audit_alert_unavailable", "There is no integrity alert to acknowledge.", 409
                )
            if self._acknowledged(team):
                return result
            alert = digest(result)
            recording.change(
                s,
                team,
                actor,
                "acknowledge_alert",
                "audit",
                "integrity_alert",
                alert,
                recording.Change("audit_acknowledgment", "head", {"digest": alert}),
                allow_blocked=True,
            )
            return result

    def reconcile(self, team: str, actor: str, *, authorized: bool = False) -> Entry:
        from . import finance, reviews

        s = self.studio
        with s.lock:
            if not authorized:
                reviews.authorize(s, team, actor, "manage_releases")
            verification = self.verify(team)
            if verification["status"] == "ok":
                for event in self.reverse_entries(team, None):
                    if interval := event.get("restored_range"):
                        first, last = interval
                        return self._restore_report(
                            event["sequence"], self.entries(team, first - 1, last - first + 1)
                        )
            if verification["status"] != "restore_required":
                raise Denied("restore_unavailable", "No verified restore gap is available.", 409)
            first = verification["sequence"] + 1
            last = verification["anchored"]
            tail = self.tail(team)
            previous = tail["hash"] if tail else recording.GENESIS
            try:
                # The response contract lists every lost change. Read and validate
                # bounded pages before starting the atomic replay.
                lost = []
                position = first - 1
                while True:
                    page = self.anchors.after(s._store_id, team, position, JOURNAL_PAGE)
                    for entry in page:
                        self._check_entry(team, entry, position + 1, previous)
                        position += 1
                        previous = entry["hash"]
                    lost.extend(page)
                    if position > last or len(page) < JOURNAL_PAGE:
                        break
                if position != last:
                    raise AuditFailure("restore_anchors_incomplete", first)
            except (KeyError, TypeError, ValueError, OSError, StoreError):
                raise Denied(
                    "restore_anchors_invalid", "The restore anchors cannot be verified.", 409
                ) from None

            with finance.transaction(s):
                for entry in lost:
                    recording.replay(s, team, entry)
                event = recording.change(
                    s,
                    team,
                    actor,
                    "reconcile_restore",
                    "audit",
                    "restore",
                    digest(lost),
                    restored_range=(first, last),
                    allow_blocked=True,
                )
                for entry in lost:
                    if _restore_action(entry) in RESTRICTIONS:
                        self._restrict(team, actor, entry, event["sequence"])
                result = self.verify(team, cache=False)
                # Keep the restore hold until SQLite has committed the entire reconciliation.
                self.reports[team] = verification
                if result["status"] != "ok":
                    raise Denied(
                        "restore_verification_failed",
                        "Reconciliation could not verify the result.",
                        409,
                    )
            self._report(team, result)
            self.notify()
            return self._restore_report(event["sequence"], lost)

    @staticmethod
    def _restore_report(sequence: int, lost: list[Entry]) -> Entry:
        return {
            "sequence": sequence,
            "lost": lost,
            "restrictions": [entry for entry in lost if _restore_action(entry) in RESTRICTIONS],
            "grants": [entry for entry in lost if _restore_action(entry) in GRANTS],
            "outcomes": [entry for entry in lost if entry["action"] in OUTCOMES],
        }

    def _restrict(self, team: str, actor: str, entry: Entry, reconciliation: int) -> None:
        from . import callers, scope_grants
        from .authority import Row

        s = self.studio
        kind, target, action = entry["kind"], entry["target"], _restore_action(entry)
        body = s.get(kind, target, team, required=False)
        dependent: list[Row] = []
        update: dict[str, Any] | None = None
        retired_from: str | None = None
        if kind == "release_governance" and action in STATUS_BY_ACTION:
            if body is not None:
                update = {
                    **body,
                    "status": STATUS_BY_ACTION[action],
                    "changed_by": actor,
                    "changed_at": s.clock(),
                }
                if action == "retire":
                    # Keep the original window and state from the authenticated entry.
                    retired_from = self._retired_from(team, entry)
                    update.update(
                        changed_by=entry["actor"],
                        changed_at=entry["time"],
                        retired_from=retired_from,
                    )
        elif kind == "operation" and action == "revoke_operation":
            if body is not None:
                update = {**body, "status": "draft"}
        elif kind == "principal" and action == "revoke" and entry.get("removed_right"):
            if body is not None:
                update = {
                    **body,
                    "permissions": sorted(set(body["permissions"]) - {entry["removed_right"]}),
                }
        elif kind == callers.APPLICATION and action == "application_removed":
            if body is not None and "enabled" in body:
                update = {**body, "enabled": False, "workflow_ids": []}
            else:
                update = callers.application_record(s, actor, target, None)
        elif kind == scope_grants.KIND and action == "scope_removed":
            update, dependent = scope_grants.removal_records(s, team, actor, target, body)
        elif kind == callers.BLOCK and action == "caller_blocked":
            update, dependent = callers.block_records(s, team, actor, target, True)
        elif kind == "principal" and entry["action"] == "block":
            if body is not None:
                update = {**body, "enabled": False}
        else:
            raise Denied(
                "restore_restriction_unknown", "A lost restriction needs a matching recorder.", 409
            )
        rows = [] if update is None else [(kind, target, update)]
        rows.extend(dependent)
        recording.change(
            s,
            team,
            actor,
            entry["action"],
            kind,
            target,
            digest(update) if update else entry["digest"],
            *(recording.Change(*row) for row in rows),
            removed_right=entry.get("removed_right"),
            reconciliation=reconciliation,
            allow_blocked=True,
            retired_from=retired_from,
        )

    def _retired_from(self, team: str, entry: Entry) -> str:
        """The state a lost retirement left: as recorded, or read from the chain before it.

        An entry written before the field existed is read conservatively: only an activation
        recorded as the version's last change before the retirement counts as active. Anything
        else, or no evidence at all, counts as suspended, which closes waiting requests at once.
        """
        recorded = entry.get("retired_from")
        if recorded in ("active", "quarantined"):
            return str(recorded)
        moves = {"activate", "quarantine", "suspend", "restore", "decline", "retire", "publish"}
        for earlier in self.reverse_entries(team, entry["sequence"]):
            if earlier.get("kind") != "release_governance" and earlier.get("action") != "publish":
                continue
            if earlier.get("target") != entry["target"] or earlier.get("action") not in moves:
                continue
            return "active" if earlier["action"] == "activate" else "quarantined"
        return "quarantined"

    def tick(self, *, incremental: bool = False) -> None:
        self._retry_verification = False
        try:
            for team in sorted(self.teams()):
                if self.verify_current(team, incremental=incremental) is None:
                    # Do not replace a prior alert with an unverified answer.
                    # Startup must establish a coherent view before serving.
                    if not incremental:
                        raise Denied("audit_unverified", "The audit changed during startup.", 409)
                    self._retry_verification = True
        except (OSError, StoreError):
            self._retry_verification = True
            self._anchor_failed()
            return
        self.flush(heartbeat=True)

    @contextmanager
    def maintenance(self) -> Iterator[None]:
        stop = threading.Event()

        def work() -> None:
            next_verification = monotonic() + VERIFY_SECONDS
            while not stop.is_set():
                self._wake.wait(RETRY_SECONDS)
                self._wake.clear()
                if stop.is_set():
                    break
                if monotonic() >= next_verification:
                    self.tick(incremental=True)
                    next_verification = monotonic() + (
                        RETRY_SECONDS if self._retry_verification else VERIFY_SECONDS
                    )
                else:
                    self.flush()

        worker = threading.Thread(target=work, name="studio-audit-maintenance")
        worker.start()
        try:
            yield
        finally:
            stop.set()
            self._wake.set()
            worker.join()

    def retirement_status(self) -> dict[str, str]:
        s = self.studio
        with s.lock:
            state = s.get("signing_ring", "root", "_store", required=False)
            if not state or state.get("resigning"):
                return {}
            in_use = set()
            for _, _, _, signature in s.store.rows():
                if signature.startswith("hmac-sha256-v1:"):
                    return {}
                parts = signature.split(":")
                if len(parts) == 4 and parts[0] == "hmac-sha256-v2":
                    in_use.add(parts[1])
            return {
                key: date
                for key, date in state.get("zero_since", {}).items()
                if key not in in_use and key in s._ring.keys
            }

    def resign(self, batch_size: int = 100) -> int:
        from .audit_rotation import resign

        return resign(self.studio, batch_size)

    def bootstrap(self) -> None:
        """Backfill signed pre-chain stores once, before normal writes."""
        from .audit_rotation import bootstrap

        bootstrap(self.studio)
