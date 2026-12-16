"""Retention checkpoints count examined candidates and commit with the deletion proof."""

from contextlib import closing
from datetime import timedelta

import pytest
from workflow_studio_server import content_access as retention
from workflow_studio_server.contracts import digest
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection

THEN = "2026-01-01T00:00:00+00:00"
NOW = "2026-01-05T00:00:00+00:00"
POLICY = retention.RetentionPolicy(requests=timedelta(days=1), access_records=timedelta(days=1))


def _run(service, n, *, finished=THEN):
    key = f"r{n}"
    service.put(
        "run",
        key,
        "lab",
        {"id": key, "team": "lab", "status": "blocked", "finished_at": finished, "receipts": {}},
    )
    service.put("request", key, "lab", {"run_id": key})
    service.put("type_request", key, "lab", {"synthetic": True})


def _no_scan(*args, **kwargs):
    pytest.fail("retention must use bounded pages and indexed family lookups")


def test_daily_retention_resumes_from_examined_keys_and_records_each_atomic_batch(
    tmp_path, monkeypatch
):
    path = tmp_path / "retention.sqlite"
    with closing(Studio(path, fixtures=False)) as service:
        with service.joined():
            for n in range(6):
                _run(service, n, finished=NOW if n >= 4 else THEN)
            service.put("access_record", "a", "lab", {"read_at": THEN})
            service.put("request_content_access", "b", "lab", {"at": THEN})
            service.put("access_record", "a", "other", {"read_at": THEN})
        monkeypatch.setattr(service.store, "keys", _no_scan)
        first = retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=2)
        assert first.more and first.deleted["requests"] == []
        assert service.get("run", "r3", "lab")
    with closing(Studio(path, fixtures=False)) as service:
        monkeypatch.setattr(service.store, "keys", _no_scan)
        _run(service, 6)  # Inserted behind the cursor, picked up on the next sweep.
        deleted, reads = [], []
        for _ in range(8):
            result = retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=2)
            assert result is not None
            assert sum(result.counts.values()) <= 2
            deleted.extend(result.deleted["requests"])
            reads.extend(result.deleted["access_records"])
            entry = service.audit_chain.tail("lab")
            assert entry["action"] == "retention"
            assert entry["digest"] == result.ids_digest == digest(result.deleted)
            if not result.more:
                break
        assert not result.more
        assert sorted(deleted) == ["r0", "r1", "r2", "r3"] and reads == ["a", "b"]
        assert retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=2) is None
        for key in deleted:
            assert retention.retention_proven(service, "lab", key)
            assert service.get("request", key, "lab")
            assert service.get("type_request", key, "lab", required=False) is None
        assert service.get("run", "r6", "lab")
        assert service.get("access_record", "a", "other")
        assert service.audit_chain.verify("lab")["status"] == "ok"


def test_lost_proof_rolls_back_batch_progress_deletion_and_event(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "retention.sqlite", fixtures=False)) as service:
        for n in range(3):
            _run(service, n)
        original = retention._record_retention

        def crash(*args):
            original(*args)
            raise RuntimeError("synthetic interruption")

        with monkeypatch.context() as patch:
            patch.setattr(retention, "_record_retention", crash)
            with pytest.raises(RuntimeError, match="synthetic interruption"):
                retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
        assert service.get("retention_state", "daily", "lab", required=False) is None
        assert service.audit_chain.tail("lab") is None
        assert service.get("run", "r2", "lab")
        assert service.get("type_request", "r2", "lab")
        assert not retention.retention_proven(service, "lab", "r2")
        report = retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
        assert report.more and report.deleted["requests"] == ["r2"]
        assert retention.retention_proven(service, "lab", "r2")


