"""Shared pricing-review examples must round-trip through the existing SDK contracts."""

from workflow_studio_sdk import WorkflowBundle
from workflow_studio_sdk.validation import validate
from workflow_studio_server import finance_domain, pricing_demo
from workflow_studio_server.model_adapter import Reply, ScriptedAdapter


def test_pricing_blueprint_and_adapter_share_the_pinned_operation():
    spec = pricing_demo.workflow()
    assert spec.id == "finance-acr-demo-v1"
    parts = {op.id: op for op in pricing_demo.operations()}
    assert spec.schema_version == 3 and len(spec.nodes) == 6
    assert validate(spec, parts) == []
    assert WorkflowBundle.build(spec, list(parts.values())).content.workflow == spec
    summary = next(node for node in spec.nodes if node.operation == "model.summary.v1")
    assert summary.bindings["description"].path == ["acr_id"]
    assert summary.bindings["customer_name"].path == ["agreement_id"]
    reviewer = next(node for node in spec.nodes if node.kind == "review")
    save = next(node for node in spec.nodes if node.kind == "publish")
    assert set(save.bindings) == {f.name for f in finance_domain.result_fields()}
    assert any(edge.source == summary.id and edge.target == reviewer.id for edge in spec.edges)
    plain = pricing_demo.workflow(include_summary=False)
    assert len(plain.nodes) == 5 and validate(plain, parts) == []
    assert finance_domain.business_workflow().id == "finance-acr-business-v1"
    op = parts[summary.operation]
    answer = ScriptedAdapter().invoke(op.id, op.example_input)
    assert isinstance(answer, Reply) and answer.status == "candidate" and answer.output["summary"]
    assert answer.requested_model == answer.served_model == "scripted"


def test_three_synthetic_cases_exercise_the_cited_sources_and_fresh_input():
    cases = pricing_demo.example_cases()
    assert len(cases) == 3 and len({case.name for case in cases}) == 3
    assert {case.action for case in cases} == {"approve", "reject"}
    assert {case.expected_route for case in cases} == {"route", "return"}
    assert {case.expected_outcome for case in cases} == {"approved", "returned"}
    ids = set()
    for case in cases:
        dossier = case.inputs["dossier"]
        ids.add(dossier["acr_id"])
        assert case.inputs["generation"] == 1
        assert finance_domain.evaluate(dossier)["route"]["action"] == case.expected_route
    assert len(ids) == len(cases)
    at = "2026-12-03T14:01:56Z"
    fresh = pricing_demo.fresh_input(at, acr_id="ACR-6002", requested="105.00")
    assert fresh["dossier"]["source_as_of"] == at
    assert finance_domain.evaluate(fresh["dossier"])["recommendation"] == "return"
    finance_domain.validate_freshness(fresh["dossier"], at)
    assert cases == pricing_demo.example_cases()


def test_pricing_blueprint_and_new_request_share_the_studio_identity_boundary(tmp_path):
    from fastapi.testclient import TestClient
    from workflow_studio_server.api import create_app
    from workflow_studio_server.demo_identities import seed_local_roles
    from workflow_studio_server.runtime import Studio

    from studio_tests.security_fixtures import enroll_test_principal

    studio = Studio(tmp_path / "blueprint.sqlite")
    try:
        seed_local_roles(studio, "lab")
        with TestClient(create_app(studio)) as client:
            assert client.get("/api/pricing-review/blueprint").status_code in {401, 403}
            enroll_test_principal(client, "requester")
            headers = {"x-studio-csrf": client.get("/api/session").json()["csrf"]}
            blueprint = client.get("/api/pricing-review/blueprint").json()
            assert blueprint["workflow"] == pricing_demo.workflow().model_dump(mode="json")
            assert blueprint["cases"] == [c.model_dump() for c in pricing_demo.example_cases()]
            endpoint = "/api/pricing-review/example-input"
            form = {"requested": "105.00", "opa_status": "none"}
            assert client.post(endpoint, json=form).status_code == 403
            inputs = [client.post(endpoint, headers=headers, json=form).json() for _ in range(2)]
            assert inputs[0]["dossier"]["acr_id"] != inputs[1]["dossier"]["acr_id"]
            for example in inputs:
                finance_domain.validate_freshness(example["dossier"], studio.clock())
                assert finance_domain.evaluate(example["dossier"])["route"]["action"] == "return"
            assert not studio.items("finance_case", "lab")
    finally:
        studio.close()
