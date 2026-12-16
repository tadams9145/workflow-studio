"""Review visibility and retained request regressions in synthetic workspaces."""

from dataclasses import replace

from workflow_studio_server import pricing_demo, type_packs
from workflow_studio_server.contracts import Denied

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


def _run_read_paths(run):
    path = f"/api/runs/{run['id']}"
    return [
        path,
        f"{path}/events",
        *(f"{path}/evidence/{receipt}" for receipt in run["receipts"].values()),
    ]


def _decision_body(review):
    return {
        "packet_digest": review["packet_digest"],
        "decision": "approve",
        "reason": "Checked the synthetic proposal.",
        "idempotency_key": "review-read-rule",
    }


def test_type_read_grant_filters_the_run_list_and_protects_run_reads(lab, monkeypatch):
    _, run, _ = _pending_ticket_review(lab, "restricted-run")
    asked = []

    def authorize(service, team, actor, permission):
        asked.append((actor, permission))
        if actor == "reviewer" and permission == "read":
            raise Denied("ticket_read_denied", "This ticket run is restricted.", 403)

    _replace_pack(monkeypatch, "ticket-review", authorize=authorize)
    reviewer = lab["reviewer"]
    before = documents(lab.studio)
    listed = reviewer.get("/api/runs")
    assert listed.status_code == 200 and listed.json() == [], listed.text
    assert len(run["receipts"]) == 2
    paths = _run_read_paths(run)
    for path in paths:
        response = reviewer.get(path)
        assert response.status_code == 403, (path, response.text)
        _refused(response, 403, "ticket_read_denied")
    assert asked == [("reviewer", "read")] * (1 + len(paths))
    assert documents(lab.studio) == before


def test_type_read_grant_precedes_the_digest_check_and_decision_replay(lab, monkeypatch):
    _, _, review = _pending_ticket_review(lab, "restricted-decision")
    allowed = False
    checked = []

    def authorize(service, team, actor, permission):
        checked.append((actor, permission))
        if actor == "reviewer" and permission == "read" and not allowed:
            raise Denied("ticket_read_denied", "This ticket proposal is restricted.", 403)

    _replace_pack(monkeypatch, "ticket-review", authorize=authorize)
    reviewer = lab["reviewer"]
    path = f"/api/reviews/{review['packet']['id']}/decisions"
    body = _decision_body(review)
    before = documents(lab.studio)
    for payload in ({**body, "packet_digest": "0" * 64}, body):
        response = reviewer.post(path, json=payload)
        assert response.status_code == 403, response.text
        _refused(response, 403, "ticket_read_denied")
    assert checked == [("reviewer", "read")] * 2
    assert documents(lab.studio) == before

    allowed = True
    accepted = reviewer.post(path, json=body)
    assert accepted.status_code == 200 and accepted.json()["status"] == "approved", accepted.text
    allowed = False
    before = documents(lab.studio)
    _refused(reviewer.post(path, json=body), 403, "ticket_read_denied")
    assert documents(lab.studio) == before


def test_pricing_run_reads_and_decisions_keep_the_finance_access_rule(lab, monkeypatch):
    _, run, review = _pending_pricing_review(lab)

    def unexpected_type_check(*args):
        raise AssertionError("This Finance run uses the Finance grant.")

    monkeypatch.setattr(lab.studio, "type_read_check", unexpected_type_check)
    reviewer = lab["reviewer"]
    listed = reviewer.get("/api/runs")
    assert listed.status_code == 200 and [row["id"] for row in listed.json()] == [run["id"]]
    for path in _run_read_paths(run):
        response = reviewer.get(path)
        assert response.status_code == 200, (path, response.text)
    _refused(lab["rule-owner"].get(f"/api/runs/{run['id']}"), 403, "finance_role_denied")
    path = f"/api/reviews/{review['packet']['id']}/decisions"
    body = _decision_body(review)
    accepted = reviewer.post(path, json=body)
    assert accepted.status_code == 200 and accepted.json()["status"] == "approved", accepted.text
    replay = reviewer.post(path, json=body)
    assert replay.status_code == 200 and replay.json() == accepted.json(), replay.text


def test_unverifiable_ticket_release_cannot_fail_the_run_list(lab):
    broken, _, _ = _pending_ticket_review(lab, "unverifiable-run")
    _, visible, _ = _pending_ticket_review(lab, "healthy-run")
    _damage_release_mac(lab, broken["id"])
    listed = lab["reviewer"].get("/api/runs")
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [visible["id"]]


def test_disposable_rehearsal_qualifies_a_type_requiring_real_workspace_grants(lab, monkeypatch):
    for actor in ("analyst", "release-owner", "requester", "reviewer"):
        lab.studio.put("ticket_domain_grant", actor, TEAM, {"allowed": True})
    asked = []

    def authorize(service, team, actor, permission):
        if service.get("ticket_domain_grant", actor, team, required=False) is None:
            raise Denied("workspace_grant_required", "This ticket action needs a grant.", 403)
        asked.append((actor, permission))

    _replace_pack(monkeypatch, "ticket-review", authorize=authorize)
    _, _, review = _pending_ticket_review(lab, "real-grants-ticket")
    response = lab["reviewer"].post(
        f"/api/reviews/{review['packet']['id']}/decisions", json=_decision_body(review)
    )
    assert response.status_code == 200 and response.json()["status"] == "approved", response.text
    assert [call for call in asked if call[1] in {"publish", "submit", "review"}] == [
        ("analyst", "publish"),
        # Admission plus the worker's dispatch and receipt authority checks.
        *[("requester", "submit")] * 5,
        ("reviewer", "review"),
    ]


