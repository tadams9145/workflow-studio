"""Bounded offline SQLite journal workload. Run from the checkout with Python -m.

Each size uses new disposable files and two journal kinds, a repeated authority and
one independently retained result. Appends include individual durable commits.
Catch-up sends the entire range through the real local anchor adapter. For a
long run --fast-anchors disables fsync only on the synthetic anchor sink. This
mode measures local ingestion, never durable delivery or hosted throughput.
"""

import argparse
import json
import resource
import secrets
import shutil
import signal
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from workflow_studio_server import content_access, recording
from workflow_studio_server.contracts import digest
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection

TEAM = "lab"
RUN = "synthetic-result"
SAMPLES = 50
SIZES = (10_000, 100_000, 1_000_000)
AT = "2026-01-01T00:00:00+00:00"


class _Undo(Exception):
    pass


@contextmanager
def _studio(path, key):
    service = Studio(path, key_provider=lambda: key, fixtures=False)
    try:
        yield service
    finally:
        # Flushes are explicit. An interrupted benchmark must never start another catch-up.
        try:
            service.audit_chain.anchors.close()
        finally:
            service.store.close()


class _MeasuredLock:
    """Track outer ownership of the real lock without counting nested acquisitions."""

    def __init__(self, lock):
        self.lock = lock
        self.depth = 0
        self.total = self.longest = 0.0

    def __enter__(self):
        self.lock.acquire()
        if not self.depth:
            self.started = perf_counter()
        self.depth += 1
        return self

    def __exit__(self, *args):
        self.depth -= 1
        if not self.depth:
            duration = perf_counter() - self.started
            self.total += duration
            self.longest = max(duration, self.longest)
        self.lock.release()


def _rss():
    scale = 1024**2 if sys.platform == "darwin" else 1024
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale, 2)


def _append(service, n):
    body = {"revision": n}
    recording.change(
        service,
        TEAM,
        "studio",
        "change_roles" if n % 2 else "grant",
        "principal",
        "synthetic",
        digest(body),
        recording.Change("principal", "synthetic", body),
        time=AT,
    )


def _seed(service, size):
    body = {
        "id": RUN,
        "team": TEAM,
        "receipts": {},
        "result": {"synthetic": True},
        "status": "completed",
        "finished_at": AT,
    }
    recording.change(
        service,
        TEAM,
        "studio",
        "save_result",
        "run",
        RUN,
        digest(body["result"]),
        recording.Change("run", RUN, body),
        time=AT,
    )
    # Seed through the actual writer in modest transactions, then time single commits.
    stop = size - SAMPLES + 1
    for start in range(2, stop, 1000):
        with service.joined():
            for n in range(start, min(start + 1000, stop)):
                _append(service, n)
    timings = []
    for n in range(stop, size + 1):
        started = perf_counter()
        _append(service, n)
        timings.append((perf_counter() - started) * 1000)
    return sorted(timings)


