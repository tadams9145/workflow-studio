"""Regressions at the certified-case and typed-request boundaries."""

from studio_lab import pricing_demo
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
    from studio_lab import custom_logic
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
    pricing_run = "studio_lab__pricing_cases__CaseRun"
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

    from studio_lab.contracts import Denied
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
