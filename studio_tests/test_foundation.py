"""Developer foundation: data contracts, package boundaries and hostile imports."""

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from workflow_studio_sdk import (
    Client,
    ConnectorPack,
    FieldSpec,
    Operation,
    StudioRequestError,
    ValueSchema,
    Workflow,
    WorkflowBundle,
    compatibility,
    validate,
)
from workflow_studio_sdk.cli import main as cli
from workflow_studio_sdk.contracts import (
    check_payload,
    digest,
    encoded,
    json_schema,
    loads_document,
)
from workflow_studio_server.api import create_app
from workflow_studio_server.developer import run_bundle_tests
from workflow_studio_server.runtime import Studio

from examples.supplier_review.build_bundle import make_bundle, make_connector
from examples.supplier_review.consumer import create_review_packet
from studio_tests.security_fixtures import approve_fixture, enroll_test_principal, publish_active


@pytest.fixture
def workspace(tmp_path):
    service = Studio(tmp_path / "foundation.sqlite")
    app = create_app(service)
    with TestClient(app) as transport:
        enroll_test_principal(transport)
        yield service, app, transport, Client(transport)
    service.close()


def import_ready(client):
    bundle = make_bundle()
    draft = client.import_bundle(bundle)
    for operation in bundle.content.operations:
        approve_fixture(client, operation.id)
    release = publish_active(client, bundle.content.workflow.id, draft["revision"])
    return bundle, draft, release


def test_supplier_team_contracts_and_separate_consumer(workspace):
    service, _, transport, client = workspace
    pack = make_connector()
    assert client.register_connector(pack)["status"] == "draft"
    for op in pack.operations:
        approve_fixture(client, op.id)
    workflow = make_bundle().content.workflow
    saved = client.save(workflow, 0)
    release = publish_active(client, workflow.id, saved["revision"])
    result = create_review_packet(transport, release["id"], "SUP-01", "consumer-demo-01")
    assert result["status"] == "completed" and result["review"] == "pending"
    assert result["packet"]["profile"]["credit_limit"] == "1250.00"
    assert result["packet"]["profile"]["contact"] is None
    assert (
        create_review_packet(transport, release["id"], "SUP-01", "consumer-demo-01")["run_id"]
        == result["run_id"]
    )
    run = client.get_run(result["run_id"])
    policy = client.get_evidence(run.id, run.receipts["policy"])
    source = client.get_evidence(run.id, policy.lineage["region"].receipt_id)
    assert policy.lineage["region"].path == ["region"]
    assert source.payload["profile"]["region"] == "north"
    assert service.items("run", "other") == []


def test_bundle_native_execution_and_exact_artifact():
    bundle = make_bundle()
    assert run_bundle_tests(bundle)["passed"]
    saved = Path("examples/supplier_review/workflow.bundle.json").read_bytes()
    assert WorkflowBundle.load(saved) == bundle


def test_import_export_edit_preserves_contracts_and_tests(workspace):
    _, _, _, client = workspace
    bundle, draft, _ = import_ready(client)
    exported = client.export_bundle(bundle.content.workflow.id)
    assert exported.digest == bundle.digest
    data = draft["spec"]
    data["nodes"][0]["label"] = "Read supplier details"
    client.save(data, draft["revision"])
    updated = client.export_bundle(bundle.content.workflow.id)
    assert updated.content.tests == bundle.content.tests
    assert updated.digest != bundle.digest
    assert run_bundle_tests(updated)["passed"]


def test_import_does_not_approve_operations(workspace):
    _, _, _, client = workspace
    bundle = make_bundle()
    draft = client.import_bundle(bundle)
    assert all(
        r["status"] == "draft"
        for r in client.catalog()
        if r["operation"]["id"].startswith("supplier.")
    )
    with pytest.raises(StudioRequestError) as error:
        publish_active(client, bundle.content.workflow.id, draft["revision"])
    assert error.value.status_code == 422
    assert client.history() == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("url", "https://invalid.example/secret"),
        ("code", "print('SENSITIVE-MARKER')"),
        ("credentials", "SENSITIVE-MARKER"),
        ("status", "approved"),
        ("team", "other"),
    ],
)
def test_connector_rejects_executable_or_authority_fields(workspace, field, value):
    service, _, transport, client = workspace
    data = make_connector().model_dump()
    data["operations"][0][field] = value
    before = service.items("operation", "lab")
    response = transport.post("/api/connectors", json=data, headers={"x-studio-csrf": client.csrf})
    assert response.status_code == 422
    assert "SENSITIVE-MARKER" not in response.text
    assert service.items("operation", "lab") == before