def test_related_requests_and_downloads_seek_by_run_and_verify_bindings(tmp_path):
    with closing(Studio(tmp_path / "related.sqlite", fixtures=False)) as service:
        for kind in ("request", "attachment_download_intent", "attachment_download_receipt"):
            with service.joined():
                for i in range(75):
                    binding = {"run_id": "selected" if i % 2 else "other", "workspace": "lab"}
                    body = binding if kind == "request" else {"binding": binding}
                    service.put(kind, f"k{i:02}", "lab", body)
            db = connection(service)
            queries = []
            db.set_trace_callback(queries.append)
            try:
                keys = list(service.store.related_keys(kind, "lab", "selected"))
            finally:
                db.set_trace_callback(None)
            assert keys == [f"k{i:02}" for i in range(1, 75, 2)]
            plan = str(db.execute("EXPLAIN QUERY PLAN " + queries[0]).fetchall())
            assert "documents_related" in plan and "TEMP B-TREE" not in plan


def test_a_writer_returning_a_mismatched_event_cannot_advance_progress(tmp_path):
    from workflow_studio_server import audit_retention
    from workflow_studio_server.contracts import Denied

    def mismatched(*args, **kwargs):
        event = audit_retention.apply(*args, **kwargs)
        return {**event, "digest": digest("different selection")}

    with closing(Studio(tmp_path / "retention.sqlite", fixtures=False)) as service:
        _run(service, 1)
        with pytest.raises(Denied, match="retention_writer_unavailable"):
            retention.run_retention(service, "lab", POLICY, now=NOW, apply=mismatched)
        assert service.get("run", "r1", "lab")
        assert service.audit_chain.tail("lab") is None


def test_policy_change_restarts_the_scan_and_new_sweep_uses_new_cutoff(tmp_path):
    with closing(Studio(tmp_path / "retention.sqlite", fixtures=False)) as service:
        _run(service, 1)
        _run(service, 2)
        policy = retention.RetentionPolicy(requests=timedelta(days=10))
        first = retention.run_retention(service, "lab", policy, now=NOW, batch_size=1)
        assert first.more and not first.deleted["requests"]
        changed = retention.run_retention(service, "lab", POLICY, now=NOW, batch_size=1)
        assert changed.more and changed.deleted["requests"] == ["r2"]
        complete = retention.run_retention(service, "lab", POLICY, now=NOW)
        assert not complete.more and complete.deleted["requests"] == ["r1"]
        assert service.get("retention_state", "manual", "lab", required=False) is None


def test_many_retention_events_do_not_rehash_every_surviving_result(tmp_path, monkeypatch):
    from workflow_studio_server import recording

    with closing(Studio(tmp_path / "proofs.sqlite", fixtures=False)) as service:
        with service.joined():
            proofs = []
            for n in range(60):
                key = str(n)
                body = {"result": {"n": n}}
                event = recording.change(
                    service,
                    "lab",
                    "studio",
                    "save_result",
                    "run",
                    key,
                    digest(body["result"]),
                    recording.Change("run", key, body),
                )
                proofs.append(
                    recording.retention_proof("run", key, event["sequence"], event["digest"])
                )
            for n, proof in enumerate(proofs):
                with service.store.write() as tx:
                    tx.delete("run", str(n), "lab")
                recording.change(
                    service,
                    "lab",
                    "studio",
                    "retention",
                    "retention",
                    "requests=1",
                    digest([str(n)]),
                    actor_kind="system",
                    retention_proofs=[proof],
                )
        count = 0
        original = recording.retention_proof

        def observe(*args):
            nonlocal count
            count += 1
            return original(*args)

        monkeypatch.setattr(recording, "retention_proof", observe)
        assert service.audit_chain.verify("lab")["status"] == "ok"
        assert count <= 2 * len(proofs)


