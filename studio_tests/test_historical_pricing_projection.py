"""Compatibility for the pricing descriptors and evidence frozen at UAT-3."""

from dataclasses import replace

import pytest
from workflow_studio_sdk import capabilities
from workflow_studio_sdk.certified_authoring import CaseEvidence
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.release_comparison import compare_releases
from workflow_studio_server import activation_replays, pricing_summary, type_cases, type_packs
from workflow_studio_server.pricing_v2 import admission, case_runner

from studio_tests import test_pricing_v2_release_journey as journey
from studio_tests.test_pricing_v3_service_extraction import _ok, _released
from studio_tests.test_release_capabilities import _contract

lab = journey.lab


def test_pinned_v1_case_panel_keeps_both_uat3_confirmation_digests():
    pack = type_packs.get("pricing-review", 1)
    catalog = {op.id: op for op in pack.operations}
    # Captured with the compatibility formatter at 8fd9cc2e, with and without the AI draft.
    digests = {
        6: "6ae6dd7f959cc4ec21ef1c73dd1dfe083399d2f3937cabf572991632cbbb7b8c",
        5: "72a7692c54a67d9b11cd72c66add1205715dab0707e7a5e5fa48e93e0046ea94",
    }
    for spec in pack.descriptor.templates():
        spec.certified_type = pack.descriptor.pin()
        assert pricing_summary.summarize(spec, catalog).digest == digests[len(spec.nodes)]


def _historical(pack):
    document = pack.descriptor.document()
    document.pop("capabilities")
    return replace(pack, descriptor=CertifiedType.model_validate(document))


@pytest.mark.parametrize("version", [2, 3])
def test_comparison_marks_each_historical_summary_without_changing_the_wire_shape(version):
    pack = type_packs.get("pricing-review", version)
    old = _contract(_historical(pack))
    current = _contract(pack)
    original = old.dumps()
    warning = capabilities.for_release(old).export_blocker
    for left, right, sides in (
        (old, current, ["before"]),
        (current, old, ["after"]),
        (old, old, ["after", "before"]),
    ):
        comparison = compare_releases(left, right)
        assert comparison.status == "review_required"
        warnings = [c for c in comparison.changes if c.code == "historical_result_discrepancy"]
        assert [c.path for c in warnings] == [f"/{side}/summary/saves" for side in sides]
        assert all(c.remediation == warning for c in warnings)
        if left is not right:
            assert any(c.code == "certified_type_changed" for c in comparison.changes)
    assert compare_releases(current, current).status == "compatible"
    assert old.dumps() == original


def _uat3_registry(patch, version):
    """Offer the actual old pin and render the original publish bindings during setup only."""
    current = type_packs.get("pricing-review", version)
    old = _historical(current)
    packs = tuple(old if p is current else p for p in type_packs.packs())
    patch.setattr(type_packs, "_registry", lambda: (packs, {p.descriptor.pin(): p for p in packs}))
    resolve = capabilities.for_type

    def original(kind):
        protocol = resolve(kind)
        if kind and kind.pin() == old.descriptor.pin():
            # UAT-3 preflighted the two local projects when publishing. The
            # corrected generator checks target availability even for this size
            # check. Restore those targets only while creating the old release.
            return replace(
                protocol,
                result_projection="publish-bindings-v1",
                caller_targets=("python-local", "typescript-local"),
                export_blocker=None,
            )
        return protocol

    patch.setattr(capabilities, "for_type", original)
    # UAT-3 only recorded the aggregate for each activation.
    patch.setattr(activation_replays, "append", lambda *args: None)
    return old.descriptor.pin()


def _record_versions(monkeypatch):
    seen = []
    execute = case_runner.run_review

    def record(*args, **kwargs):
        answer = execute(*args, **kwargs)
        seen.append(answer.packet["type"]["version"])
        return answer

    monkeypatch.setattr(case_runner, "run_review", record)
    return seen


