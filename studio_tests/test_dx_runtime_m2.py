"""Audit the actual HTTP schema and run deterministic fault cases without a listener."""

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from workflow_studio_sdk import WorkflowBundle
from workflow_studio_sdk.bundles import Scenario
from workflow_studio_sdk.contracts import Binding, Edge, Operation, encoded, json_schema
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_sdk.testkit import ReviewSuite
from workflow_studio_server import __version__
from workflow_studio_server.api import create_app
from workflow_studio_server.developer_tools import run_rehearsal
from workflow_studio_server.fixtures import operations, review_template, template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import approve_fixture, enroll_test_principal, publish_active


@pytest.fixture
def workspace(tmp_path):
    studio = Studio(tmp_path / "audit.sqlite")
    app = create_app(studio)
    try:
        with TestClient(app) as client:
            yield studio, app, client
    finally:
        studio.close()


# The routes that deliver one file's bytes rather than JSON.
BINARY_DOWNLOADS = {
    ("GET", "/api/reviews/{review_id}/attachments/{attachment_id}"),
    ("GET", "/api/pricing-review/v2/runs/{run_id}/attachments/{attachment_id}"),
}


def test_openapi_audit_covers_every_public_operation_and_validates_body_examples(workspace):
    studio, app, client = workspace
    # The API reference is declared `read`, so a reader signs in for it, as for any route.
    enroll_test_principal(client, "author")
    before = studio.db.total_changes
    schema = client.get("/api/openapi.json").json()
    assert schema == app.openapi()
    audit = schema["x-workflow-studio-schema-audit"]
    assert audit["schema_version"] == 1
    rows = {(item["method"], item["path"]): item for item in audit["operations"]}
    routes = {
        (method, route.path): route
        for route in app.routes
        if isinstance(route, APIRoute) and route.include_in_schema
        for method in route.methods
    }
    assert routes.keys() == rows.keys()
    assert schema["info"]["version"] == __version__
    assert all("/synthetic/" not in path for path in schema["paths"])
    for (method, path), route in routes.items():
        operation = schema["paths"][path][method.lower()]
        row = rows[method, path]
        status = str(route.status_code or 200)
        content = operation["responses"][status]["content"]
        if (method, path) in BINARY_DOWNLOADS:
            assert content == {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"},
                }
            }
        else:
            response = content["application/json"]["schema"]
            if response.get("type") == "array":
                response = response["items"]
            assert response["$ref"].startswith("#/components/schemas/")
        assert ("security" in operation) == (path != "/api/session")
        if route.body_field is not None:
            request = operation["requestBody"]["content"]["application/json"]
            assert row["request"] == "typed" and row["example"] == "synthetic"
            route.body_field.field_info.annotation.model_validate(request["example"])
            assert operation["responses"]["422"]["content"]["application/json"]["schema"]["oneOf"]
        if row["response"] == "workflow_dependent":
            assert row["notes"]
    assert studio.db.total_changes == before


