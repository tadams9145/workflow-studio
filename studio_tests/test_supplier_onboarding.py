"""Exercise the offered supplier type through its public workflow journey."""

import json
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, cast

import pytest
from eva_workflow_sdk import Client, StudioRequestError, WorkflowBundle
from eva_workflow_sdk.certified_types import carried
from eva_workflow_sdk.client import Transport
from eva_workflow_sdk.validation import validate

from studio_lab import custom_logic, type_packs
from studio_lab.api import create_app
from studio_lab.demo_identities import PERMISSIONS, seed_demo
from studio_lab.logic_engine import evaluate_definition
from studio_lab.model_adapter import ScriptedAdapter
from studio_lab.row_auth import disposable_store_key
from studio_lab.runtime import Studio
from studio_tests.test_certified_journey import TEAM, Lab, _refused, _sign_in

TYPE = "supplier-onboarding"
TYPE_PATH = f"/api/workflow-types/{TYPE}"
WORKFLOW = "supplier-intake"
CASES = f"/api/workflows/{WORKFLOW}/cases"


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    with ExitStack() as stack:
        studio = Studio(
            tmp_path / "supplier.sqlite",
            key_provider=disposable_store_key(),
            model_adapter=ScriptedAdapter(),
        )
        stack.callback(studio.close)
        seed_demo(studio, TEAM)
        codes = {role: f"synthetic-{role}-onboarding" for role in PERMISSIONS}
        app = create_app(studio, fixture_access={code: (TEAM, r) for r, code in codes.items()})
        yield Lab(studio, {role: _sign_in(stack, app, code) for role, code in codes.items()})


