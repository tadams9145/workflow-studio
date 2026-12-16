"""PC-11 exercises the real Studio writer, verifier and restore boundary."""

import shutil
from contextlib import ExitStack

import pytest
from workflow_studio_server.contracts import Denied
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection

from studio_tests.test_release_suspension import (
    decision,
    supplier_release,
    waiting_review,
    workspace,
)


def test_decision_and_result_link_to_audited_review_evidence(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        release, inputs = supplier_release(space)
        owner = space["release-owner"]
        owner.client.activate(release)
        run, review = waiting_review(space, release, inputs, "audit-request")
        response = space["reviewer"].post(
            f"/api/reviews/{review}/decisions", decision(space, review).model_dump()
        )
        assert response.is_success, response.text
        while space.studio.work_next():
            pass
        records = owner.get("/api/audit?limit=100").json()
        assert records[0]["action"] == "save_result"
        assert records[0]["request_id"] == run
        decided = next(row for row in records if row["action"] == "review_decision")
        assert (
            decided["packet_digest"] == space.studio.get("review", review, "lab")["packet_digest"]
        )
        assert owner.post("/api/audit/verify").json()["status"] == "ok"
        packet = space.studio.get("review", review, "lab")["packet"]
        receipt = next(iter(packet["receipt_digests"]))
        with connection(space.studio):
            connection(space.studio).execute(
                "DELETE FROM documents WHERE kind='receipt' AND id=?", (receipt,)
            )
        assert owner.post("/api/audit/verify").json()["status"] == "integrity_failed"


def test_restore_refuses_activation_and_reapplies_lost_suspension(tmp_path):
    path = tmp_path / "studio.sqlite"
    backup = tmp_path / "backup.sqlite"
    s = Studio(path)
    release = s.publish("lab", "service-brief", 1)["id"]
    s.activate("lab", release, actor="publisher")
    s.close()
    shutil.copyfile(path, backup)
    s = Studio(path)
    s.quarantine("lab", release, actor="publisher")
    s.close()
    shutil.copyfile(backup, path)

    s = Studio(path)
    try:
        with pytest.raises(Denied, match="restore_reconciliation_required"):
            s.activate("lab", release, actor="publisher")
        outcome = s.audit_chain.reconcile("lab", "publisher")
        assert [row["action"] for row in outcome["lost"]] == ["quarantine"]
        assert s.get("release_governance", release, "lab")["status"] == "quarantined"
        assert s.audit_chain.verify("lab")["status"] == "ok"
    finally:
        s.close()


@pytest.mark.parametrize("tamper", ["change", "delete", "unrecorded"])
def test_verifier_detects_tampering(tmp_path, tamper):
    s = Studio(tmp_path / "studio.sqlite")
    try:
        s.publish("lab", "service-brief", 1)
        newest = s.keys("security_audit", "lab")[0]
        with connection(s):
            if tamper == "change":
                connection(s).execute(
                    "UPDATE documents SET body='{}' WHERE kind='security_audit' AND id=?", (newest,)
                )
            elif tamper == "delete":
                connection(s).execute(
                    "DELETE FROM documents WHERE kind='security_audit' AND id=?", (newest,)
                )
            else:
                # A holder of the signing key can bypass the recorder, but cannot bypass pairing.
                s.put("logic_approval", "unrecorded", "lab", {"digest": "0" * 64})
        assert s.audit_chain.verify("lab")["status"] != "ok"
    finally:
        s.close()


def test_rotation_reads_old_rows_and_resigns_them_in_batches(tmp_path):
    from workflow_studio_server.row_auth import KeyRing

    path = tmp_path / "studio.sqlite"
    old = b"old synthetic key" * 3
    new = b"new synthetic key" * 3
    s = Studio(path, key_provider=lambda: old)
    release = s.publish("lab", "service-brief", 1)["id"]
    s.activate("lab", release, actor="publisher")
    run = s.submit("lab", release, {"case_id": "CASE-1042"}, "rotation-cursor")["id"]
    cursor = s.events("lab", run, None, 1).next_cursor
    s.close()
    from workflow_studio_server.row_auth import legacy_key_id

    previous = legacy_key_id(old)
    ring = KeyRing("new", {previous: old, "new": new})
    s = Studio(path, key_provider=lambda: ring)
    try:
        assert s.get("release", release, "lab")["id"] == release
        assert s.events("lab", run, cursor, 1).events == []
        assert s.audit_chain.verify("lab")["status"] == "ok"
        with pytest.raises(ValueError, match="backup"):
            ring.without(previous, s.audit_chain.retirement_status(), backup_days=7)
    finally:
        s.close()


def test_restore_route_reports_lost_outcomes_and_refuses_pending_decisions(tmp_path):
    import sqlite3
    from contextlib import closing

    from fastapi.testclient import TestClient
    from workflow_studio_server.api import create_app

    backup = tmp_path / "snapshot.sqlite"
    path = tmp_path / "workspace.sqlite"
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        release, inputs = supplier_release(space)
        owner = space["release-owner"]
        owner.client.activate(release)
        run, review = waiting_review(space, release, inputs, "restore-original")
        payload = decision(space, review).model_dump()
        with closing(sqlite3.connect(backup)) as archive:
            connection(space.studio).backup(archive)
        assert space["reviewer"].post(f"/api/reviews/{review}/decisions", payload).is_success
        while space.studio.work_next():
            pass
        owner.client.quarantine(release)
        space.studio.revoke("lab", "requester", "submit", actor="grant_admin")
    shutil.copyfile(backup, path)

    with ExitStack() as stack:
        s = Studio(path)
        stack.callback(s.close)
        app = create_app(s)

        def principal(subject):
            client = stack.enter_context(TestClient(app))
            token, session = app.state.sessions.mint("lab", subject)
            client.cookies.set("studio_session", token)
            client.headers["x-studio-csrf"] = session["csrf"]
            return client

        owner, reviewer = principal("release-owner"), principal("reviewer")
        refused = reviewer.post(f"/api/reviews/{review}/decisions", json=payload)
        assert refused.status_code == 409
        assert refused.json()["code"] == "restore_reconciliation_required"
        assert reviewer.post("/api/audit/reconcile").status_code == 403
        result = owner.post("/api/audit/reconcile")
        assert result.is_success, result.text
        report = result.json()
        assert [row["action"] for row in report["restrictions"]] == ["quarantine", "revoke"]
        assert [(row["action"], row["request_id"]) for row in report["outcomes"]] == [
            ("review_decision", run),
            ("save_result", run),
        ]
        assert "submit" not in s.get("principal", "requester", "lab")["permissions"]
        assert s.get("release_governance", release, "lab")["status"] == "quarantined"
        assert owner.post("/api/audit/verify").json()["status"] == "ok"
        assert owner.post("/api/audit/reconcile").json() == report


def test_anchor_outage_keeps_business_commit_and_retries_in_order(tmp_path, monkeypatch):
    s = Studio(tmp_path / "studio.sqlite")
    try:
        external = s.audit_chain.anchors
        first = external.head(s._store_id, "lab")["sequence"]
        with monkeypatch.context() as substitute:

            def offline(*args):
                raise OSError("synthetic monitoring outage")

            substitute.setattr(external, "send", offline)
            release = s.publish("lab", "service-brief", 1)
            s.audit_chain.flush()
            s.activate("lab", release["id"], actor="publisher")
            s.audit_chain.flush()
            assert s.audit_chain.anchor_failures == 2
            assert external.head(s._store_id, "lab")["sequence"] == first
        s.audit_chain.flush()
        assert [entry["action"] for entry in external.after(s._store_id, "lab", first)] == [
            "publish",
            "activate",
        ]
        assert s.audit_chain.verify("lab")["status"] == "ok"
    finally:
        s.close()


def test_acknowledgement_is_audited_and_lifts_an_activation_hold(tmp_path):
    s = Studio(tmp_path / "studio.sqlite")
    try:
        release = s.publish("lab", "service-brief", 1)
        s.audit_chain.flush()
        with connection(s):
            connection(s).execute(
                "UPDATE documents SET body='{}' WHERE kind='security_audit' AND id=? AND team='lab'",
                (s.keys("security_audit", "lab")[0],),
            )
        assert s.audit_chain.verify("lab")["status"] == "integrity_failed"
        with pytest.raises(Denied, match="audit_alert_pending"):
            s.activate("lab", release["id"], actor="publisher")
        with pytest.raises(Denied, match="permission_denied"):
            s.audit_chain.acknowledge("lab", "observer")
        s.audit_chain.acknowledge("lab", "publisher")
        assert s.items("security_audit", "lab", 1)[0]["action"] == "acknowledge_alert"
        assert s.activate("lab", release["id"], actor="publisher")["status"] == "active"
        assert s.audit_chain.verify("lab")["status"] == "integrity_failed"
    finally:
        s.close()


def test_key_job_versions_only_the_ring_and_observes_the_backup_period():
    from datetime import UTC, datetime, timedelta

    from workflow_studio_server.key_rotation_job import add_key, remove_key
    from workflow_studio_server.row_auth import KeyRing

    class SyntheticSecret:
        def __init__(self):
            self.values = [(b"synthetic original key" * 3).hex()]

        def read(self):
            return str(len(self.values)), self.values[-1]

        def write(self, value, *, replacing):
            assert replacing == str(len(self.values))
            self.values.append(value)

    secret = SyntheticSecret()
    old = KeyRing.load(secret.values[0])
    current = add_key(secret)
    updated = KeyRing.load(secret.values[-1])
    assert updated.current == current and current != old.current
    assert updated.keys[old.current] == old.keys[old.current]
    with pytest.raises(ValueError, match="backup"):
        remove_key(secret, old.current, {}, backup_days=7)
    zero_since = {old.current: (datetime.now(UTC) - timedelta(days=8)).isoformat()}
    remove_key(secret, old.current, zero_since, backup_days=7)
    assert set(KeyRing.load(secret.values[-1]).keys) == {current}
    assert len(secret.values) == 3


def test_legacy_signed_authority_is_backfilled_with_audited_upgrade(tmp_path):
    import sqlite3
    from contextlib import closing
    from uuid import uuid4

    from workflow_studio_server.contracts import encoded
    from workflow_studio_server.row_auth import row_mac

    path = tmp_path / "legacy.sqlite"
    key = b"synthetic legacy signing bytes" * 2
    store = uuid4().hex
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE documents (kind TEXT, id TEXT, team TEXT, body TEXT, digest TEXT, "
            "PRIMARY KEY(kind,id,team))"
        )
        records = [
            ("store_identity", "root", "_store", {"id": store}, ""),
            (
                "principal",
                "author",
                "lab",
                {"enabled": True, "permissions": ["read", "author", "author_uncertified"]},
                store,
            ),
            (
                "security_audit",
                "audit_legacy",
                "lab",
                {
                    "actor": "approver",
                    "action": "approve",
                    "target": "synthetic-item",
                    "digest": "0" * 64,
                    "time": "2026-12-03T15:00:00+00:00",
                },
                store,
            ),
        ]
        for kind, identity, team, body, namespace in records:
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?,?)",
                (
                    kind,
                    identity,
                    team,
                    encoded(body),
                    row_mac(key, kind, identity, team, body, namespace),
                ),
            )
    s = Studio(path, key_provider=lambda: key)
    try:
        assert s.get("principal", "author", "lab")["permissions"] == [
            "read",
            "author",
            "author_uncertified",
        ]
        history = s.audit_chain.entries("lab")
        assert [item["action"] for item in history[:4]] == [
            "approve",
            "start_upgrade",
            "upgrade_authority",
            "end_upgrade",
        ]
        assert s.audit_chain.verify("lab")["status"] == "ok"
    finally:
        s.close()


