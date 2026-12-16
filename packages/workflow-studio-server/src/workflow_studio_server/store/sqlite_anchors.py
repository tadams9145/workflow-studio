"""Restore-independent local anchor stream and its monitoring adapter contract."""

import json
import sqlite3
from pathlib import Path
from threading import RLock

from ..contracts import encoded
from .audit import AnchorConflict, Entry


def anchor_path(database: Path) -> Path:
    return database.with_name(f"{database.name}.anchors.sqlite")


def anchor_files(database: Path) -> tuple[Path, ...]:
    path = anchor_path(database)
    return tuple(path.with_name(path.name + suffix) for suffix in ("", "-journal", "-wal", "-shm"))


class LocalAnchors:
    """An unsampled journal outside the database being restored."""

    def __init__(self, path: Path):
        self._lock = RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS anchors (
                store TEXT, team TEXT, sequence INTEGER, body TEXT,
                PRIMARY KEY(store, team, sequence)
            );
            CREATE TABLE IF NOT EXISTS heartbeats (
                store TEXT, team TEXT, time TEXT, sequence INTEGER, hash TEXT,
                PRIMARY KEY(store, team, time)
            );
        """)

    def bind(self, store: str | None) -> None:
        with self._lock:
            held = self._db.execute("SELECT DISTINCT store FROM anchors").fetchall()
            if held and held != [(store,)]:
                raise AnchorConflict(
                    "The database identity differs from its external audit stream."
                )

    def teams(self, store: str) -> list[str]:
        with self._lock:
            return [
                row[0]
                for row in self._db.execute(
                    "SELECT DISTINCT team FROM anchors WHERE store=? ORDER BY team", (store,)
                )
            ]

    def after(self, store: str, team: str, sequence: int, limit: int = -1) -> list[Entry]:
        with self._lock:
            rows = self._db.execute(
                "SELECT body FROM anchors WHERE store=? AND team=? AND sequence>? ORDER BY sequence LIMIT ?",
                (store, team, sequence, limit),
            )
            return [json.loads(row[0]) for row in rows]

    def head(self, store: str, team: str) -> Entry | None:
        with self._lock:
            row = self._db.execute(
                "SELECT body FROM anchors WHERE store=? AND team=? ORDER BY sequence DESC LIMIT 1",
                (store, team),
            ).fetchone()
            return json.loads(row[0]) if row else None

    def send(self, store: str, team: str, entry: Entry, sent_at: str) -> None:
        with self._lock, self._db:
            prior = self.head(store, team)
            sequence = entry["sequence"]
            if prior and sequence == prior["sequence"]:
                if entry != prior:
                    raise AnchorConflict("Different audit hashes for the same sequence.")
            elif sequence != (prior["sequence"] if prior else 0) + 1 or (
                prior and entry["previous_hash"] != prior["hash"]
            ):
                raise AnchorConflict("Audit anchor arrived out of order.")
            else:
                self._db.execute(
                    "INSERT INTO anchors VALUES(?,?,?,?)", (store, team, sequence, encoded(entry))
                )
            self._db.execute(
                "INSERT OR IGNORE INTO heartbeats VALUES(?,?,?,?,?)",
                (store, team, sent_at, sequence, entry["hash"]),
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()