def create(lab: Lab, optional: tuple[str, ...] = ("draft",)) -> dict[str, Any]:
    response = lab["analyst"].post(
        f"{TYPE_PATH}/workflows",
        json={"id": WORKFLOW, "name": "Supplier intake", "optional": optional},
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def read_cases(lab: Lab) -> dict[str, Any]:
    response = lab["analyst"].get(CASES, params={"revision": 1})
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def publish(lab: Lab) -> dict[str, Any]:
    response = lab.publish(WORKFLOW, 1)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def test_supplier_pack_is_discovered_and_offered_with_its_request_and_cases(lab: Lab) -> None:
    offered = lab["analyst"].get("/api/workflow-types")
    assert offered.status_code == 200, offered.text
    assert TYPE in {entry["id"] for entry in offered.json()}

    pack = type_packs.get(TYPE)
    type_packs.check(pack)
    detail = lab["analyst"].get(TYPE_PATH)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["pin"] == pack.descriptor.pin().model_dump()
    assert body["definition"]["workflow_id"] is None
    assert [field["name"] for field in body["form"]] == ["supplier_id", "annual_spend"]
    assert [field["path"] for field in body["observed"]] == [["route"]]
    assert {choice["value"] for choice in body["observed"][0]["choices"]} == {
        "standard_review",
        "enhanced_review",
        "return_missing_documents",
    }
    assert 4 <= len(body["cases"]) <= 6
    assert all(set(case["expected"]) == {"route"} for case in body["cases"])
    assert {case["expected_outcome"] for case in body["cases"]} == {"approved", "returned"}
    review = next(role for role in body["definition"]["roles"] if role["role"] == "review")
    assert "can choose a different outcome" in review["detail"]


def test_supplier_journey_qualifies_activates_reviews_and_delivers_once(
    lab: Lab, tmp_path: Path
) -> None:
    draft = create(lab)
    from examples.supplier_onboarding.consumer import receive_approved

    assert draft["spec"]["id"] == WORKFLOW
    summary = read_cases(lab)["summary"]
    assert summary["reads"] and summary["decides"] and summary["saves"]
    assert any("Save the reviewed supplier" in line for line in summary["saves"])
    assert any("can choose a different outcome" in line for line in summary["access"])
    assert any("approves or returns it" in line for line in summary["decides"])
    assert "choose-supplier-route" in str(summary["rules"])
    assert [block["label"] for block in summary["blocks"] if "(draft)" in block["label"]] == [
        "Draft a supplier brief (draft)"
    ]
    lab.qualify_cases(WORKFLOW, 1)
    release = publish(lab)
    path = f"/api/releases/{release['id']}"
    evidence = lab["analyst"].get(f"{path}/evidence")
    assert evidence.status_code == 200, evidence.text
    proof = evidence.json()
    assert proof["release_digest"] == release["digest"]
    assert proof["confirmation"]["confirmed_by"] == "analyst"
    assert all(result["passed"] for result in proof["run"]["results"])
    assert {result["name"]: result["observed"]["route"] for result in proof["run"]["results"]} == {
        "standard-below-threshold": "standard_review",
        "enhanced-by-spend": "enhanced_review",
        "enhanced-by-risk": "enhanced_review",
        "enhanced-by-region": "enhanced_review",
        "return-missing-documents": "return_missing_documents",
        "return-missing-documents-standard": "return_missing_documents",
    }
    _refused(lab["analyst"].post(f"{path}/activate"), 403, "permission_denied")
    activated = lab.activate(release["id"])
    assert activated.status_code == 200, activated.text

    reader = Client(cast(Transport, lab["requester"]))
    destination = tmp_path / "approved.sqlite"
    statuses = {}
    received = {}
    for supplier, spend, route, decision, status in (
        ("SUP-DEMO-01", "24999", "standard_review", "approve", "completed"),
        ("SUP-DEMO-02", "1000", "enhanced_review", "approve", "completed"),
        ("SUP-DEMO-05", "1000", "return_missing_documents", "reject", "rejected"),
        ("SUP-DEMO-03", "30000", "return_missing_documents", "approve", "completed"),
    ):
        submitted = lab["requester"].post(
            f"{path}/requests",
            json={
                "form": {"supplier_id": supplier, "annual_spend": spend},
                "idempotency_key": f"supplier-request-{supplier}",
            },
        )
        assert submitted.status_code == 202, submitted.text
        run_id = submitted.json()["id"]
        lab.work()
        pending = lab.run(run_id)
        assert pending["status"] == "awaiting_review" and pending["result"] is None
        assert receive_approved(reader, destination, run_id) == "pending"
        response = lab["reviewer"].get(f"/api/reviews/{pending['approval']['review_id']}")
        assert response.status_code == 200, response.text
        review = response.json()
        packet = review["packet"]
        assert packet["fields"]["route"] == route
        assert packet["origins"]["ai_summary"] == "ai_draft"
        decided = lab["reviewer"].post(
            f"/api/reviews/{packet['id']}/decisions",
            json={
                "packet_digest": review["packet_digest"],
                "decision": decision,
                "reason": "Checked the synthetic supplier profile and documents.",
                "idempotency_key": f"supplier-decision-{supplier}",
            },
        )
        assert decided.status_code == 200, decided.text
        lab.work()
        done = lab.run(run_id)
        assert done["status"] == status
        statuses[run_id] = status
        if decision == "approve":
            reviewed = {k: v for k, v in packet["fields"].items() if k != "ai_summary"}
            assert done["result"]["fields"] == reviewed
            assert packet["fields"]["ai_summary"] not in str(done["result"])
            assert "ai_draft" not in done["result"]["origins"].values()
            if route == "return_missing_documents":
                assert done["result"]["fields"]["documents_complete"] is False
                assert receive_approved(reader, destination, run_id) == "missing_documents"
            else:
                assert receive_approved(reader, destination, run_id) == "recorded"
                assert receive_approved(reader, destination, run_id) == "already_recorded"
                received[run_id] = (done["result"]["receipt_id"], reviewed)
        else:
            assert done["result"] is None
            assert receive_approved(reader, destination, run_id) == "returned"

    history = lab["requester"].get("/api/runs")
    assert history.status_code == 200, history.text
    assert {entry["id"]: entry["status"] for entry in history.json()} == statuses
    with closing(sqlite3.connect(destination)) as db:
        rows = db.execute("SELECT run_id, receipt_id, fields FROM approved_suppliers")
        assert {
            run_id: (receipt, json.loads(fields)) for run_id, receipt, fields in rows
        } == received


def test_missing_proof_and_a_wrong_case_expectation_block_submission(lab: Lab) -> None:
    draft = create(lab, optional=())
    assert all(node["id"] != "draft" for node in draft["spec"]["nodes"])
    _refused(lab.publish(WORKFLOW, 1), 409, "type_cases_required")
    starters = read_cases(lab)["cases"]
    cases = [starters[0], starters[1], starters[-1]]
    cases[0]["expected"]["route"] = "enhanced_review"
    tested = lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases})
    assert tested.status_code == 200, tested.text
    state = tested.json()
    result = state["run"]["results"][0]
    assert not result["passed"] and result["observed"] == {"route": "standard_review"}
    assert result["failures"] and not state["can_confirm"]
    _refused(lab.publish(WORKFLOW, 1), 409, "type_cases_required")
    cases[0]["expected"]["route"] = "standard_review"
    retested = lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases})
    assert retested.status_code == 200 and retested.json()["can_confirm"], retested.text
    lab.qualify_cases(WORKFLOW, 1)
    publish(lab)


