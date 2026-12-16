"""Lane 9D over HTTP: certification, cases at activation, decline, retire and the views."""

from contextlib import ExitStack

import pytest
from workflow_studio_server import type_cases, versions
from workflow_studio_server.contracts import Denied

from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_release_suspension import supplier_release, waiting_review, workspace
from studio_tests.test_type_cases_api import WORKFLOW
from studio_tests.test_type_cases_api import release as typed_release

FULL = {
    "process_owner": "00000000-0000-4000-8000-000000000001",
    "security_reviewer": "00000000-0000-4000-8000-000000000002",
    "signed_on": "2026-12-10",
    "filed_at": "Synthetic review folder, item 1",
}


def kind_of(lab, release_id):
    kind = lab.studio.release_type(lab.studio.release("lab", release_id))
    assert kind is not None
    return kind


def code(response):
    return (response.status_code, response.json().get("code"))


def test_activation_needs_a_certification_record_when_required(lab, monkeypatch):
    monkeypatch.setenv("STUDIO_CERTIFICATION", "required")
    release = typed_release(lab)
    assert code(lab.activate(release["id"])) == (409, "certification_required")

    kind = kind_of(lab, release["id"])
    body = {"type_id": kind.id, "version": kind.version, **FULL}
    for role in ("analyst", "requester", "reviewer", "developer"):
        assert lab[role].post("/api/certifications", json=body).status_code == 403
    entered = lab["release-owner"].post("/api/certifications", json=body)
    assert entered.status_code == 200, entered.text
    assert entered.json()["entered_by"] == "release-owner"
    audit = [a for a in lab.studio.items("security_audit", "lab", -1) if a["action"] == "certify"]
    assert len(audit) == 1

    assert lab.activate(release["id"]).status_code == 200
    listed = lab["requester"].get(f"/api/workflows/{WORKFLOW}/versions").json()
    assert listed["current"] == release["id"]
    assert listed["versions"][0]["certification"] == "certified"


def test_provisional_record_counts_only_where_the_setting_allows_it(lab, monkeypatch):
    monkeypatch.setenv("STUDIO_CERTIFICATION", "required")
    release = typed_release(lab)
    kind = kind_of(lab, release["id"])
    provisional = {
        "type_id": kind.id,
        "version": kind.version,
        "provisional_reason": "Synthetic acceptance before the signers return",
    }
    refused = lab["release-owner"].post("/api/certifications", json=provisional)
    assert code(refused) == (409, "certification_provisional_refused")

    monkeypatch.setenv("STUDIO_CERTIFICATION", "provisional")
    entered = lab["release-owner"].post("/api/certifications", json=provisional)
    assert entered.status_code == 200, entered.text
    setting = lab["requester"].get("/api/certifications").json()
    assert setting["mode"] == "provisional" and len(setting["records"]) == 1
    assert lab.activate(release["id"]).status_code == 200
    record = lab.studio.release("lab", release["id"])
    assert versions.certification_label(lab.studio, "lab", record) == "provisionally certified"

    # Production never counts a provisional record.
    monkeypatch.setenv("STUDIO_PROFILE", "production")
    with pytest.raises(Denied, match="certification_required"):
        versions.require_certified(lab.studio, "lab", record)


def test_a_record_is_complete_and_a_provisional_one_names_no_signers(lab, monkeypatch):
    monkeypatch.setenv("STUDIO_CERTIFICATION", "provisional")
    release = typed_release(lab)
    kind = kind_of(lab, release["id"])
    mixed = {
        "type_id": kind.id,
        "version": kind.version,
        "provisional_reason": "Synthetic",
        "process_owner": FULL["process_owner"],
    }
    assert code(lab["release-owner"].post("/api/certifications", json=mixed)) == (
        422,
        "certification_invalid",
    )
    partial = {"type_id": kind.id, "version": kind.version, "process_owner": "synthetic"}
    assert code(lab["release-owner"].post("/api/certifications", json=partial)) == (
        422,
        "certification_invalid",
    )
    unknown = {**FULL, "type_id": "no-such-type", "version": 1}
    assert code(lab["release-owner"].post("/api/certifications", json=unknown)) == (
        404,
        "certification_type_unknown",
    )


