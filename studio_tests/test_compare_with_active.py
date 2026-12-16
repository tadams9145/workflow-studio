"""An optional comparison can never qualify a draft or rewrite release evidence."""

from copy import deepcopy

import pytest
from workflow_studio_sdk import release_comparison
from workflow_studio_sdk.contracts import ReleaseMaterial, digest
from workflow_studio_sdk.logic_contract import LogicPin
from workflow_studio_server import case_execution, custom_logic, guidelines, type_cases
from workflow_studio_server.packs import pricing_review_v2 as pricing
from workflow_studio_server.pricing_v2 import admission, case_runner, real

from studio_tests.test_certified_journey import TEAM
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_type_cases_api import CASES, panel, release

WORKFLOW = "compare-pricing"
BASE = f"/api/workflows/{WORKFLOW}"
COMPARE = f"{BASE}/cases/compare"


def _start(lab, version=2):
    analyst = lab["analyst"]
    created = analyst.post(
        "/api/workflow-types/pricing-review/workflows",
        params={"version": version},
        json={"id": WORKFLOW, "name": "Synthetic pricing", "optional": ["extract"]},
    )
    assert created.status_code == 201, created.text
    cases = analyst.get(f"{BASE}/cases?revision=1").json()["cases"][:3]
    return created.json()["spec"], {"revision": 1, "cases": cases}


