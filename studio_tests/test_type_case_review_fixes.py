"""Regressions at the certified-case and typed-request boundaries."""

from workflow_studio_server import pricing_demo

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.test_certified_journey import TEAM, _refused
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab


def _pricing_release(lab):
    spec = pricing_demo.workflow()
    saved = lab.save(spec.model_dump())
    assert saved.status_code == 200, saved.text
    revision = saved.json()["revision"]
    qualify_pricing_draft(lab.studio, revision)
    published = lab.publish(spec.id, revision)
    assert published.status_code == 200, published.text
    return published.json()["id"]


def test_inactive_pricing_requests_leave_the_keys_and_finance_capacity_free(lab):
    release_id = _pricing_release(lab)
    path = f"/api/releases/{release_id}/requests"
    requester = lab["requester"]
    for index in range(100):
        body = {"form": {}, "idempotency_key": f"preflight-{index:03}"}
        _refused(requester.post(path, json=body), 409, "release_inactive")
    assert lab.studio.items("type_request", TEAM) == []
    assert lab.studio.items("finance_case", TEAM) == []
    assert lab.studio.items("run", TEAM) == []

    assert lab.activate(release_id).status_code == 200
    accepted = requester.post(path, json=body)
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["status"] == "queued"
    assert len(lab.studio.items("type_request", TEAM)) == 1
    assert len(lab.studio.items("finance_case", TEAM)) == 1


def test_suspended_release_still_replays_accepted_request_and_keeps_conflicts_read_only(lab):
    from studio_tests.test_type_cases_api import release

    first = _pricing_release(lab)
    second = release(lab)["id"]
    assert lab.activate(first).status_code == 200
    assert lab.activate(second).status_code == 200
    requester = lab["requester"]
    path = f"/api/releases/{first}"
    body = {"form": {}, "idempotency_key": "suspended-replay"}
    accepted = requester.post(f"{path}/requests", json=body)
    assert accepted.status_code == 202, accepted.text
    suspended = lab["release-owner"].post(f"{path}/quarantine")
    assert suspended.status_code == 200, suspended.text
    replay = requester.post(f"{path}/requests", json=body)
    assert replay.status_code == 202, replay.text
    assert replay.json()["id"] == accepted.json()["id"]

    rows = lab.studio.items("type_request", TEAM)
    _refused(
        requester.post(f"{path}/requests", json={**body, "form": {"requested": "130.00"}}),
        409,
        "idempotency_conflict",
    )
    assert lab.studio.items("type_request", TEAM) == rows
    _refused(
        requester.post(f"/api/releases/{second}/requests", json=body), 409, "idempotency_conflict"
    )
    assert lab.studio.items("type_request", TEAM) == rows
    assert len(lab.studio.items("finance_case", TEAM)) == 1
    assert len(lab.studio.items("run", TEAM)) == 1


def test_every_case_must_set_every_observed_expectation(lab):
    from studio_tests.test_type_cases_api import CASES, create, panel

    create(lab)
    cases = panel(lab)["cases"]
    cases[0]["form"] = {"age_minutes": "90"}
    cases[0]["expected"] = {}
    response = lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases})
    assert response.status_code == 422, response.text
    refused = _refused(response, 422, "type_invalid_cases")
    assert "queue" in refused["message"] and cases[0]["name"] in refused["message"]
    assert panel(lab)["run"] is None


def test_a_draft_can_rehearse_an_approved_rule_version_the_pack_does_not_ship(lab):
    from workflow_studio_server import custom_logic

    from studio_tests import sample_type
    from studio_tests.test_certified_journey import _publish_rule_two
    from studio_tests.test_type_cases_api import CASES, WORKFLOW, confirm, panel

    _publish_rule_two(lab)
    rule = sample_type.rule(2)
    approved = lab["release-owner"].post(
        f"/api/logic/definitions/{rule.id}/versions/2/approval", json={"digest": rule.digest}
    )
    assert approved.status_code == 200, approved.text
    saved = lab.save(sample_type.pinned_document(workflow_id=WORKFLOW, version=2))
    assert saved.status_code == 200, saved.text
    validation = lab["analyst"].post("/api/logic/validate", json=saved.json()["spec"])
    assert validation.status_code == 200 and validation.json()["valid"], validation.text
    cases = panel(lab)["cases"]
    cases[1]["expected"] = {"queue": "urgent"}
    body = {"revision": 1, "cases": cases}
    tested = lab["analyst"].post(f"{CASES}/test", json=body)
    assert tested.status_code == 200, tested.text
    assert all(result["passed"] for result in tested.json()["run"]["results"])
    assert confirm(lab, tested.json())["ready"]
    published = lab.publish(WORKFLOW, 1)
    assert published.status_code == 200, published.text
    assert published.json()["material"]["spec"]["nodes"][0]["logic"]["digest"] == rule.digest

    with lab.studio.lock, lab.studio.db:
        lab.studio.db.execute(
            "DELETE FROM documents WHERE kind = 'logic_approval' AND team = ? AND id = ?",
            (TEAM, custom_logic._key(rule.id, 2)),
        )
    _refused(lab["analyst"].post(f"{CASES}/test", json=body), 409, "rule_unapproved")
    _refused(lab.publish(WORKFLOW, 1), 409, "rule_unapproved")


