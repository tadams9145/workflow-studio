"""Durable application intents and local effects, independent of Studio storage."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from workflow_studio_sdk import (
    DecisionRequest,
    EventPage,
    ReleaseContract,
    ReviewRecord,
    compare_releases,
)

from .web import DeskError, unavailable


def now() -> str:
    return datetime.now(UTC).isoformat()


def encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Store:
    def __init__(
        self,
        path: str | Path,
        contract: ReleaseContract,
        *,
        adopt_release: bool = False,
        acknowledge_behavior_change: bool = False,
    ) -> None:
        self.path = Path(path)
        release = contract.release
        self.configured_release = (release.id, release.digest)
        self.team = release.material.team
        with self.write() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS desk_release "
                "(singleton INTEGER PRIMARY KEY CHECK (singleton = 1), id TEXT, digest TEXT)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS desk_releases (
                    id TEXT PRIMARY KEY, digest TEXT NOT NULL, team TEXT NOT NULL,
                    contract TEXT NOT NULL
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS assessments (
                    id TEXT PRIMARY KEY, team TEXT NOT NULL, subject TEXT NOT NULL,
                    request_key TEXT NOT NULL, inputs TEXT NOT NULL, supersedes TEXT,
                    created_at TEXT NOT NULL, intent_state TEXT NOT NULL,
                    run_id TEXT, error TEXT, cursor TEXT, has_more INTEGER NOT NULL DEFAULT 0,
                    reconciliation_required INTEGER NOT NULL DEFAULT 0, snapshot TEXT,
                    cursor_sequence INTEGER, last_observed_status TEXT,
                    last_observed_review_status TEXT, observation_started TEXT,
                    UNIQUE (team, request_key), UNIQUE (team, run_id)
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS decisions (
                    assessment_id TEXT NOT NULL REFERENCES assessments(id),
                    review_id TEXT NOT NULL, request_key TEXT NOT NULL, subject TEXT NOT NULL,
                    packet_digest TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL,
                    created_at TEXT NOT NULL, intent_state TEXT NOT NULL, error TEXT,
                    PRIMARY KEY (assessment_id, request_key)
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS events (
                    assessment_id TEXT NOT NULL REFERENCES assessments(id),
                    event_id TEXT NOT NULL, sequence INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY (assessment_id, event_id), UNIQUE (assessment_id, sequence)
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS handoffs (
                    assessment_id TEXT NOT NULL REFERENCES assessments(id),
                    team TEXT NOT NULL, run_id TEXT NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY (team, run_id), UNIQUE (assessment_id)
                )
                """)

            self._configure_release(db, contract, adopt_release, acknowledge_behavior_change)

    def _configure_release(
        self,
        db: sqlite3.Connection,
        contract: ReleaseContract,
        adopt_release: bool,
        acknowledge_behavior_change: bool,
    ) -> None:
        saved = db.execute("SELECT id, digest FROM desk_release WHERE singleton=1").fetchone()
        columns = {row["name"] for row in db.execute("PRAGMA table_info(assessments)")}
        if "release_id" not in columns:
            if saved is not None and tuple(saved) != self.configured_release:
                raise ValueError("Open the legacy desk database with its original pinned release.")
            if saved is None and db.execute("SELECT 1 FROM assessments LIMIT 1").fetchone():
                raise ValueError("The desk database is missing its original pinned release.")
            self._retain(db, contract)
            db.execute(
                "ALTER TABLE assessments ADD COLUMN release_id TEXT REFERENCES desk_releases(id)"
            )
            db.execute("ALTER TABLE assessments ADD COLUMN release_digest TEXT")
            db.execute(
                "UPDATE assessments SET release_id=?,release_digest=?", self.configured_release
            )
            db.execute("""
                CREATE TRIGGER assessment_release_required BEFORE INSERT ON assessments
                WHEN NOT EXISTS (
                    SELECT 1 FROM desk_releases WHERE id=NEW.release_id AND digest=NEW.release_digest
                )
                BEGIN SELECT RAISE(ABORT, 'Assessment requires a retained release'); END
                """)
            db.execute("""
                CREATE TRIGGER assessment_release_immutable
                BEFORE UPDATE OF release_id,release_digest ON assessments
                WHEN OLD.release_id IS NOT NEW.release_id OR OLD.release_digest IS NOT NEW.release_digest
                BEGIN SELECT RAISE(ABORT, 'Assessment release is immutable'); END
                """)
            if saved is None:
                db.execute("INSERT INTO desk_release VALUES (1, ?, ?)", self.configured_release)
            return
        if saved is None:
            raise ValueError("The desk database is missing its active release.")
        current = self._load_retained(db, saved["id"], saved["digest"])
        if current.release.workflow_id != contract.release.workflow_id:
            raise ValueError("Use a separate desk database for a different workflow.")
        if tuple(saved) == self.configured_release:
            self._retain(db, contract)
            return
        if not adopt_release:
            raise ValueError("Use the pinned release or explicitly adopt the candidate release.")
        status = compare_releases(current, contract).status
        if status == "breaking":
            raise ValueError("The candidate release has breaking changes.")
        if status == "review_required" and not acknowledge_behavior_change:
            raise ValueError(
                "Acknowledge the candidate release's behavior changes before adopting it."
            )
        self._retain(db, contract)
        db.execute(
            "UPDATE desk_release SET id=?,digest=? WHERE singleton=1", self.configured_release
        )

    @staticmethod
    def _retain(db: sqlite3.Connection, contract: ReleaseContract) -> None:
        release = contract.release
        content = contract.dumps()
        existing = db.execute(
            "SELECT digest,team,contract FROM desk_releases WHERE id=?", (release.id,)
        ).fetchone()
        records = (release.digest, release.material.team, content)
        if existing is None:
            db.execute("INSERT INTO desk_releases VALUES (?, ?, ?, ?)", (release.id, *records))
        elif tuple(existing) != records:
            raise ValueError("The candidate conflicts with an immutable retained release.")

    @staticmethod
    def _verified(row: sqlite3.Row) -> ReleaseContract:
        contract = ReleaseContract.load(row["contract"])
        release = contract.release
        if (release.id, release.digest, release.material.team) != (
            row["id"],
            row["digest"],
            row["team"],
        ):
            raise ValueError("The retained release does not match its stored identity.")
        return contract

    @classmethod
    def _load_retained(
        cls, db: sqlite3.Connection, release_id: str, release_digest: str
    ) -> ReleaseContract:
        row = db.execute(
            "SELECT * FROM desk_releases WHERE id=? AND digest=?", (release_id, release_digest)
        ).fetchone()
        if row is None:
            raise ValueError("The desk database is missing a retained release.")
        return cls._verified(row)

    def contract(self, row: sqlite3.Row) -> ReleaseContract:
        with self.connection() as db:
            return self._load_retained(db, row["release_id"], row["release_digest"])

    def releases(self, team: str) -> dict[str, Any]:
        if team != self.team:
            raise unavailable()
        with self.connection() as db, db:
            db.execute("BEGIN")
            current = db.execute("SELECT id,digest FROM desk_release WHERE singleton=1").fetchone()
            contract = self._load_retained(db, current["id"], current["digest"])
            if contract.release.material.team != team:
                raise unavailable()
            active = self._metadata(contract)
            retained = [
                self._metadata(self._verified(row))
                for row in db.execute("SELECT * FROM desk_releases WHERE team=?", (team,))
            ]
        retained.sort(key=lambda item: (item["version"], item["id"]))
        return {
            "active": active,
            "retained": [{**item, "active": item["id"] == active["id"]} for item in retained],
        }

    @staticmethod
    def _metadata(contract: ReleaseContract) -> dict[str, Any]:
        release = contract.release
        return {
            "id": release.id,
            "digest": release.digest,
            "version": release.version,
            "workflow_id": release.workflow_id,
        }

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self.connection() as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def get(self, team: str, assessment_id: str) -> sqlite3.Row | None:
        with self.connection() as db:
            return cast(
                sqlite3.Row | None,
                db.execute(
                    "SELECT * FROM assessments WHERE team=? AND id=?", (team, assessment_id)
                ).fetchone(),
            )

    def list(self, team: str, *, unacknowledged_subject: str | None = None) -> list[sqlite3.Row]:
        with self.connection() as db:
            return db.execute(
                """
                SELECT * FROM assessments
                WHERE team=? AND (? IS NULL OR subject=? OR run_id IS NOT NULL)
                ORDER BY created_at DESC, id LIMIT 200
                """,
                (team, unacknowledged_subject, unacknowledged_subject),
            ).fetchall()

    def prepare(
        self,
        team: str,
        subject: str,
        key: str,
        inputs: dict[str, Any],
        supersedes: str | None,
        *,
        validate_inputs: Callable[[ReleaseContract, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> tuple[sqlite3.Row, bool]:
        with self.write() as db:
            row = db.execute(
                "SELECT * FROM assessments WHERE team=? AND request_key=?", (team, key)
            ).fetchone()
            if row is not None:
                return row, False
            if team != self.team:
                raise unavailable()
            active = db.execute("SELECT id,digest FROM desk_release WHERE singleton=1").fetchone()
            if active is None or tuple(active) != self.configured_release:
                raise DeskError(
                    409, "desk_release_changed", "Restart the desk with the active release."
                )
            if validate_inputs is not None:
                contract = self._load_retained(db, active["id"], active["digest"])
                inputs = validate_inputs(contract, inputs)
            assessment_id = "asm_" + uuid4().hex
            db.execute(
                """
                INSERT INTO assessments
                    (id,team,subject,request_key,inputs,supersedes,created_at,intent_state,
                     release_id,release_digest)
                VALUES (?,?,?,?,?,?,?,'prepared',?,?)
                """,
                (
                    assessment_id,
                    team,
                    subject,
                    key,
                    encode(inputs),
                    supersedes,
                    now(),
                    *self.configured_release,
                ),
            )
            row = db.execute("SELECT * FROM assessments WHERE id=?", (assessment_id,)).fetchone()
            assert row is not None
            return cast(sqlite3.Row, row), True

    def run_outcome(
        self, row: sqlite3.Row, state: str, error: dict[str, str] | None, run_id: str | None = None
    ) -> None:
        with self.write() as db:
            db.execute(
                """
                UPDATE assessments SET intent_state=?, error=?, run_id=?
                WHERE id=? AND run_id IS NULL AND (
                    ? = 'accepted' OR intent_state != 'unknown' OR ? = 'unknown'
                )
                """,
                (state, encode(error) if error else None, run_id, row["id"], state, state),
            )

    def prepare_decision(
        self, row: sqlite3.Row, review_id: str, subject: str, request: DecisionRequest
    ) -> sqlite3.Row:
        with self.write() as db:
            pending = db.execute(
                """
                SELECT 1 FROM decisions WHERE assessment_id=? AND review_id=?
                    AND request_key!=? AND intent_state IN ('prepared','unknown')
                """,
                (row["id"], review_id, request.idempotency_key),
            ).fetchone()
            if pending is not None:
                raise DeskError(
                    409,
                    "decision_unresolved",
                    "Recover the original decision intent before making a new one.",
                )
            db.execute(
                """
                INSERT INTO decisions
                    (assessment_id,review_id,request_key,subject,packet_digest,decision,reason,
                     created_at,intent_state)
                VALUES (?,?,?,?,?,?,?,?,'prepared')
                ON CONFLICT(assessment_id,request_key) DO NOTHING
                """,
                (
                    row["id"],
                    review_id,
                    request.idempotency_key,
                    subject,
                    request.packet_digest,
                    request.decision,
                    request.reason,
                    now(),
                ),
            )
            saved = db.execute(
                "SELECT * FROM decisions WHERE assessment_id=? AND request_key=?",
                (row["id"], request.idempotency_key),
            ).fetchone()
            assert saved is not None
            return cast(sqlite3.Row, saved)

    def decision_outcome(
        self, assessment_id: str, key: str, state: str, error: dict[str, str] | None
    ) -> None:
        with self.write() as db:
            db.execute(
                """
                UPDATE decisions SET intent_state=?, error=?
                WHERE assessment_id=? AND request_key=? AND intent_state!='accepted'
                AND (intent_state != 'unknown' OR ? = 'unknown')
                """,
                (state, encode(error) if error else None, assessment_id, key, state),
            )

    def acknowledge_decision(self, assessment_id: str, review: ReviewRecord) -> None:
        decision = review.decision
        if decision is None:
            return
        with self.write() as db:
            db.execute(
                """
                UPDATE decisions SET intent_state='accepted',error=NULL
                WHERE assessment_id=? AND review_id=? AND request_key=? AND subject=?
                AND packet_digest=? AND decision=? AND reason=? AND intent_state!='accepted'
                """,
                (
                    assessment_id,
                    review.packet.id,
                    decision.idempotency_key,
                    decision.reviewer,
                    decision.packet_digest,
                    decision.decision,
                    decision.reason,
                ),
            )

    def save_handoff(self, row: sqlite3.Row, handoff: dict[str, Any]) -> None:
        with self.write() as db:
            self._save_handoff(db, row, handoff)

    @staticmethod
    def _save_handoff(db: sqlite3.Connection, row: sqlite3.Row, handoff: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO handoffs VALUES (?,?,?,?) ON CONFLICT(team,run_id) DO NOTHING",
            (row["id"], row["team"], row["run_id"], encode(handoff)),
        )

    def expire_events(self, row: sqlite3.Row) -> None:
        with self.write() as db:
            db.execute(
                "UPDATE assessments SET reconciliation_required=1 WHERE id=? AND cursor IS ?",
                (row["id"], row["cursor"]),
            )

    def save_events(
        self, row: sqlite3.Row, page: EventPage, snapshot: dict[str, Any] | None
    ) -> bool:
        with self.write() as db:
            current = db.execute(
                "SELECT cursor,reconciliation_required FROM assessments WHERE id=?", (row["id"],)
            ).fetchone()
            if tuple(current) != (row["cursor"], row["reconciliation_required"]):
                return False
            sequence = row["cursor_sequence"]
            if page.events and snapshot is None and sequence is not None:
                if page.events[0].sequence > sequence + 1:
                    raise ValueError("Event page skipped a sequence.")
                if page.events[-1].sequence <= sequence:
                    for event in page.events:
                        prior = db.execute(
                            "SELECT body FROM events WHERE assessment_id=? AND event_id=?",
                            (row["id"], event.event_id),
                        ).fetchone()
                        if prior is None or prior["body"] != encode(event.model_dump(mode="json")):
                            raise ValueError("Event history changed.")
                    return True
            if page.events:
                sequence = page.events[-1].sequence
            elif snapshot is not None:
                sequence = None
            for event in page.events:
                body = encode(event.model_dump(mode="json"))
                prior = db.execute(
                    "SELECT body FROM events WHERE assessment_id=? AND event_id=?",
                    (row["id"], event.event_id),
                ).fetchone()
                if prior is None:
                    db.execute(
                        "INSERT INTO events VALUES (?,?,?,?)",
                        (row["id"], event.event_id, event.sequence, body),
                    )
                elif prior["body"] != body:
                    raise ValueError("Event identity changed.")
            db.execute(
                """
                UPDATE assessments SET cursor=?,has_more=?,reconciliation_required=0,
                    snapshot=COALESCE(?,snapshot),cursor_sequence=? WHERE id=?
                """,
                (
                    page.next_cursor,
                    page.has_more,
                    encode(snapshot) if snapshot else None,
                    sequence,
                    row["id"],
                ),
            )
            return True

    def record_observation(
        self, row: sqlite3.Row, status: str, review_status: str | None, started: str
    ) -> None:
        with self.write() as db:
            db.execute(
                """
                UPDATE assessments
                SET last_observed_status=?,last_observed_review_status=?,observation_started=?
                WHERE id=? AND (observation_started IS NULL OR observation_started<=?)
                """,
                (status, review_status, started, row["id"], started),
            )

    def view(self, row: sqlite3.Row, *, subject: str | None = None) -> dict[str, Any]:
        summary = subject is None
        assessment_id = row["id"]
        with self.connection() as db, db:
            db.execute("BEGIN")
            latest = db.execute("SELECT * FROM assessments WHERE id=?", (assessment_id,)).fetchone()
            assert latest is not None
            release = self._load_retained(
                db, latest["release_id"], latest["release_digest"]
            ).release
            handoff = db.execute(
                "SELECT body FROM handoffs WHERE assessment_id=?", (assessment_id,)
            ).fetchone()
            count = db.execute(
                "SELECT COUNT(*) FROM events WHERE assessment_id=?", (assessment_id,)
            ).fetchone()[0]
            events = (
                []
                if summary
                else db.execute(
                    "SELECT body FROM events WHERE assessment_id=? ORDER BY sequence DESC LIMIT 100",
                    (assessment_id,),
                ).fetchall()
            )
            decisions = (
                []
                if summary
                else db.execute(
                    """
                SELECT request_key,packet_digest,decision,reason,subject,intent_state,error,created_at
                FROM decisions WHERE assessment_id=? AND subject=? ORDER BY created_at DESC LIMIT 100
                """,
                    (assessment_id, subject),
                ).fetchall()
            )
        body = {
            key: latest[key]
            for key in (
                "id",
                "request_key",
                "subject",
                "team",
                "intent_state",
                "run_id",
                "created_at",
                "supersedes",
                "last_observed_status",
                "last_observed_review_status",
            )
        }
        return {
            **body,
            "inputs": json.loads(latest["inputs"]),
            "release_id": release.id,
            "release_digest": release.digest,
            "release_version": release.version,
            "run": None,
            "review": None,
            "review_summary": None,
            "handoff": json.loads(handoff[0]) if handoff else None,
            "error": json.loads(latest["error"]) if latest["error"] else None,
            "decision_intents": [
                {**dict(d), "error": json.loads(d["error"]) if d["error"] else None}
                for d in decisions
            ],
            "events": {
                "cursor": latest["cursor"],
                "count": count,
                "has_more": bool(latest["has_more"]),
                "reconciliation_required": bool(latest["reconciliation_required"]),
                "items": [json.loads(event[0]) for event in reversed(events)],
                "snapshot": json.loads(latest["snapshot"]) if latest["snapshot"] else None,
            },
        }