@pytest.mark.parametrize("version", [2, 3])
def test_previously_active_pricing_can_finish_on_its_original_pin(lab, monkeypatch, version):
    studio, login = lab
    analyst, owner = login("analyst"), login("release-owner")
    caller, reviewer = login("requester"), login("reviewer")
    workflow = f"pre-correction-{version}"
    with monkeypatch.context() as patch:
        old_pin = _uat3_registry(patch, version)
        release = _released(analyst, workflow, version)
        base = f"/api/releases/{release['id']}"
        _ok(owner.post(f"{base}/activate"), "original activation")
        body = {
            "workflow_id": workflow,
            "request_id": journey.DOCUMENT_CASE.acr_id,
            "release_id": release["id"],
            "key": "accepted-on-old-release",
        }
        requests = f"{journey.ROOT}/requests"
        reference = _ok(caller.post(requests, json=body), "submit")["reference"]
        admission.process_pending(studio, "lab", admission.real_admitter(studio))
        status = _ok(caller.get(f"{requests}/{reference}"), "original admission")
        assert status["state"] == "admitted"
        frozen = studio.get(type_cases.EVIDENCE, release["id"], "lab")
        assert "export_blocker" not in frozen
        assert "request_id (string)" not in " ".join(frozen["summary"]["saves"])

    assert type_packs.pinned(old_pin) is None
    seen = _record_versions(monkeypatch)
    _ok(owner.post(f"{base}/quarantine"), "suspend")
    path = f"{journey.ROOT}/runs/{status['run_id']}"
    assert reviewer.post(f"{path}/decision", json={"action": "approve"}).status_code == 409
    assert _ok(owner.post(f"{base}/restore"), "restore")["status"] == "published"
    studio.grant("lab", "analyst", "activate", actor="grant_admin")
    assert analyst.post(f"{base}/activate").status_code == 403
    assert _ok(owner.post(f"{base}/activate"), "reactivate")["status"] == "active"
    assert seen == [version] * 6
    history = activation_replays.history(studio, "lab", "release-owner", release["id"])
    assert history.legacy_totals.passed == 6
    assert len(history.receipts) == 1 and history.receipts[0].passed == 6
    assert history.receipts[0].submission_digest == frozen["run"]["results_digest"]
    assert _ok(caller.post(requests, json=body), "replay")["reference"] == reference
    refused = caller.post(requests, json={**body, "key": "new-on-old-release"})
    assert refused.status_code == 409
    assert owner.get(f"{base}/integration").status_code == 409
    run = studio.get(admission.RUNS, status["run_id"], "lab")
    assert run["release"]["type_pin"] == old_pin.model_dump()
    decision = reviewer.post(
        f"{path}/decision", json={"action": "approve", "packet_digest": run["packet"]["digest"]}
    )
    assert _ok(decision, "original decision")["status"] == "approved"
    result = caller.get(f"{path}/result", params={"release_id": release["id"]})
    assert _ok(result, "saved result") == decision.json()["result"]
    assert studio.get(type_cases.EVIDENCE, release["id"], "lab") == frozen


@pytest.mark.parametrize("version", [2, 3])
def test_historical_warning_is_read_only_and_does_not_enable_first_activation(
    lab, monkeypatch, version
):
    studio, login = lab
    analyst, owner = login("analyst"), login("release-owner")
    with monkeypatch.context() as patch:
        _uat3_registry(patch, version)
        release = _released(analyst, "old-submission", version)
    base = f"/api/releases/{release['id']}"
    stored = studio.get(type_cases.EVIDENCE, release["id"], "lab")
    answer = _ok(owner.get(f"{base}/evidence"), "historical evidence")
    warning = capabilities.for_release(release).export_blocker
    assert warning and CaseEvidence.model_validate(answer).export_blocker == warning
    assert answer == {**stored, "export_blocker": warning}
    assert owner.post(f"{base}/activate").status_code == 409
    assert studio.get(type_cases.EVIDENCE, release["id"], "lab") == stored


def test_corrected_v3_replays_version_three_before_recording_activation(lab, monkeypatch):
    studio, login = lab
    seen = _record_versions(monkeypatch)
    release = _released(login("analyst"), "corrected-three", 3)
    assert seen == [3] * 6
    owner = login("release-owner")
    base = f"/api/releases/{release['id']}"
    _ok(owner.post(f"{base}/activate"), "activate")
    assert seen == [3] * 12
    assert "export_blocker" not in _ok(owner.get(f"{base}/evidence"), "evidence")
    history = activation_replays.history(studio, "lab", "release-owner", release["id"])
    (receipt,) = history.receipts
    assert receipt.release_digest == release["digest"]
    assert receipt.passed == receipt.total == len(receipt.results) == 6
