"""Approval and return on each certified pricing variant, including the stored bytes."""

from copy import deepcopy

import pytest
from workflow_studio_sdk.contracts import check_payload, digest
from workflow_studio_server.pricing_v2 import admission, models, packet

from studio_tests import test_pricing_v2_release_journey as journey

lab = journey.lab
ROOT = journey.ROOT
FIELDS = {
    "request_id": "string",
    "resubmission": "integer",
    "route": "string",
    "approval_level": "string",
    "findings": "array",
    "packet_digest": "string",
}
SAVED = {
    "request_id": "SYN-42",
    "resubmission": 0,
    "route": "return-to-preparer",
    "approval_level": "standard",
    "findings": [
        {
            "rule_version": "pricing-v2-guidelines@1/document.currency-differs",
            "label": "AI-assisted",
        }
    ],
    "packet_digest": "a" * 64,
}


def malformed():
    for name in SAVED:
        yield {k: v for k, v in SAVED.items() if k != name}
        yield {**SAVED, name: None}
    yield {**SAVED, "division": "SYNTHETIC"}
    for field, value in [
        ("request_id", ""),
        ("resubmission", True),
        ("resubmission", -1),
        ("resubmission", "0"),
        ("resubmission", 0.0),
        ("resubmission", 2**53),
        ("route", "unknown"),
        ("approval_level", "unknown"),
        ("approval_level", "senior"),
        ("packet_digest", "A" * 64),
        ("packet_digest", "a" * 63),
        ("findings", {}),
        ("findings", [SAVED["findings"][0]] * 51),
    ]:
        yield {**SAVED, field: value}
    finding = SAVED["findings"][0]
    for bad in [
        {**finding, "extracted": "private"},
        {"label": "source"},
        {"rule_version": finding["rule_version"]},
        {**finding, "rule_version": 1},
        {**finding, "rule_version": ""},
        {**finding, "label": "AI-proposed"},
        {**finding, "label": True},
    ]:
        yield {**SAVED, "findings": [bad]}


@pytest.mark.parametrize("bad", list(malformed()))
def test_result_is_closed_and_never_coerces_a_wire_value(bad):
    with pytest.raises(ValueError):
        models.SavedResult.model_validate(bad)
    from workflow_studio_sdk.pricing_result import validate_approved_result

    with pytest.raises(ValueError) as error:
        validate_approved_result(bad, request_id="SYN-42", resubmission=0, packet_digest="a" * 64)
    assert "private" not in str(error.value) and "SYN-42" not in str(error.value)


@pytest.mark.parametrize(
    "change",
    [
        {"request_id": "SYN-43"},
        {"resubmission": 1},
        {"resubmission": False},
        {"packet_digest": "b" * 64},
    ],
)
def test_consumption_requires_the_identity_and_packet_of_the_approved_run(change):
    from workflow_studio_sdk.pricing_result import validate_approved_result

    expected = {k: SAVED[k] for k in ("request_id", "resubmission", "packet_digest")}
    with pytest.raises(ValueError):
        validate_approved_result(SAVED, **{**expected, **change})


@pytest.mark.parametrize("status,result", [("approved", None), ("returned", SAVED)])
def test_decision_and_result_cannot_contradict_each_other(status, result):
    with pytest.raises(ValueError):
        models.Decision.model_validate({"run_id": "example", "status": status, "result": result})


def test_projection_verifies_the_packet_and_rejects_unknown_origins():
    body = {
        "request": {"request_id": "SYN-42", "resubmission": 0},
        "route": {"id": "return-to-preparer"},
        "approval_level": "standard",
        "findings": [{"rule_version": SAVED["findings"][0]["rule_version"], "class": "model"}],
    }
    with pytest.raises(ValueError):
        packet.saved_result({**body, "digest": digest(body)})
    body["findings"][0]["class"] = "source"
    with pytest.raises(ValueError):
        packet.saved_result({**body, "digest": "0" * 64})


