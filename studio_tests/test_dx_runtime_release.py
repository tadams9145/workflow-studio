"""Published developer contracts are strict, immutable, and scoped to the reader."""

import copy
import json

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk.contracts import (
    Binding,
    Edge,
    FieldSpec,
    Node,
    Operation,
    ReviewPolicy,
    Workflow,
    digest,
)
from workflow_studio_sdk.release_contract import RELEASE_CONTRACT_MAX_BYTES, ReleaseContract
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import approve_fixture, publish_active


@pytest.fixture
def workspace(tmp_path):
    studio = Studio(tmp_path / "release-contract.sqlite")
    app = create_app(studio)
    try:
        yield studio, app
    finally:
        studio.close()


def read_as(app, team="lab", subject="observer"):
    token, _ = app.state.sessions.mint(team, subject)
    return TestClient(app, cookies={"studio_session": token})


def test_contract_pins_the_published_draft_and_catalog(workspace):
    studio, app = workspace
    original = publish_active(studio, "lab", "service-brief", 1)
    draft = studio.get("draft", "service-brief", "lab")
    draft["spec"]["name"] = "Changed draft"
    saved = studio.save("lab", Workflow.model_validate(draft["spec"]), draft["revision"])
    operation_id = next(iter(original["material"]["operations"]))
    operation = studio.get("operation", operation_id, "lab")
    operation["status"] = "draft"
    operation["operation"]["label"] = "Changed catalog label"
    studio.put("operation", operation_id, "lab", operation)

    changes = studio.db.total_changes
    path = f"/api/releases/{original['id']}/contract"
    with read_as(app) as client:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"schema_version": 1, "release": original}
        assert client.get("/api/workflows/service-brief").json() == saved
        assert client.get("/api/workflows/missing").status_code == 404
    assert studio.db.total_changes == changes

    contract = ReleaseContract.load(response.content)
    assert ReleaseContract.load(contract.dumps()) == contract
    assert contract.manifest("0.6.0") == {
        "schema_version": 1,
        "workflow_id": original["workflow_id"],
        "release_id": original["id"],
        "release_digest": original["digest"],
        "release_version": original["version"],
        "operation_digests": {
            key: digest(operation) for key, operation in original["material"]["operations"].items()
        },
        "generator_version": "0.6.0",
    }
    assert contract.bundle().workflow.model_dump() == original["material"]["spec"]


def test_release_endpoints_use_session_read_and_team_scope(workspace):
    studio, app = workspace
    release = publish_active(studio, "lab", "service-brief", 1)
    root = f"/api/releases/{release['id']}"
    paths = [root + "/contract", root + "/integration?language=python"]
    with TestClient(app) as unsigned, read_as(app, "other") as other, read_as(app) as observer:
        for path in paths:
            assert unsigned.get(path).status_code == 401
            response = other.get(path)
            assert response.status_code == 404
            assert release["id"] not in response.text
        assert observer.get(root + "/integration?language=javascript").status_code == 422
        studio.put("principal", "observer", "lab", {"enabled": False, "permissions": ["read"]})
        for path in paths:
            assert observer.get(path).status_code == 403


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_integration_returns_exact_offline_generator_files(workspace, language):
    from workflow_studio_sdk.integration import generate_integration_project

    studio, app = workspace
    release = publish_active(studio, "lab", "service-brief", 1)
    changes = studio.db.total_changes
    with read_as(app) as client:
        root = f"/api/releases/{release['id']}"
        contract = ReleaseContract.load(client.get(root + "/contract").content)
        response = client.get(root + "/integration", params={"language": language})
    assert response.status_code == 200, response.text
    files = generate_integration_project(contract, language)
    assert response.json() == {"files": files, "manifest": json.loads(files["consumer-lock.json"])}
    assert studio.db.total_changes == changes


