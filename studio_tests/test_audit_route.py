"""Only the release owner and auditor can read ordered workspace audit metadata."""

from contextlib import ExitStack

from fastapi.testclient import TestClient
from workflow_studio_server import recording

from studio_tests.test_release_suspension import supplier_release, workspace


def test_audit_lists_governance_actions_newest_first(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "audit")
        release_id, _ = supplier_release(space)
        owner = space["release-owner"]
        owner.client.activate(release_id)
        owner.client.quarantine(release_id)

        response = owner.get("/api/audit")
        assert response.status_code == 200, response.text
        records = response.json()
        recent = [(r["action"], r["actor"]) for r in records[:5]]
        assert recent[:3] == [
            ("quarantine", "release-owner"),
            ("activate", "release-owner"),
            ("publish", "developer"),
        ]
        assert set(recent[3:]) == {("approve", "release-owner")}
        assert {r["target"] for r in records[:3]} == {release_id}
        assert records[0]["previous_hash"] == records[1]["hash"]
        assert records[0]["sequence"] == records[1]["sequence"] + 1

        limited = owner.get("/api/audit?limit=2")
        assert limited.json() == records[:2]
        for bad in ("0", "101", "many"):
            refused = owner.get(f"/api/audit?limit={bad}")
            assert (refused.status_code, refused.json()["code"]) == (422, "invalid_request")

        for role in ("requester", "reviewer", "analyst", "developer"):
            denied = space[role].get("/api/audit")
            assert (denied.status_code, denied.json()["code"]) == (403, "permission_denied")
            assert space[role].post("/api/audit/verify").status_code == 403

        app = owner.http.app
        auditor = stack.enter_context(TestClient(app))
        token, session = app.state.sessions.mint("lab", "auditor")
        auditor.cookies.set("studio_session", token)
        assert auditor.get("/api/audit").json() == records
        assert (
            auditor.post("/api/audit/verify", headers={"x-studio-csrf": session["csrf"]}).json()[
                "status"
            ]
            == "ok"
        )
        assert (
            auditor.post(
                "/api/audit/reconcile", headers={"x-studio-csrf": session["csrf"]}
            ).status_code
            == 403
        )


def test_audit_is_scoped_to_the_callers_workspace(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "scoped")
        release_id, _ = supplier_release(space)
        other = space.studio.publish("other", "service-brief", 1)
        records = space["release-owner"].get("/api/audit?limit=100").json()
        targets = {r["target"] for r in records}
        assert other["id"] not in targets and release_id in targets


def test_audit_filters_before_selecting_a_page(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "many")
        owner = space["release-owner"]
        with space.studio.joined():
            for number in range(120):
                space.clock.at(number)
                recording.change(
                    space.studio,
                    "lab",
                    "studio",
                    "retention",
                    "task",
                    f"synthetic-retention-{number}",
                    f"{number:064x}",
                    actor_kind="system",
                )
        query = "/api/audit?action=retention&actor=studio"
        newest = [f"synthetic-retention-{number}" for number in reversed(range(120))]
        first = owner.get(query).json()
        assert [r["target"] for r in first] == newest[:50]
        older = owner.get(f"{query}&before={first[-1]['sequence']}").json()
        assert [r["target"] for r in older] == newest[50:100]
        narrowed = owner.http.get(
            query,
            params={"object": newest[-1], "end": "2026-12-03T15:00:00Z"},
        ).json()
        assert [r["target"] for r in narrowed] == newest[-1:]