def test_an_access_only_deletion_without_an_event_cannot_commit(tmp_path):
    from workflow_studio_server.contracts import Denied

    def unrecorded(s, team, deleted, **kwargs):
        with s.store.write() as tx:
            tx.delete("access_record", deleted["access_records"][0], team)

    with closing(Studio(tmp_path / "missing-event.sqlite", fixtures=False)) as service:
        service.put("access_record", "old", "lab", {"read_at": THEN})
        with pytest.raises(Denied, match="retention_writer_unavailable"):
            retention.retention_due(service, "lab", POLICY, now=NOW, apply=unrecorded)
        assert service.get("access_record", "old", "lab")
        assert service.get("retention_state", "daily", "lab", required=False) is None


def test_full_preflight_finishes_before_the_batch_write_transaction(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "preflight.sqlite", fixtures=False)) as service:
        _run(service, 1)
        observed = []
        verify = service.audit_chain.verify

        def checked(*args, **kwargs):
            observed.append(service.store.in_transaction)
            return verify(*args, **kwargs)

        monkeypatch.setattr(service.audit_chain, "verify", checked)
        report = retention.run_retention(service, "lab", POLICY, now=NOW)
        assert observed == [False]
        assert report.deleted["requests"] == ["r1"]
        assert retention.retention_proven(service, "lab", "r1")


@pytest.mark.parametrize("last_run", [None, THEN])
def test_daily_progress_does_not_hide_a_due_sweep_from_a_legacy_scheduler(tmp_path, last_run):
    path = tmp_path / "rollback.sqlite"
    with closing(Studio(path, fixtures=False)) as service:
        old = {"last_run": last_run} if last_run else None
        if old:
            service.put("retention_state", "daily", "lab", old)
        for n in range(3):
            _run(service, n)
        first = retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
        assert first.more and first.deleted["requests"] == ["r2"]
        assert service.get("retention_state", "daily", "lab", required=False) == old
    with closing(Studio(path, fixtures=False)) as service:
        # UAT-3's eligibility condition. Its completion must invalidate the old cursor.
        state = service.get("retention_state", "daily", "lab", required=False)
        if state is None or retention._before(
            state.get("last_run"), retention._moment(NOW) - timedelta(days=1)
        ):
            service.put("retention_state", "daily", "lab", {"last_run": NOW})
        assert service.get("retention_state", "daily", "lab") == {"last_run": NOW}
        _run(service, 3, finished=NOW)
    with closing(Studio(path, fixtures=False)) as service:
        assert retention.retention_due(service, "lab", POLICY, now=NOW) is None
        later = "2026-01-07T00:00:00+00:00"
        final = retention.retention_due(service, "lab", POLICY, now=later)
        assert not final.more and final.deleted["requests"] == ["r0", "r1", "r3"]
        assert service.get("retention_state", "daily", "lab") == {"last_run": later}
        assert service.get("retention_state", "daily_progress", "lab", required=False) is None
        assert service.audit_chain.verify("lab")["status"] == "ok"


@pytest.mark.parametrize(
    "kind", ["request", "attachment_download_intent", "attachment_download_receipt"]
)
@pytest.mark.parametrize("broken", ["renamed", "unreadable"])
def test_a_damaged_binding_cannot_hide_content_from_retention(tmp_path, kind, broken):
    from workflow_studio_server.contracts import Denied
    from workflow_studio_server.pricing_v2 import admission

    with closing(Studio(tmp_path / "binding.sqlite", fixtures=False)) as service:
        if kind == "request":
            _run(service, 1)
            key, run_kind = "r1", "run"
        else:
            key, run_kind = "dl_test", admission.RUNS
            service.put(
                run_kind, "r1", "lab", {"id": "r1", "status": "closed", "closed": {"at": THEN}}
            )
            service.put(
                kind, key, "lab", {"binding": {"workspace": "lab", "run_id": "r1", "call_id": key}}
            )
        db = connection(service)
        replacement = "replace(body, 'r1', 'r2')" if broken == "renamed" else "'{'"
        db.execute(f"UPDATE documents SET body={replacement} WHERE kind=? AND id=?", (kind, key))
        with pytest.raises(Denied, match="integrity_failed"):
            service.get(kind, key, "lab")
        # The SQL run-id predicate is now false for the very row we must prove.
        with pytest.raises(Denied, match="integrity_failed|retention_ineligible"):
            retention.retention_due(service, "lab", POLICY, now=NOW)
        assert service.get(run_kind, "r1", "lab")
        assert not retention.retention_proven(service, "lab", "r1")
        assert service.audit_chain.tail("lab") is None
        if kind == "request":
            assert service.get("type_request", key, "lab")


