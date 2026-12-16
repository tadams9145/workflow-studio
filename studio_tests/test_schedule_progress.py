"""F16. Bounded scheduling must make progress despite older damaged work."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from workflow_studio_server import due_work, freshness
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.due import Schedule
from workflow_studio_server.store.testing import connection

from studio_tests.test_version_lifecycle import OWNER, active, later, waiting


@pytest.fixture
def service(tmp_path):
    opened = Studio(tmp_path / "deadline-progress.sqlite")
    try:
        yield opened
    finally:
        opened.close()


def test_expiry_advances_past_an_entire_page_of_unverifiable_runs(service):
    spec, release = active(service)
    runs = []
    for n in range(due_work.BATCH_SIZE + 1):
        run, _ = waiting(service, spec, release, f"bad-head-{n}")
        runs.append(run)
        later(service, seconds=1)
    db = connection(service)
    for run in runs[:-1]:
        db.execute("UPDATE documents SET digest='invalid' WHERE kind='run' AND id=?", (run["id"],))
    later(service, days=2)
    for _ in range(3):
        service.work_next()
    last = service.get("run", runs[-1]["id"], "lab")
    assert last["reason"]["code"] == "review_expired"
    assert len(list(service.store.queued_everywhere(("awaiting_review",)))) == len(runs) - 1


def test_exactly_one_corrupt_batch_cannot_hide_a_shortened_deadline(service):
    spec, release = active(service)
    corrupt = [
        waiting(service, spec, release, f"bad-policy-{n}")[0]["id"]
        for n in range(due_work.BATCH_SIZE)
    ]
    later(service, seconds=3500)
    recent, _ = waiting(service, spec, release, "shorter-policy")
    db = connection(service)
    for key in corrupt:
        db.execute("UPDATE documents SET digest='invalid' WHERE kind='run' AND id=?", (key,))
    service.review_policy = freshness.Policy(expires_after_seconds=60)
    later(service, seconds=180)
    for _ in range(5):
        if not service.work_next():
            break
    final = service.get("run", recent["id"], "lab")
    assert final["status"] == "blocked" and final["reason"]["code"] == "review_expired"
    assert not service.work_next()


def test_interrupted_index_upgrade_keeps_the_signed_wait_and_rebuilds_only_stale_indexes(service):
    spec, release = active(service)
    run, _ = waiting(service, spec, release, "old-index")
    path, ring, db = service.store.path, service._ring, connection(service)
    signed = "SELECT body,digest FROM documents WHERE kind='run' AND id=?"
    before = db.execute(signed, (run["id"],)).fetchone()
    db.execute("DROP INDEX generic_expiry")
    db.execute("CREATE INDEX generic_expiry ON documents(team,id) WHERE kind='review'")
    db.execute("CREATE INDEX generic_unrelated ON documents(digest)")
    service.close()
    reopened = Studio(path, key_provider=lambda: ring)
    try:
        db = connection(reopened)
        assert db.execute(signed, (run["id"],)).fetchone() == before
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='generic_unrelated'").fetchone()
        later(reopened, days=2)
        assert reopened.work_next()
        assert reopened.get("run", run["id"], "lab")["reason"]["code"] == "review_expired"
    finally:
        reopened.close()


@pytest.mark.parametrize("legacy", [False, True])
def test_missing_review_cannot_hide_the_run_from_its_deadline(service, legacy):
    spec, release = active(service)
    run, _ = waiting(service, spec, release, "missing-review")
    with service.store.write() as tx:
        if legacy:
            for field in ("_refresh_at", "_review_expires_at", "_review_created_at"):
                run.pop(field, None)
            tx.put("run", run["id"], "lab", run)
        tx.delete("review", run["_review_id"], "lab")
    later(service, days=2)
    assert service.work_next()
    final = service.get("run", run["id"], "lab")
    assert final["status"] == "blocked" and final["reason"]["code"] == "review_integrity"


@pytest.mark.parametrize("offset", [-5, 5.5])
@pytest.mark.parametrize("gate", ["hold", "not_before"])
def test_offset_instants_control_claims_without_premature_markers(service, offset, gate):
    moment = datetime(2026, 12, 11, 12, tzinfo=UTC)
    due = moment + timedelta(minutes=30, microseconds=999999)
    value = due.astimezone(timezone(timedelta(hours=offset))).isoformat()
    fields = (
        {"not_before": value}
        if gate == "not_before"
        else {"_source_hold": {"since": moment.isoformat(), "next_at": value}}
    )
    with service.store.write() as tx:
        tx.put("run", "offset", "lab", {"status": "queued", **fields})
    db = connection(service)
    writes = db.total_changes
    assert service.store.claim_next("test", moment.isoformat()) is None
    assert service.store.claim_next("test", (due - timedelta(microseconds=1)).isoformat()) is None
    assert db.total_changes == writes
    claim = service.store.claim_next("test", due.isoformat())
    assert claim is not None and claim.run_id == "offset"
    service.store.schedule.released("offset", "lab")
    assert service.store.claim_next("test", due.isoformat()).run_id == "offset"


@pytest.mark.parametrize("offset", [-5, 5.5])
def test_hold_deadline_orders_absolute_instants(service, offset):
    start = datetime(2026, 12, 11, 12, 30, tzinfo=UTC)
    since = start.astimezone(timezone(timedelta(hours=offset))).isoformat()
    with service.store.write() as tx:
        tx.put("run", "wait", "lab", {"status": "queued", "_source_hold": {"since": since}})
    schedule = service.store.schedule
    assert schedule.holds(start - timedelta(microseconds=1), 1) == []
    assert schedule.holds(start, 1) == [("wait", "lab")]


@pytest.mark.parametrize("gate", ["hold", "not_before"])
def test_signed_recheck_returns_an_early_claim_to_the_queue(service, monkeypatch, gate):
    moment = datetime(2026, 12, 11, 12, tzinfo=UTC)
    due = (moment + timedelta(minutes=10)).isoformat()
    fields = (
        {"not_before": due}
        if gate == "not_before"
        else {"_source_hold": {"since": moment.isoformat(), "next_at": due}}
    )
    with service.store.write() as tx:
        tx.put("run", "early", "lab", {"status": "queued", **fields})
    claim = service.store.claim_next
    # Model an index hint that disagrees with the verified retry time.
    monkeypatch.setattr(service, "hold_clock", lambda: moment)
    monkeypatch.setattr(service.store, "claim_next", lambda worker, now: claim(worker, due))
    with service.store.write():
        assert service._claim() is None
    assert claim("due", due).run_id == "early"


@pytest.mark.parametrize("retired", [False, True])
def test_wait_deadlines_pass_a_full_unverifiable_batch_without_busy_polling(service, retired):
    spec, release = active(service)
    runs = [
        service.submit("lab", release["id"], spec.example_input, f"slow-{n}")
        for n in range(due_work.BATCH_SIZE + 1)
    ]
    moment = datetime.fromisoformat(service.clock())
    service.hold_clock = lambda: moment
    with service.store.write() as tx:
        for item in runs:
            run = service.get("run", item["id"], "lab")
            run["not_before"] = (moment + timedelta(days=30)).isoformat()
            if not retired:
                run["_source_hold"] = {
                    "since": (moment - timedelta(days=2)).isoformat(),
                    "next_at": run["not_before"],
                }
            tx.put("run", item["id"], "lab", run)
    if retired:
        service.retire("lab", release["id"], actor=OWNER)
        later(service, days=15)
    db = connection(service)
    for item in runs[:-1]:
        db.execute("UPDATE documents SET digest='invalid' WHERE kind='run' AND id=?", (item["id"],))
    for _ in range(4):
        if not service.work_next():
            break
    assert service.get("run", runs[-1]["id"], "lab")["status"] == "blocked"
    assert not service.work_next()


def test_recovery_releases_orphaned_queued_claims(service):
    moment = datetime.now(UTC).isoformat()
    with service.store.write() as tx:
        tx.put("run", "orphan", "lab", {"status": "queued"})
    assert service.store.claim_next("interrupted", moment).run_id == "orphan"
    assert service.store.claim_next("pending", moment) is None
    service.recover_worker()
    assert service.store.claim_next("resumed", moment).run_id == "orphan"


def _instructions(db, operation):
    steps = 0

    def step():
        nonlocal steps
        steps += 1
        return 0

    db.set_progress_handler(step, 1)
    try:
        result = operation()
    finally:
        db.set_progress_handler(None, 0)
    return steps, result


def test_claim_selection_and_live_metrics_do_not_sort_or_scan_a_ready_backlog(service, capsys):
    db = connection(service)
    schedule = service.store.schedule
    moment = datetime(2026, 12, 11, tzinfo=UTC).isoformat()
    measured = []
    start = 0
    for size in (1_000, 25_000):
        with service.store.write() as tx:
            for n in range(start, size):
                tx.put("run", f"new-{n}", "lab", {"status": "queued", "created_at": moment})
        start = size
        ready_steps, selected = _instructions(db, lambda: schedule.ready(moment))
        metrics_steps, counts = _instructions(db, schedule.queue)
        assert counts == (size, 0, 0, moment, None, None)
        assert selected == [("new-0", "lab")]
        measured.append((ready_steps, metrics_steps))
    for small, large in zip(*measured, strict=True):
        assert large <= small * 2 and large < 1_000
    with capsys.disabled():
        print(f"\nSQLite VM steps at 1k and 25k (ready, queue) = {measured}")


def test_queue_measurements_follow_committed_replacement_deletion_and_rollback(service):
    queue = service.store.schedule.queue
    now = datetime(2026, 12, 11, tzinfo=UTC).isoformat()
    with service.store.write() as tx:
        tx.insert("run", "a", "lab", {"status": "queued", "created_at": now})
        tx.put("run", "b", "lab", {"status": "running", "_state_since": now})
    assert queue() == (1, 1, 0, now, now, None)
    with pytest.raises(RuntimeError), service.store.write() as tx:
        tx.put("run", "a", "lab", {"status": "completed"})
        tx.delete("run", "b", "lab")
        raise RuntimeError()
    assert queue() == (1, 1, 0, now, now, None)
    with service.store.write() as tx:
        tx.put("run", "a", "lab", {"status": "recovering", "_source_hold": {"since": now}})
        tx.delete("run", "b", "lab")
    assert queue() == (1, 0, 1, None, None, now)
    service.recover_worker()
    assert queue() == (1, 0, 1, None, None, now)


def test_claimed_rows_do_not_accumulate_in_the_ready_seek(service, capsys):
    from workflow_studio_server.contracts import Denied

    db = connection(service)
    schedule = service.store.schedule
    now = datetime(2026, 12, 11, tzinfo=UTC).isoformat()
    costs = []
    start = 0
    for size in (1_000, 25_000):
        with service.store.write() as tx:
            for i in range(start, size):
                tx.put("run", f"old-{i}", "lab", {"status": "queued"})
            db.execute("UPDATE documents SET digest='invalid' WHERE kind='run'")
            for _ in range(start, size):
                with pytest.raises(Denied) as refused:
                    service.store.claim_next("worker", now)
                assert refused.value.code == "integrity_failed"
            tx.put("run", "ready", "lab", {"status": "queued"})
        cost, selected = _instructions(db, lambda: schedule.ready(now))
        assert selected == [("ready", "lab")]
        costs.append(cost)
        assert cost < 1000
        with service.store.write() as tx:
            tx.delete("run", "ready", "lab")
        assert schedule.ready(now) == []
        start = size
    assert costs[1] <= 2 * costs[0]
    with capsys.disabled():
        print(f"\nSQLite ready VM steps behind 1k and 25k refused claims = {costs}")


def test_retry_continuation_seeks_past_equal_timestamps_and_onto_the_next_instant(service):
    db = connection(service)
    schedule = service.store.schedule
    now = datetime(2026, 12, 11, tzinfo=UTC)
    retry = (now - timedelta(seconds=1)).isoformat()
    with service.store.write() as tx:
        for i in range(1_001):
            tx.put("run", str(i), "lab", {"status": "queued", "not_before": retry})
        tx.put("run", "later", "lab", {"status": "queued", "not_before": now.isoformat()})
        for key, following in (("999", "1000"), ("1000", "later")):
            seq, when = db.execute(
                "SELECT seq,due FROM generic_pending WHERE id=?", (key,)
            ).fetchone()
            schedule._claimed_position = seq, when
            schedule.rejected_hint()
            cost, next_key = _instructions(db, lambda: schedule.ready(now.isoformat()))
            assert next_key == [(following, "lab")] and cost < 500
            assert schedule.ready((now - timedelta(minutes=1)).isoformat()) == []


def test_postgres_releases_queued_markers_and_ties_ready_order_to_sequence():
    queries = []

    def emit(statement, **params):
        queries.append((statement, params))
        return []

    schedule = Schedule(emit, postgres=True)
    schedule.released("queued", "lab")
    schedule.recover()
    schedule.claim("worker", datetime.now(UTC).isoformat())
    assert all(
        "claimed_by=NULL" in query
        for query, _ in queries
        if query.startswith("UPDATE") and "RETURNING" not in query
    )
    assert any("claimed_by=NULL" in query and "AND team=:team" in query for query, _ in queries)
    assert any(
        "claimed_by=NULL" in query and "claimed_by IS NOT NULL" in query for query, _ in queries
    )
    sql, _ = queries[-1]
    assert "FOR UPDATE OF d SKIP LOCKED" in sql and "ORDER BY" in sql and "d.seq" in sql


def test_rejected_retry_is_skipped_until_the_batch_ends(service, monkeypatch):
    moment = datetime(2026, 12, 11, 12, tzinfo=UTC)
    due = (moment + timedelta(minutes=10)).isoformat()
    with service.store.write() as tx:
        tx.put("run", "early", "lab", {"status": "queued", "not_before": due})
        tx.put("run", "ready", "lab", {"status": "queued"})
    real = service.store.claim_next
    seen = []

    def optimistic(worker, _now):
        candidate = real(worker, due)
        if candidate:
            seen.append(candidate.run_id)
        return candidate

    monkeypatch.setattr(service, "hold_clock", lambda: moment)
    monkeypatch.setattr(service.store, "claim_next", optimistic)
    with service.store.write():
        chosen = service._claim()
    assert seen == ["early", "ready"]
    assert chosen[:2] == ("ready", "lab")
    assert real("before", moment.isoformat()) is None
    assert real("due", due).run_id == "early"


def test_source_wait_age_uses_the_oldest_instant_across_time_zones(service):
    from workflow_studio_server.telemetry import Telemetry

    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    service.hold_clock = lambda: now
    with service.store.write() as tx:
        for name, since in (
            ("old", "2026-12-11T15:30:00+05:30"),
            ("new", "2026-12-11T06:40:00-05:00"),
        ):
            tx.put("run", name, "lab", {"status": "queued", "_source_hold": {"since": since}})
    events = []
    service.telemetry = Telemetry(events.append)
    due_work.sample_queue(service)
    sample = next(e for e in events if e["event"] == "generic_queue")
    assert sample["source_wait_seconds"] == 7200
    assert sample["source_stuck"] is True


def test_deep_deadline_pages_seek_even_when_every_time_or_release_is_identical(capsys):
    import json
    import sqlite3
    from contextlib import closing

    from workflow_studio_server.store.due import sqlite_schedule

    # Only the scheduler's derived keys are used. Give it exact cursor positions
    # near the tail, independently of the time to populate the earlier pages.
    moment = datetime(2026, 12, 11, 12, tzinfo=UTC)
    start = moment - timedelta(hours=2)
    stamp = start.isoformat()
    held = start.replace(tzinfo=None).isoformat(timespec="microseconds")

    def hints(first, size):
        for n in range(first, size):
            key = f"{n:05d}"
            yield (
                "run",
                f"r{key}",
                json.dumps(
                    {
                        "status": "awaiting_review",
                        "release_id": f"g{key}",
                        "_review_id": f"p{key}",
                        "_review_expires_at": stamp,
                        "_refresh_at": (start + timedelta(microseconds=n)).isoformat(),
                    }
                ),
            )
            yield "review", f"p{key}", json.dumps({"packet": {"created_at": stamp}})
            yield (
                "run",
                f"h{key}",
                json.dumps(
                    {
                        "status": "queued",
                        "release_id": "shared",
                        "_source_hold": {"since": stamp},
                    }
                ),
            )
            yield "release_governance", f"g{key}", '{"status":"retired"}'

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE documents(kind TEXT,id TEXT,team TEXT,body TEXT,digest TEXT,PRIMARY KEY(kind,id,team))"
        )
        schedule = sqlite_schedule(db)
        insert = "INSERT INTO documents VALUES(?,?,'lab',?,'unused')"
        db.execute(insert, ("release_governance", "shared", '{"status":"retired"}'))

        def sample(position):
            key = f"{position:05d}"
            measured = {}

            def measure(label, prefix, query):
                count, result = _instructions(db, query)
                assert result == [
                    (f"{prefix}{n:05d}", "lab") for n in range(position + 1, position + 9)
                ]
                measured[label] = count

            def rowid(kind, name):
                return db.execute(
                    "SELECT rowid FROM documents WHERE kind=? AND id=? AND team='lab'", (kind, name)
                ).fetchone()[0]

            schedule._checking_policy = False
            schedule._pages["expiry"] = stamp, "lab", f"r{key}"
            measure("expiry", "r", lambda: schedule.expiry(moment, 3600, 8))
            schedule._checking_policy = True
            schedule._pages["created"] = stamp, "lab", f"p{key}"
            measure("policy", "r", lambda: schedule.expiry(moment, 3600, 8))
            schedule._cursor = (
                (start + timedelta(microseconds=position)).isoformat(),
                "lab",
                f"r{key}",
            )
            measure("refresh", "r", lambda: schedule.refresh(moment, 8))
            schedule._pages["hold"] = held, "lab", f"h{key}"
            measure("hold", "h", lambda: schedule.holds(moment, 8))
            for label, release, prefix in (
                ("one_release", "shared", "h"),
                ("many_releases", f"g{key}", "r"),
            ):
                schedule._pages["retired"] = (
                    "",
                    rowid("release_governance", release),
                    rowid("run", prefix + key),
                )
                measure(label, prefix, lambda: schedule.retired(moment, 8, None, None))
            return measured

        samples = []
        previous = 0
        for size in (1_000, 25_000):
            db.executemany(insert, hints(previous, size))
            previous = size
            samples.append(sample(size - 12))
    with capsys.disabled():
        print(f"\nDeep SQLite deadline pages, VM instructions at 1k and 25k = {samples}")
    small, large = samples
    for label, count in large.items():
        assert count <= 2 * small[label] and count < 2000, label


def test_empty_retirements_advance_before_sparse_and_dense_waits(service):
    schedule = service.store.schedule
    cutoff = datetime.now(UTC)
    with service.store.write() as tx:
        for n in range(7):
            body = {"status": "retired"}
            if n >= 5:
                body.update(retired_from="active", changed_at=cutoff.isoformat())
            tx.put("release_governance", f"g{n}", "lab", body)
        for n in range(5):
            tx.put("run", f"r{n}", "lab", {"status": "queued", "release_id": "g3"})
        tx.put("run", "later", "lab", {"status": "recovering", "release_id": "g6"})
        tx.put("run", "done", "lab", {"status": "completed", "release_id": "g2"})
        tx.put("run", "other", "elsewhere", {"status": "queued", "release_id": "g2"})

    def page():
        return schedule.retired(cutoff, 2, None, None)

    assert page() == []
    assert schedule.more_retired
    # Explicit closure of a suspended release does not move the worker's cursor.
    assert schedule.retired(cutoff, 2, "lab", "g6") == [("later", "lab")]
    assert page() == [("r0", "lab")]
    assert page() == [("r1", "lab"), ("r2", "lab")]
    assert page() == [("r3", "lab"), ("r4", "lab")]
    assert page() == []
    assert schedule.more_retired
    assert page() == [("later", "lab")]
    assert not schedule.more_retired


def test_empty_retirement_seek_cost_is_bounded_by_page_size(service, capsys):
    db, schedule = connection(service), service.store.schedule
    cutoff = datetime.now(UTC)
    samples = []
    previous = 0
    for size in (1_000, 25_000):
        with service.store.write():
            db.executemany(
                "INSERT INTO documents VALUES('release_governance',?,'lab',?,'unused')",
                ((f"g{n}", '{"status":"retired"}') for n in range(previous, size)),
            )
        previous = size
        schedule._pages.pop("retired", None)
        first, rows = _instructions(db, lambda: schedule.retired(cutoff, 8, None, None))
        assert not rows and schedule.more_retired
        owner = db.execute(
            "SELECT rowid FROM documents WHERE kind='release_governance' AND id=? AND team='lab'",
            (f"g{size - 12}",),
        ).fetchone()[0]
        schedule._pages["retired"] = "", owner, 0
        deep, rows = _instructions(db, lambda: schedule.retired(cutoff, 8, None, None))
        assert not rows and schedule.more_retired
        assert schedule.retired(cutoff, 8, None, None) == []
        assert not schedule.more_retired
        explicit, rows = _instructions(
            db, lambda size=size: schedule.retired(cutoff, 8, "lab", f"g{size - 1}")
        )
        assert not rows
        samples.append((first, deep, explicit))
    with capsys.disabled():
        print(f"\nSparse SQLite retirement pages, first/deep/explicit at 1k and 25k = {samples}")
    for small, large in zip(*samples, strict=True):
        assert large <= 2 * small and large < 2000


def test_empty_retirement_batch_keeps_the_worker_polling_until_the_last_wait(service):
    spec, release = active(service)
    run = service.submit("lab", release["id"], spec.example_input, "deferred-request")
    with service.store.write() as tx:
        waiting_run = service.get("run", run["id"], "lab")
        waiting_run["not_before"] = (datetime.now(UTC) + timedelta(days=30)).isoformat()
        tx.put("run", run["id"], "lab", waiting_run)
        for n in range(due_work.BATCH_SIZE):
            tx.put("release_governance", f"g{n}", "lab", {"status": "retired"})
    service.retire("lab", release["id"], actor=OWNER)
    later(service, days=15)
    assert service.work_next()
    assert service.get("run", run["id"], "lab")["status"] == "queued"
    assert service.work_next()
    assert service.get("run", run["id"], "lab")["reason"]["code"] == "release_retired"
    assert not service.work_next()
