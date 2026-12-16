"""Certified draft qualification, activation and requests through the public API."""

from copy import deepcopy
from dataclasses import replace

import pytest
from workflow_studio_server import type_packs
from workflow_studio_server.contracts import Denied

from studio_tests import sample_type
from studio_tests.test_certified_journey import (
    BRIEF,
    TEAM,
    _decide,
    _refused,
    _texts,
)
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab

TYPE_PATH = "/api/workflow-types/ticket-review"
WORKFLOW = "analyst-ticket"
CASES = f"/api/workflows/{WORKFLOW}/cases"


def create(lab, **overrides):
    response = lab["analyst"].post(
        f"{TYPE_PATH}/workflows",
        json={"id": WORKFLOW, "name": "Ticket intake", "optional": ["summary"], **overrides},
    )
    assert response.status_code == 201, response.text
    return response.json()


def panel(lab, revision=1):
    response = lab["analyst"].get(CASES, params={"revision": revision})
    assert response.status_code == 200, response.text
    return response.json()


def rehearse(lab, cases=None, revision=1):
    response = lab["analyst"].post(
        f"{CASES}/test",
        json={"revision": revision, "cases": cases if cases is not None else panel(lab)["cases"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


def confirmation(state):
    return {
        "revision": state["revision"],
        "results_digest": state["run"]["results_digest"],
        "summary_digest": state["summary"]["digest"],
    }


def confirm(lab, state):
    response = lab["analyst"].post(f"{CASES}/confirm", json=confirmation(state))
    assert response.status_code == 200, response.text
    return response.json()


def release(lab):
    create(lab)
    confirm(lab, rehearse(lab))
    published = lab.publish(WORKFLOW, 1)
    assert published.status_code == 200, published.text
    return published.json()


def test_catalog_template_and_workflow_creation(lab):
    rule_owner = lab["rule-owner"]
    offered = rule_owner.get("/api/workflow-types")
    assert offered.status_code == 200, offered.text
    _refused(rule_owner.get("/api/workflow-types/pricing-review"), 403, "finance_role_denied")
    offered_types = offered.json()
    assert sample_type.TYPE.pin().model_dump() in [item["pin"] for item in offered_types]
    assert (
        next(item["workflow_id"] for item in offered_types if item["id"] == "ticket-review") is None
    )
    assert (
        next(item["workflow_id"] for item in offered_types if item["id"] == "pricing-review")
        == "finance-acr-demo-v1"
    )
    detail = lab["requester"].get(TYPE_PATH)
    assert detail.status_code == 200, detail.text
    detail = detail.json()
    assert detail["definition"] == sample_type.TYPE.document()
    assert detail["pin"] == sample_type.TYPE.pin().model_dump()
    assert [f["name"] for f in detail["form"]] == ["age_minutes", "severity", "contract_tier"]
    assert detail["observed"][0]["path"] == ["queue"]
    assert detail["access"] == []

    draft = create(lab)
    assert draft["spec"]["id"] == WORKFLOW
    assert draft["spec"]["certified_type"] == detail["pin"]
    state = panel(lab)
    assert state["cases"] == detail["cases"]
    assert lab.studio.get("type_cases", f"{WORKFLOW}@1", TEAM)["cases"] == detail["cases"]
    assert state["run"] is None and not state["ready"]
    assert "Draft a ticket summary (draft)" in [b["label"] for b in state["summary"]["blocks"]]
    assert "choose-support-queue" in str(state["summary"]["blocks"])
    other = create(lab, id="without-ai", optional=[])
    assert all(node["id"] != "summary" for node in other["spec"]["nodes"])
    body = {"id": WORKFLOW, "name": "Replace", "optional": []}
    _refused(lab["analyst"].post(f"{TYPE_PATH}/workflows", json=body), 409, "workflow_exists")
    _refused(
        lab["analyst"].post(
            f"{TYPE_PATH}/workflows", json={**body, "id": "used", "optional": ["save"]}
        ),
        422,
        "invalid_variant",
    )
    _refused(
        lab["analyst"].post("/api/workflow-types/pricing-review/workflows", json=body),
        422,
        "workflow_mismatch",
    )
    _refused(lab["requester"].post(f"{TYPE_PATH}/workflows", json=body), 403, "permission_denied")


def test_certified_draft_must_run_cases_before_publication(lab):
    saved = lab.save(sample_type.pinned_document(workflow_id=WORKFLOW))
    assert saved.status_code == 200, saved.text
    response = lab.publish(WORKFLOW, 1)
    assert response.status_code == 409, response.text
    _refused(response, 409, "type_cases_required")
    assert lab.studio.items("release", TEAM) == []


def test_certified_journey_qualifies_and_only_saves_reviewed_fields(lab):
    published = release(lab)
    path = f"/api/releases/{published['id']}"
    evidence = lab["requester"].get(f"{path}/evidence")
    assert evidence.status_code == 200, evidence.text
    body = evidence.json()
    assert body["release_digest"] == published["digest"]
    assert body["confirmation"]["confirmed_by"] == "analyst"
    assert [r["actual_outcome"] for r in body["run"]["results"]] == [
        "approved",
        "approved",
        "returned",
    ]
    assert all(r["passed"] for r in body["run"]["results"])
    _refused(lab["analyst"].post(f"{path}/activate"), 403, "permission_denied")
    activated = lab.activate(published["id"])
    assert activated.status_code == 200, activated.text
    submitted = lab["requester"].post(
        f"{path}/requests",
        json={"form": {"age_minutes": "65"}, "idempotency_key": "ticket-journey"},
    )
    assert submitted.status_code == 202, submitted.text
    lab.work()
    run = lab.run(submitted.json()["id"])
    assert run["status"] == "awaiting_review", run
    review = lab["reviewer"].get(f"/api/reviews/{run['approval']['review_id']}")
    assert review.status_code == 200, review.text
    assert review.json()["packet"]["fields"]["ai_summary"] == BRIEF
    _decide(lab, review.json())
    lab.work()
    result = lab.run(run["id"])["result"]
    assert set(result["fields"]) == {"remaining_minutes", "queue", "reason"}
    assert BRIEF not in _texts(result)


@pytest.mark.parametrize("problem", ["observation", "no-return", "no-approval", "under-minimum"])
def test_threshold_requires_three_passing_cases_with_both_outcomes(lab, problem):
    create(lab)
    cases = panel(lab)["cases"]
    if problem == "under-minimum":
        response = lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases[:2]})
        _refused(response, 422, "invalid_request")
    else:
        if problem == "observation":
            cases[0]["expected"]["queue"] = "unexpected"
        else:
            action = {"no-return": ("approve", "approved"), "no-approval": ("reject", "returned")}
            for case in cases:
                case["action"], case["expected_outcome"] = action[problem]
        tested = rehearse(lab, cases)
        if problem == "observation":
            wrong = tested["run"]["results"][0]
            assert not wrong["passed"]
            assert wrong["observed"] == {"queue": "standard"}
            assert wrong["failures"]
        else:
            assert all(r["passed"] for r in tested["run"]["results"])
        assert not tested["can_confirm"]
        _refused(
            lab["analyst"].post(f"{CASES}/confirm", json=confirmation(tested)),
            409,
            "type_cases_failing",
        )
    _refused(lab.publish(WORKFLOW, 1), 409, "type_cases_required")


def test_one_failure_blocks_confirmation_and_submission(lab):
    create(lab)
    cases = panel(lab)["cases"]
    additional = deepcopy(cases[0])
    additional.update(name="wrong-queue", expected={"queue": "wrong"})
    tested = rehearse(lab, [*cases, additional])
    assert [case["passed"] for case in tested["run"]["results"]] == [True, True, True, False]
    assert "Every example case must pass." in tested["blockers"]
    _refused(
        lab["analyst"].post(f"{CASES}/confirm", json=confirmation(tested)),
        409,
        "type_cases_failing",
    )
    _refused(lab.publish(WORKFLOW, 1), 409, "type_cases_required")


def test_confirmation_is_bound_to_revision_cases_results_and_summary(lab):
    draft = create(lab)
    tested = rehearse(lab)
    _refused(lab.publish(WORKFLOW, 1), 409, "type_cases_required")
    body = confirmation(tested)
    _refused(
        lab["analyst"].post(f"{CASES}/confirm", json={**body, "summary_digest": "a" * 64}),
        409,
        "type_summary_changed",
    )
    confirm(lab, tested)
    cases = tested["cases"]
    cases[0]["form"]["age_minutes"] = "12"
    edited = rehearse(lab, cases)
    assert edited["run"]["results_digest"] != body["results_digest"]
    _refused(lab["analyst"].post(f"{CASES}/confirm", json=body), 409, "type_results_changed")
    _refused(lab.publish(WORKFLOW, 1), 409, "type_cases_required")
    confirm(lab, edited)
    saved = lab.save({**draft["spec"], "name": "Changed draft"}, revision=1)
    assert saved.status_code == 200, saved.text
    _refused(lab.publish(WORKFLOW, 2), 409, "type_cases_required")
    _refused(
        lab["analyst"].post(f"{CASES}/confirm", json=confirmation(edited)), 409, "draft_conflict"
    )
    assert panel(lab, 2)["cases"] == cases


def test_a_caller_cannot_post_results_or_unknown_expectations(lab):
    create(lab)
    cases = panel(lab)["cases"]
    _refused(
        lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases, "results": []}),
        422,
        "invalid_request",
    )
    cases[0]["expected"] = {"made-up": "value"}
    _refused(
        lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases}),
        422,
        "type_invalid_cases",
    )
    assert panel(lab)["run"] is None