def test_capabilities_use_current_read_permission_and_match_openapi_example(workspace):
    studio, app, client = workspace
    path = "/api/capabilities"
    assert client.get(path).status_code == 401
    token, _ = app.state.sessions.mint("lab", "observer")
    client.cookies.set("studio_session", token)
    response = client.get(path)
    assert response.status_code == 200
    assert response.json() == {
        "schema_version": 1,
        "runtime_version": __version__,
        "mode": "offline",
        "workflow_schema_versions": [1, 2, 3, 4],
        "release_contract_versions": [1, 2],
        "logic_languages": ["workflow-studio.logic/1"],
        "logic_evaluators": ["workflow-studio.eval/1"],
        "logic_profiles": ["bounded/1"],
        "logic_source_formats": ["csv_table", "json_table", "spreadsheet_formula"],
        "event_envelope_versions": [1],
    }
    example = app.openapi()["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]
    assert example["example"] == response.json()
    studio.put("principal", "observer", "lab", {"enabled": False, "permissions": ["read"]})
    assert client.get(path).status_code == 403


def test_documented_models_keep_release_catalog_contract_and_bundle_numeric_tokens(workspace):
    studio, _, client = workspace
    operation = Operation.model_validate(
        {
            "id": "numeric.echo.v1",
            "label": "Read synthetic numbers",
            "connection": "synthetic-fixture",
            "schema_version": 2,
            "inputs": [{"name": "case_id"}],
            "outputs": [
                {"name": "float_value", "type": "number"},
                {"name": "wide", "type": "integer"},
            ],
            "example_input": {"case_id": "CASE-1042"},
            "fixture_response": {"float_value": 1.0, "wide": 9007199254740991},
        }
    )
    studio.register("lab", operation)
    approve_fixture(studio, "lab", operation.id)
    spec = template()
    spec.id = "numeric-fixture"
    spec.nodes = [spec.nodes[0], spec.nodes[4]]
    spec.nodes[0].operation = operation.id
    spec.nodes[1].bindings = {
        "float_value": Binding(source="case", field="float_value"),
        "wide": Binding(source="case", field="wide"),
    }
    spec.edges = [Edge(source="case", target="publish")]
    draft = studio.save("lab", spec, 0)
    revision = draft["revision"]
    release = publish_active(studio, "lab", spec.id, revision)
    enroll_test_principal(client)
    csrf = client.get("/api/session").json()["csrf"]
    workflow_root = f"/api/workflows/{spec.id}"
    release_root = f"/api/releases/{release['id']}"
    published = client.post(
        workflow_root + "/publish", json={"revision": revision}, headers={"x-studio-csrf": csrf}
    )
    assert published.status_code == 200
    assert encoded(published.json()) == encoded(release)
    catalog = client.get("/api/catalog")
    assert catalog.status_code == 200
    item = next(value for value in catalog.json() if value["operation"]["id"] == operation.id)
    assert encoded(item) == encoded(
        {
            **studio.get("operation", operation.id, "lab"),
            "request_schema": json_schema(operation.inputs),
            "response_schema": json_schema(operation.outputs),
            "endpoint": f"POST /synthetic/operations/{operation.id}",
        }
    )
    bundle = client.get(workflow_root + "/bundle")
    assert bundle.status_code == 200
    assert (
        WorkflowBundle.load(bundle.content).dumps() == studio.export_bundle("lab", spec.id).dumps()
    )
    contract = client.get(release_root + "/contract")
    assert contract.status_code == 200
    assert ReleaseContract.load(contract.content).dumps() == encoded(
        {"schema_version": 1, "release": release}
    )


def test_extended_rehearsal_distinguishes_dispatch_expiry_and_unavailable_outcomes():
    workflow = review_template()
    bundle = WorkflowBundle.build(workflow, operations())
    exercises = {
        "malformed_ack": ("completed", "unknown", True),
        "pre_dispatch_timeout": ("completed", "unknown", False),
        "post_dispatch_timeout": ("completed", "unknown", True),
        "expired_review": ("blocked", "blocked", None),
        "unavailable_operation": ("blocked", "blocked", None),
    }
    suite = ReviewSuite.load(
        encoded(
            {
                "version": 1,
                "cases": [
                    {"name": name, "exercise": name, "inputs": workflow.example_input}
                    for name in exercises
                ],
            }
        ),
        bundle,
    )
    report = run_rehearsal(bundle, suite)
    assert report["passed"] and report["review_case_count"] == 5
    assert {
        item["exercise"]: (
            item["status"],
            item["application_outcome"],
            item.get("admitted_before_replay"),
        )
        for item in report["review_cases"]
        if item["passed"]
    } == exercises


def test_branch_rehearsals_verify_different_publish_contracts():
    workflow = template()
    bundle = WorkflowBundle.build(
        workflow,
        operations(),
        [
            Scenario(
                name="priority-branch",
                inputs={"case_id": "CASE-1042"},
                status="completed",
                expected_fields={"customer": "Northstar Kitchens (fictional)"},
            ),
            Scenario(
                name="routine-branch",
                inputs={"case_id": "CASE-1043"},
                status="completed",
                expected_fields={"customer": "Northstar Kitchens (fictional)"},
            ),
        ],
    )
    report = run_rehearsal(bundle, None)
    assert report["passed"]
    assert {case["name"]: case["publish_node"] for case in report["cases"]} == {
        "priority-branch": "publish",
        "routine-branch": "routine",
    }
