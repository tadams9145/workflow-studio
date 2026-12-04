"""Review visibility and retained request regressions in synthetic workspaces."""

from dataclasses import replace

from studio_lab import pricing_demo, type_packs
from studio_lab.contracts import Denied
from studio_tests import sample_type
from studio_tests.certified_support import documents
from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.test_certified_journey import TEAM, _refused
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab


def _pending_ticket_review(lab, workflow_id):
    release = lab.active(sample_type.pinned_document(workflow_id=workflow_id))
    return release, *lab.to_review(release, f"request-{workflow_id}")


def _published_pricing(lab):
    spec = pricing_demo.workflow()
    saved = lab.save(spec.model_dump())
    assert saved.status_code == 200, saved.text
    revision = saved.json()["revision"]
    qualify_pricing_draft(lab.studio, revision)
    published = lab.publish(spec.id, revision)
    assert published.status_code == 200, published.text
    return published.json()


def _pending_pricing_review(lab):
    release = _published_pricing(lab)
    assert lab.activate(release["id"]).status_code == 200
    pack = type_packs.get("pricing-review")
    inputs = pack.build_input(type_packs.form_values(pack, {}), lab.studio.clock())
    pack.before_submit(lab.studio, TEAM, "requester", inputs)
    submitted = lab.submit(release["id"], inputs, "synthetic-pricing-review")
    assert submitted.status_code == 202, submitted.text
    lab.work()
    run = lab.run(submitted.json()["id"])
    assert run["status"] == "awaiting_review", run
    review = lab["reviewer"].get(f"/api/reviews/{run['approval']['review_id']}")
    assert review.status_code == 200, review.text
    return release, run, review.json()


def _damage_release_mac(lab, release_id):
    with lab.studio.lock, lab.studio.db:
        lab.studio.db.execute(
            "UPDATE documents SET digest = ? WHERE team = ? AND kind = 'release' AND id = ?",
            ("a" * 64, TEAM, release_id),
        )


def _remove_finance_release(lab, release_id):
    with lab.studio.lock, lab.studio.db:
        lab.studio.db.execute(
            "DELETE FROM documents WHERE team = ? AND kind = 'finance_release' AND id = ?",
            (TEAM, release_id),
        )


def test_unverifiable_ticket_release_cannot_fail_the_review_inbox(lab):
    bad, _, hidden = _pending_ticket_review(lab, "unverifiable-ticket")
    _, _, visible = _pending_ticket_review(lab, "healthy-ticket")
    _damage_release_mac(lab, bad["id"])

    reviewer = lab["reviewer"]
    inbox = reviewer.get("/api/reviews")
    assert inbox.status_code == 200, inbox.text
    assert [row["packet"]["id"] for row in inbox.json()] == [visible["packet"]["id"]]
    statuses = reviewer.get("/api/review-status")
    assert statuses.status_code == 200, statuses.text
    assert [row["review_id"] for row in statuses.json()] == [visible["packet"]["id"]]
    _refused(reviewer.get(f"/api/reviews/{hidden['packet']['id']}"), 409, "integrity_failed")


def test_pricing_review_reads_keep_main_behavior_without_a_finance_release_row(lab):
    release, _, review = _pending_pricing_review(lab)
    _remove_finance_release(lab, release["id"])
    reviewer = lab["reviewer"]
    review_id = review["packet"]["id"]

    inbox = reviewer.get("/api/reviews")
    assert inbox.status_code == 200, inbox.text
    assert inbox.json() == [review]
    packet = reviewer.get(f"/api/reviews/{review_id}")
    assert packet.status_code == 200 and packet.json() == review, packet.text
    statuses = reviewer.get("/api/review-status")
    assert statuses.status_code == 200 and [r["review_id"] for r in statuses.json()] == [review_id]
    status = reviewer.get(f"/api/review-status/{review_id}")
    assert status.status_code == 200 and status.json()["review_id"] == review_id, status.text


def _replace_pack(monkeypatch, type_id, **changes):
    original = type_packs.get(type_id)
    instrumented = replace(original, **changes)
    offered, pinned = type_packs._registry()
    monkeypatch.setattr(
        type_packs,
        "_registry",
        lambda: (
            tuple(instrumented if pack is original else pack for pack in offered),
            {**pinned, original.descriptor.pin(): instrumented},
        ),
    )


def test_unadmitted_pricing_intent_cannot_prepare_while_suspended(lab, monkeypatch):
    release_id = _published_pricing(lab)["id"]
    assert lab.activate(release_id).status_code == 200
    pricing = type_packs.get("pricing-review")
    preparations = []

    def prepare(service, team, actor, inputs):
        preparations.append(actor)
        if len(preparations) == 1:
            raise Denied("source_pending", "Synthetic source is temporarily unavailable.", 409)
        pricing.before_submit(service, team, actor, inputs)

    _replace_pack(monkeypatch, "pricing-review", before_submit=prepare)
    path = f"/api/releases/{release_id}"
    body = {"form": {}, "idempotency_key": "pending-pricing-source"}
    requester, owner = lab["requester"], lab["release-owner"]
    _refused(requester.post(f"{path}/requests", json=body), 409, "source_pending")
    assert len(lab.studio.items("type_request", TEAM)) == 1
    assert not lab.studio.items("run", TEAM)
    assert owner.post(f"{path}/quarantine").status_code == 200
    before = documents(lab.studio)

    _refused(requester.post(f"{path}/requests", json=body), 409, "release_inactive")
    assert documents(lab.studio) == before
    assert preparations == ["requester"]

    assert owner.post(f"{path}/restore").status_code == 200
    assert lab.activate(release_id).status_code == 200
    admitted = requester.post(f"{path}/requests", json=body)
    assert admitted.status_code == 202, admitted.text
    assert owner.post(f"{path}/quarantine").status_code == 200
    replay = requester.post(f"{path}/requests", json=body)
    assert replay.status_code == 202 and replay.json()["id"] == admitted.json()["id"], replay.text
    assert len(lab.studio.items("finance_case", TEAM)) == 1


def test_unadmitted_ticket_intent_rechecks_the_submit_grant(lab, monkeypatch):
    release = lab.active(sample_type.pinned_document(workflow_id="pending-ticket"))
    allowed = True
    preparations = []

    def authorize(service, team, actor, right):
        if actor == "requester" and right == "submit" and not allowed:
            raise Denied("ticket_submit_denied", "The type grant was withdrawn.", 403)

    def prepare(service, team, actor, inputs):
        preparations.append(actor)
        if len(preparations) == 1:
            raise Denied("source_pending", "Synthetic source is temporarily unavailable.", 409)

    _replace_pack(monkeypatch, "ticket-review", authorize=authorize, before_submit=prepare)
    path = f"/api/releases/{release['id']}/requests"
    body = {"form": {}, "idempotency_key": "pending-ticket-source"}
    requester = lab["requester"]
    _refused(requester.post(path, json=body), 409, "source_pending")
    allowed = False
    before = documents(lab.studio)
    _refused(requester.post(path, json=body), 403, "ticket_submit_denied")
    assert preparations == ["requester"]
    assert documents(lab.studio) == before
    allowed = True
    response = requester.post(path, json=body)
    assert response.status_code == 202 and response.json()["status"] == "queued", response.text