def test_activation_requires_evidence_even_for_a_valid_certified_release(lab):
    saved = lab.save(sample_type.pinned_document(workflow_id=WORKFLOW))
    assert saved.status_code == 200, saved.text
    lab.studio._case_rehearsal = True
    published = lab.publish(WORKFLOW, 1)
    assert published.status_code == 200, published.text
    lab.studio._case_rehearsal = False
    activated = lab.activate(published.json()["id"])
    assert activated.status_code == 404, activated.text
    _refused(activated, 404, "type_evidence_unavailable")


def test_request_replays_retained_inputs_and_repeats_safe_preparation(lab, monkeypatch):
    published = release(lab)
    other = lab.released(sample_type.pinned_document(workflow_id="other-ticket"))
    path = f"/api/releases/{published['id']}/requests"
    assert lab.activate(published["id"]).status_code == 200
    build_calls, prepare_calls = [], []
    pack = sample_type.PACK

    def build(form, now):
        build_calls.append(dict(form))
        return pack.build_input(form, now)

    def prepare(service, team, actor, inputs):
        stored = service.items("type_request", team)
        assert len(stored) == 1 and stored[0]["inputs"] == inputs
        prepare_calls.append(inputs)
        if len(prepare_calls) == 1:
            raise Denied("source_unavailable", "Synthetic temporary refusal.", 409)

    offered, pinned = type_packs._registry()
    instrumented = replace(pack, build_input=build, before_submit=prepare)
    monkeypatch.setattr(
        type_packs,
        "_registry",
        lambda: (
            tuple(instrumented if item is pack else item for item in offered),
            {**pinned, pack.descriptor.pin(): instrumented},
        ),
    )
    requester = lab["requester"]
    body = {"form": {"age_minutes": "10"}, "idempotency_key": "retained-request"}
    _refused(requester.post(path, json=body), 409, "source_unavailable")
    assert lab.studio.items("run", TEAM) == []
    first = requester.post(path, json={**body, "form": {}})
    again = requester.post(path, json=body)
    assert first.status_code == again.status_code == 202, (first.text, again.text)
    assert first.json()["id"] == again.json()["id"]
    changed = {**body, "form": {"age_minutes": "11"}}
    _refused(requester.post(path, json=changed), 409, "idempotency_conflict")
    _refused(
        requester.post(f"/api/releases/{other['id']}/requests", json=body),
        409,
        "idempotency_conflict",
    )
    assert len(build_calls) == 1 and len(prepare_calls) == 3
    assert len(lab.studio.items("run", TEAM)) == 1


