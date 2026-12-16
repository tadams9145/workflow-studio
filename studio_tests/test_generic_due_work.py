"""Generic scheduling under delays and restart. All broker traffic is in-process."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic

import pytest
from workflow_studio_server import reviews, versions
from workflow_studio_server.contracts import Denied
from workflow_studio_server.health import Health, WorkerWatch
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection
from workflow_studio_server.telemetry import Telemetry

from studio_tests.test_remote_freshness import _waiting, aged, remote_studio
from studio_tests.test_reviews import request
from studio_tests.test_version_lifecycle import active, later, waiting


@contextmanager
def blocked_read(studio, monkeypatch, action):
    """Stop just the first confirmation. Bound both sides even when an assertion fails."""
    entered, release = Event(), Event()
    original = studio.broker_client.reread

    def delayed(*args):
        answer = original(*args)
        if not entered.is_set():
            assert answer is not None
            entered.set()
            assert release.wait(5)
        return answer

    monkeypatch.setattr(studio.broker_client, "reread", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        work = pool.submit(action)
        try:
            assert entered.wait(3)
            yield work, pool
        finally:
            release.set()


def test_delayed_refresh_does_not_block_readiness_admission_or_an_unrelated_decision(
    tmp_path, monkeypatch, capsys
):
    with aged(tmp_path) as (s, _, _, _, clock, run, _, _):
        # Prepare a second, still-fresh proposal without refreshing the first one.
        clock.moment -= timedelta(minutes=25)
        second = s.submit("lab", run.release_id, {"case_id": "CASE-1042"}, "second-request")
        assert s.work_next()
        packet = reviews.ReviewRecord.model_validate(s.items("review", "lab")[0])
        assert packet.packet.run_id == second["id"]
        clock.moment += timedelta(minutes=25)
        events = []
        s.telemetry = Telemetry(events.append)
        watch = WorkerWatch(s.telemetry)
        health = Health(s.store_health, watch, s.telemetry)
        watch.report()

        def unrelated():
            began = monotonic()
            assert health.details().ready
            submitting = monotonic()
            s.submit("lab", run.release_id, {"case_id": "CASE-1042"}, "marker-never-emitted")
            submitted = monotonic()
            result = reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet))
            return result["status"], monotonic() - began, submitted - submitting

        with blocked_read(s, monkeypatch, s.work_next) as (work, pool):
            status, seconds, admission = pool.submit(unrelated).result(timeout=2)
            assert status == "approved" and seconds < 2 and not work.done()
        work.result()
        metrics = [e for e in events if e["event"].startswith("generic_")]
        assert {"generic_queue", "generic_decision", "generic_poll", "generic_readiness"} <= {
            e["event"] for e in metrics
        }
        assert all(
            isinstance(v, int | float | bool) for e in metrics for k, v in e.items() if k != "event"
        )
        assert "marker-never-emitted" not in repr(metrics)
        poll = next(e for e in metrics if e["event"] == "generic_poll")
        assert poll["queries"] > 0 and 0 < poll["lock_ms"] < poll["duration_ms"]
        with capsys.disabled():
            print(
                f"\nDelayed refresh. Unrelated admission {admission * 1000:.1f} ms. Measurements {metrics}"
            )


@pytest.mark.parametrize("change", ["submitter", "release", "epoch", "pin", "expired", "owner"])
def test_late_refresh_cannot_commit_after_a_change(tmp_path, monkeypatch, change):
    with aged(tmp_path) as (s, _, _, _, clock, run, _, pins):

        def invalidate():
            if change == "submitter":
                s.revoke("lab", "author", "submit", actor="grant_admin")
            if change == "release":
                s.quarantine("lab", run.release_id, actor="publisher")
            if change == "epoch":
                current = s.get("run", run.id, "lab")
                current["_execution"]["epoch"] += 1
                s.put("run", run.id, "lab", current)
            if change == "pin":
                key = next(iter(pins))
                pins[key] = {**pins[key], "version": "replacement"}
                s.put("receipt_source", key, "lab", pins[key])
            if change == "expired":
                clock.moment += timedelta(hours=1)
            if change == "owner":
                s.recover_worker()

        with blocked_read(s, monkeypatch, s.work_next) as (work, pool):
            pool.submit(invalidate).result(timeout=2)
        work.result()
        assert {key: s.get("receipt_source", key, "lab") for key in pins} == pins
        assert "_superseded_by" not in s.get("run", run.id, "lab")


def test_late_decision_rechecks_authority_with_no_open_write(tmp_path, monkeypatch):
    with remote_studio(tmp_path) as (s, sdk, release, _, _):
        run, packet = _waiting(s, sdk, release)

        def decide():
            return reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet))

        with blocked_read(s, monkeypatch, decide) as (work, pool):
            assert not connection(s).in_transaction
            pool.submit(s.revoke, "lab", "reviewer", "review", actor="grant_admin").result(
                timeout=2
            )
        with pytest.raises(Denied):
            work.result()
        assert reviews.record(s, "lab", packet.packet.id)["decision"] is None
        assert s.get("run", run.id, "lab")["status"] == "awaiting_review"


def test_no_broker_transport_under_the_lock_from_submission_through_publication(
    tmp_path, monkeypatch
):
    with remote_studio(tmp_path) as (s, sdk, release, _, _):
        held = []
        original = s.broker.invoke

        def measured(call):
            held.append((s.lock._is_owned(), connection(s).in_transaction))
            return original(call)

        monkeypatch.setattr(s.broker, "invoke", measured)
        run, packet = _waiting(s, sdk, release)
        reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet))
        assert s.work_next()
        assert s.get("run", run.id, "lab")["status"] == "completed"
        assert held and set(held) == {(False, False)}


def test_late_refresh_never_writes_after_actual_file_lease_takeover(tmp_path, monkeypatch):
    with aged(tmp_path) as (s, _, _, _, clock, run, _, before):
        path, ring = s.store.path, s._ring
        with blocked_read(s, monkeypatch, s.work_next) as (work, pool):
            pool.submit(s.close).result(timeout=2)
            successor = Studio(path, key_provider=lambda: ring, broker_factory=lambda _: s.broker)
            try:
                assert successor.store.lease.held and not s.store.lease.held
                successor.clock, successor.review_policy = clock, s.review_policy
                clock.moment += timedelta(seconds=2)
                assert successor.work_next()
                newer = {rid: successor.get("receipt_source", rid, "lab") for rid in before}
                assert all(pin["as_of"] == clock() for pin in newer.values())
            finally:
                successor.close()
        work.result()
        check = Studio(path, key_provider=lambda: ring)
        try:
            assert {rid: check.get("receipt_source", rid, "lab") for rid in before} == newer
            assert check.get("run", run.id, "lab")["status"] == "awaiting_review"
        finally:
            check.close()


def test_unconfirmed_refresh_backs_off_across_restart(tmp_path):
    with aged(tmp_path) as (s, _, broker, source, clock, run, _, pins):
        source.down = True
        s.work_next()
        first = len(broker.log.lines)
        for _ in range(4):
            assert not s.work_next()
        assert len(broker.log.lines) == first
        path, ring, adapter, policy = s.store.path, s._ring, s.broker, s.review_policy
        s.close()
        successor = Studio(path, key_provider=lambda: ring, broker_factory=lambda _: adapter)
        try:
            successor.clock, successor.review_policy = clock, policy
            assert not successor.work_next()
            assert len(broker.log.lines) == first
            source.down = False
            clock.moment += timedelta(minutes=1)
            successor.work_next()
            assert all(
                successor.get("receipt_source", rid, "lab")["as_of"] == clock() for rid in pins
            )
        finally:
            successor.close()


def test_idle_query_cost_does_not_scale_with_review_or_source_backlog(tmp_path, capsys):
    s = Studio(tmp_path / "queue.sqlite")
    try:
        spec, release = active(s)
        run, saved = waiting(s, spec, release, "one-review")
        db = connection(s)
        moment = datetime.now(UTC)
        s.hold_clock = lambda: moment

        def measure():
            s._next_queue_sample = 0.0
            statements = []
            db.set_trace_callback(statements.append)
            try:
                assert not s.work_next()
            finally:
                db.set_trace_callback(None)
            assert not any("SELECT body,digest" in q for q in statements)
            return len(statements)

        s.telemetry = Telemetry(lambda _: None)
        small = measure()
        with s.store.write() as tx:
            for n in range(1000):
                tx.put("run", f"finished-{n}", "lab", {"status": "completed"})
            for n in range(200):
                # Scheduling hints only. Reading an unrelated body here would also fail binding.
                tx.put("run", f"waiting-{n}", "lab", {**run, "id": f"waiting-{n}"})
                hold = {
                    "since": moment.isoformat(),
                    "next_at": (moment + timedelta(hours=1)).isoformat(),
                }
                tx.put("run", f"held-{n}", "lab", {"status": "queued", "_source_hold": hold})
        large = measure()
        assert large <= small + 4 and large <= 12
        idle = measure()
        assert idle <= small
        with capsys.disabled():
            print(f"\nSQLite statements. One waiting {small}, backlog {large}, idle {idle}")
        assert not versions.reread_stale(s)
    finally:
        s.close()


def test_deadlines_drain_in_bounded_batches(tmp_path):
    s = Studio(tmp_path / "expiry.sqlite")
    try:
        spec, release = active(s)
        from workflow_studio_server.due_work import BATCH_SIZE

        for n in range(BATCH_SIZE + 2):
            waiting(s, spec, release, f"expiry-{n:03}")
        later(s, days=2)
        assert s.work_next()
        assert len(list(s.store.queued_everywhere(("awaiting_review",)))) == 2
        assert s.work_next()
        assert not list(s.store.queued_everywhere(("awaiting_review",)))
    finally:
        s.close()


def test_wake_is_after_commit_and_idle_delay_resets(tmp_path):
    from workflow_studio_server.health import IdleWait

    s = Studio(tmp_path / "wake.sqlite")
    try:
        _, release = active(s)
        wake = s.work_wake
        wake.clear()
        with pytest.raises(RuntimeError), s.store.write():
            s.submit("lab", release["id"], {"case_id": "CASE-1042"}, "rolled-back")
            assert not wake.is_set()
            raise RuntimeError()
        assert not wake.is_set()
        with s.store.write():
            s.submit("lab", release["id"], {"case_id": "CASE-1042"}, "committed")
            assert not wake.is_set()
        assert wake.is_set()
        idle = IdleWait(wake)
        assert idle.delay == 0.2
        idle.wait()
        assert not wake.is_set() and idle.delay == 0.2
        delays = []
        wake.wait = lambda seconds: delays.append(seconds) or False
        for _ in range(10):
            idle.wait()
        assert max(delays) == 5 and delays[:3] == [0.2, 0.4, 0.8]
        idle.wait(standby=True)
        assert delays[-1] == 1
        idle.reset()
        assert idle.delay == 0.2
    finally:
        s.close()


def test_scheduler_uses_indexed_range_reads_and_both_join_keys(tmp_path):
    from workflow_studio_server.store.due import Schedule
    from workflow_studio_server.store.migrate import _statements, load

    s = Studio(tmp_path / "plans.sqlite")
    try:
        db = connection(s)
        plans = []

        def explain(sql, **params):
            plans.extend(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params))
            return db.execute(sql, params)

        schedule = Schedule(explain, postgres=False)
        now = datetime.now(UTC)
        schedule.expiry(now, 3600, 8)
        schedule.retired(now, 8, None, None)
        schedule.refresh(now, 8)
        schedule.holds(now, 8)
        schedule.queue()
        schedule.claim("studio", now.isoformat())
        for name in ("expiry", "created", "held", "retired", "refresh", "status"):
            assert any(f"USING INDEX generic_{name} (" in row and "SEARCH" in row for row in plans)
        assert sum("SEARCH" in row and "INDEX generic_available (" in row for row in plans) == 2
        for name in ("release", "review"):
            assert any(f"generic_{name} (team=? AND <expr>=?)" in row for row in plans)
        assert not any("SCAN " in row for row in plans)
        assert not any("USE TEMP B-TREE" in row for row in plans)

        # The PostgreSQL stage exercises the actual upgrade. Simulate DDL name
        # resolution for both schema 3 layouts so IF NOT EXISTS cannot conceal a
        # stale index, even when the new definition has the same name.
        from pathlib import Path

        from workflow_studio_server.store.postgres import SCHEMA_NUMBER

        migrations = {m.number: m for m in load()}
        assert SCHEMA_NUMBER == max(migrations) == 6
        assert migrations[3].oldest_supported == migrations[5].oldest_supported == 1
        kept = (
            Path(__file__).resolve().parents[1]
            / "storage_tests/fixtures/schema3/0003_generic_due.sql"
        )
        expected = {q.split()[5]: q for q in Schedule(print, postgres=True).indexes()}
        for initial in (migrations[3].sql, kept.read_text()):
            installed = {q.split()[5]: q for q in _statements(initial)}
            for query in _statements(migrations[5].sql):
                if query.startswith("DROP INDEX IF EXISTS "):
                    for name in query.removeprefix("DROP INDEX IF EXISTS ").split(", "):
                        assert name in expected
                        installed.pop(name, None)
                else:
                    assert query.startswith("CREATE INDEX IF NOT EXISTS ")
                    installed.setdefault(query.split()[5], query)
            assert installed == expected
    finally:
        s.close()


def test_retry_and_not_before_are_both_enforced_with_no_claim_or_rewrite(tmp_path):
    s = Studio(tmp_path / "retry.sqlite")
    try:
        now = datetime.now(UTC)
        later_at = now + timedelta(minutes=1)
        with s.store.write() as tx:
            for key, first, second in [("a", now, later_at), ("b", later_at, now)]:
                tx.put(
                    "run",
                    key,
                    "lab",
                    {
                        "status": "queued",
                        "not_before": first.isoformat(),
                        "_source_hold": {"since": now.isoformat(), "next_at": second.isoformat()},
                    },
                )
        db = connection(s)
        writes = db.total_changes
        assert s.store.claim_next("worker", now.isoformat()) is None
        assert db.total_changes == writes
        assert s.store.claim_next("worker", later_at.isoformat()).run_id == "a"
        assert s.store.claim_next("worker", later_at.isoformat()).run_id == "b"
    finally:
        s.close()


def test_old_waits_are_reindexed_without_changing_evidence_and_denials_do_not_starve(
    tmp_path,
):
    from workflow_studio_server.due_work import BATCH_SIZE

    s = Studio(tmp_path / "legacy.sqlite")
    try:
        spec, release = active(s)
        run, saved = waiting(s, spec, release, "legacy-packet")
        pins = {
            k: s.get("receipt_source", k, "lab", required=False) for k in run["receipts"].values()
        }
        run.pop("_refresh_at")
        with s.store.write() as tx:
            tx.put("run", run["id"], "lab", run)
            for n in range(BATCH_SIZE):
                key = f"bad-{n}"
                tx.put("run", key, "lab", {**run, "id": key, "_submitter": "no-permission"})
        for _ in range(3):
            s.work_next()
        current = s.get("run", run["id"], "lab")
        assert current.pop("_refresh_at") > s.clock()
        assert current == run and s.get("review", run["_review_id"], "lab") == saved
        assert {k: s.get("receipt_source", k, "lab", required=False) for k in pins} == pins
        entries = [e for e in s.items("security_audit", "lab") if e["kind"] == "review_schedule"]
        assert [e["action"] for e in entries] == ["end_upgrade", "start_upgrade"]
    finally:
        s.close()


def test_claim_rollback_recovery_and_wait_metrics_are_numeric_only(tmp_path):
    from workflow_studio_server import due_work
    from workflow_studio_server.health import IdleWait

    s = Studio(tmp_path / "metrics.sqlite")
    try:
        events = []
        s.telemetry = Telemetry(events.append)
        now = datetime.now(UTC)
        s.clock = lambda: now.isoformat()
        s.hold_clock = lambda: now
        s.recover_worker()
        marker = "never-emit-this"
        with pytest.raises(RuntimeError), s.store.write() as tx:
            tx.put("run", marker, "lab", {"status": "queued"})
            raise RuntimeError(marker)
        with s.store.write() as tx:
            tx.put(
                "run",
                "a",
                "lab",
                {
                    "status": "queued",
                    "_state_since": (now - timedelta(minutes=16)).isoformat(),
                },
            )
            tx.put(
                "run",
                "b",
                "lab",
                {
                    "status": "queued",
                    "_source_hold": {
                        "since": (now - timedelta(hours=2)).isoformat(),
                        "next_at": (now + timedelta(minutes=10)).isoformat(),
                    },
                },
            )
            tx.put(
                "run",
                "c",
                "lab",
                {
                    "status": "running",
                    "_state_since": (now - timedelta(minutes=1)).isoformat(),
                },
            )
        due_work.sample_queue(s)
        IdleWait(s.work_wake, s.telemetry).wait()
        queue = next(e for e in events if e["event"] == "generic_queue")
        assert queue["rollbacks"] == 1
        assert queue["queue_age_seconds"] == 960 and queue["source_wait_seconds"] == 7200
        assert queue["run_stuck"] and queue["source_stuck"] and queue["waiting_for_source"] == 1
        assert {"generic_recovery", "generic_wait"} <= {e["event"] for e in events}
        assert marker not in repr(events)
    finally:
        s.close()


def test_different_broker_edition_and_future_time_cannot_publish_a_successor(tmp_path, monkeypatch):
    with aged(tmp_path) as (s, _, _, _, clock, run, _, pins):
        real = s.broker_client.reread

        def future(*args):
            answer = real(*args)
            return {
                **answer,
                "as_of": (clock.moment + timedelta(days=1)).isoformat(),
                "version": "next",
            }

        monkeypatch.setattr(s.broker_client, "reread", future)
        s.work_next()
        assert {key: s.get("receipt_source", key, "lab") for key in pins} == pins
        assert s.get("run", run.id, "lab")["status"] == "awaiting_review"
        assert len(s.keys("run", "lab")) == 1


def test_expired_remote_confirmation_cannot_record_a_decision(tmp_path, monkeypatch):
    from workflow_studio_server import freshness

    with remote_studio(tmp_path) as (s, sdk, release, _, _):
        run, packet = _waiting(s, sdk, release)
        seconds = [0.0]
        monkeypatch.setattr(freshness, "monotonic", lambda: seconds[0])
        with blocked_read(
            s,
            monkeypatch,
            lambda: reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet)),
        ) as (work, _):
            seconds[0] += 30
        with pytest.raises(Denied):
            work.result()
        assert s.get("run", run.id, "lab")["status"] == "awaiting_review"
        assert reviews.record(s, "lab", packet.packet.id)["decision"] is None


def test_a_concurrent_pass_cannot_duplicate_a_refresh_claim(tmp_path, monkeypatch):
    with aged(tmp_path) as (s, _, _, _, clock, run, _, pins):
        with blocked_read(s, monkeypatch, s.work_next) as (work, pool):
            assert not pool.submit(s.work_next).result(timeout=2)
            assert {key: s.get("receipt_source", key, "lab") for key in pins} == pins
        assert work.result()
        assert all(s.get("receipt_source", rid, "lab")["as_of"] == clock() for rid in pins)
        assert s.get("run", run.id, "lab")["status"] == "awaiting_review"