def test_contract_rejects_versions_tampering_and_malformed_graphs(workspace):
    studio, app = workspace
    release = publish_active(studio, "lab", "service-brief", 1)
    good = {"schema_version": 1, "release": release}
    for version in [None, True, 1.0, 2, "1"]:
        with pytest.raises(ValueError, match="Invalid release contract"):
            ReleaseContract.load(json.dumps({**good, "schema_version": version}))
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load('{"schema_version":1,' + json.dumps(good)[1:])
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load(b" " * RELEASE_CONTRACT_MAX_BYTES + b"{}")

    changed = copy.deepcopy(good)
    changed["release"]["material"]["spec"]["name"] = "Changed material"
    with pytest.raises(ValueError, match="wire material"):
        ReleaseContract.model_validate(changed)
    changed["release"]["material"]["spec"]["edges"] = []
    changed["release"]["digest"] = digest(changed["release"]["material"])
    with pytest.raises(ValueError, match="published workflow is invalid"):
        ReleaseContract.model_validate(changed)

    studio.put("release", release["id"], "lab", changed["release"])
    with read_as(app) as client:
        response = client.get(f"/api/releases/{release['id']}/contract")
    assert response.status_code == 409
    assert response.json()["code"] == "release_integrity"
    assert "Changed material" not in response.text


def test_release_can_exceed_portable_bundle_limit(workspace):
    studio, app = workspace
    operations = []
    for key in ("first", "second"):
        operation = Operation.model_validate(
            {
                "schema_version": 2,
                "id": f"large.{key}.v1",
                "label": key,
                "connection": "synthetic-fixture",
                "inputs": [{"name": "key"}],
                "outputs": [{"name": "data"}],
                "example_input": {"key": "example"},
                "fixture_response": {"data": "value"},
                "fixture_cases": [
                    {"inputs": {"key": str(index) + "x" * 1900}, "response": {"data": "x" * 2000}}
                    for index in range(10)
                ],
            }
        )
        studio.register("lab", operation)
        approve_fixture(studio, "lab", operation.id)
        operations.append(operation)
    spec = Workflow(
        id="large-release",
        name="Large release",
        inputs=[FieldSpec(name="key")],
        example_input={"key": "example"},
        nodes=[
            Node(
                id=key,
                kind="operation",
                label=key,
                operation=operation.id,
                bindings={"key": Binding(source="input", field="key")},
            )
            for key, operation in zip(("first", "second"), operations, strict=True)
        ]
        + [
            Node(
                id="publish",
                kind="publish",
                label="Publish",
                bindings={"data": Binding(source="second", field="data")},
            )
        ],
        edges=[Edge(source="first", target="second"), Edge(source="second", target="publish")],
    )
    studio.save("lab", spec, 0)
    release = publish_active(studio, "lab", spec.id, 1)
    with read_as(app) as client:
        response = client.get(f"/api/releases/{release['id']}/contract")
    assert response.status_code == 200
    assert len(response.content) > 65536
    assert ReleaseContract.load(response.content).bundle().operations == operations


@pytest.mark.parametrize("mode", ["legacy", "durable", "review"])
@pytest.mark.parametrize("limit", ["payload", "schema"])
def test_projection_bounds_block_before_saving_a_result_or_proposal(workspace, mode, limit):
    studio, _ = workspace
    if limit == "payload":
        field = FieldSpec(name="source")
        value = "x" * 1800
    else:
        properties = [FieldSpec(name=f"property_{index}") for index in range(6)]
        field = FieldSpec(name="source", type="object", properties=properties)
        value = {item.name: "small" for item in properties}
    inputs = {"source": value}
    bindings = {
        f"projected_{index}": Binding(source="input", field="source") for index in range(10)
    }
    nodes = [Node(id="publish", kind="publish", label="Publish", bindings=bindings)]
    edges = []
    if mode == "review":
        nodes.insert(
            0,
            Node(
                id="review", kind="review", label="Review", bindings=bindings, review=ReviewPolicy()
            ),
        )
        edges.append(Edge(source="review", target="publish", port="approved"))
    spec = Workflow(
        schema_version=3 if mode == "review" else 2,
        id="projection-bounds",
        name="Projection bounds",
        inputs=[field],
        example_input=inputs,
        nodes=nodes,
        edges=edges,
    )
    studio.save("lab", spec, 0)
    release = publish_active(studio, "lab", spec.id, 1)
    if mode == "legacy":
        run = studio.run("lab", release["id"], inputs, "projection-legacy")
    else:
        admitted = studio.submit("lab", release["id"], inputs, "projection-durable")
        assert studio.work_next()
        run = studio.view("lab", admitted["id"])
    assert run["status"] == "blocked"
    assert run["reason"]["code"] == "invalid_projection"
    assert run["result"] is None and run["receipts"] == {}
    assert studio.items("review", "lab") == []