def test_refused_form_and_missing_submit_permission_store_nothing(lab):
    published = release(lab)
    path = f"/api/releases/{published['id']}/requests"
    assert lab.activate(published["id"]).status_code == 200
    body = {"form": {"severity": "impossible"}, "idempotency_key": "invalid-request"}
    _refused(lab["requester"].post(path, json=body), 422, "invalid_inputs")
    _refused(
        lab["requester"].post(path, json={**body, "form": {"age_minutes": "not a number"}}),
        422,
        "invalid_inputs",
    )
    _refused(lab["reviewer"].post(path, json={**body, "form": {}}), 403, "permission_denied")
    assert lab.studio.items("type_request", TEAM) == []
    assert lab.studio.items("run", TEAM) == []


def test_logic_validation_checks_the_pinned_type_and_rule_approval(lab):
    document = sample_type.pinned_document()
    rule = sample_type.rule()
    with lab.studio.lock, lab.studio.db:
        lab.studio.db.execute(
            "DELETE FROM documents WHERE kind = 'logic_approval' AND team = ? AND id LIKE ?",
            (TEAM, f"%{rule.id}%"),
        )
    response = lab["analyst"].post("/api/logic/validate", json=document)
    assert response.status_code == 200, response.text
    assert not response.json()["valid"]
    assert "rule_unapproved" in {issue["code"] for issue in response.json()["issues"]}