def test_a_missing_request_binding_cannot_leave_an_orphan_typed_form(tmp_path):
    from workflow_studio_server.contracts import Denied

    with closing(Studio(tmp_path / "orphan.sqlite", fixtures=False)) as service:
        _run(service, 1)
        with service.store.write() as tx:
            tx.delete("request", "r1", "lab")
        with pytest.raises(Denied, match="integrity_failed|retention_ineligible"):
            retention.run_retention(service, "lab", POLICY, now=NOW)
        assert service.get("run", "r1", "lab")
        assert service.get("type_request", "r1", "lab")
        assert service.audit_chain.tail("lab") is None


def test_uninterrupted_sweep_verifies_history_once_even_with_empty_pages(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "once.sqlite", fixtures=False)) as service:
        for n in range(9):
            _run(service, n, finished=NOW if n >= 4 else THEN)
        checks = []
        verify = service.audit_chain.verify

        def observe(*args, **kwargs):
            checks.append(service.store.in_transaction)
            return verify(*args, **kwargs)

        monkeypatch.setattr(service.audit_chain, "verify", observe)
        deleted = []
        for _ in range(16):
            report = retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
            deleted.extend(report.deleted["requests"])
            if not report.more:
                break
        assert not report.more and deleted == ["r3", "r2", "r1", "r0"]
        assert checks == [False]
        assert verify("lab")["status"] == "ok"


@pytest.mark.parametrize("damage", ["binding", "journal", "external"])
def test_damage_between_pages_invalidates_the_prior_verification(tmp_path, damage):
    import sqlite3

    from workflow_studio_server.contracts import Denied

    path = tmp_path / "changed.sqlite"
    with closing(Studio(path, fixtures=False)) as service:
        for n in range(3):
            _run(service, n)
        first = retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
        assert first.more and first.deleted["requests"] == ["r2"]
        db = connection(service)
        if damage == "journal":
            db.execute("UPDATE documents SET body='{}' WHERE kind='security_audit'")
        else:
            sql = "UPDATE documents SET body=replace(body, 'r1', 'r5') WHERE kind='request' AND id='r1'"
            if damage == "external":
                with closing(sqlite3.connect(path, isolation_level=None)) as external:
                    external.execute(sql)
            else:
                db.execute(sql)
        with pytest.raises(Denied):
            retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
        assert service.get("run", "r1", "lab")
        assert service.get("type_request", "r1", "lab")
        assert not retention.retention_proven(service, "lab", "r1")


def test_retention_anchor_read_and_journal_hashing_release_the_service_lock(tmp_path, monkeypatch):
    from studio_tests.test_audit_index import append

    with closing(Studio(tmp_path / "optimistic.sqlite", fixtures=False)) as service:
        for n in range(105):
            append(service, n)
        _run(service, 1)
        chain = service.audit_chain
        read, check = chain.anchors.head, chain._check_entry
        observed = []

        def observed_head(*args):
            observed.append("anchor")
            assert not service.lock._is_owned()
            return read(*args)

        def observed_check(*args):
            observed.append("link")
            assert not service.lock._is_owned()
            return check(*args)

        with monkeypatch.context() as patch:
            patch.setattr(chain.anchors, "head", observed_head)
            patch.setattr(chain, "_check_entry", observed_check)
            assert retention.run_retention(service, "lab", POLICY, now=NOW).deleted["requests"] == [
                "r1"
            ]
        assert "anchor" in observed
        assert observed.count("link") >= 105
        assert chain.verify("lab")["status"] == "ok"


