"""ST-13: offline database writer cannot regenerate trusted row authentication."""

import pytest
from workflow_studio_server.contracts import Denied, digest, encoded
from workflow_studio_server.runtime import Studio


@pytest.fixture(autouse=True)
def test_key(monkeypatch):
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", KEY.hex())
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)


KEY = b"synthetic-test-only-key-material!" * 2


@pytest.mark.parametrize("kind", ["receipt", "review", "security_audit", "checkpoint", "principal"])
def test_st13_unkeyed_rehash_cannot_forge_authority(tmp_path, kind):
    s = Studio(tmp_path / "mac.sqlite")
    try:
        s.put(kind, "tamper", "lab", {"origin": "ai_draft", "decision": "pending", "value": 1})
        body = {"origin": "synthetic_source", "decision": "approved", "value": 2}
        s.db.execute(
            "UPDATE documents SET body=?,digest=? WHERE kind=? AND id=?",
            (encoded(body), digest(body), kind, "tamper"),
        )
        s.db.commit()
        with pytest.raises(Denied, match="integrity_failed"):
            s.get(kind, "tamper", "lab")
    finally:
        s.close()


def test_st13_key_external_and_rows_bound_to_identity(tmp_path):
    path = tmp_path / "mac.sqlite"
    s = Studio(path)
    try:
        s.put("receipt", "one", "lab", {"value": "synthetic"})
        body, mac = s.db.execute(
            "SELECT body,digest FROM documents WHERE kind='receipt' AND id='one'"
        ).fetchone()
        s.db.execute(
            "INSERT INTO documents VALUES(?,?,?,?,?)", ("receipt", "two", "other", body, mac)
        )
        s.db.commit()
        with pytest.raises(Denied, match="integrity_failed"):
            s.get("receipt", "two", "other")
        assert not s.db.execute(
            "SELECT name FROM sqlite_master WHERE name='workspace_metadata'"
        ).fetchall()
        dump = "\n".join(s.db.iterdump())
        assert KEY.hex() not in dump and KEY.decode() not in dump
    finally:
        s.close()
    with pytest.raises(Denied, match="integrity_failed"):
        Studio(path, key_provider=lambda: b"wrong-test-key" * 4)
    reopened = Studio(path)
    try:
        assert reopened.get("receipt", "one", "lab") == {"value": "synthetic"}
    finally:
        reopened.close()


def test_st13_missing_key_fails_before_database_creation(tmp_path, monkeypatch):
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY", raising=False)
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)
    path = tmp_path / "missing.sqlite"
    with pytest.raises(ValueError, match="key"):
        Studio(path)
    assert not path.exists()


def test_st13_legacy_unsigned_store_requires_reviewed_migration(tmp_path):
    path = tmp_path / "legacy.sqlite"
    s = Studio(path)
    try:
        row = s.get("principal", "author", "lab")
        s.db.execute(
            "UPDATE documents SET digest=? WHERE kind='principal' AND id='author' AND team='lab'",
            (digest(row),),
        )
        s.db.commit()
    finally:
        s.close()
    with pytest.raises(Denied, match="integrity_failed"):
        Studio(path)


def test_st13_port_review_rewritten_result_and_relabelled_origin(tmp_path):
    from studio_tests.security_fixtures import publish_active

    s = Studio(tmp_path / "result.sqlite")
    try:
        release = publish_active(s, "lab", "service-brief", 1)
        result = s.run("lab", release["id"], {"case_id": "CASE-1042"}, "forged-result")
        raw = s.get("run", result["id"], "lab")
        receipt_id = raw["result"]["receipt_id"]
        receipt = s.get("receipt", receipt_id, "lab")
        receipt["payload"]["customer"] = "Injected synthetic result"
        receipt["origin"] = "synthetic_source"
        receipt["content_digest"] = digest(receipt["payload"])
        raw["result"]["fields"] = receipt["payload"]
        for kind, key, body in [("receipt", receipt_id, receipt), ("run", raw["id"], raw)]:
            s.db.execute(
                "UPDATE documents SET body=?,digest=? WHERE kind=? AND id=? AND team=?",
                (encoded(body), digest(body), kind, key, "lab"),
            )
        s.db.commit()
        with pytest.raises(Denied, match="integrity_failed"):
            s.view("lab", raw["id"])
        with pytest.raises(Denied, match="integrity_failed"):
            s.receipt("lab", raw["id"], receipt_id)
    finally:
        s.close()
