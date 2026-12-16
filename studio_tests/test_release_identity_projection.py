"""The release owner's readback is for one exact version, independent of list pages."""

from fastapi.testclient import TestClient
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from examples.supplier_review.build_bundle import make_bundle
from studio_tests.security_fixtures import enroll_test_principal
from studio_tests.test_certified_journey import TEAM
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_type_cases_api import WORKFLOW, confirm, panel, rehearse, release


def _read(owner, release):
    response = owner.get(f"/api/releases/{release['id']}/governance")
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["release_id"] == release["id"]
    assert row["workflow_id"] == release["workflow_id"]
    assert row["version"] == release["version"]
    assert row["release_digest"] == release["digest"]
    return row


def test_distinguish_same_material_submissions_and_keep_replays_separate(lab):
    first = release(lab)
    owner = lab["release-owner"]
    initial = _read(owner, first)
    assert initial["submission_policy"] == "required"
    assert initial["current"] is None
    assert initial["activatable"] is True
    assert not _read(lab["analyst"], first)["activatable"]
    path = f"/api/releases/{first['id']}"
    snapshot = owner.get(f"{path}/evidence").json()
    old_reply = lab.activate(first["id"])
    assert old_reply.status_code == 200 and "submission_policy" not in old_reply.json()
    cases = panel(lab)["cases"]
    cases[0]["name"] = "updated-case"
    confirm(lab, rehearse(lab, cases))
    second = lab.publish(WORKFLOW, 1).json()
    assert first["digest"] == second["digest"] and first["id"] != second["id"]
    comparison = _read(owner, second)
    assert comparison["current"]["id"] == first["id"]
    assert comparison["current"]["version"] == first["version"]
    assert comparison["activation_cases"] is None
    for change in ("quarantine", "restore", "activate"):
        response = owner.post(f"{path}/{change}?versioned=true")
        assert response.status_code == 200, response.text
        assert response.json() == _read(owner, first)
    history = owner.get(f"{path}/activation-replays").json()
    assert history["legacy_totals"] is None
    assert [item["sequence"] for item in history["receipts"]] == [2, 1]
    assert owner.get(f"{path}/evidence").json() == snapshot
    total = _read(owner, first)["activation_cases"]
    assert total == {key: history["receipts"][0][key] for key in total}
    assert _read(owner, second)["activation_cases"] is None


def test_uncertified_policy_is_explicit_without_changing_frozen_governance(tmp_path):
    studio = Studio(tmp_path / "uncertified.sqlite")
    try:
        bundle = make_bundle()
        saved = studio.import_workflow(TEAM, bundle.dumps(), actor="author")
        for operation in bundle.content.operations:
            studio.approve(TEAM, operation.id, actor="approver")
        item = studio.publish(
            TEAM, bundle.content.workflow.id, saved["revision"], actor="publisher"
        )
        studio.grant(TEAM, "approver", "activate", actor="grant_admin")
        before = studio.get("release_governance", item["id"], TEAM)
        for profile in ("development", "production"):
            with TestClient(create_app(studio, profile=profile)) as owner:
                enroll_test_principal(owner, "approver", TEAM)
                row = _read(owner, item)
                assert row["submission_policy"] == f"untyped-{profile}"
                assert row["activatable"] is (profile == "development")
                absent = owner.get(f"/api/releases/{item['id']}/evidence")
                assert absent.status_code == 404
                assert absent.json()["code"] == "type_evidence_unavailable"
        assert studio.get("release_governance", item["id"], TEAM) == before
        with TestClient(create_app(studio, profile="development")) as owner:
            enroll_test_principal(owner, "approver", TEAM)
            path = f"/api/releases/{item['id']}"
            owner.headers["x-studio-csrf"] = owner.get("/api/session").json()["csrf"]
            changed = owner.post(f"{path}/activate?versioned=true")
            assert changed.status_code == 200, changed.text
            assert changed.json() == _read(owner, item)
            assert changed.json()["status"] == "active"
            assert changed.json()["activation_cases"] is None
    finally:
        studio.close()
