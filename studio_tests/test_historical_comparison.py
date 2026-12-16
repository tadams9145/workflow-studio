"""Compare a corrected draft with the active pre-correction pricing release."""

import pytest
from workflow_studio_server import type_cases, type_packs

from studio_tests.test_historical_pricing_projection import _uat3_registry
from studio_tests.test_pricing_v2_release_journey import lab as lab
from studio_tests.test_pricing_v3_service_extraction import _ok, _released


@pytest.mark.parametrize("version", [2, 3])
def test_compare_with_historical_active_release_keeps_warning_and_original_evidence(
    lab, monkeypatch, version
):
    studio, login = lab
    analyst, owner = login("analyst"), login("release-owner")
    workflow = f"historical-compare-{version}"
    with monkeypatch.context() as old:
        _uat3_registry(old, version)
        release = _released(analyst, workflow, version)
        base = f"/api/releases/{release['id']}"
        _ok(owner.post(f"{base}/activate"), "prior activation")
    frozen = studio.get(type_cases.EVIDENCE, release["id"], "lab")
    evidence = _ok(owner.get(f"{base}/evidence"), "historical evidence")
    current = type_packs.get("pricing-review", version)
    updated = {
        **release["material"]["spec"],
        "certified_type": current.descriptor.pin().model_dump(),
    }
    _ok(
        analyst.put(f"/api/logic/workflows/{workflow}", json={"revision": 1, "spec": updated}),
        "save updated draft",
    )
    cases = f"/api/workflows/{workflow}/cases"
    answer = _ok(
        analyst.post(f"{cases}/compare", json={"revision": 2, "cases": frozen["cases"]}),
        "compare against the original active version",
    )
    assert answer["active_digest"] == release["digest"]
    assert all(row["comparable"] for row in answer["cases"])
    compatibility = answer["compatibility"]
    assert compatibility["status"] == "review_required"
    (discrepancy,) = [
        c for c in compatibility["changes"] if c["code"] == "historical_result_discrepancy"
    ]
    assert discrepancy["path"] == "/before/summary/saves"
    assert discrepancy["remediation"] == evidence["export_blocker"]
    assert studio.get(type_cases.EVIDENCE, release["id"], "lab") == frozen
    assert not _ok(analyst.get(cases, params={"revision": 2}), "draft panel")["ready"]