@pytest.mark.parametrize(
    "document",
    [
        '{"schema_version":2,"schema_version":1,"secret":"SENSITIVE-MARKER"}',
        '{"__proto__":{"secret":"SENSITIVE-MARKER"}}',
        '{"value":1e999}',
        '{"$ref":"https://invalid.example/schema"}',
        "[" * 1200 + "0" + "]" * 1200,
    ],
)
def test_hostile_imports_are_bounded_without_mutation(workspace, document):
    service, _, transport, client = workspace
    before = service.items("draft", "lab")
    for route in ("/api/imports/preview", "/api/imports"):
        response = transport.post(
            route, json={"document": document}, headers={"x-studio-csrf": client.csrf}
        )
        assert response.status_code == 422
        assert "SENSITIVE-MARKER" not in response.text and "Traceback" not in response.text
    assert service.items("draft", "lab") == before


def test_modified_bundle_digest_is_rejected(workspace):
    _, _, transport, client = workspace
    data = make_bundle().model_dump()
    data["content"]["workflow"]["name"] = "SENSITIVE-MARKER"
    response = transport.post(
        "/api/imports", json={"document": json.dumps(data)}, headers={"x-studio-csrf": client.csrf}
    )
    assert response.status_code == 422 and "SENSITIVE-MARKER" not in response.text


def test_conflicting_operation_import_is_atomic(workspace):
    service, _, _, client = workspace
    bundle = make_bundle()
    changed = bundle.content.operations[0].model_dump()
    changed["label"] = "A different registered contract"
    client.register(Operation.model_validate(changed))
    before = service.items("operation", "lab")
    with pytest.raises(StudioRequestError) as error:
        client.import_bundle(bundle)
    assert error.value.status_code == 409
    assert service.items("operation", "lab") == before
    assert not service.get("draft", "supplier-review", "lab", required=False)


def test_connector_duplicate_registration_and_import_never_overwrite(workspace):
    service, _, _, client = workspace
    pack = make_connector()
    client.register_connector(pack)
    before = service.items("operation", "lab")
    with pytest.raises(StudioRequestError):
        client.register_connector(pack)
    assert service.items("operation", "lab") == before
    bundle = make_bundle()
    draft = client.import_bundle(bundle)
    with pytest.raises(StudioRequestError):
        client.import_bundle(bundle)
    assert service.get("draft", "supplier-review", "lab") == draft


def test_import_endpoints_enforce_session_csrf_and_workspace(workspace):
    service, app, transport, client = workspace
    bundle, _, release = import_ready(client)
    body = {"document": bundle.dumps()}
    assert transport.post("/api/imports", json=body).status_code == 403
    assert transport.post("/api/connectors", json=make_connector().model_dump()).status_code == 403
    token, _ = app.state.sessions.mint("other", "author")
    transport.cookies.clear()
    transport.cookies.set("studio_session", token)
    other = Client(transport)
    with pytest.raises(StudioRequestError) as error:
        other.export_bundle("supplier-review")
    assert error.value.status_code == 404
    with pytest.raises(StudioRequestError):
        other.start_run(release["id"], bundle.content.workflow.example_input)
    assert service.items("run", "other") == []


@pytest.mark.parametrize("bad", [None, True, 1, 1.2, "2027-02-30", "20270201"])
def test_date_fields_are_strict(bad):
    with pytest.raises(ValueError):
        check_payload([FieldSpec(name="date", format="date")], {"date": bad})


@pytest.mark.parametrize("bad", [12.50, "1e3", "NaN", "01.00", "1.0000000", True])
def test_decimal_fields_preserve_exact_strings(bad):
    with pytest.raises(ValueError):
        check_payload([FieldSpec(name="money", format="decimal")], {"money": bad})


def test_nested_types_optional_null_and_json_schema():
    fields = make_connector().operations[0].outputs
    good = make_connector().operations[0].fixture_response
    check_payload(fields, good)
    missing_optional = copy.deepcopy(good)
    del missing_optional["profile"]["contact"]
    check_payload(fields, missing_optional)
    for modify in [
        lambda d: d["profile"].update(region="east"),
        lambda d: d["profile"].update(tags=["x"] * 4),
        lambda d: d["profile"].update(undeclared="secret"),
        lambda d: d["profile"].update(credit_limit=1250),
    ]:
        bad = copy.deepcopy(good)
        modify(bad)
        with pytest.raises(ValueError):
            check_payload(fields, bad)
    schema = json_schema(fields)
    profile = schema["properties"]["profile"]
    assert profile["additionalProperties"] is False
    assert "contact" not in profile["required"]
    assert profile["properties"]["contact"]["type"] == ["string", "null"]


