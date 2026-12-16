"""Composition checks for the lead's F02 patches on shared files."""

from workflow_studio_server import type_cases
from workflow_studio_server.contracts import digest
from workflow_studio_server.pricing_v2 import admission, case_runner

from studio_tests import test_pricing_v2_release_journey as journey
from studio_tests.test_pricing_v3_service_extraction import _released

lab = journey.lab


def _stale(monkeypatch):
    real = type_cases.release_evidence

    def stale(*args):
        evidence = real(*args)
        evidence.summary.saves = ["An incorrect summary"]
        # Exercise the projection check even with an internally consistent old confirmation.
        evidence.summary.digest = digest(evidence.summary.model_dump(exclude={"digest"}))
        evidence.confirmation.summary_digest = evidence.summary.digest
        return evidence

    monkeypatch.setattr(type_cases, "release_evidence", stale)


def test_decline_activation_if_the_frozen_result_summary_changed(lab, monkeypatch):
    studio, login = lab
    release = _released(login("analyst"), "test-desk", 2)
    _stale(monkeypatch)
    answer = login("release-owner").post(f"/api/releases/{release['id']}/activate")
    assert answer.status_code == 409 and answer.json()["code"] == "type_summary_changed"


def test_withhold_export_if_the_summary_no_longer_matches(lab, monkeypatch):
    studio, login = lab
    release_id, owner = journey._release(studio, login)
    url = f"/api/releases/{release_id}/integration"
    assert owner.get(url).status_code == 200
    _stale(monkeypatch)
    answer = owner.get(url)
    assert answer.status_code == 409 and answer.json()["code"] == "type_summary_changed"


def test_no_readback_of_structurally_valid_but_different_result(lab, monkeypatch):
    studio, login = lab
    release_id, _ = journey._release(studio, login)
    requester, reviewer = login("requester"), login("reviewer")
    body = {
        "workflow_id": journey.WORKFLOW,
        "request_id": journey.DOCUMENT_CASE.acr_id,
        "key": "requested",
    }
    prefix = journey.ROOT
    ref = requester.post(f"{prefix}/requests", json=body).json()["reference"]
    run_id = requester.get(f"{prefix}/requests/{ref}").json()["run_id"]
    path = f"{prefix}/runs/{run_id}"
    assert reviewer.post(f"{path}/decision", json={"action": "approve"}).json()["result"][
        "findings"
    ]
    real = studio.get

    def altered(kind, *args, **kwargs):
        item = real(kind, *args, **kwargs)
        return {**item, "findings": []} if kind == admission.RESULTS and item else item

    monkeypatch.setattr(studio, "get", altered)
    answer = requester.get(f"{path}/result", params={"release_id": release_id})
    assert answer.status_code == 409 and answer.json()["code"] == "integrity_failed"


def test_rehearsal_uses_the_actual_type_version(lab, monkeypatch):
    studio, login = lab
    versions = []
    real = case_runner.run_review

    def record(*args, **kwargs):
        result = real(*args, **kwargs)
        versions.append(result.packet["type"]["version"])
        return result

    monkeypatch.setattr(case_runner, "run_review", record)
    release = _released(login("analyst"), "test-desk", 3)
    assert versions == [3] * 6
    owner = login("release-owner")
    base = f"/api/releases/{release['id']}"
    assert owner.post(f"{base}/activate").status_code == 200
    assert versions == [3] * 12
    (receipt,) = owner.get(f"{base}/activation-replays").json()["receipts"]
    assert receipt["release_id"] == release["id"]
    assert receipt["passed"] == receipt["total"] == 6