def _ok(response):
    assert response.is_success, response.text
    return response.json()


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("optional", [[], ["extract"], ["summarise"], ["extract", "summarise"]])
def test_exact_result_on_every_activated_variant(lab, version, optional):
    studio, login = lab
    analyst, owner, requester, reviewer = map(
        login, ("analyst", "release-owner", "requester", "reviewer")
    )
    workflow = "synthetic-desk"
    _ok(
        analyst.post(
            "/api/workflow-types/pricing-review/workflows",
            params={"version": version},
            json={"id": workflow, "name": "Synthetic desk", "optional": optional},
        )
    )
    path = f"/api/workflows/{workflow}/cases"
    panel = _ok(analyst.get(path, params={"revision": 1}))
    # Independent of extraction. Leave all six originals and the regression key untouched.
    tested = _ok(analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"][:3]}))
    assert tested["can_confirm"] and not tested["ready"]
    summary = tested["summary"]
    saved = " ".join(summary["saves"])
    for field in [*FIELDS, "rule_version", "source", "AI-assisted", "integer"]:
        assert field in saved
    save_block = next(n for n in summary["blocks"] if n["kind"] == "publish")
    for field in ("division", "outcome", "open_changes", "agreement_id"):
        assert field not in saved and field not in " ".join(save_block["settings"])
    proof = {"revision": 1, "results_digest": tested["run"]["results_digest"]}
    stale = analyst.post(f"{path}/confirm", json={**proof, "summary_digest": "0" * 64})
    assert stale.status_code == 409 and stale.json()["code"] == "type_summary_changed"
    publish = f"/api/workflows/{workflow}/publish"
    assert analyst.post(publish, json={"revision": 1}).status_code == 409
    _ok(analyst.post(f"{path}/confirm", json={**proof, "summary_digest": summary["digest"]}))
    release = _ok(analyst.post(publish, json={"revision": 1}))
    release_id = release["id"]
    _ok(owner.post(f"/api/releases/{release_id}/activate"))
    from workflow_studio_sdk import capabilities
    from workflow_studio_sdk.pricing_result import validate_approved_result

    resolved = capabilities.for_release(release)
    assert resolved.admission_mode == "pricing" and set(resolved.optional) == set(optional)
    fields = resolved.result_fields["save"]
    assert {f.name: f.type for f in fields} == FIELDS
    assert all(f.required and not f.nullable for f in fields)
    for action, ordinal in (("approve", 28 if "extract" in optional else 13), ("return", 4)):
        request_id = journey.CORPUS.cases[ordinal - 1].request.acr_id
        body = dict(workflow_id=workflow, release_id=release_id, request_id=request_id, key=action)
        reference = _ok(requester.post(f"{ROOT}/requests", json=body))["reference"]
        run_id = _ok(requester.get(f"{ROOT}/requests/{reference}"))["run_id"]
        run = studio.get(admission.RUNS, run_id, "lab")
        assert run["release"]["type_pin"]["version"] == version
        assert set(run["release"]["nodes"]) == set(optional)
        url = f"{ROOT}/runs/{run_id}"
        seen = _ok(reviewer.get(f"{url}/packet"))
        decision = {"action": action, "packet_digest": seen["digest"]}
        if action == "return":
            decision["reason"] = "Synthetic open change"
        answer = _ok(reviewer.post(f"{url}/decision", json=decision))
        stored = studio.get(admission.RESULTS, run_id, "lab", required=False)
        result = requester.get(f"{url}/result", params={"release_id": release_id})
        if action == "return":
            assert answer["status"] == "returned" and stored is answer["result"] is None
            assert result.status_code == 409
            continue
        assert answer["status"] == "approved" and seen["findings"]
        expected = {
            "request_id": request_id,
            "resubmission": seen["request"]["resubmission"],
            "route": seen["route"]["id"],
            "approval_level": seen["approval_level"],
            "findings": [
                {
                    "rule_version": f["rule_version"],
                    "label": {"source": "source", "ai-assisted": "AI-assisted"}[f["class"]],
                }
                for f in seen["findings"]
            ],
            "packet_digest": seen["digest"],
        }
        assert _ok(result) == stored == answer["result"] == expected
        assert type(stored["resubmission"]) is int
        check_payload(fields, stored)
        checked = validate_approved_result(
            stored,
            request_id=request_id,
            packet_digest=seen["digest"],
            resubmission=seen["request"]["resubmission"],
        )
        assert checked == expected
        tampered = deepcopy(run["packet"])
        tampered["request"]["resubmission"] += 1
        with pytest.raises(ValueError):
            packet.saved_result(tampered)


def test_readback_must_match_the_approved_packet_not_just_its_shape():
    body = {
        "request": {"request_id": "SYN-42", "resubmission": 0},
        "route": {"id": "return-to-preparer"},
        "approval_level": "standard",
        "findings": [
            {"rule_version": SAVED["findings"][0]["rule_version"], "class": "ai-assisted"}
        ],
    }
    run = {
        **body["request"],
        "status": "approved",
        "packet": {**body, "digest": digest(body)},
        "decision": {"action": "approve", "packet_digest": digest(body)},
    }
    original = {**SAVED, "packet_digest": digest(body)}
    assert packet.verified_result(run, original) == original
    for changed in [
        {"findings": []},
        {"packet_digest": "b" * 64},
        {"resubmission": True},
        {"request_id": "SYN-OTHER"},
    ]:
        with pytest.raises(ValueError):
            packet.verified_result(run, {**original, **changed})
    with pytest.raises(ValueError):
        packet.verified_result({**run, "status": "returned"}, original)


def test_recheck_frozen_confirmation_before_activation_or_download(lab):
    from workflow_studio_server import type_cases, type_summary
    from workflow_studio_server.contracts import Denied

    studio, login = lab
    release_id, _ = journey._release(studio, login)
    release = studio.release("lab", release_id)
    evidence = type_cases.release_evidence(studio, "lab", "release-owner", release_id)
    original = evidence.model_dump()
    type_summary.require_confirmed_projection(release, evidence)
    for section, field, value in [
        ("confirmation", "summary_digest", "0" * 64),
        ("confirmation", "results_digest", "0" * 64),
        ("run", "spec_digest", "0" * 64),
        ("summary", "saves", ["Save an unreviewed field."]),
    ]:
        altered = evidence.model_copy(deep=True)
        setattr(getattr(altered, section), field, value)
        with pytest.raises(Denied) as refusal:
            type_summary.require_confirmed_projection(release, altered)
        assert refusal.value.code == "type_summary_changed"
    assert evidence.model_dump() == original