def measure(size, root, *, fast_anchors=False):
    if not 200 <= size <= max(SIZES):
        raise ValueError("Choose 200 to 1,000,000 synthetic entries.")
    key = secrets.token_bytes(32)
    result = {"size": size, "fast_anchors": fast_anchors, "rss_start_mib": _rss()}
    with TemporaryDirectory(dir=root, prefix="audit-bench-") as workspace:
        path = Path(workspace) / "journal.sqlite"
        backup = Path(workspace) / "before-retention.sqlite"
        with _studio(path, key) as service:
            chain = service.audit_chain
            started = perf_counter()
            timings = _seed(service, size)
            result["seed_s"] = round(perf_counter() - started, 3)
            result["append_p95_ms"] = round(timings[47], 4)
            result["journal_mib"] = round(path.stat().st_size / 1024**2, 2)
            assert chain.tail(TEAM)["sequence"] == size
            if fast_anchors:
                chain.anchors._db.execute("PRAGMA synchronous=OFF")
                chain.anchors._db.execute("PRAGMA journal_mode=MEMORY")
            started = perf_counter()
            chain.flush()
            result["catch_up_s"] = round(perf_counter() - started, 3)
            head = chain.anchors.head(service._store_id, TEAM)
            assert head == chain.tail(TEAM) and not chain.anchor_failures
            result["anchored"] = head["sequence"]
            started = perf_counter()
            assert chain.verify(TEAM) == {"status": "ok", "sequence": size}
            result["verify_s"] = round(perf_counter() - started, 3)
            result["rss_verified_mib"] = _rss()
            # A deleted event at the first page boundary must not be skipped.
            try:
                with service.store.write() as tx:
                    tx.delete("security_audit", recording.entry_id(100), TEAM)
                    result["gap"] = chain.verify(TEAM)["status"]
                    assert result["gap"] == "integrity_failed"
                    raise _Undo
            except _Undo:
                pass
            with closing(sqlite3.connect(backup)) as archive:
                connection(service).backup(archive)
            writes = []

            def observe(statement):
                if statement.startswith("BEGIN"):
                    writes.append(perf_counter())

            connection(service).set_trace_callback(observe)
            assert service.lock is service.store.lock
            measured = _MeasuredLock(service.lock)
            try:
                service.lock = service.store.lock = measured
                started = perf_counter()
                report = content_access.run_retention(
                    service,
                    TEAM,
                    content_access.RetentionPolicy(requests=timedelta(days=1)),
                    now="2026-01-03T00:00:00+00:00",
                )
                finished = perf_counter()
            finally:
                service.lock = service.store.lock = measured.lock
                connection(service).set_trace_callback(None)
            result["retention_max_lock_ms"] = round(measured.longest * 1000, 4)
            result["retention_total_lock_ms"] = round(measured.total * 1000, 4)
            assert len(writes) == 1
            result["retention_s"] = round(finished - started, 3)
            result["retention_tx_ms"] = round((finished - writes[0]) * 1000, 4)
            event = chain.tail(TEAM)
            assert report.deleted["requests"] == [RUN] and event["digest"] == report.ids_digest
            assert len(event["retention_proofs"]) == 1
            assert service.get("run", RUN, TEAM, required=False) is None
            result["retained"] = content_access.retention_proven(service, TEAM, RUN)
            assert result["retained"]
            chain.flush()
            assert chain.anchors.head(service._store_id, TEAM) == event
            assert chain.verify(TEAM)["status"] == "ok"
        # Restore only the business database. The independent anchor file stays ahead.
        shutil.copyfile(backup, path)
        started = perf_counter()
        with _studio(path, key) as restored:
            chain = restored.audit_chain
            assert chain.status(TEAM) == "restore_required"
            receipt = chain.reconcile(TEAM, "synthetic-owner", authorized=True)
            assert receipt["lost"] == [event]
            assert restored.get("run", RUN, TEAM)["result"] == {"synthetic": True}
            assert not content_access.retention_proven(restored, TEAM, RUN)
            chain.flush()
            assert chain.anchors.head(restored._store_id, TEAM) == chain.tail(TEAM)
            result["restored"] = chain.status(TEAM) == "ok"
            assert result["restored"]
        result["restore_s"] = round(perf_counter() - started, 3)
        result["rss_mib"] = _rss()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=SIZES)
    parser.add_argument("--fast-anchors", action="store_true")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 1800 or len(args.sizes) > 3:
        parser.error("Use at most three sizes and 1 to 1800 seconds.")
    if not __debug__:
        parser.error("The benchmark requires assertions enabled.")
    root = Path(__file__).resolve().parents[1] / ".demo-tmp"
    root.mkdir(exist_ok=True)

    def timeout(*_):
        raise TimeoutError("Synthetic journal benchmark exceeded its time budget.")

    signal.signal(signal.SIGALRM, timeout)
    signal.signal(signal.SIGTERM, timeout)
    signal.alarm(args.timeout)
    try:
        for size in args.sizes:
            print(json.dumps(measure(size, root, fast_anchors=args.fast_anchors)), flush=True)
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    main()