def test_restore_replays_access_removals_and_blocks_but_skips_lost_grants(tmp_path):
    from workflow_studio_server import recording, reviews
    from workflow_studio_server.contracts import digest

    path = tmp_path / "access.sqlite"
    backup = tmp_path / "snapshot.sqlite"
    restrictions = [
        (
            "remove_application",
            "calling_application",
            "synthetic-application",
            {"enabled": True, "workflow_ids": ["service-brief"]},
            {"enabled": False, "workflow_ids": []},
        ),
        (
            "remove_scope",
            "scope_grant",
            "synthetic-scope",
            {"enabled": True, "values": ["synthetic-division"]},
            {"enabled": False, "values": []},
        ),
    ]
    s = Studio(path)
    try:
        for _, kind, identity, grant, _ in restrictions:
            recording.change(
                s,
                "lab",
                "publisher",
                "grant_scope",
                kind,
                identity,
                digest(grant),
                recording.Change(kind, identity, grant),
            )
    finally:
        s.close()
    shutil.copyfile(path, backup)

    s = Studio(path)
    try:
        for action, kind, identity, _, removal in restrictions:
            recording.change(
                s,
                "lab",
                "publisher",
                action,
                kind,
                identity,
                digest(removal),
                recording.Change(kind, identity, removal),
            )
        block = {"blocked": True}
        recording.change(
            s,
            "lab",
            "publisher",
            "block",
            "caller_block",
            "author",
            digest(block),
            recording.Change("caller_block", "author", block),
        )
        s.grant("lab", "observer", "submit", actor="grant_admin")
    finally:
        s.close()
    shutil.copyfile(backup, path)

    s = Studio(path)
    try:
        report = s.audit_chain.reconcile("lab", "publisher")
        assert [entry["action"] for entry in report["restrictions"]] == [
            "remove_application",
            "remove_scope",
            "block",
        ]
        assert [entry["action"] for entry in report["grants"]] == ["grant"]
        assert "submit" not in s.get("principal", "observer", "lab")["permissions"]
        for _, kind, identity, _, removal in restrictions:
            assert s.get(kind, identity, "lab") == removal
        with pytest.raises(Denied, match="caller_blocked"):
            reviews.authorize(s, "lab", "author", "read")
        assert s.audit_chain.verify("lab")["status"] == "ok"
    finally:
        s.close()