def test_development_activates_a_typed_version_without_a_record(lab, monkeypatch):
    monkeypatch.delenv("STUDIO_CERTIFICATION", raising=False)
    monkeypatch.delenv("STUDIO_PROFILE", raising=False)
    release = typed_release(lab)
    assert lab.activate(release["id"]).status_code == 200


def test_cases_run_again_at_activation_and_their_result_is_kept(lab):
    release = typed_release(lab)
    assert lab.activate(release["id"]).status_code == 200
    kept = versions.activation_cases(lab.studio, "lab", release["id"])
    assert kept is not None and kept["total"] >= 1 and kept["passed"] == kept["total"]
    assert kept["ran_by"] == "release-owner"
    listed = lab["requester"].get(f"/api/workflows/{WORKFLOW}/versions").json()
    assert listed["versions"][0]["activation_cases"]["passed"] == kept["total"]


def test_an_activation_whose_cases_fail_is_refused(lab, monkeypatch):
    release = typed_release(lab)
    real = type_cases.run_cases

    def failing(spec, operations, cases, pack):
        return [r.model_copy(update={"passed": False}) for r in real(spec, operations, cases, pack)]

    # The name the activation check calls, in this lane and in lane 7J alike.
    monkeypatch.setattr(type_cases, "run_cases", failing)
    assert code(lab.activate(release["id"])) == (409, "type_cases_failing")
    status = lab["requester"].get(f"/api/releases/{release['id']}/governance").json()["status"]
    assert status == "published"
    assert versions.activation_cases(lab.studio, "lab", release["id"]) is None


def test_decline_and_retire_routes_need_the_manage_right(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        release_id, inputs = supplier_release(space)
        for role in ("analyst", "requester", "reviewer", "developer"):
            refused = space[role].post(f"/api/releases/{release_id}/decline", {"reason": "x"})
            assert (refused.status_code, refused.json()["code"]) == (403, "permission_denied")
        declined = space["release-owner"].post(
            f"/api/releases/{release_id}/decline", {"reason": "Synthetic: needs another case"}
        )
        assert declined.status_code == 200, declined.text
        assert declined.json()["status"] == "declined"
        listed = {r["id"]: r["status"] for r in space["requester"].get("/api/releases").json()}
        assert listed[release_id] == "declined"
        with pytest.raises(Denied, match="release_declined"):
            space.studio.submit("lab", release_id, inputs, "declined-key", actor="requester")


def test_retire_route_and_where_used(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        run_id, _ = waiting_review(space, release_id, inputs, "retire-waiting")
        retired = space["release-owner"].post(f"/api/releases/{release_id}/retire")
        assert retired.status_code == 200, retired.text
        assert retired.json()["retired_from"] == "active"
        assert space.studio.view("lab", run_id)["status"] == "awaiting_review"
        operation = next(iter(space.studio.release("lab", release_id)["material"]["operations"]))
        used = space["requester"].get(f"/api/parts/operation/{operation}/usage")
        assert used.status_code == 200, used.text
        assert {(u["release_id"], u["status"]) for u in used.json()} == {(release_id, "retired")}


def test_what_changed_route_is_for_reviewers_and_empty_for_a_first_packet(lab):
    release = typed_release(lab)
    assert lab.activate(release["id"]).status_code == 200
    run, review = lab.to_review(release, "first-packet-changes")
    path = f"/api/reviews/{review['packet']['id']}/changes"
    read = lab["reviewer"].get(path)
    assert read.status_code == 200, read.text
    assert read.json() == {"changes": None}
    assert lab["requester"].get(path).status_code == 403
