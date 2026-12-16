"""Restore real access API changes, with their dependent authority rows."""

import shutil
from contextlib import ExitStack, contextmanager

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import authority, finance
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.runtime import Studio

TEAM = "lab"
APP = "00000000-0000-4000-8000-000000000091"
OTHER_APP = "00000000-0000-4000-8000-000000000092"
SCOPE = "/api/access/scope-grants/pricing-review"
ALIASES = {
    "application_removed": "remove_application",
    "scope_removed": "remove_scope",
    "caller_blocked": "block",
    "application_registered": "register_application",
    "application_changed": "change_application",
    "scope_granted": "grant_scope",
    "caller_unblocked": "unblock",
}


@contextmanager
def workspace(path, *, seed=False):
    with ExitStack() as stack:
        service = Studio(path)
        stack.callback(service.close)
        if seed:
            seed_demo(service, TEAM)
        app = create_app(service)

        def sign_in(subject):
            client = stack.enter_context(TestClient(app))
            cookie, session = app.state.sessions.mint(TEAM, subject)
            client.cookies.set("studio_session", cookie)
            client.headers["x-studio-csrf"] = session["csrf"]
            return client

        yield service, sign_in


def _ok(response):
    assert response.is_success, response.text
    return response.json()


def _app_path(key=APP):
    return f"/api/access/applications/{key}"


def _assert_live_access(s, owner, requester):
    applications = _ok(owner.get("/api/access/applications"))
    assert {row["object_id"] for row in applications} == {APP}
    assert _ok(owner.get("/api/access/blocks")) == []
    assert finance.DIVISION in s.get("finance_grant", "requester", TEAM)["divisions"]
    assert requester.get("/api/finance/policy").status_code == 200
    assert s.get("principal", "reviewer", TEAM)["enabled"]


def _scenario(tmp_path, lost):
    path, backup = tmp_path / "studio.sqlite", tmp_path / "backup.sqlite"
    with workspace(path, seed=True) as (s, sign_in):
        owner = sign_in("release-owner")
        _ok(
            owner.put(
                _app_path(), json={"display_name": "Synthetic app", "workflow_ids": ["brief"]}
            )
        )
        # The requester has a Finance projection but no matching scope document yet.
        assert s.get("scope_grant", "pricing-review.requester", TEAM, required=False) is None
        _ok(owner.put(f"{SCOPE}/reviewer", json={"values": ["*"]}))
        _assert_live_access(s, owner, sign_in("requester"))
    shutil.copyfile(path, backup)
    with workspace(path) as (s, sign_in):
        lost(s, sign_in("release-owner"))
    shutil.copyfile(backup, path)
    return path


def _make_lost_changes(_s, owner):
    _ok(owner.delete(_app_path()))
    _ok(owner.delete(f"{SCOPE}/requester"))
    _ok(owner.delete(f"{SCOPE}/reviewer"))
    _ok(owner.put("/api/access/blocks/reviewer"))
    _ok(
        owner.put(
            _app_path(OTHER_APP), json={"display_name": "Other app", "workflow_ids": ["brief"]}
        )
    )
    _ok(
        owner.put(
            _app_path(OTHER_APP), json={"display_name": "Edited app", "workflow_ids": ["notes"]}
        )
    )
    _ok(owner.put(f"{SCOPE}/requester", json={"values": [finance.DIVISION]}))
    _ok(owner.delete("/api/access/blocks/reviewer"))


@pytest.mark.parametrize("historical", [False, True])
def test_restore_reapplies_real_access_restrictions_and_reports_lost_grants(
    tmp_path, monkeypatch, historical
):
    def write_lost(s, owner):
        if not historical:
            _make_lost_changes(s, owner)
            return
        record = authority.record

        def old_writer(service, team, actor, action, *args, **kwargs):
            return record(service, team, actor, ALIASES.get(action, action), *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(authority, "record", old_writer)
            _make_lost_changes(s, owner)

    path = _scenario(tmp_path, write_lost)
    with workspace(path) as (s, sign_in):
        owner, requester, reviewer = (
            sign_in("release-owner"),
            sign_in("requester"),
            sign_in("reviewer"),
        )
        assert s.audit_chain.status(TEAM) == "restore_required"
        assert reviewer.post("/api/audit/reconcile").status_code == 403
        report = _ok(owner.post("/api/audit/reconcile"))

        def expected(actions):
            return [ALIASES[action] if historical else action for action in actions]

        assert [entry["action"] for entry in report["restrictions"]] == expected(
            ["application_removed", "scope_removed", "scope_removed", "caller_blocked"]
        )
        assert [entry["action"] for entry in report["grants"]] == expected(
            ["application_registered", "application_changed", "scope_granted", "caller_unblocked"]
        )
        assert _ok(owner.get("/api/access/applications")) == []
        assert s.get("calling_application", APP, TEAM)["workflow_ids"] == []
        assert s.get("calling_application", OTHER_APP, TEAM, required=False) is None
        for person in ("requester", "reviewer"):
            assert s.get("scope_grant", f"pricing-review.{person}", TEAM)["values"] == []
            assert s.get("finance_grant", person, TEAM)["divisions"] == []
        assert s.get("finance_grant", "reviewer", TEAM)["approval_levels"] == [
            finance.APPROVAL_LEVEL
        ]
        assert requester.get("/api/finance/policy").json()["code"] == "finance_role_denied"
        assert reviewer.get("/api/workflows").json()["code"] == "caller_blocked"
        assert not s.get("principal", "reviewer", TEAM)["enabled"]
        [block] = _ok(owner.get("/api/access/blocks"))
        assert block["object_id"] == "reviewer" and block["changed_by"] == "release-owner"
        assert _ok(owner.post("/api/audit/verify"))["status"] == "ok"
        assert _ok(owner.post("/api/audit/reconcile")) == report

        replayed = s.audit_chain.entries(TEAM, report["sequence"])
        assert all(event["reconciliation"] == report["sequence"] for event in replayed)
        assert {(r["kind"], r["id"]) for r in replayed[1]["changes"]} == {
            ("scope_grant", "pricing-review.requester"),
            ("finance_grant", "requester"),
        }
        assert {(r["kind"], r["id"]) for r in replayed[-1]["changes"]} == {
            ("caller_block", "reviewer"),
            ("principal", "reviewer"),
        }
        _ok(owner.delete("/api/access/blocks/reviewer"))
        assert reviewer.get("/api/workflows").status_code == 200
        assert s.get("principal", "reviewer", TEAM)["enabled"]
        assert s.get("finance_grant", "reviewer", TEAM)["divisions"] == []


def test_replay_rolls_back_every_restriction_when_a_later_write_fails(tmp_path, monkeypatch):
    path = _scenario(tmp_path, _make_lost_changes)
    with workspace(path) as (s, sign_in):
        owner, requester = sign_in("release-owner"), sign_in("requester")
        before = s.audit_chain.tail(TEAM)
        insert = s._insert

        def stop(kind, key, team, body):
            if body.get("action") == "caller_blocked" and body.get("reconciliation"):
                raise RuntimeError("Synthetic restore write failure")
            return insert(kind, key, team, body)

        with monkeypatch.context() as patch:
            patch.setattr(s, "_insert", stop)
            assert owner.post("/api/audit/reconcile").status_code == 500

        _assert_live_access(s, owner, requester)
        assert s.audit_chain.tail(TEAM) == before
        assert s.audit_chain.status(TEAM) == "restore_required"
        assert _ok(owner.post("/api/audit/reconcile"))["restrictions"]
        assert _ok(owner.post("/api/audit/verify"))["status"] == "ok"
