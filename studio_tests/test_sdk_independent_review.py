"""Regression coverage from the independent SDK review."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from workflow_studio_sdk import (
    Binding,
    Client,
    ConnectorPack,
    Edge,
    FieldSpec,
    FixtureCase,
    Node,
    Operation,
    StudioRequestError,
    ValueSchema,
    Workflow,
)
from workflow_studio_sdk.contracts import check_value, digest
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import approve_fixture, enroll_test_principal, publish_active


@pytest.fixture
def workspace(tmp_path):
    service = Studio(tmp_path / "sdk-review.sqlite")
    try:
        app = create_app(service)
        app.state.fixture_service = service
        with TestClient(app) as transport:
            enroll_test_principal(transport)
            yield app, transport, Client(transport)
    finally:
        service.close()


def respond(client, value):
    client.transport = SimpleNamespace(
        request=lambda *args, **kwargs: SimpleNamespace(status_code=200, json=lambda: value)
    )


def numeric_fixture(operation_id="numeric.read.v1"):
    return Operation(
        id=operation_id,
        schema_version=2,
        label="Read synthetic measurement",
        connection="synthetic-fixture",
        inputs=[FieldSpec(name="value", type="number", enum=[1.0])],
        outputs=[FieldSpec(name="sample", type="number")],
        example_input={"value": 1.0},
        fixture_response={"sample": 99.0},
        fixture_cases=[FixtureCase(inputs={"value": 1.0}, response={"sample": 1.0})],
    )


@pytest.mark.parametrize("mutation", ["id", "status", "credential"])
def test_single_registration_and_approval_validate_response(workspace, mutation):
    _, _, client = workspace
    op = numeric_fixture()
    record = {"operation": op.model_dump(), "status": "draft"}
    if mutation == "id":
        record["operation"]["id"] = "unrelated.operation.v1"
    elif mutation == "status":
        record["status"] = "approved"
    else:
        record["operation"]["credential"] = "SENSITIVE-MARKER"
    respond(client, record)
    with pytest.raises(StudioRequestError) as caught:
        client.register(op)
    assert "SENSITIVE-MARKER" not in str(caught.value)
    assert caught.value.__context__ is None
    record["status"] = "draft"
    with pytest.raises(StudioRequestError):
        approve_fixture(client, op.id)


@pytest.mark.parametrize("method", ["run", "start_run"])
def test_run_checks_input_identity_even_with_matching_release(workspace, method):
    _, _, client = workspace
    release = publish_active(client, "service-brief", 1)
    run = client.run(release["id"], {"case_id": "CASE-1043"})
    respond(client, run)
    with pytest.raises(StudioRequestError, match="request inputs") as caught:
        getattr(client, method)(release["id"], {"case_id": "CASE-1042"}, "stable-review-key")
    assert caught.value.request_key == "stable-review-key"
    assert "CASE-1043" not in str(caught.value)


@pytest.mark.parametrize("method", ["inspect", "get_run"])
def test_run_inspection_refuses_inconsistent_state(workspace, method):
    _, _, client = workspace
    release = publish_active(client, "service-brief", 1)
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    respond(client, {**run, "id": "run_" + "d" * 24})
    with pytest.raises(StudioRequestError):
        getattr(client, method)(run["id"])
    respond(client, {**run, "status": "blocked"})
    with pytest.raises(StudioRequestError):
        getattr(client, method)(run["id"])


@pytest.mark.parametrize("method", ["evidence", "get_evidence"])
def test_evidence_refuses_substitution_or_invalid_digest_without_payload(workspace, method):
    _, _, client = workspace
    release = publish_active(client, "service-brief", 1)
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    receipt_id = run["result"]["receipt_id"]
    receipt = client.evidence(run["id"], receipt_id)
    respond(client, {**receipt, "id": "rcp_" + "d" * 24})
    with pytest.raises(StudioRequestError):
        getattr(client, method)(run["id"], receipt_id)
    respond(client, {**receipt, "payload": {"value": "SENSITIVE-MARKER"}})
    with pytest.raises(StudioRequestError) as caught:
        getattr(client, method)(run["id"], receipt_id)
    assert "SENSITIVE-MARKER" not in str(caught.value)
    assert caught.value.__context__ is None


def test_reserved_builtins_cannot_be_registered_in_an_unseeded_workspace(workspace):
    app, _, _ = workspace
    operation = numeric_fixture("case.lookup.v1")
    pack = ConnectorPack(
        id="reserved-fixture", version="1.0.0", operations=[numeric_fixture(), operation]
    )
    app.state.fixture_service.put(
        "principal",
        "author",
        "sdk-unseeded-review",
        {"enabled": True, "permissions": ["read", "author", "submit"]},
    )
    with TestClient(app) as transport:
        token, session = app.state.sessions.mint("sdk-unseeded-review", "author")
        transport.cookies.set("studio_session", token)
        headers = {"x-studio-csrf": session["csrf"]}
        for path, body in [
            ("/api/connectors", pack.model_dump()),
            ("/api/operations", operation.model_dump()),
        ]:
            response = transport.post(path, json=body, headers=headers)
            assert response.status_code == 422
            assert response.json()["code"] == "reserved_operation"
        assert transport.get("/api/catalog").json() == []


def test_number_enum_fixture_and_replay_agree_on_portable_json_numbers(workspace):
    _, _, client = workspace
    operation = numeric_fixture()
    client.register(operation)
    approve_fixture(client, operation.id)
    spec = Workflow(
        schema_version=2,
        id="numeric-review",
        name="Synthetic numeric review",
        inputs=operation.inputs,
        example_input={"value": 1},
        nodes=[
            Node(
                id="read",
                kind="operation",
                label="Read",
                operation=operation.id,
                bindings={"value": Binding(source="input", field="value")},
            ),
            Node(
                id="save",
                kind="publish",
                label="Save",
                bindings={"sample": Binding(source="read", field="sample")},
            ),
        ],
        edges=[Edge(source="read", target="save")],
    )
    draft = client.save(spec, 0)
    release = publish_active(client, spec.id, draft["revision"])
    run = client.start_run(release["id"], {"value": 1}, "portable-number-01")
    assert run.status == "completed" and run.result is not None
    assert run.result.fields == {"sample": 1.0}
    evidence = client.get_evidence(run.id, run.result.receipt_id)
    assert evidence.content_digest == digest({"sample": 1.0})
    assert client.start_run(release["id"], {"value": 1.0}, "portable-number-01").id == run.id
    with pytest.raises(StudioRequestError) as caught:
        client.start_run(release["id"], {"value": True}, "portable-number-01")
    assert caught.value.status_code == 409
    for invalid in (True, float("inf"), 2**53, 10**400):
        with pytest.raises(ValueError):
            check_value(operation.inputs[0], invalid)
    with pytest.raises(ValidationError, match="unique"):
        ValueSchema(type="number", enum=[1, 1.0])
    with pytest.raises(ValidationError, match="unique"):
        Operation.model_validate(
            {
                **operation.model_dump(),
                "fixture_cases": [
                    *operation.model_dump()["fixture_cases"],
                    {"inputs": {"value": 1}, "response": {"sample": 2}},
                ],
            }
        )
