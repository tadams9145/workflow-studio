"""Certification of a corrected pin must not replace a historical activation's proof."""

import pytest
from workflow_studio_server import versions

from studio_tests.test_historical_pricing_projection import _uat3_registry
from studio_tests.test_pricing_v2_release_journey import lab as lab
from studio_tests.test_pricing_v3_service_extraction import _certify, _ok, _released


@pytest.mark.parametrize("version", [2, 3])
def test_recertification_preserves_the_exact_historical_authority_record(lab, monkeypatch, version):
    monkeypatch.setenv("STUDIO_CERTIFICATION", "required")
    studio, login = lab
    analyst, owner = login("analyst"), login("release-owner")
    with monkeypatch.context() as old:
        pin = _uat3_registry(old, version)
        release = _released(analyst, "historical-cert", version)
        base = f"/api/releases/{release['id']}"
        original = _ok(_certify(owner, version), "prior certification")
        assert original["digest"] == pin.digest
        _ok(owner.post(f"{base}/activate"), "prior activation")
    _ok(owner.post(f"{base}/quarantine"), "suspend")
    _ok(owner.post(f"{base}/restore"), "restore")
    corrected = _released(analyst, "corrected-cert", version)
    activate = f"/api/releases/{corrected['id']}/activate"
    refused = owner.post(activate)
    assert refused.status_code == 409 and refused.json()["code"] == "certification_required"

    current = _ok(_certify(owner, version), "corrected certification")
    assert current["digest"] != pin.digest
    _ok(owner.post(activate), "corrected activation")
    _ok(owner.post(f"{base}/activate"), "historical reactivation")
    assert versions.certification_label(studio, "lab", release) == "certified"
    assert versions.certification_label(studio, "lab", corrected) == "certified"
    assert versions.certification(studio, "lab", pin.id, version) == current
    assert studio.get("certification", f"{pin.id}@{version}", "lab") == original
    records = _ok(owner.get("/api/certifications"), "list")["records"]
    assert {row["digest"] for row in records} == {pin.digest, current["digest"]}
    assert studio.audit_chain.verify("lab")["status"] == "ok"