def test_an_interleaved_change_requires_a_fresh_preflight_before_any_deletion(
    tmp_path, monkeypatch
):
    from workflow_studio_server.contracts import Denied

    from studio_tests.test_audit_index import append

    with closing(Studio(tmp_path / "during-check.sqlite", fixtures=False)) as service:
        append(service, 1)
        _run(service, 1)
        original = service.audit_chain.verify
        damage = True

        def changed(*args, **kwargs):
            nonlocal damage
            result = original(*args, **kwargs)
            if damage:
                damage = False
                connection(service).execute(
                    "UPDATE documents SET body='{}' WHERE kind='audit_access'"
                )
            return result

        monkeypatch.setattr(service.audit_chain, "verify", changed)
        with pytest.raises(Denied, match="retention_audit_unverified"):
            retention.run_retention(service, "lab", POLICY, now=NOW)
        assert service.get("run", "r1", "lab")
        assert not retention.retention_proven(service, "lab", "r1")


def test_a_new_external_restore_hold_stops_cached_progress(tmp_path, monkeypatch):
    from workflow_studio_server.contracts import Denied

    with closing(Studio(tmp_path / "restore.sqlite", fixtures=False)) as service:
        _run(service, 1)
        _run(service, 2)
        assert retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1).more
        service.audit_chain.flush()
        head = service.audit_chain.anchors.head(service._store_id, "lab")
        monkeypatch.setattr(
            service.audit_chain.anchors, "head", lambda *args: {**head, "sequence": 2}
        )
        with pytest.raises(Denied, match="retention_audit_unverified"):
            retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
        assert service.audit_chain.status("lab") == "restore_required"
        assert service.get("run", "r1", "lab")


def test_a_duplicate_json_field_cannot_hide_a_signed_request_from_the_index(tmp_path):
    from workflow_studio_server.contracts import Denied

    with closing(Studio(tmp_path / "ambiguous.sqlite", fixtures=False)) as service:
        _run(service, 1)
        db = connection(service)
        # JSON readers can disagree about duplicate properties. The signed read
        # sees the last value and SQLite's expression index sees the first.
        db.execute(
            """UPDATE documents SET body='{"run_id":"other","run_id":"r1"}'
            WHERE kind='request' AND id='r1'"""
        )
        assert service.get("request", "r1", "lab")["run_id"] == "r1"
        with pytest.raises(Denied, match="integrity_failed"):
            retention.run_retention(service, "lab", POLICY, now=NOW)
        assert service.get("type_request", "r1", "lab")
        assert service.get("run", "r1", "lab")
        assert service.audit_chain.tail("lab") is None


def test_finished_candidates_seek_past_newer_outstanding_runs_in_both_executors(tmp_path):
    from workflow_studio_server.pricing_v2 import admission

    with closing(Studio(tmp_path / "status.sqlite", fixtures=False)) as service:
        with service.joined():
            _run(service, 1)
            service.put(
                admission.RUNS,
                "old",
                "lab",
                {"id": "old", "status": "closed", "closed": {"at": THEN}},
            )
            for n in range(101):
                for kind in ("run", admission.RUNS):
                    service.put(kind, f"future{n}", "lab", {"id": f"future{n}", "status": "queued"})
        db = connection(service)
        queries = []
        db.set_trace_callback(queries.append)
        try:
            report = retention.run_retention(service, "lab", POLICY, now=NOW)
        finally:
            db.set_trace_callback(None)
        assert not report.more and report.deleted["requests"] == ["old", "r1"]
        for kind in ("run", admission.RUNS):
            plans = [
                str(db.execute("EXPLAIN QUERY PLAN " + q).fetchall())
                for q in queries
                if f"retention_{kind}" in q and q.startswith("SELECT")
            ]
            assert plans and all("SEARCH" in plan and "TEMP B-TREE" not in plan for plan in plans)
            assert service.get(kind, "future100", "lab")["status"] == "queued"
