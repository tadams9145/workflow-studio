"""Audit scans must yield to callers and only publish a coherent view."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

import pytest
from workflow_studio_server import content_access as retention
from workflow_studio_server.contracts import Denied
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection

from studio_tests.test_audit_index import append
from studio_tests.test_retention_batches import NOW, POLICY, _run


@pytest.mark.parametrize("during", ["history", "bindings"])
def test_a_concurrent_commit_cannot_force_verification_under_the_service_lock(
    tmp_path, monkeypatch, during
):
    with closing(Studio(tmp_path / "race.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        _run(service, 1)
        with service.joined():
            for n in range(101):
                append(service, n)
        observed = []
        injected = False

        def checking(phase, original):
            def check(*args, **kwargs):
                nonlocal injected
                assert not service.lock._is_owned(), phase
                observed.append(phase)
                if not injected and phase == during:
                    injected = True
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pool.submit(append, service, 101).result(timeout=4)
                return original(*args, **kwargs)

            return check

        with monkeypatch.context() as patch:
            for phase, obj, name in (
                ("history", chain, "_check_entry"),
                ("authority", chain, "_authority_rows"),
                ("bindings", service.store, "verify_retention_bindings"),
                ("anchor", chain.anchors, "head"),
            ):
                patch.setattr(obj, name, checking(phase, getattr(obj, name)))
            report = retention.retention_due(service, "lab", POLICY, now=NOW)
        assert injected and report.deleted["requests"] == ["r1"]
        assert set(observed) == {"anchor", "history", "authority", "bindings"}
        assert chain.verify("lab") == {"status": "ok", "sequence": 103}


@pytest.mark.parametrize("incremental", [False, True])
def test_periodic_verification_retries_a_mixed_view_without_publishing_it(
    tmp_path, monkeypatch, incremental
):
    with closing(Studio(tmp_path / "tick.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        append(service, 1)
        assert chain.verify("lab")["status"] == "ok"
        append(service, 2)
        events, reports = [], []
        publish = chain._report

        def record(team, report):
            assert service.lock._is_owned()
            reports.append(report)
            return publish(team, report)

        def check(name, original):
            def checked(*args, **kwargs):
                assert not service.lock._is_owned(), name
                if name == "_authority_rows" and name not in events:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pool.submit(append, service, 3).result(timeout=4)
                events.append(name)
                return original(*args, **kwargs)

            return checked

        with monkeypatch.context() as patch:
            patch.setattr(chain, "_report", record)
            for obj, name in (
                (chain.anchors, "teams"),
                (chain.anchors, "head"),
                (chain, "_check_entry"),
                (chain, "_authority_rows"),
            ):
                patch.setattr(obj, name, check(name, getattr(obj, name)))
            chain.tick(incremental=incremental)
        assert events.count("_authority_rows") >= 2
        assert reports == [{"status": "ok", "sequence": 3}]
        assert chain._checkpoints["lab"][0] == 3


def test_unrelated_traffic_cannot_starve_a_retention_sweep(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "active.sqlite", fixtures=False)) as service:
        _run(service, 1)
        _run(service, 2)
        chain = service.audit_chain
        original = chain.anchors.head
        writes = []

        def ingress(*args):
            assert not service.lock._is_owned()
            assert len(writes) < 10
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(append, service, len(writes), "other").result(timeout=4)
                pool.submit(service.put, "note", "last", "lab", {"n": len(writes)}).result(
                    timeout=4
                )
            writes.append(True)
            return original(*args)

        with monkeypatch.context() as patch:
            patch.setattr(chain.anchors, "head", ingress)
            for expected in ("r2", "r1"):
                report = retention.retention_due(service, "lab", POLICY, now=NOW, batch_size=1)
                assert report.deleted["requests"] == [expected]
        assert len(writes) == 2
        assert chain.verify("lab")["status"] == "ok"


def test_a_write_before_the_transaction_cannot_evade_the_revision_fence(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "late.sqlite", fixtures=False)) as service:
        _run(service, 1)
        original = service.store.write
        injected = False

        @contextmanager
        def raced():
            nonlocal injected
            if not injected:
                injected = True
                connection(service).execute("UPDATE documents SET body='{}' WHERE kind='request'")
            with original() as tx:
                yield tx

        monkeypatch.setattr(service.store, "write", raced)
        with pytest.raises(Denied, match="retention_audit_unverified|integrity_failed"):
            retention.retention_due(service, "lab", POLICY, now=NOW)
        assert service.get("run", "r1", "lab")
        assert service.get("type_request", "r1", "lab")
        assert service.audit_chain.tail("lab") is None
        assert not retention.retention_proven(service, "lab", "r1")


def test_historical_rewrite_during_scan_cannot_be_hidden_by_a_later_append(tmp_path, monkeypatch):
    from workflow_studio_server.recording import entry_id

    with closing(Studio(tmp_path / "rewritten.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        _run(service, 1)
        for n in range(4):
            append(service, n)
        original = chain._authority_rows
        injected = False

        def rewrite(*args):
            nonlocal injected
            assert not service.lock._is_owned()
            if not injected:
                injected = True
                connection(service).execute(
                    "UPDATE documents SET body='{}' WHERE kind='audit_access' AND id=?",
                    (entry_id(2),),
                )
                append(service, 5)
            return original(*args)

        with monkeypatch.context() as patch:
            patch.setattr(chain, "_authority_rows", rewrite)
            with pytest.raises(Denied, match="retention_audit_unverified"):
                retention.retention_due(service, "lab", POLICY, now=NOW)
        assert chain.reports["lab"] == {
            "status": "integrity_failed",
            "sequence": 2,
            "reason": "audit_record",
        }
        assert service.get("run", "r1", "lab")
        assert not retention.retention_proven(service, "lab", "r1")


def test_contention_is_bounded_and_a_retry_resumes_when_the_writer_settles(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "busy.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        _run(service, 1)
        append(service, 1)
        chain.tick()
        original = chain._authority_rows
        checked = []

        def busy(*args):
            assert not service.lock._is_owned()
            result = original(*args)
            checked.append(True)
            assert len(checked) <= 6
            append(service, len(checked) + 1)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(chain, "_authority_rows", busy)
            with pytest.raises(Denied, match="retention_audit_unverified"):
                retention.retention_due(service, "lab", POLICY, now=NOW)
            assert service.get("run", "r1", "lab")
            assert service.get("retention_state", "daily", "lab", required=False) is None
            chain.tick(incremental=True)
            assert chain._retry_verification
            assert chain.reports["lab"] == {"status": "ok", "sequence": 1}

        chain.tick(incremental=True)
        assert not chain._retry_verification
        assert chain.reports["lab"] == {"status": "ok", "sequence": 1 + len(checked)}
        report = retention.retention_due(service, "lab", POLICY, now=NOW)
        assert report.deleted["requests"] == ["r1"]


def test_verified_prefix_is_reused_across_appends_and_replaced_after_direct_edits(
    tmp_path, monkeypatch
):
    from workflow_studio_server.recording import entry_id

    with closing(Studio(tmp_path / "progress.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        with service.joined():
            for n in range(250):
                append(service, n)
        chain.tick()
        checked = []
        original = chain._check_entry

        def track(team, entry, sequence, previous):
            assert not service.lock._is_owned()
            checked.append(sequence)
            return original(team, entry, sequence, previous)

        with monkeypatch.context() as patch:
            patch.setattr(chain, "_check_entry", track)
            append(service, 250)
            chain.flush()
            checked.clear()
            chain.tick(incremental=True)
            assert checked == [251]
            connection(service).execute(
                "UPDATE documents SET body='{}' WHERE kind='security_audit' AND id=?",
                (entry_id(3),),
            )
            chain.tick(incremental=True)
            assert chain.reports["lab"] == {
                "status": "integrity_failed",
                "sequence": 3,
                "reason": "audit_record",
            }
            assert "lab" not in chain._checkpoints


def test_revision_counters_cover_the_same_rows_on_both_stores(tmp_path):
    import re

    from workflow_studio_server import recording
    from workflow_studio_server.store import journal, migrate

    migration = next(m for m in migrate.load() if m.number == 6)
    table, callback, trigger = migrate._statements(migration.sql)
    assert table.startswith("CREATE TABLE studio_audit_revisions")
    assert callback.startswith("CREATE FUNCTION studio_note_audit_revision")
    assert "RETURN NULL;" in callback and callback.endswith("$revision$")
    assert trigger.startswith("CREATE TRIGGER studio_document_revision")
    assert "UPDATE OF kind, id, team, body, digest" in trigger
    assert recording.AUTHORITY_KINDS <= journal._EVIDENCE
    labels = set(re.findall(r"'([a-z0-9_]+)'", callback))
    assert labels == journal._LINKS | journal._EVIDENCE | set(journal.JOURNAL_KINDS)
    with closing(Studio(tmp_path / "counters.sqlite", fixtures=False)) as service:
        store = service.store
        for kind in sorted(labels):
            prior = store.retention_revision("lab")
            with store.write() as tx:
                tx.insert(kind, "audit-witness", "lab", {"example": True})
            inserted = store.retention_revision("lab")
            assert inserted != prior
            connection(service).execute(
                "UPDATE documents SET body=body WHERE team='lab' AND kind=?", (kind,)
            )
            edited = store.retention_revision("lab")
            assert edited != inserted
            if kind in journal.JOURNAL_KINDS:
                assert not edited.extends(inserted)
            with store.write() as tx:
                tx.delete(kind, "audit-witness", "lab")
            assert store.retention_revision("lab") != edited


def test_migration_statements_keep_dollar_quoted_procedures_intact():
    from workflow_studio_server.store.migrate import _statements

    procedure = (
        "CREATE FUNCTION f() RETURNS void AS $$ BEGIN PERFORM 1; RETURN; END; $$ LANGUAGE plpgsql"
    )
    assert _statements(procedure + ";\nSELECT 2;") == [procedure, "SELECT 2"]
    with pytest.raises(ValueError, match="Unterminated dollar-quoted"):
        _statements("CREATE FUNCTION f() RETURNS void AS $body$ BEGIN RETURN;")


def test_a_slow_preflight_cannot_overwrite_a_newer_restore_hold(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "superseded.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        _run(service, 1)
        append(service, 1)
        chain.flush()
        original = chain.anchors.head
        head = original(service._store_id, "lab")
        ahead = {**head, "sequence": head["sequence"] + 1}
        calls = []

        def overlapping(*args):
            calls.append(True)
            if len(calls) == 1:
                # Another verification has already seen the later external
                # witness by the time this older read returns.
                with service.lock:
                    chain._report(
                        "lab", {"status": "restore_required", "sequence": 1, "anchored": 2}
                    )
                return head
            return ahead

        monkeypatch.setattr(chain.anchors, "head", overlapping)
        with pytest.raises(Denied, match="retention_audit_unverified"):
            retention.retention_due(service, "lab", POLICY, now=NOW)
        assert len(calls) >= 2 and chain.status("lab") == "restore_required"
        assert service.get("run", "r1", "lab")
        assert not retention.retention_proven(service, "lab", "r1")


def test_an_instrumented_writer_can_delegate_to_the_checked_transaction(tmp_path, monkeypatch):
    from workflow_studio_server import audit_retention

    with closing(Studio(tmp_path / "delegation.sqlite", fixtures=False)) as service:
        _run(service, 1)
        chain = service.audit_chain
        original = chain.anchors.head
        checked = []

        def head(*args):
            assert not service.lock._is_owned()
            checked.append(True)
            return original(*args)

        def instrumented(*args, **kwargs):
            assert service.store.in_transaction
            return audit_retention.apply(*args, **kwargs)

        monkeypatch.setattr(chain.anchors, "head", head)
        report = retention.retention_due(service, "lab", POLICY, now=NOW, apply=instrumented)
        assert report.deleted["requests"] == ["r1"] and checked == [True]
        assert retention.retention_proven(service, "lab", "r1")