def test_legacy_pricing_openapi_component_names(lab):
    response = lab["analyst"].get("/api/openapi.json")
    assert response.status_code == 200, response.text
    schema = response.json()
    paths = schema["paths"]
    root = "/api/workflows/{workflow_id}/pricing-cases"
    for method, path, model in (
        ("get", root, "CaseState"),
        ("post", f"{root}/test", "CaseState"),
        ("post", f"{root}/confirm", "CaseState"),
        ("get", "/api/releases/{release_id}/pricing-cases", "ReleaseEvidence"),
    ):
        content = paths[path][method]["responses"]["200"]["content"]["application/json"]
        assert content["schema"]["$ref"] == f"#/components/schemas/{model}"
    for action, model in (("test", "CaseRunRequest"), ("confirm", "ConfirmRequest")):
        content = paths[f"{root}/{action}"]["post"]["requestBody"]["content"]["application/json"]
        assert content["schema"]["$ref"] == f"#/components/schemas/{model}"
    components = schema["components"]["schemas"]
    # Finance already had a different CaseRun, so this name was qualified in the legacy API.
    pricing_run = "workflow_studio_server__pricing_cases__CaseRun"
    assert components["ReleaseEvidence"]["properties"]["run"]["$ref"] == (
        f"#/components/schemas/{pricing_run}"
    )
    assert components[pricing_run]["properties"]["results"]["items"]["$ref"] == (
        "#/components/schemas/CaseResult"
    )


def test_summary_identifies_the_exact_pinned_rule_digest(lab):
    from studio_tests import sample_type
    from studio_tests.test_type_cases_api import create, panel

    create(lab)
    summary = panel(lab)["summary"]
    rule = next(block for block in summary["blocks"] if block["kind"] == "logic")
    assert f"Pinned dependency {sample_type.rule().digest}" in rule["settings"]


def test_request_to_a_withdrawn_type_uses_the_engine_refusal(lab, monkeypatch):
    from studio_tests.certified_support import offer
    from studio_tests.test_type_cases_api import release

    published = release(lab)
    release_id = published["id"]
    assert lab.activate(release_id).status_code == 200
    offer(monkeypatch)
    response = lab["requester"].post(
        f"/api/releases/{release_id}/requests",
        json={"form": {}, "idempotency_key": "withdrawn-type-request"},
    )
    _refused(response, 422, "certified_type_unavailable")
    assert lab.studio.items("type_request", TEAM) == []
    _refused(
        lab["requester"].get("/api/workflow-types/ticket-review"),
        404,
        "certified_type_unavailable",
    )
    assert lab["requester"].get(f"/api/releases/{release_id}/contract").status_code == 200


def test_hidden_case_draft_never_discloses_its_revision(lab, monkeypatch):
    from dataclasses import replace

    from workflow_studio_server.contracts import Denied

    from studio_tests import sample_type
    from studio_tests.certified_support import offer
    from studio_tests.test_type_cases_api import CASES, create, panel

    create(lab)
    cases = panel(lab)["cases"]

    def authorize(service, team, actor, right):
        if actor in {"reviewer", "analyst"} and right in {"read", "author"}:
            raise Denied("ticket_hidden", "This ticket draft is restricted.", 403)

    offer(monkeypatch, replace(sample_type.PACK, authorize=authorize))
    missing = lab["reviewer"].get("/api/workflows/unknown-ticket/cases", params={"revision": 1})
    _refused(missing, 404, "unavailable")
    for revision in (1, 2):
        read = lab["reviewer"].get(CASES, params={"revision": revision})
        assert (read.status_code, read.json()) == (missing.status_code, missing.json())
        test = lab["analyst"].post(f"{CASES}/test", json={"revision": revision, "cases": cases})
        assert (test.status_code, test.json()) == (missing.status_code, missing.json())
        confirm = lab["analyst"].post(
            f"{CASES}/confirm",
            json={"revision": revision, "results_digest": "a" * 64, "summary_digest": "b" * 64},
        )
        assert (confirm.status_code, confirm.json()) == (missing.status_code, missing.json())