def test_request_key_status_and_give_up_are_scoped_to_the_caller(lab):
    published = release(lab)
    assert lab.activate(published["id"]).status_code == 200
    path = "/api/submissions/by-key"
    requester = lab["requester"]
    key = "synthetic-request-key"
    submit_path = f"/api/releases/{published['id']}/requests"
    submit = {"form": {"age_minutes": "65"}, "idempotency_key": key}

    assert requester.get(f"{path}/{key}").json() == {"state": "unrecorded"}
    queued = requester.post(submit_path, json=submit)
    assert queued.status_code == 202, queued.text
    accepted = {"state": "accepted", "run_id": queued.json()["id"], "status": "queued"}
    assert requester.get(f"{path}/{key}").json() == accepted
    assert lab["analyst"].get(f"{path}/{key}").json() == {"state": "unrecorded"}
    assert requester.post(f"{path}/give-up", json={"key": key}).json() == accepted

    key = "synthetic-abandoned-key"
    for _ in range(2):
        assert requester.post(f"{path}/give-up", json={"key": key}).json() == {"state": "abandoned"}
    assert requester.get(f"{path}/{key}").json() == {"state": "abandoned"}
    assert lab["analyst"].get(f"{path}/{key}").json() == {"state": "unrecorded"}
    _refused(
        requester.post(submit_path, json={**submit, "idempotency_key": key}),
        409,
        "request_abandoned",
    )


def test_stored_case_damage_returns_a_named_refusal(lab):
    create(lab)
    rehearse(lab)
    record = lab.studio.get("type_cases", f"{WORKFLOW}@1", TEAM)
    record["run"]["results"] = "damaged"
    lab.studio.put("type_cases", f"{WORKFLOW}@1", TEAM, record)
    _refused(lab["analyst"].get(CASES, params={"revision": 1}), 409, "integrity_failed")


def test_sdk_and_canvas_draft_share_digest_and_layout_does_not_change_summary(open_lab):
    from workflow_studio_sdk import Client
    from workflow_studio_sdk.contracts import Workflow

    canvas = open_lab(name="canvas")
    browser = create(canvas)
    canvas_version = rehearse(canvas)
    confirm(canvas, canvas_version)
    canvas_release = canvas.publish(WORKFLOW, 1)
    assert canvas_release.status_code == 200, canvas_release.text

    code = open_lab(name="sdk")
    sdk = Client(code["analyst"])
    spec = {**sample_type.pinned_document(workflow_id=WORKFLOW), "name": "Ticket intake"}
    draft = sdk.save(Workflow.model_validate(spec), 0)
    assert draft["spec"] == browser["spec"]
    code_version = rehearse(code)
    confirm(code, code_version)
    frozen = sdk.publish(WORKFLOW, 1)
    assert frozen["digest"] == canvas_release.json()["digest"]

    moved = deepcopy(draft["spec"])
    moved["nodes"][0]["position"]["x"] += 30
    sdk.save(moved, 1)
    moved_version = rehearse(code, cases=code_version["cases"], revision=2)
    confirm(code, moved_version)
    assert moved_version["summary"] == code_version["summary"] == canvas_version["summary"]
    assert sdk.publish(WORKFLOW, 2)["digest"] != frozen["digest"]
