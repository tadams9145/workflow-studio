"""ST-04: independent approval, explicit activation and atomic authority audit."""

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied, Operation
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal


def operation():
    return Operation.model_validate(
        {
            "id": "approval.test.v1",
            "schema_version": 2,
            "label": "Read fixture",
            "connection": "synthetic-fixture",
            "inputs": [{"name": "value"}],
            "outputs": [{"name": "value"}],
            "example_input": {"value": "one"},
            "fixture_response": {"value": "one"},
        }
    )


def test_st04_author_cannot_approve_own_tool(tmp_path):
    s = Studio(tmp_path / "approve.sqlite")
    try:
        s.register("lab", operation())
        with TestClient(create_app(s)) as c:
            enroll_test_principal(c)
            csrf = c.get("/api/session").json()["csrf"]
            response = c.post(
                "/api/operations/approval.test.v1/approve", headers={"x-studio-csrf": csrf}
            )
            assert response.status_code == 403
            assert s.get("operation", "approval.test.v1", "lab")["status"] == "draft"
    finally:
        s.close()


def test_st04_publish_needs_separate_grant_and_activation(tmp_path):
    s = Studio(tmp_path / "publish.sqlite")
    try:
        s.put("principal", "author", "lab", {"enabled": True, "permissions": ["read", "author"]})
        with pytest.raises(Denied, match="permission"):
            s.publish("lab", "service-brief", 1, actor="author")
    finally:
        s.close()


def test_st04_publication_does_not_activate(tmp_path):
    s = Studio(tmp_path / "activate.sqlite")
    try:
        release = s.publish("lab", "service-brief", 1)
        with pytest.raises(Denied, match="activ"):
            s.submit("lab", release["id"], {"case_id": "CASE-1042"}, "before-active")
    finally:
        s.close()


def test_st04_approval_audit_and_state_rollback_together(tmp_path, monkeypatch):
    s = Studio(tmp_path / "atomic.sqlite")
    try:
        s.register("lab", operation())
        insert = s._insert

        def fail_audit(kind, *args):
            if kind == "security_audit":
                raise RuntimeError("synthetic audit failure")
            return insert(kind, *args)

        monkeypatch.setattr(s, "_insert", fail_audit)
        with pytest.raises(RuntimeError, match="synthetic audit failure"):
            s.approve("lab", "approval.test.v1", actor="approver")
        assert s.get("operation", "approval.test.v1", "lab")["status"] == "draft"
        monkeypatch.setattr(s, "_insert", insert)
        s.approve("lab", "approval.test.v1", actor="approver")
        gov = s.get("operation_governance", "approval.test.v1", "lab")
        assert gov["registered_by"] == "author"
        assert gov["approved_by"] == "approver"
        assert gov["approved_at"]
        assert s.items("security_audit", "lab")[0]["actor"] == "approver"
    finally:
        s.close()


def test_st04_even_dual_grant_cannot_self_approve(tmp_path):
    s = Studio(tmp_path / "self.sqlite")
    try:
        s.grant("lab", "author", "approve_tool", actor="grant_admin")
        s.register("lab", operation())
        with pytest.raises(Denied, match="independent_approver_required"):
            s.approve("lab", operation().id, actor="author")
    finally:
        s.close()


def test_st04_release_author_with_activation_permission_cannot_activate(tmp_path):
    from workflow_studio_server import governance

    s = Studio(tmp_path / "independent.sqlite")
    try:
        s.grant("lab", "author", "activate", actor="grant_admin")
        with TestClient(create_app(s)) as transport:
            enroll_test_principal(transport)
            client = Client(transport)
            draft = s.get("draft", "service-brief", "lab")
            spec = {**draft["spec"], "name": "Synthetic review"}
            revision = client.save(spec, draft["revision"])["revision"]
            release = client.publish(spec["id"], revision)
            with pytest.raises(StudioRequestError) as denied:
                client.activate(release["id"])
            assert (denied.value.status_code, denied.value.code) == (
                403,
                "independent_activator_required",
            )
        record = governance.state(s, "lab", release["id"])
        assert record["status"] == "published"
        assert record["publisher"] == "author" and record["authors"] == ["author"]
        assert record["published_at"] and record["release_digest"] == release["digest"]
        s.activate("lab", release["id"], actor="publisher")
        assert governance.state(s, "lab", release["id"])["changed_by"] == "publisher"
        before = s.db.execute("SELECT * FROM documents ORDER BY kind,id,team").fetchall()
        with pytest.raises(Denied, match="independent_activator_required"):
            s.activate("lab", release["id"], actor="author")
        assert s.db.execute("SELECT * FROM documents ORDER BY kind,id,team").fetchall() == before
    finally:
        s.close()


@pytest.mark.parametrize("command", ["publish", "grant", "revoke", "quarantine", "restore"])
def test_st04_authority_commands_roll_back_if_audit_fails(tmp_path, monkeypatch, command):
    from workflow_studio_server import governance

    s = Studio(tmp_path / "commands.sqlite")
    try:
        rel = s.publish("lab", "service-brief", 1)
        s.activate("lab", rel["id"], actor="publisher")
        if command == "restore":
            s.quarantine("lab", rel["id"], actor="publisher")
        if command == "publish":
            draft = s.get("draft", "service-brief", "lab")
            from workflow_studio_server.contracts import Workflow

            spec = Workflow.model_validate(draft["spec"]).model_copy(
                update={"name": "Changed fixture"}
            )
            s.save("lab", spec, 1)
        before = s.db.execute("SELECT * FROM documents ORDER BY kind,id,team").fetchall()
        insert = s._insert

        def fail(kind, *args):
            if kind == "security_audit":
                raise RuntimeError("synthetic audit failure")
            return insert(kind, *args)

        monkeypatch.setattr(s, "_insert", fail)
        with pytest.raises(RuntimeError, match="synthetic audit failure"):
            if command == "publish":
                s.publish("lab", "service-brief", 2)
            elif command in ("grant", "revoke"):
                getattr(s, command)("lab", "author", "submit", actor="grant_admin")
            else:
                getattr(s, command)("lab", rel["id"], actor="publisher")
        assert s.db.execute("SELECT * FROM documents ORDER BY kind,id,team").fetchall() == before
        monkeypatch.setattr(s, "_insert", insert)
        if command == "restore":
            s.restore("lab", rel["id"], actor="publisher")
            assert governance.state(s, "lab", rel["id"])["status"] == "published"
            with pytest.raises(Denied, match="active"):
                s.submit("lab", rel["id"], {"case_id": "CASE-1042"}, "quarantine-test")
    finally:
        s.close()