def test_release_owner_cannot_activate_without_evidence(lab: Lab) -> None:
    create(lab)
    # Create a release as the disposable rehearsal would, then activate in the normal workspace.
    lab.studio._case_rehearsal = True
    try:
        release = publish(lab)
    finally:
        lab.studio._case_rehearsal = False
    _refused(lab.activate(release["id"]), 404, "type_evidence_unavailable")


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        ("missing-review", "supplier_block_missing"),
        ("draft-to-result", "draft_authority"),
        ("extra-block", "supplier_block_forbidden"),
    ],
)
def test_supplier_structure_refuses_unaccepted_drafts(lab: Lab, edit: str, code: str) -> None:
    spec = create(lab)["spec"]
    if edit == "missing-review":
        spec["nodes"] = [node for node in spec["nodes"] if node["id"] != "review"]
        spec["edges"] = [
            edge for edge in spec["edges"] if "review" not in (edge["source"], edge["target"])
        ]
    elif edit == "draft-to-result":
        save = next(node for node in spec["nodes"] if node["id"] == "save")
        save["bindings"]["leaked_draft"] = {"source": "draft", "field": "brief"}
    else:
        spec["nodes"].append(
            {
                "id": "extra",
                "kind": "condition",
                "label": "Extra branch",
                "equals": "SUP-DEMO-01",
                "bindings": {"value": {"source": "input", "field": "supplier_id"}},
            }
        )
    response = lab["analyst"].post("/api/logic/validate", json=spec)
    assert response.status_code == 200, response.text
    body = response.json()
    assert not body["valid"]
    assert code in {issue["code"] for issue in body["issues"]}
    saved = lab.save(spec, revision=1)
    assert saved.status_code == 200, saved.text
    _refused(lab.publish(WORKFLOW, 2), 422, "invalid_workflow")
    client = Client(cast(Transport, lab["analyst"]))
    with pytest.raises(StudioRequestError) as caught:
        client.publish(WORKFLOW, 2)
    assert caught.value.code == "invalid_workflow"
    assert caught.value.outcome == "rejected"


def test_missing_rule_approval_blocks_submission_and_activation(lab: Lab) -> None:
    create(lab)
    lab.qualify_cases(WORKFLOW, 1)
    release = publish(lab)
    rule = type_packs.get(TYPE).rules[0]
    status = lab["release-owner"].get(f"/api/logic/definitions/{rule.id}/versions/1/approval")
    assert status.status_code == 200, status.text
    approval = status.json()
    assert approval["status"] == "approved"
    assert approval["approved_by"] == "release-owner"
    developer = lab["developer"].get("/api/logic/approvals", params={"include_context": True})
    assert developer.status_code == 200, developer.text
    assert any(entry["digest"] == rule.digest and entry["is_author"] for entry in developer.json())
    with lab.studio.lock, lab.studio.db:
        deleted = lab.studio.db.execute(
            "DELETE FROM documents WHERE kind = 'logic_approval' AND team = ? AND id = ?",
            (TEAM, f"{rule.id}:1"),
        )
        assert deleted.rowcount == 1
    assert (rule.id, 1) not in custom_logic.approved_rules(lab.studio, TEAM)
    _refused(lab.publish(WORKFLOW, 1), 409, "rule_unapproved")
    _refused(lab.activate(release["id"]), 409, "rule_unapproved")


def test_exported_supplier_bundle_validates_with_only_the_sdk(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    create(lab)
    response = lab["analyst"].get(f"/api/workflows/{WORKFLOW}/bundle")
    assert response.status_code == 200, response.text
    for name in list(sys.modules):
        if name == "studio_lab" or name.startswith("studio_lab."):
            monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(ImportError):
        __import__("studio_lab")
    bundle = WorkflowBundle.load(response.content)
    workflow = bundle.content.workflow
    definitions = carried(workflow, bundle.content.certified_type)
    assert workflow.id == WORKFLOW and definitions[0].id == TYPE
    assert not validate(
        workflow, {op.id: op for op in bundle.content.operations}, types=definitions
    )


def test_standard_risk_missing_documents_case_reaches_return_route(lab: Lab) -> None:
    detail = lab["analyst"].get(TYPE_PATH)
    assert detail.status_code == 200, detail.text
    cases = detail.json()["cases"]
    matching = [case for case in cases if case["name"] == "return-missing-documents-standard"]
    assert len(matching) == 1
    missing = matching[0]
    assert missing["form"] == {"supplier_id": "SUP-DEMO-05", "annual_spend": "1000"}
    assert missing["expected"] == {"route": "return_missing_documents"}
    assert missing["expected_outcome"] == "returned" and missing["action"] == "reject"


def test_rule_covers_low_spend_standard_risk_with_missing_documents() -> None:
    from studio_lab.supplier_onboarding_rule import routing_rule

    definition = routing_rule().definition
    inputs = {
        "risk_tier": "standard",
        "region": "north",
        "annual_spend": 1000,
        "documents_complete": False,
    }
    expected = {"route": "return_missing_documents"}
    assert evaluate_definition(definition, inputs)["outputs"] == expected
    assert any(
        case["inputs"] == inputs and case["expect"] == {"kind": "output", "outputs": expected}
        for case in definition["cases"]
    )