def test_ticket_read_grant_controls_all_review_reads_and_preserves_pricing(lab, monkeypatch):
    from dataclasses import replace

    from workflow_studio_server.contracts import Denied

    from studio_tests import sample_type
    from studio_tests.certified_support import offer
    from studio_tests.test_type_cases_api import release

    ticket = release(lab)
    assert lab.activate(ticket["id"]).status_code == 200
    _, ticket_review = lab.to_review(ticket, "restricted-review")
    ticket_id = ticket_review["packet"]["id"]

    pricing = _pricing_release(lab)
    assert lab.activate(pricing).status_code == 200
    submitted = lab["requester"].post(
        f"/api/releases/{pricing}/requests",
        json={"form": {}, "idempotency_key": "ordinary-pricing-review"},
    )
    assert submitted.status_code == 202, submitted.text
    lab.work()
    pricing_id = lab.run(submitted.json()["id"])["approval"]["review_id"]
    reviewer = lab["reviewer"]
    pricing_packet = reviewer.get(f"/api/reviews/{pricing_id}")
    assert pricing_packet.status_code == 200, pricing_packet.text

    admitted = False
    checked = []

    def authorize(service, team, actor, permission):
        checked.append((team, actor, permission))
        if actor == "reviewer" and permission == "read" and not admitted:
            raise Denied("ticket_read_denied", "The review is restricted.", 403)

    offer(monkeypatch, replace(sample_type.PACK, authorize=authorize))
    for root in ("/api/reviews", "/api/review-status"):
        response = reviewer.get(f"{root}/{ticket_id}")
        assert response.status_code == 403, response.text
        _refused(response, 403, "ticket_read_denied")
    for path in ("/api/reviews", "/api/review-status"):
        response = reviewer.get(path)
        assert response.status_code == 200, response.text
        assert len(response.json()) == 1
        assert pricing_id in response.text and ticket_id not in response.text
    assert reviewer.get(f"/api/reviews/{pricing_id}").json() == pricing_packet.json()
    assert reviewer.get(f"/api/review-status/{pricing_id}").status_code == 200

    admitted = True
    for root in ("/api/reviews", "/api/review-status"):
        assert reviewer.get(f"{root}/{ticket_id}").status_code == 200
        response = reviewer.get(root)
        assert response.status_code == 200 and len(response.json()) == 2, response.text
        assert ticket_id in response.text and pricing_id in response.text
    assert checked == [(TEAM, "reviewer", "read")] * 8


def test_evidence_remains_readable_when_its_certified_type_is_withdrawn(lab, monkeypatch):
    from workflow_studio_server import type_packs

    from studio_tests.test_type_cases_api import release

    ticket = release(lab)["id"]
    pricing = _pricing_release(lab)
    paths = [f"/api/releases/{key}/evidence" for key in (ticket, pricing)]
    requester = lab["requester"]
    original = [requester.get(path) for path in paths]
    assert [response.status_code for response in original] == [200, 200]
    monkeypatch.setattr(type_packs, "_registry", lambda: ((), {}))
    for path, expected in zip(paths, original, strict=True):
        response = requester.get(path)
        assert response.status_code == 200, response.text
        assert response.json() == expected.json()


def test_type_submit_grant_is_checked_before_any_request_write(lab, monkeypatch):
    from dataclasses import replace

    from workflow_studio_server.contracts import Denied

    from studio_tests import sample_type
    from studio_tests.certified_support import offer
    from studio_tests.test_type_cases_api import release

    published = release(lab)
    release_id = published["id"]
    assert lab.activate(release_id).status_code == 200
    allowed = False
    built = []

    def authorize(service, team, actor, right):
        if actor == "requester" and right == "submit" and not allowed:
            raise Denied("ticket_submit_denied", "The type grant is missing.", 403)

    def build(values, now):
        built.append(dict(values))
        return sample_type.PACK.build_input(values, now)

    offer(monkeypatch, replace(sample_type.PACK, authorize=authorize, build_input=build))
    path = f"/api/releases/{release_id}/requests"
    body = {"form": {}, "idempotency_key": "grant-then-retry"}
    requester = lab["requester"]
    _refused(requester.post(path, json=body), 403, "ticket_submit_denied")
    assert not built
    assert lab.studio.items("type_request", TEAM) == []
    assert lab.studio.items("run", TEAM) == []
    allowed = True
    accepted = requester.post(path, json=body)
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["status"] == "queued" and len(built) == 1


