"""Pricing v2 source changes and actor eligibility through the normal review routes."""

from datetime import timedelta

from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.pricing_v2 import admission

from studio_tests.test_pricing_v2_freshness import journey as journey
from studio_tests.test_pricing_v2_release_journey import (
    CORPUS,
    DOCUMENT_CASE,
    ROOT,
    WORKFLOW,
    _release,
)
from studio_tests.test_pricing_v2_release_journey import lab as lab


def _pending(requester, case) -> str:
    sent = requester.post(
        f"{ROOT}/requests",
        json={"workflow_id": WORKFLOW, "request_id": case.acr_id, "key": "reviewer-experience"},
    )
    assert sent.status_code == 202
    reference = sent.json()["reference"]
    run = requester.get(f"{ROOT}/requests/{reference}").json()
    return f"{ROOT}/runs/{run['run_id']}"


def test_a_replacement_packet_shows_the_changed_validated_source_price(journey):
    studio, requester, reviewer, path, release, time, original = journey
    raw_source = original["comparison"][0]["source"]
    # Rehearse a reviewer reaching the model limit on the original packet.
    usage = studio.get("model_use", original["run"]["id"], "lab")
    assert usage["calls"] == 2
    studio.broker_client.limits["model_calls_per_run"] = usage["calls"]
    time["clock"] += timedelta(seconds=61)
    time["source"] = time["clock"]
    time["price"] = "0.13"
    assert reviewer.get(f"{path}/packet").json()["freshness"]["state"] == "reading_again"
    stale = reviewer.post(
        f"{path}/decision", json={"action": "approve", "packet_digest": original["digest"]}
    )
    assert stale.status_code == 409 and stale.json()["code"] == "review_superseded"
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 409
    assert not studio.items(admission.RESULTS, "lab")

    current = reviewer.get(f"{path}/packet").json()
    assert current["source_changes"] == [
        {
            "item": original["comparison"][0]["item"],
            "field": "Requested price",
            "before": f"{raw_source['requested_price']} {raw_source['currency']}",
            "after": f"0.13 {raw_source['currency']}",
        }
    ]
    assert current["draft"] is None and current["evidence"]["synthetic"] is True
    assert any("model budget" in note for note in current["notes"])
    assert studio.get("model_use", original["run"]["id"], "lab") == usage
    assert current["decision_eligibility"] == "eligible"
    outline = reviewer.get(path).json()
    assert not {"source_changes", "comparison", "decision_eligibility"} & outline.keys()
    assert "0.13" not in str(outline)
    approved = reviewer.post(
        f"{path}/decision", json={"action": "approve", "packet_digest": current["digest"]}
    )
    assert approved.status_code == 200
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 200


def test_a_changed_price_recomputes_the_enabled_draft_with_remaining_budget(journey):
    studio, requester, reviewer, path, release, time, original = journey
    run_id = original["run"]["id"]
    used = studio.get("model_use", run_id, "lab")["calls"]
    assert used == 2
    studio.broker_client.limits["model_calls_per_run"] = used + 2
    time["clock"] += timedelta(seconds=61)
    time["source"] = time["clock"]
    time["price"] = "0.13"
    assert reviewer.get(f"{path}/packet").json()["freshness"]["state"] == "reading_again"
    current = reviewer.get(f"{path}/packet").json()
    assert current["run"] == original["run"] and current["digest"] != original["digest"]
    assert current["freshness"]["state"] == "current"
    assert current["comparison"][0]["source"]["requested_price"] == "0.13"
    assert current["draft"]["label"] == "AI draft" and current["draft"] != original["draft"]
    new_findings = {f["id"] for f in current["findings"]} - {f["id"] for f in original["findings"]}
    assert new_findings.intersection(
        sentence["finding"] for sentence in current["draft"]["sentences"]
    )
    assert studio.get("model_use", run_id, "lab")["calls"] == used + 2
    decision = reviewer.post(
        f"{path}/decision", json={"action": "approve", "packet_digest": current["digest"]}
    )
    assert decision.status_code == 200
    approved = requester.get(f"{path}/result", params={"release_id": release}).json()
    assert approved == decision.json()["result"]
    assert approved["packet_digest"] == current["digest"] and "draft" not in approved


def test_a_known_raiser_gets_a_private_eligibility_refusal(lab):
    studio, login = lab
    release, _ = _release(studio, login)
    requester, reviewer, analyst = login("requester"), login("reviewer"), login("analyst")
    path = _pending(requester, CORPUS.cases[0].request)
    opened = reviewer.get(f"{path}/packet")
    assert opened.status_code == 200
    packet = opened.json()
    assert packet["decision_eligibility"] == "not_independent"
    assert not {"raiser_id", "raiser_directory_id"} & packet["request"].keys()
    assert requester.get(f"{path}/packet").json()["decision_eligibility"] == "not_reviewer"
    assert analyst.get(f"{path}/packet").status_code == 403
    assert "decision_eligibility" not in analyst.get(path).json()
    for action in ("approve", "return"):
        refused = reviewer.post(
            f"{path}/decision", json={"action": action, "packet_digest": packet["digest"]}
        )
        assert refused.status_code == 403 and refused.json()["code"] == "reviewer_not_independent"
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 409


def test_an_unknown_source_raiser_still_requires_confirmation(lab, monkeypatch):
    studio, login = lab
    _release(studio, login)
    original = SyntheticPricingSource._data

    def unmapped(self, name, query):
        result = original(self, name, query)
        return {**result, "directory_id": None} if name == "raiser" else result

    monkeypatch.setattr(SyntheticPricingSource, "_data", unmapped)
    requester, reviewer = login("requester"), login("reviewer")
    path = _pending(requester, DOCUMENT_CASE)
    packet = reviewer.get(f"{path}/packet").json()
    assert packet["decision_eligibility"] == "confirm_not_raiser"
    assert not {"raiser_id", "raiser_directory_id"} & packet["request"].keys()
    decision = {"action": "approve", "packet_digest": packet["digest"]}
    refused = reviewer.post(f"{path}/decision", json=decision)
    assert refused.status_code == 409 and refused.json()["code"] == "raiser_confirmation_required"
    assert (
        reviewer.post(
            f"{path}/decision", json={**decision, "not_raiser_confirmed": True}
        ).status_code
        == 200
    )


def test_the_decision_api_does_not_drop_a_return_reason_from_an_approval(lab):
    studio, login = lab
    release, _ = _release(studio, login)
    requester, reviewer = login("requester"), login("reviewer")
    path = _pending(requester, DOCUMENT_CASE)
    packet = reviewer.get(f"{path}/packet").json()
    body = {"action": "approve", "packet_digest": packet["digest"]}
    refused = reviewer.post(
        f"{path}/decision", json={**body, "reason": "Reconcile the requested amount."}
    )
    assert refused.status_code == 422 and refused.json()["code"] == "approval_has_return_reason"
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 409
    assert reviewer.post(f"{path}/decision", json=body).status_code == 200