def _activate(lab, version=2):
    spec, body = _start(lab, version)
    analyst = lab["analyst"]
    tested = analyst.post(f"{BASE}/cases/test", json=body)
    assert tested.status_code == 200, tested.text
    state = tested.json()
    confirmed = analyst.post(
        f"{BASE}/cases/confirm",
        json={
            "revision": 1,
            "results_digest": state["run"]["results_digest"],
            "summary_digest": state["summary"]["digest"],
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    published = lab.publish(WORKFLOW, 1)
    assert published.status_code == 200, published.text
    key = published.json()["id"]
    activated = lab.activate(key)
    assert activated.status_code == 200, activated.text
    return key, spec, body


def _compare(lab, body):
    response = lab["analyst"].post(COMPARE, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _case(report, name):
    return next(row for row in report["cases"] if row["name"] == name)


@pytest.mark.parametrize("version", [2, 3])
def test_summary_only_is_a_step_change_and_never_an_approval_or_business_change(
    lab, version, monkeypatch
):
    key, spec, body = _activate(lab, version)
    before = lab.studio.get(type_cases.EVIDENCE, key, TEAM)
    updated = pricing.DESCRIPTOR.templates()[0].model_dump()
    updated.update({k: spec[k] for k in ("id", "certified_type", "name")})
    saved = lab.save(updated, revision=1)
    assert saved.status_code == 200, saved.text
    body["revision"] = 2
    seen = []
    original = case_runner._evaluate

    def observe(runtime, *args, **kwargs):
        result = original(runtime, *args, **kwargs)
        seen.append((runtime, result))
        return result

    monkeypatch.setattr(case_runner, "_evaluate", observe)
    report = _compare(lab, body)
    assert report["active_release_id"] == key and report["revision"] == 2
    assert report["mode"] == "synthetic/offline"
    assert len(seen) == len({id(runtime.store) for runtime, _ in seen}) == 6
    assert all(runtime.closed for runtime, _ in seen)
    assert all(result.fields["type"]["version"] == version for _, result in seen)
    assert report["compatibility"]["status"] == "review_required"
    assert report["schema_changed"] is False
    assert report["reviewer_changed"] is False
    assert set(report["draft"]["schema"]["save"]) == {
        "request_id",
        "route",
        "approval_level",
        "findings",
        "resubmission",
        "packet_digest",
    }
    assert report["draft"]["schema"]["save"]["resubmission"]["type"] == "integer"
    assert report["draft"]["origins"]["save.route"] == "check.route"
    assert report["draft"]["reviewers"]["review"]["evidence_max_age_seconds"] == 86400
    assert len(report["cases"]) == 3
    for case in report["cases"]:
        assert case["comparable"] and case["first_difference"] == "summarise"
        assert case["changes"] == ["steps"]
        assert case["active"]["source_digest"] == case["draft"]["source_digest"]
        assert case["active"]["business"] == case["draft"]["business"]
        assert case["active"]["metadata"]["as_of"]
        assert case["draft"]["passed_submitted"] and case["draft"]["passed_draft"]
    approved = _case(report, "below-minimum-senior")["draft"]
    assert approved["business"]["route"] == "senior-review"
    assert set(approved["business"]) == {"request_id", "findings", "route", "approval_level"}
    assert len(approved["metadata"]["packet_digest"]) == 64
    assert all(set(f) == {"rule_version", "label"} for f in approved["business"]["findings"])
    returned = _case(report, "open-change-returned")["draft"]
    assert returned["business"] is None and "packet_digest" not in returned["metadata"]
    assert "raiser_directory_id" not in str(report) and "extracted" not in str(report)
    assert lab.studio.get(type_cases.EVIDENCE, key, TEAM) == before
    assert lab.studio.get(type_cases.KIND, f"{WORKFLOW}@2", TEAM, required=False) is None
    assert lab.publish(WORKFLOW, 2).json()["code"] == "type_cases_required"
    for kind in (admission.RUNS, admission.RESULTS, admission.PENDING, "run", "review"):
        assert lab.studio.keys(kind, TEAM) == []


def test_separately_approved_guideline_explains_route_and_preserves_old_expectations(lab):
    key, spec, body = _activate(lab)
    changed = real.GUIDELINE_CSV.replace(
        "requested_price,lt,100.00,senior-review", "requested_price,lt,100.00,return-to-preparer"
    )
    rows = guidelines.parse(changed)
    definition = guidelines._definition(
        real.GUIDELINE_ID,
        real.GUIDELINE_LABEL,
        "Synthetic pricing guideline table",
        rows,
        real._cases(rows),
    )
    owner = (lab.studio, TEAM, "developer", real.GUIDELINE_ID)
    saved = custom_logic.save(
        *owner,
        custom_logic.SaveLogic(
            revision=0,
            visibility="shared",
            workflow_id=None,
            definition=definition,
            case_reasons={
                "example-price.below-minimum": "Compare a separate synthetic return policy below the minimum."
            },
        ),
    )
    stamp = {"revision": saved["revision"], "digest": saved["digest"]}
    assert custom_logic.test(*owner, custom_logic.TestLogic(**stamp))["passed"]
    published = custom_logic.publish(*owner, custom_logic.PublishLogic(**stamp))
    pin = LogicPin.model_validate({k: published[k] for k in ("id", "version", "digest")})
    table = custom_logic.version(lab.studio, TEAM, "developer", pin.id, pin.version)
    spec["logic_definitions"] = {pin.digest: table}
    next(node for node in spec["nodes"] if node["kind"] == "logic")["logic"] = pin.model_dump()
    saved = lab.save(spec, revision=1)
    assert saved.status_code == 200, saved.text
    body["revision"] = 2
    refused = lab["analyst"].post(COMPARE, json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "rule_unapproved")
    real.approve_table(lab.studio, TEAM, "release-owner", pin)
    report = _compare(lab, body)
    changed_case = _case(report, "below-minimum-senior")
    assert changed_case["first_difference"] == "check"
    assert {"findings", "route", "business", "approval_level"} <= set(changed_case["changes"])
    assert changed_case["active"]["observed"]["route"] == "senior-review"
    assert changed_case["draft"]["observed"]["route"] == "return-to-preparer"
    assert changed_case["draft"]["outcome"] == "approved"
    assert changed_case["action"] == "approve"
    assert not changed_case["draft"]["passed_submitted"]
    assert not changed_case["draft"]["passed_draft"]
    finding = next(f for f in changed_case["draft"]["findings"] if f["id"] == "price.below-minimum")
    assert finding["route"] == "return-to-preparer"
    assert finding["lines"][0] in changed_case["facts"]
    assert float(changed_case["facts"][finding["lines"][0]]["requested_price"]) < 100
    assert report["draft"]["rules"]["price.below-minimum"]["right"] == "100.00"
    body["cases"][1]["expected"].update(route="return-to-preparer", outcome="insufficient")
    updated = _case(_compare(lab, body), "below-minimum-senior")
    assert updated["expectation_changed"]
    assert updated["draft"]["passed_draft"] and not updated["draft"]["passed_submitted"]
    assert updated["active"]["passed_submitted"] and not updated["active"]["passed_draft"]
    assert updated["submitted_expectation"]["expected"]["route"] == "senior-review"
    assert (
        lab.studio.get(type_cases.EVIDENCE, key, TEAM)["cases"][1]["expected"]["route"]
        == "senior-review"
    )
    assert lab.publish(WORKFLOW, 2).status_code == 409


def test_expectations_and_case_membership_never_stand_in_for_behavior(lab):
    _, _, body = _activate(lab)
    cases = body["cases"]
    cases[0]["expected"]["route"] = "senior-review"
    cases[1]["name"] = "different-name"
    cases[2]["action"] = "approve"
    cases.append({**cases[0], "name": "unknown", "form": {"request_id": "SYN-unrecorded"}})
    cases.append({**cases[0], "name": "unbuildable", "form": {"request_id": "  "}})
    report = _compare(lab, body)
    changed = _case(report, "eligible-standard")
    assert changed["expectation_changed"] and changed["changes"] == []
    assert changed["first_difference"] is None and changed["comparable"]
    assert changed["draft"]["passed_submitted"] and not changed["draft"]["passed_draft"]
    added = _case(report, "different-name")
    assert added["membership"] == "added" and added["active"]["passed_submitted"] is None
    missing = _case(report, "below-minimum-senior")
    assert missing["membership"] == "missing" and missing["draft"] is None
    action = _case(report, "open-change-returned")
    assert action["membership"] == "action_changed" and action["changes"] == []
    assert action["draft"]["passed_submitted"] is None and not action["draft"]["passed_draft"]
    for name in ("unknown", "unbuildable"):
        invalid = _case(report, name)
        assert not invalid["comparable"] and invalid["reason"] and not invalid["changes"]
    assert "pricing_case_unrecorded" in _case(report, "unknown")["reason"]


def test_comparison_requires_an_active_version_author_rights_and_unique_bounded_cases(lab):
    _, body = _start(lab)
    for role, expected in (("requester", 403), ("analyst", 409)):
        result = lab[role].post(COMPARE, json=body)
        assert result.status_code == expected, result.text
    assert result.json()["code"] == "release_inactive"
    assert (
        lab["analyst"].post(COMPARE, json={**body, "revision": 2}).json()["code"]
        == "draft_conflict"
    )
    for cases in (body["cases"][:2], body["cases"] * 5, body["cases"] * 2):
        assert lab["analyst"].post(COMPARE, json={**body, "cases": cases}).status_code == 422


def test_comparison_rechecks_active_release_after_private_runs(lab, monkeypatch):
    key, _, body = _activate(lab)
    run = case_execution.run_set
    calls = []

    def change_active(*args, **kwargs):
        result = run(*args, **kwargs)
        if not calls:
            calls.append(True)
            lab.studio.quarantine(TEAM, key, actor="release-owner")
        return result

    monkeypatch.setattr(case_execution, "run_set", change_active)
    response = lab["analyst"].post(COMPARE, json=body)
    assert response.status_code == 409 and response.json()["code"] == "release_inactive"


def test_pricing_cases_validate_saved_projection_against_the_reviewed_packet(lab, monkeypatch):
    _, body = _start(lab)
    original = admission.decide

    def corrupt(*args, **kwargs):
        result = original(*args, **kwargs)
        if result["result"]:
            result["result"]["request_id"] = "another-request"
        return result

    monkeypatch.setattr(admission, "decide", corrupt)
    answer = lab["analyst"].post(f"{BASE}/cases/test", json=body)
    assert answer.status_code == 409, answer.text
    assert "case_result_invalid" in answer.json()["message"]


def test_generic_comparison_uses_one_materialized_input_and_real_saved_fields(lab, monkeypatch):
    frozen = release(lab)
    assert lab.activate(frozen["id"]).status_code == 200
    cases = panel(lab)["cases"]
    cases[0]["form"]["age_minutes"] = "65"
    run = case_execution.evaluate_case
    observed = []

    def inspect(runtime, bundle, values, **options):
        observed.append((runtime, deepcopy(values)))
        return run(runtime, bundle, values, **options)

    monkeypatch.setattr(case_execution, "evaluate_case", inspect)
    response = lab["analyst"].post(f"{CASES}/compare", json={"revision": 1, "cases": cases})
    assert response.status_code == 200, response.text
    row = response.json()["cases"][0]
    assert row["membership"] == "input_changed" and row["active"]["passed_submitted"] is None
    assert row["active"]["business"] == row["draft"]["business"]
    assert set(row["draft"]["business"]) == {"queue", "reason", "remaining_minutes"}
    assert row["draft"]["origins"]["queue"]
    assert row["changes"] == []
    assert len(observed) == len({id(store) for store, _ in observed}) == 6
    assert all(store.closed for store, _ in observed)
    assert [values for _, values in observed[:3]] == [values for _, values in observed[3:]]


def test_material_comparison_reports_directional_input_break_without_inventing_a_release(lab):
    frozen = release(lab)
    before = ReleaseMaterial.model_validate(frozen["material"])
    candidate = before.model_dump()
    candidate["spec"]["certified_type"] = None
    candidate["certified_type"] = None
    candidate["spec"]["inputs"].append({"name": "region", "type": "string"})
    candidate["spec"]["example_input"]["region"] = "north"
    after = ReleaseMaterial.model_validate(candidate)
    assert hasattr(release_comparison, "compare_materials")
    changes = release_comparison.compare_materials(before, after)
    assert changes.status == "breaking"
    assert ("field_added", "/workflow/inputs/region") in {(c.code, c.path) for c in changes.changes}
    assert digest(before) == frozen["digest"]


def test_comparing_charges_both_runs_before_either_starts(lab, monkeypatch):
    from fastapi.testclient import TestClient
    from workflow_studio_server.api import create_app
    from workflow_studio_server.interfaces.limits import LIMITS

    from studio_tests.test_api_limits import authorized

    _, _, body = _activate(lab)
    monkeypatch.setenv(LIMITS["case_runs_per_hour"].setting, "5")
    app = create_app(lab.studio)
    with TestClient(app) as client:
        response = authorized(client, app, "analyst").post(COMPARE, json=body)
    assert (response.status_code, response.json().get("code")) == (429, "case_run_limited")


def test_reserved_pricing_uses_its_grant_and_preserves_stored_cases(lab):
    from workflow_studio_server import finance, pricing_cases, pricing_demo

    from studio_tests.pricing_fixtures import qualify_pricing_draft

    spec = pricing_demo.workflow()
    assert lab.save(spec.model_dump()).status_code == 200
    qualify_pricing_draft(lab.studio, 1)
    published = lab.publish(spec.id, 1)
    key = published.json()["id"]
    assert lab.activate(key).status_code == 200
    before = lab.studio.get(pricing_cases.EVIDENCE, key, TEAM)
    body = {"revision": 1, "cases": []}
    for case in deepcopy(before["cases"]):
        case["expected"] = {"route": case.pop("expected_route")}
        body["cases"].append(case)
    response = lab["analyst"].post(f"/api/workflows/{spec.id}/cases/compare", json=body)
    assert response.status_code == 200, response.text
    policy = next(iter(response.json()["active"]["reviewers"].values()))
    assert policy["approval_level"] == finance.APPROVAL_LEVEL
    assert policy["scope"] == "division"
    assert all(c["comparable"] and not c["changes"] for c in response.json()["cases"])
    assert lab.studio.get(pricing_cases.EVIDENCE, key, TEAM) == before


def test_pricing_source_facts_explain_the_open_change_and_each_assessed_line(lab):
    _, _, body = _activate(lab)
    rows = _compare(lab, body)
    flight = _case(rows, "open-change-returned")
    assert flight["facts"]["request"]["open_changes"] > 0
    assert any(f["id"] == "flight.open-change" for f in flight["draft"]["findings"])
    senior = _case(rows, "below-minimum-senior")
    line = next(
        f["lines"][0] for f in senior["draft"]["findings"] if f["id"] == "price.below-minimum"
    )
    assert "required_document_present" in senior["facts"][line]


def test_reviewer_change_is_separate_from_result_and_trace(lab):
    _, spec, body = _activate(lab)
    review = next(node for node in spec["nodes"] if node["kind"] == "review")
    review["review"]["evidence_max_age_seconds"] = 300
    saved = lab.save(spec, revision=1)
    assert saved.status_code == 200, saved.text
    report = _compare(lab, {**body, "revision": 2})
    assert report["reviewer_changed"] and not report["schema_changed"]
    assert all(
        row["changes"] == ["reviewer"] and row["first_difference"] == "review"
        for row in report["cases"]
    )
    assert any(
        item["code"] == "review_policy_changed" for item in report["compatibility"]["changes"]
    )


def test_a_caller_that_omits_saved_fields_cannot_be_reported_as_compatible(lab, monkeypatch):
    from workflow_studio_server import comparison_report

    _, _, body = _activate(lab)
    original = comparison_report.published_fields

    def incomplete(material):
        generated = original(material)
        return {
            node: [field for field in fields if field.name != "route"]
            for node, fields in generated.items()
        }

    monkeypatch.setattr(comparison_report, "published_fields", incomplete)
    report = _compare(lab, body)
    assert any("save.route" in warning for warning in report["draft"]["caller_issues"])
    assert report["compatibility"]["status"] == "review_required"
    assert any(
        change["code"] == "result_projection_unverified"
        for change in report["compatibility"]["changes"]
    )


def test_a_source_change_is_not_reported_as_a_rule_change(lab, monkeypatch):
    from workflow_studio_server.pricing_v2 import case_source

    _, _, body = _activate(lab)
    original = case_source.RecordedPricingSource.read
    starts = []

    def another_recording(self, operation, **kwargs):
        result = original(self, operation, **kwargs)
        if operation == "request":
            starts.append(True)
            if len(starts) > 3:
                from dataclasses import replace

                return replace(
                    result,
                    observation=replace(result.observation, version="other-synthetic-recording"),
                )
        return result

    monkeypatch.setattr(case_source.RecordedPricingSource, "read", another_recording)
    report = _compare(lab, body)
    assert all(not row["comparable"] and "source facts" in row["reason"] for row in report["cases"])
    assert all(not row["changes"] and row["first_difference"] is None for row in report["cases"])


def test_the_caller_check_inspects_nested_findings_and_field_presence(lab, monkeypatch):
    from workflow_studio_sdk.contracts import FieldSpec, ValueSchema
    from workflow_studio_server import comparison_report

    _, _, body = _activate(lab)
    fields = [
        FieldSpec(name="request_id"),
        FieldSpec(name="route", enum=["standard-review", "senior-review", "return-to-preparer"]),
        FieldSpec(name="approval_level", enum=["standard", "senior"]),
        FieldSpec(name="resubmission", type="integer"),
        FieldSpec(name="packet_digest"),
        FieldSpec(
            name="findings",
            type="array",
            items=ValueSchema(
                type="object",
                properties=[
                    FieldSpec(name="rule_version"),
                    FieldSpec(name="label", enum=["source", "AI-assisted"]),
                ],
            ),
        ),
    ]
    monkeypatch.setattr(
        comparison_report,
        "published_fields",
        lambda material: {n.id: fields for n in material.spec.nodes if n.kind == "publish"},
    )
    assert not _compare(lab, body)["draft"]["caller_issues"]
    fields[1].required = False
    fields[-1].items.properties[0].nullable = True
    fields[-1].items.properties[1].enum = ["source"]
    fields[-1].items.properties.append(FieldSpec(name="private_note"))
    report = _compare(lab, body)
    assert report["compatibility"]["status"] == "review_required"
    issues = " ".join(report["draft"]["caller_issues"])
    for name in ("route", "findings[].rule_version", "findings[].label", "findings[].private_note"):
        assert f"save.{name}" in issues


def test_equivalent_typed_facts_keep_the_submitted_verdict(lab):
    name = "comparison-supplier"
    created = lab["analyst"].post(
        "/api/workflow-types/supplier-onboarding/workflows",
        json={"id": name, "name": "Compare suppliers", "optional": []},
    )
    assert created.status_code == 201, created.text
    lab.qualify_cases(name, 1)
    release_id = lab.publish(name, 1).json()["id"]
    assert lab.activate(release_id).status_code == 200
    cases = lab.studio.get(type_cases.EVIDENCE, release_id, TEAM)["cases"]
    assert cases[0]["form"]["annual_spend"] == "24999"
    cases[0]["form"]["annual_spend"] = "024999"
    cases[0]["expected"] = {"route": "enhanced_review"}
    form = cases[1].pop("form")
    cases[1]["inputs"] = {**form, "annual_spend": int(form["annual_spend"])}
    cases[2]["form"]["annual_spend"] = "1001"
    response = lab["analyst"].post(
        f"/api/workflows/{name}/cases/compare", json={"revision": 1, "cases": cases}
    )
    assert response.status_code == 200, response.text
    formatted, explicit, different = response.json()["cases"][:3]
    for same in (formatted, explicit):
        assert same["membership"] == "matched"
        assert same["active"]["passed_submitted"] and same["draft"]["passed_submitted"]
    assert formatted["expectation_changed"] and not formatted["draft"]["passed_draft"]
    assert different["membership"] == "input_changed"
    assert different["draft"]["passed_submitted"] is None


@pytest.mark.parametrize("side", ["active", "draft"])
def test_a_single_refusal_keeps_the_other_decision_and_first_differing_step(lab, monkeypatch, side):
    key = release(lab)["id"]
    assert lab.activate(key).status_code == 200
    cases = panel(lab)["cases"]
    decide = case_execution.reviews.decide
    index = 0

    def refuse_once(*args, **kwargs):
        from workflow_studio_server.contracts import Denied

        nonlocal index
        index += 1
        if index == (1 if side == "active" else len(cases) + 1):
            raise Denied("review_refused", "Synthetic refusal.", 409)
        return decide(*args, **kwargs)

    monkeypatch.setattr(case_execution.reviews, "decide", refuse_once)
    response = lab["analyst"].post(f"{CASES}/compare", json={"revision": 1, "cases": cases})
    assert response.status_code == 200, response.text
    row = response.json()["cases"][0]
    assert not row["comparable"] and row["reason"]
    assert row["first_difference"] == "review"
    assert {"decision", "refusal"} <= set(row["changes"])
    refused = row[side]
    assert refused["blocked"] == "review_refused" and refused["outcome"] is None
    assert refused["passed_submitted"] is False and refused["passed_draft"] is False
    assert refused["steps"][-1] == {"node_id": "review", "status": "blocked"}
    completed = row["draft" if side == "active" else "active"]
    assert completed["outcome"] == "approved" and completed["business"]
    assert completed["passed_submitted"] is True and completed["passed_draft"] is True