def test_request_replay_precheck_rejects_a_key_used_for_different_raw_inputs(lab, monkeypatch):
    from dataclasses import replace

    from studio_tests import sample_type
    from studio_tests.certified_support import INPUTS, offer
    from studio_tests.test_type_cases_api import release

    published = release(lab)
    release_id = published["id"]
    assert lab.activate(release_id).status_code == 200
    key = "shared-with-raw-submit"
    raw = lab.submit(release_id, INPUTS, key)
    assert raw.status_code == 202, raw.text
    prepared = []

    def before_submit(service, team, actor, inputs):
        prepared.append(inputs)

    offer(monkeypatch, replace(sample_type.PACK, before_submit=before_submit))
    response = lab["requester"].post(
        f"/api/releases/{release_id}/requests",
        json={"form": {"age_minutes": "35"}, "idempotency_key": key},
    )
    _refused(response, 409, "idempotency_conflict")
    assert not prepared
    assert lab.studio.items("type_request", TEAM) == []
    assert [run["id"] for run in lab.studio.items("run", TEAM)] == [raw.json()["id"]]


def test_type_creation_requires_the_pack_author_grant(lab, monkeypatch):
    from dataclasses import replace

    from workflow_studio_server.contracts import Denied

    from studio_tests import sample_type
    from studio_tests.certified_support import offer
    from studio_tests.test_type_cases_api import TYPE_PATH, WORKFLOW

    def authorize(service, team, actor, right):
        if actor == "analyst" and right == "author":
            raise Denied("ticket_author_denied", "The type grant is missing.", 403)

    offer(monkeypatch, replace(sample_type.PACK, authorize=authorize))
    body = {"id": WORKFLOW, "name": "Ticket intake", "optional": ["summary"]}
    response = lab["analyst"].post(f"{TYPE_PATH}/workflows", json=body)
    assert response.status_code == 403, response.text
    _refused(response, 403, "ticket_author_denied")
    assert lab.studio.get("draft", WORKFLOW, TEAM, required=False) is None
    assert lab.studio.items("type_cases", TEAM) == []


def test_type_detail_requires_the_pack_read_grant(lab, monkeypatch):
    from dataclasses import replace

    from workflow_studio_server.contracts import Denied

    from studio_tests import sample_type
    from studio_tests.certified_support import offer
    from studio_tests.test_type_cases_api import TYPE_PATH

    def authorize(service, team, actor, right):
        if actor == "requester" and right == "read":
            raise Denied("ticket_type_read_denied", "The type grant is missing.", 403)

    offer(monkeypatch, replace(sample_type.PACK, authorize=authorize))
    assert lab["requester"].get("/api/workflow-types").status_code == 200
    response = lab["requester"].get(TYPE_PATH)
    assert response.status_code == 403, response.text
    _refused(response, 403, "ticket_type_read_denied")


def test_validate_passes_offered_types_and_workspace_approved_rules(lab, monkeypatch):
    from workflow_studio_server import api
    from workflow_studio_server.fixtures import template

    from studio_tests import sample_type

    arguments = {}
    validate = api.validate

    def capture(spec, catalog, **kwargs):
        arguments.update(kwargs)
        return validate(spec, catalog, **kwargs)

    monkeypatch.setattr(api, "validate", capture)
    response = lab["analyst"].post("/api/validate", json=template().model_dump())
    assert response.status_code == 200 and response.json()["valid"], response.text
    assert sample_type.TYPE.pin() in {kind.pin() for kind in arguments.get("types", ())}
    rule = sample_type.rule()
    assert arguments.get("approved_rules", {}).get((rule.id, rule.version)) == rule.digest


