"""A frozen release is read from the type it carries; acting on it needs an offered pack."""

from dataclasses import replace
from typing import Any

from studio_tests import sample_type
from studio_tests import test_certified_journey as journey
from studio_tests.certified_support import INPUTS, documents, offer
from studio_tests.test_certified_journey import (
    TEAM,
    TYPE,
    Lab,
    _decide,
    _refused,
)

# The journey's workspace, with every demo role signed in over HTTP.
open_lab = journey.open_lab
lab = journey.lab


def _reads(lab: Lab, release: dict[str, Any], run: dict[str, Any], review_id: str) -> None:
    requester, reviewer = lab["requester"], lab["reviewer"]
    for client, path in [
        (requester, f"/api/releases/{release['id']}/contract"),
        (requester, f"/api/releases/{release['id']}/integration"),
        (requester, f"/api/releases/{release['id']}/governance"),
        (requester, "/api/releases"),
        (requester, f"/api/runs/{run['id']}"),
        (requester, f"/api/runs/{run['id']}/events"),
        (requester, f"/api/runs/{run['id']}/evidence/{run['receipts']['summary']}"),
        (requester, "/api/runs"),
        (reviewer, "/api/reviews"),
        (reviewer, f"/api/reviews/{review_id}"),
        (reviewer, "/api/review-status"),
        (reviewer, f"/api/review-status/{review_id}"),
    ]:
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
    listed = [item["packet"]["id"] for item in reviewer.get("/api/reviews").json()]
    assert review_id in listed


def _prepared(lab: Lab) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """An active release with a run awaiting review, and a second release still published."""
    document = sample_type.pinned_document()
    active = lab.active(document)
    run, review = lab.to_review(active, "ticket-offer-01")
    revised = {**document, "description": "Revised."}
    saved = lab.save(revised, lab.studio.get("draft", document["id"], TEAM)["revision"])
    assert saved.status_code == 200, saved.text
    revision = saved.json()["revision"]
    lab.qualify_cases(document["id"], revision)
    published = lab.publish(document["id"], revision)
    assert published.status_code == 200, published.text
    return active, run, review, published.json()


def _refused_quietly(lab: Lab, call) -> None:
    before = documents(lab.studio)
    _refused(call(), 422, "certified_type_unavailable")
    assert documents(lab.studio) == before


def test_a_release_whose_type_is_withdrawn_is_read_but_never_acted_on(lab, monkeypatch):
    active, run, review, published = _prepared(lab)
    offer(monkeypatch)
    _reads(lab, active, run, review["packet"]["id"])
    _refused_quietly(lab, lambda: lab.submit(active["id"], INPUTS, "ticket-offer-02"))
    body = {
        "packet_digest": review["packet_digest"],
        "decision": "approve",
        "reason": "Checked against the synthetic ticket.",
        "idempotency_key": "decision-withdrawn",
    }
    path = f"/api/reviews/{review['packet']['id']}/decisions"
    _refused_quietly(lab, lambda: lab["reviewer"].post(path, json=body))
    _refused_quietly(lab, lambda: lab.activate(published["id"]))
    owner = lab["release-owner"]
    quarantined = owner.post(f"/api/releases/{active['id']}/quarantine", json={})
    assert quarantined.status_code == 200, quarantined.text
    _refused_quietly(lab, lambda: owner.post(f"/api/releases/{active['id']}/restore", json={}))
    assert lab.run(run["id"])["status"] == "awaiting_review"


def test_a_release_of_an_older_version_uses_the_newer_offered_pack_s_hooks(lab, monkeypatch):
    active, run, review, published = _prepared(lab)
    asked: list[tuple[str, str]] = []

    def authorize(service, team, actor, permission):
        asked.append((actor, permission))

    newer = TYPE.model_copy(update={"version": 2})
    assert newer.pin() != TYPE.pin()
    offer(monkeypatch, replace(sample_type.PACK, descriptor=newer, authorize=authorize))
    _reads(lab, active, run, review["packet"]["id"])
    assert lab.studio.release(TEAM, active["id"])["material"]["certified_type"] == TYPE.document()
    _decide(lab, review)
    lab.work()
    assert lab.run(run["id"])["status"] == "completed"
    assert lab.submit(active["id"], INPUTS, "ticket-offer-03").status_code == 202
    assert lab.activate(published["id"]).status_code == 200
    assert asked == [("requester", "read")] * 4 + [("reviewer", "read")] * 6 + [
        ("reviewer", "review"),
        # The worker rechecks both actors before resuming the persisted decision.
        ("requester", "submit"),
        ("reviewer", "review"),
        ("requester", "read"),
        ("requester", "submit"),
        ("release-owner", "read"),
    ]


def test_a_release_whose_type_is_still_offered_is_read_and_acted_on(lab):
    active, run, review, published = _prepared(lab)
    _reads(lab, active, run, review["packet"]["id"])
    _decide(lab, review)
    assert lab.submit(active["id"], INPUTS, "ticket-offer-04").status_code == 202
    owner = lab["release-owner"]
    assert owner.post(f"/api/releases/{active['id']}/quarantine", json={}).status_code == 200
    assert owner.post(f"/api/releases/{active['id']}/restore", json={}).status_code == 200
    assert lab.activate(published["id"]).status_code == 200


def test_the_pricing_review_stays_certified_when_its_pack_is_withdrawn(tmp_path, monkeypatch):
    """Its ID is reserved by a type the SDK ships, so no release or draft becomes uncertified."""
    from workflow_studio_server import pricing_demo, type_packs
    from workflow_studio_server.contracts import Denied

    from studio_tests import test_pricing_runtime as pricing_runtime

    service, release = pricing_runtime._studio(tmp_path)
    try:
        pack = type_packs.for_workflow(pricing_demo.workflow())
        assert pack is not None
        inputs = pack.build_input(type_packs.form_values(pack, {}), service.clock())
        pack.before_submit(service, "lab", "requester", inputs)
        monkeypatch.setattr(type_packs, "_registry", lambda: ((), {}))

        stored = service.release("lab", release["id"])  # reading still works
        assert service.release_type(stored) is not None
        before = documents(service)
        for call in (
            lambda: service.submit("lab", release["id"], inputs, "withdrawn-01", actor="requester"),
            lambda: service.activate("lab", release["id"], actor="release-owner"),
            lambda: service.save("lab", pricing_demo.workflow(), 1, actor="analyst"),
        ):
            try:
                call()
            except Denied as refused:
                assert (refused.code, refused.status) == ("certified_type_unavailable", 422)
            else:
                raise AssertionError("A pricing review with no pack was acted on.")
        assert documents(service) == before
    finally:
        service.close()
