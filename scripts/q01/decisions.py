"""Check the real reviewed packet, decision, saved projection and caller boundaries."""

from datetime import datetime, timedelta

from workflow_studio_server.pricing_v2 import admission

from .checks import canonical, check_projection
from .studio import PRICING, REQUESTS, TEAM, ok


def pricing_decision(lab, release, run_id, request_id, outcome):
    service, reviewer = lab.service, lab.as_role("reviewer")
    path = f"{PRICING}/runs/{run_id}"
    run = service.get(admission.RUNS, run_id, TEAM)
    assert run["submitter"] == lab.ids["requester"] != lab.ids["reviewer"]
    assert run["request_id"] == request_id and run["status"] == "in_review"
    assert run["release"]["release_id"] == release["id"]
    assert run["release"]["release_digest"] == release["digest"]
    assert run["release"]["nodes"] == list(lab.cell.optional)
    assert run["release"]["type_pin"]["version"] == lab.cell.version
    assert service.get(admission.RESULTS, run_id, TEAM, required=False) is None
    packet = ok(reviewer.get(path + "/packet"))
    assert packet["type"] == {"id": "pricing-review", "version": lab.cell.version}
    assert packet["request"]["request_id"] == request_id
    assert packet["digest"] == run["packet"]["digest"]
    assert packet["evidence"]["synthetic"] is True
    assert packet["decision_eligibility"] in ("eligible", "confirm_not_raiser")
    if outcome == "approved":
        assert packet["route"]["id"] == "standard-review" and packet["outcome"] == "eligible"
    if outcome == "returned":
        assert packet["route"]["id"] == "return-to-preparer"
    body = {
        "action": "return" if outcome == "returned" else "approve",
        "not_raiser_confirmed": packet["decision_eligibility"] == "confirm_not_raiser",
        "packet_digest": packet["digest"],
    }
    if outcome == "returned":
        body["reason"] = "Recheck the synthetic source record."
    if outcome == "expired":
        later = datetime.fromisoformat(service.clock()) + timedelta(days=60)
        service.clock = lambda: later.isoformat()
        assert ok(reviewer.get(path))["status"] == "expired"
        refused = reviewer.post(path + "/decision", json=body)
        assert refused.status_code == 409 and refused.json()["code"] == "review_expired"
    else:
        reply = ok(reviewer.post(path + "/decision", json=body))
        assert reply["status"] == outcome and reply["run_id"] == run_id
    stored = service.get(admission.RUNS, run_id, TEAM)
    assert stored["status"] == outcome
    saved = service.get(admission.RESULTS, run_id, TEAM, required=False)
    if outcome == "expired":
        assert stored.get("decision") is None
    else:
        decision = stored["decision"]
        assert decision["reviewer"] == lab.ids["reviewer"] and decision["action"] == body["action"]
        assert decision["packet_digest"] == packet["digest"]
        assert canonical(reply["result"]) == canonical(saved)
    if outcome == "approved":
        check_projection(saved, packet)
    else:
        assert saved is None
    return saved


def pricing_access(lab, release, reference, key, run_id, outcome, saved):
    requester, other = lab.as_role("requester"), lab.as_role("other")
    path = f"{REQUESTS}/{reference}"
    result = f"{path}/result?release_id={release['id']}"
    status = ok(requester.get(f"{path}/status"))
    assert status["run_id"] == run_id and status["run_status"] == outcome
    assert status["reference"] == reference and status["release_id"] == release["id"]
    assert status["release_digest"] == release["digest"]
    assert ok(requester.get(f"{REQUESTS}/by-key/{key}")) == status
    if saved is None:
        refusal = requester.get(result)
        assert (refusal.status_code, refusal.json()["code"]) == (409, "pricing_result_unavailable")
    else:
        assert canonical(ok(requester.get(result))) == canonical(saved)
        assert status["packet_digest"] == saved["packet_digest"]
        assert status["resubmission"] == saved["resubmission"]
        assert any(
            read["content"] == "result" and read["reader"] == lab.ids["requester"]
            for read in admission.content_reads(lab.service, TEAM, run_id)
        )
    # A valid second identity with the same workflow and scope must not distinguish these
    # from an unused key and a missing reference. A missing endpoint cannot count as denial.
    assert ok(other.get(f"{REQUESTS}/by-key/{key}")) == {"state": "unrecorded"}
    missing = other.get(f"{REQUESTS}/adm-{'0' * 32}/status")
    assert missing.status_code == 404 and missing.json()["code"] == "unavailable"
    for denied in (other.get(f"{path}/status"), other.get(result)):
        assert denied.status_code == 404 and denied.content == missing.content
    assert not any(
        read["reader"] == lab.ids["other"]
        for read in admission.content_reads(lab.service, TEAM, run_id)
    )
    if lab.application:
        for private in ("packet", "attachments"):
            assert requester.get(f"{PRICING}/runs/{run_id}/{private}").status_code == 403
        assert (
            requester.post(
                f"{PRICING}/runs/{run_id}/decision", json={"action": "approve"}
            ).status_code
            == 403
        )


def generic_decision(lab, release, run_id, inputs, outcome):
    requester, reviewer = lab.as_role("requester"), lab.as_role("reviewer")
    path = f"/api/runs/{run_id}"
    waiting = ok(requester.get(path))
    assert waiting["status"] == "awaiting_review" and waiting["result"] is None
    assert waiting["release_id"] == release["id"] and waiting["release_digest"] == release["digest"]
    assert waiting["inputs"] == inputs
    review_path = f"/api/reviews/{waiting['approval']['review_id']}"
    review = ok(reviewer.get(review_path))
    assert review["packet"]["submitter"] == lab.ids["requester"] != lab.ids["reviewer"]
    assert review["packet"]["run_id"] == run_id
    approving = outcome == "approved"
    decision = ok(
        reviewer.post(
            review_path + "/decisions",
            json={
                "packet_digest": review["packet_digest"],
                "decision": "approve" if approving else "reject",
                "reason": "Checked the synthetic packet.",
                "idempotency_key": f"q01-decision-{outcome}",
            },
        )
    )
    assert decision["decision"]["reviewer"] == lab.ids["reviewer"]
    lab.work()
    done = ok(requester.get(path))
    assert done["status"] == ("completed" if approving else "rejected")
    assert lab.as_role("other").get(path).status_code in (403, 404)
    if approving:
        fields = done["result"]["fields"]
        assert canonical(fields) == canonical(review["packet"]["fields"])
        return fields
    assert done["result"] is None
    return None