def test_rule_scope_is_checked_before_a_case_route_discloses_the_revision(lab):
    from workflow_studio_server import custom_logic

    workflow = sample_type.pinned_document(workflow_id="private-rule-ticket")
    saved = lab.save(workflow)
    assert saved.status_code == 200, saved.text
    rule = sample_type.rule()
    key = custom_logic._key(rule.id, rule.version)
    stored = lab.studio.get("logic_version", key, TEAM)
    stored["acl"] = {"owner": "developer", "visibility": "private", "workflow_id": "other-ticket"}
    lab.studio.put("logic_version", key, TEAM, stored)
    path = f"/api/workflows/{workflow['id']}/cases"
    analyst = lab["analyst"]
    cases = [case.model_dump() for case in sample_type.PACK.cases]
    before = documents(lab.studio)
    for revision in (1, 2):
        panel = analyst.get(path, params={"revision": revision})
        tested = analyst.post(f"{path}/test", json={"revision": revision, "cases": cases})
        confirmed = analyst.post(
            f"{path}/confirm",
            json={"revision": revision, "results_digest": "a" * 64, "summary_digest": "b" * 64},
        )
        for response in (panel, tested, confirmed):
            _refused(response, 403, "logic_scope")
    assert documents(lab.studio) == before


def _withdraw_approval(lab):
    from workflow_studio_server import custom_logic

    rule = sample_type.rule()
    with lab.studio.lock, lab.studio.db:
        lab.studio.db.execute(
            "DELETE FROM documents WHERE team = ? AND kind = 'logic_approval' AND id = ?",
            (TEAM, custom_logic._key(rule.id, rule.version)),
        )


def test_request_api_describes_how_to_resume_or_replace_a_retained_key(lab):
    response = lab["analyst"].get("/api/openapi.json")
    assert response.status_code == 200, response.text
    route = next(
        row
        for row in response.json()["x-workflow-studio-schema-audit"]["operations"]
        if row["path"] == "/api/releases/{release_id}/requests" and row["method"] == "POST"
    )
    notes = " ".join(route["notes"])
    assert "Resend the identical form to the same release with the same key" in notes
    assert "Use a new key for a changed form or another release" in notes
    assert "abandon the key after the 30-minute source window" in notes


def test_admission_can_reject_a_rule_after_retaining_the_intent(lab):
    import json
    from pathlib import Path

    release = lab.active(sample_type.pinned_document(workflow_id="approval-intent-ticket"))
    _withdraw_approval(lab)
    response = lab["requester"].post(
        f"/api/releases/{release['id']}/requests",
        json={"form": {}, "idempotency_key": "refused-approved-rule"},
    )
    _refused(response, 409, "rule_unapproved")
    assert len(lab.studio.items("type_request", TEAM)) == 1
    assert not lab.studio.items("run", TEAM)
    row = json.loads((Path(__file__).parent / "fixtures" / "refusal_outcomes.json").read_text())[
        "rule_unapproved"
    ]
    assert row["outcome"] == "rejected"
    assert "type request may already have retained" in row["reason"]


def _rehearse_while_workspace_changes(lab, monkeypatch, change):
    from workflow_studio_server import type_cases

    workflow_id = "changing-during-rehearsal"
    saved = lab.save(sample_type.pinned_document(workflow_id=workflow_id))
    assert saved.status_code == 200, saved.text
    run_cases = type_cases.run_cases

    def run_then_change(*args):
        results = run_cases(*args)
        assert all(result.passed for result in results)
        change(lab)
        return results

    monkeypatch.setattr(type_cases, "run_cases", run_then_change)
    response = lab["analyst"].post(
        f"/api/workflows/{workflow_id}/cases/test",
        json={"revision": 1, "cases": [case.model_dump() for case in sample_type.PACK.cases]},
    )
    return (
        response.status_code,
        response.json().get("code"),
        len(lab.studio.items("type_cases", TEAM)),
    )


def test_mid_rehearsal_rule_approval_withdrawal_discards_the_results(lab, monkeypatch):
    outcome = _rehearse_while_workspace_changes(lab, monkeypatch, _withdraw_approval)
    assert outcome == (409, "rule_unapproved", 0)


def test_mid_rehearsal_operation_change_discards_the_results(lab, monkeypatch):
    def replace_operation(lab):
        operation = lab.studio.get("operation", sample_type.MODEL.id, TEAM)
        operation["operation"]["label"] = "Changed ticket brief"
        lab.studio.put("operation", sample_type.MODEL.id, TEAM, operation)

    outcome = _rehearse_while_workspace_changes(lab, monkeypatch, replace_operation)
    assert outcome == (409, "operation_revoked", 0)


def test_unadmitted_key_is_bound_to_its_release_even_with_an_identical_form(lab, monkeypatch):
    first = lab.active(sample_type.pinned_document(workflow_id="first-key-ticket"))
    second = lab.active(sample_type.pinned_document(workflow_id="second-key-ticket"))
    preparations = []

    def prepare(service, team, actor, inputs):
        preparations.append(actor)
        if len(preparations) == 1:
            raise Denied("source_pending", "Synthetic source is temporarily unavailable.", 409)

    _replace_pack(monkeypatch, "ticket-review", before_submit=prepare)
    requester = lab["requester"]
    body = {"form": {}, "idempotency_key": "intent-release-binding"}
    _refused(
        requester.post(f"/api/releases/{first['id']}/requests", json=body), 409, "source_pending"
    )
    assert len(lab.studio.items("type_request", TEAM)) == 1
    assert not lab.studio.items("run", TEAM)
    before = documents(lab.studio)
    response = requester.post(f"/api/releases/{second['id']}/requests", json=body)
    assert response.status_code == 409, response.text
    _refused(response, 409, "idempotency_conflict")
    assert documents(lab.studio) == before
    assert preparations == ["requester"]