def test_nested_mapping_cannot_map_optional_or_wrong_type_to_required():
    bundle = make_bundle()
    data = bundle.content.workflow.model_dump()
    data["nodes"][1]["bindings"]["region"]["path"] = ["contact"]
    issues = validate(
        Workflow.model_validate(data), {op.id: op for op in bundle.content.operations}
    )
    assert "binding_type" in {i.code for i in issues}
    data["nodes"][1]["bindings"]["region"]["path"] = ["does-not-exist"]
    assert "binding_field" in {
        i.code
        for i in validate(
            Workflow.model_validate(data), {op.id: op for op in bundle.content.operations}
        )
    }


def test_schema_nesting_and_nonfinite_bounds():
    data = {"type": "string"}
    for _ in range(6):
        data = {"type": "array", "items": data}
    with pytest.raises(ValidationError):
        ValueSchema.model_validate(data)
    for value in (float("inf"), float("nan"), 2**60, True):
        with pytest.raises(ValueError):
            check_payload([FieldSpec(name="number", type="number")], {"number": value})


def test_compatibility_reports_breaking_and_immutable_changes():
    op = make_connector().operations[1]
    same = compatibility(op, op)
    assert same == {
        "compatible": True,
        "reasons": [],
        "changed": False,
        "new_operation_id_required": False,
        "review_required": False,
    }
    data = op.model_dump()
    data["label"] = "New label"
    assert compatibility(op, Operation.model_validate(data))["new_operation_id_required"]
    data = op.model_dump()
    data["inputs"][0]["enum"] = ["north"]
    data["fixture_cases"] = [data["fixture_cases"][0]]
    changed = Operation.model_validate(data)
    report = compatibility(op, changed)
    assert not report["compatible"] and "input_contract" in report["reasons"]


def test_published_version_keeps_its_workflow_and_rechecks_operation(workspace):
    service, _, _, client = workspace
    bundle, draft, release = import_ready(client)
    data = draft["spec"]
    data["name"] = "Edited draft"
    client.save(data, draft["revision"])
    run = client.start_run(release["id"], bundle.content.workflow.example_input)
    assert run.workflow_name == bundle.content.workflow.name
    op = service.get("operation", "supplier.policy.v1", "lab")
    op["status"] = "draft"
    service.put("operation", "supplier.policy.v1", "lab", op)
    with pytest.raises(StudioRequestError):
        client.start_run(release["id"], bundle.content.workflow.example_input)


def test_failing_rehearsal_does_not_print_sensitive_comparison(capsys, tmp_path):
    bundle = make_bundle()
    tests = bundle.content.tests
    tests[0].expected_fields["supplier"] = "SENSITIVE-MARKER"
    failed = WorkflowBundle.build(bundle.content.workflow, bundle.content.operations, tests)
    report = run_bundle_tests(failed)
    assert not report["passed"] and "SENSITIVE-MARKER" not in json.dumps(report)
    path = tmp_path / "bad.json"
    path.write_text('{"SENSITIVE-MARKER": true}')
    assert cli(["validate", str(path)]) == 2
    assert "SENSITIVE-MARKER" not in capsys.readouterr().out


def test_sdk_transport_failures_and_bad_typed_response_are_bounded(workspace):
    _, _, _, client = workspace
    bundle, _, release = import_ready(client)
    original = client.transport

    class Broken:
        def request(self, *args, **kwargs):
            raise RuntimeError("SENSITIVE-MARKER")

    client.transport = Broken()
    with pytest.raises(StudioRequestError) as error:
        client.start_run(release["id"], bundle.content.workflow.example_input, "replay-foundation")
    assert (
        "SENSITIVE-MARKER" not in str(error.value)
        and error.value.request_key == "replay-foundation"
    )
    client.transport = original
    result = client.start_run(
        release["id"], bundle.content.workflow.example_input, error.value.request_key
    )
    assert result.status == "completed"


def test_cli_pack_roundtrip_and_refuses_overwrite(tmp_path, capsys):
    bundle = make_bundle()
    source, output = tmp_path / "content.json", tmp_path / "bundle.json"
    source.write_text(encoded(bundle.content))
    assert cli(["pack", str(source), str(output)]) == 0
    assert WorkflowBundle.load(output.read_bytes()).digest == bundle.digest
    assert cli(["pack", str(source), str(output)]) == 2
    assert cli(["validate", str(output)]) == 0
    assert '"executed": false' in capsys.readouterr().out