def test_case_routes_require_access_to_the_workflows_rule(lab):
    from workflow_studio_server import custom_logic

    from studio_tests import sample_type
    from studio_tests.test_type_cases_api import CASES, create, panel

    create(lab)
    cases = panel(lab)["cases"]
    rule = sample_type.rule()
    key = custom_logic._key(rule.id, rule.version)
    stored = lab.studio.get("logic_version", key, TEAM)
    stored["acl"] = {"owner": "developer", "visibility": "private", "workflow_id": "other-ticket"}
    lab.studio.put("logic_version", key, TEAM, stored)
    analyst = lab["analyst"]
    calls = (
        analyst.get(CASES, params={"revision": 1}),
        analyst.post(f"{CASES}/test", json={"revision": 1, "cases": cases}),
        analyst.post(
            f"{CASES}/confirm",
            json={"revision": 1, "results_digest": "a" * 64, "summary_digest": "b" * 64},
        ),
    )
    for response in calls:
        assert response.status_code == 403, response.text
        _refused(response, 403, "logic_scope")


def test_rehearsal_discards_results_if_draft_material_changes_under_the_same_revision(
    lab, monkeypatch
):
    from workflow_studio_server import type_cases

    from studio_tests.test_type_cases_api import CASES, WORKFLOW, create, panel

    create(lab)
    cases = panel(lab)["cases"]
    run_cases = type_cases.run_cases

    def edit_after_rehearsal(*args):
        results = run_cases(*args)
        draft = lab.studio.get("draft", WORKFLOW, TEAM)
        draft["spec"]["name"] = "Changed while the rehearsal was running"
        lab.studio.put("draft", WORKFLOW, TEAM, draft)
        return results

    monkeypatch.setattr(type_cases, "run_cases", edit_after_rehearsal)
    initial = lab.studio.get("type_cases", f"{WORKFLOW}@1", TEAM)
    response = lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases})
    assert response.status_code == 409, response.text
    _refused(response, 409, "draft_conflict")
    assert lab.studio.get("type_cases", f"{WORKFLOW}@1", TEAM) == initial


def test_case_state_rejects_retained_confirmation_of_a_different_summary(lab):
    from studio_tests.test_type_cases_api import WORKFLOW, confirm, create, panel, rehearse

    create(lab)
    ready = confirm(lab, rehearse(lab))
    assert ready["ready"]
    key = f"{WORKFLOW}@1"
    retained = lab.studio.get("type_cases", key, TEAM)
    retained["confirmation"]["summary_digest"] = "a" * 64
    lab.studio.put("type_cases", key, TEAM, retained)
    assert not panel(lab)["ready"]
    _refused(lab.publish(WORKFLOW, 1), 409, "type_cases_required")


def test_case_evidence_must_match_the_release_digest(lab):
    from studio_tests.test_type_cases_api import release

    release_id = release(lab)["id"]
    retained = lab.studio.get("type_release_evidence", release_id, TEAM)
    retained["release_digest"] = "a" * 64
    lab.studio.put("type_release_evidence", release_id, TEAM, retained)
    response = lab["requester"].get(f"/api/releases/{release_id}/evidence")
    assert response.status_code == 404, response.text
    _refused(response, 404, "type_evidence_unavailable")
    _refused(lab.activate(release_id), 404, "type_evidence_unavailable")


def test_uncertified_release_has_no_request_form(lab):
    published = lab.publish("service-brief", 1, role="developer")
    assert published.status_code == 200, published.text
    response = lab["requester"].post(
        f"/api/releases/{published.json()['id']}/requests",
        json={"form": {}, "idempotency_key": "no-type-form"},
    )
    _refused(response, 409, "release_unavailable")
    assert lab.studio.items("type_request", TEAM) == []
    assert lab.studio.items("run", TEAM) == []


def test_reserved_pricing_workflow_can_be_created_from_its_type_template(lab):
    from workflow_studio_server import type_packs

    workflow_id = pricing_demo.WORKFLOW_ID
    body = {"id": workflow_id, "name": "Pricing review", "optional": []}
    analyst = lab["analyst"]
    created = analyst.post("/api/workflow-types/pricing-review/workflows", json=body)
    assert created.status_code == 201, created.text
    draft = created.json()
    assert (
        draft["spec"]["certified_type"]
        == type_packs.get("pricing-review").descriptor.pin().model_dump()
    )
    expected = [case.model_dump() for case in pricing_demo.example_cases()]
    assert lab.studio.get("pricing_cases", f"{workflow_id}@1", TEAM)["cases"] == expected
    panel = analyst.get(f"/api/workflows/{workflow_id}/cases", params={"revision": 1})
    assert panel.status_code == 200 and panel.json()["cases"] == expected
    lab.qualify_cases(workflow_id, 1)
    published = lab.publish(workflow_id, 1)
    assert published.status_code == 200, published.text
    assert lab.activate(published.json()["id"]).status_code == 200