def test_named_key_secret_first_version_refuses_startup_then_bootstraps(tmp_path, monkeypatch):
    from workflow_studio_server.key_rotation_job import add_key
    from workflow_studio_server.row_auth import UninitializedKeyRing

    class NamedSecret:
        value = "uninitialized"
        version = 1

        def read(self):
            return str(self.version), self.value

        def write(self, value, *, replacing):
            assert replacing == str(self.version)
            self.value = value
            self.version += 1

    secret = NamedSecret()
    path = tmp_path / "studio.sqlite"
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", secret.value)
    with pytest.raises(UninitializedKeyRing):
        Studio(path)
    assert not path.exists()

    initial_key = add_key(secret)
    assert secret.version == 2
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", secret.value)
    service = Studio(path)
    try:
        assert service.audit_chain.verify("lab")["status"] == "ok"
        assert service._ring.current == initial_key and len(service._ring.keys) == 1
    finally:
        service.close()
    assert add_key(secret) != initial_key
    assert secret.version == 3

    monkeypatch.delenv("STUDIO_STORE_MAC_KEY")
    from workflow_studio_server.row_auth import disposable_store_key

    tester = Studio(tmp_path / "tester.sqlite", key_provider=disposable_store_key())
    try:
        assert tester.audit_chain.verify("lab")["status"] == "ok"
    finally:
        tester.close()