def test_portable_parser_rejects_duplicates_in_nested_fixtures():
    with pytest.raises(ValueError):
        loads_document('{"nested":{"key":1,"key":2}}')


def test_schema_v1_does_not_silently_accept_v2_features():
    data = make_bundle().content.workflow.model_dump()
    data["schema_version"] = 1
    with pytest.raises(ValidationError):
        Workflow.model_validate(data)


def test_connector_pack_is_data_only():
    data = make_connector().model_dump()
    data["entrypoint"] = "os:system"
    with pytest.raises(ValidationError):
        ConnectorPack.model_validate(data)


@pytest.mark.parametrize("version", [True, False, 1.0, "2"])
def test_versions_do_not_coerce(version):
    data = make_bundle().content.workflow.model_dump()
    data["schema_version"] = version
    with pytest.raises(ValidationError):
        Workflow.model_validate(data)


def test_mutated_model_instances_are_revalidated():
    bundle = make_bundle()
    bundle.content.operations[0].connection = "scripted-model"
    with pytest.raises(ValidationError):
        WorkflowBundle.build(
            bundle.content.workflow, bundle.content.operations, bundle.content.tests
        )


def test_rehearsal_cannot_substitute_builtin_operations():
    bundle = WorkflowBundle.load(Path("examples/service_brief.bundle.json").read_bytes())
    bundle.content.operations[0].label = "A changed builtin contract"
    changed = WorkflowBundle.build(
        bundle.content.workflow, bundle.content.operations, bundle.content.tests
    )
    with pytest.raises(ValueError, match="bundled operation"):
        run_bundle_tests(changed)


def test_connector_response_cannot_substitute_approval_targets(workspace):
    _, _, _, client = workspace

    class Response:
        status_code = 201

        def json(self):
            return {
                "id": "procurement-fixtures",
                "version": "1.0.0",
                "status": "draft",
                "operations": ["unrelated.operation.v1"],
            }

    class Substituted:
        def request(self, *args, **kwargs):
            return Response()

    client.transport = Substituted()
    with pytest.raises(StudioRequestError):
        client.register_connector(make_connector())


def test_pre_sdk_v1_changed_release_requires_new_publication(workspace):
    service, _, _, client = workspace
    draft = next(d for d in client.workflows() if d["spec"]["id"] == "service-brief")
    release = publish_active(client, "service-brief", draft["revision"])

    def old_operation(op):
        result = copy.deepcopy(op)
        result.pop("schema_version", None)
        result.pop("fixture_cases", None)
        for direction in ("inputs", "outputs"):
            result[direction] = [
                {"name": field["name"], "type": field["type"]} for field in result[direction]
            ]
        return result

    for key, op in list(release["material"]["operations"].items()):
        old = old_operation(op)
        release["material"]["operations"][key] = old
        service.put("operation", key, "lab", {"operation": old, "status": "approved"})
    spec = release["material"]["spec"]
    spec["inputs"] = [{"name": f["name"], "type": f["type"]} for f in spec["inputs"]]
    for node in spec["nodes"]:
        for binding in node["bindings"].values():
            binding.pop("path", None)
    release["digest"] = digest(release["material"])
    service.put("release", release["id"], "lab", release)
    with pytest.raises(StudioRequestError) as denied:
        client.start_run(release["id"], {"case_id": "CASE-1042"})
    assert denied.value.code == "release_inactive"


def test_execution_rechecks_nested_paths_if_admission_validator_fails(workspace, monkeypatch):
    _, _, _, client = workspace
    bundle, draft, _ = import_ready(client)
    spec = draft["spec"]
    for node in spec["nodes"]:
        if node["kind"] == "publish":
            node["bindings"] = {
                "bad": {"source": "lookup", "field": "profile", "path": ["missing"]}
            }
    saved = client.save(spec, draft["revision"])
    monkeypatch.setattr("workflow_studio_server.runtime.validate", lambda *_: [])
    release = publish_active(client, spec["id"], saved["revision"])
    run = client.start_run(release["id"], bundle.content.workflow.example_input)
    assert run.status == "blocked" and run.result is None
    assert run.reason.code == "invalid_binding"
    assert set(run.receipts) == {"lookup", "policy", "route"}
