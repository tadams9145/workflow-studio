from copy import deepcopy

import pytest
from workflow_studio_sdk import (
    BoundWorkflow,
    Client,
    FrozenLogic,
    ReleaseContract,
    Workflow,
    WorkflowBundle,
    check_consumer_lock,
    compare_releases,
    definition_digest,
    generate_client,
    generate_types,
    load_consumer_lock,
    validate_definition_shape,
)
from workflow_studio_sdk.contracts import digest, encoded
from workflow_studio_sdk.release_contract import ReleaseMaterial


def _definition():
    return {
        "id": "support.duration",
        "label": "Support duration",
        "description": "Synthetic duration contract",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [{"name": "minutes", "type": "integer"}],
        "output_fields": [{"name": "elapsed", "type": "integer"}],
        "constraints": {"minutes": {"minimum": 0}},
        "derived": [],
        "table": None,
        "outputs": {"elapsed": {"id": "minutes.read", "op": "ref", "name": "minutes"}},
        "cases": [
            {
                "id": "basic",
                "inputs": {"minutes": 5},
                "expect": {"kind": "output", "outputs": {"elapsed": 5}},
            }
        ],
    }


def _spec(definition, version=1):
    pin = {"id": definition["id"], "version": version, "digest": definition_digest(definition)}
    return {
        "schema_version": 4,
        "id": "support",
        "name": "Support",
        "inputs": definition["inputs"],
        "example_input": {"minutes": 5},
        "nodes": [
            {
                "id": "calculate",
                "kind": "logic",
                "label": "Calculate",
                "logic": pin,
                "bindings": {"minutes": {"source": "input", "field": "minutes"}},
            },
            {
                "id": "finished",
                "kind": "publish",
                "label": "Finished",
                "bindings": {"elapsed": {"source": "calculate", "field": "elapsed"}},
            },
        ],
        "edges": [{"source": "calculate", "target": "finished"}],
        "logic_definitions": {pin["digest"]: {**pin, "definition": definition}},
    }


def _contract(definition, version=1):
    workflow = Workflow.model_validate(_spec(definition, version))
    material = ReleaseMaterial(spec=workflow, operations={}, team="support")
    return ReleaseContract.model_validate(
        {
            "schema_version": 2,
            "release": {
                "id": f"rel_{version:024x}",
                "workflow_id": workflow.id,
                "version": version,
                "digest": digest(material),
                "material": material,
                "created_at": "2026-11-17T00:00:00Z",
            },
        }
    )


def test_operation_free_contract_round_trip_and_generation():
    definition = _definition()
    contract = _contract(definition)
    assert ReleaseContract.load(contract.dumps()).dumps() == contract.dumps()
    assert contract.bundle().operations == []
    workflow = contract.release.material.spec
    bundle = WorkflowBundle.build(workflow, [])
    assert bundle.version == 2
    assert WorkflowBundle.load(bundle.dumps()) == bundle
    lock = load_consumer_lock(encoded(contract.manifest("0.10.0")))
    assert check_consumer_lock(lock, contract)["schema_version"] == 2
    assert (
        lock["logic_digests"][definition_digest(definition)]["evaluator"]
        == "workflow-studio.eval/1"
    )

    generated = {}
    exec(generate_client(contract, "python"), generated)
    assert generated["WorkflowOutput"].__annotations__ == {"elapsed": int}
    assert "elapsed" in generate_types(bundle, "typescript")
    transport = _Transport()
    bound = generated["bind"](Client(transport))
    assert isinstance(bound, BoundWorkflow)
    assert bound.validate_inputs({"minutes": 6}) == {"minutes": 6}


def test_frozen_definition_preserves_omissions_and_review_on_pin_change():
    original = _definition()
    changed = deepcopy(original)
    changed["inputs"][0]["required"] = True
    assert definition_digest(changed) != definition_digest(original)
    first, second = _contract(original), _contract(changed, version=2)
    assert (
        first.release.material.spec.logic_definitions[definition_digest(original)].definition
        == original
    )
    report = compare_releases(first, second)
    assert report.status == "review_required"
    assert [change.code for change in report.changes] == ["logic_changed"]


@pytest.mark.parametrize(
    "defect", ["unknown_operator", "forward_reference", "unknown_field", "bool_minimum"]
)
def test_definition_closed_shape(defect):
    definition = _definition()
    expr = definition["outputs"]["elapsed"]
    if defect == "unknown_operator":
        definition["outputs"]["elapsed"] = {"id": "minutes.read", "op": "exec", "args": []}
    elif defect == "forward_reference":
        expr["name"] = "unknown"
    elif defect == "unknown_field":
        expr["expression"] = "minutes"
    else:
        definition["constraints"]["minutes"]["minimum"] = True
    with pytest.raises(ValueError):
        validate_definition_shape(definition)


@pytest.mark.parametrize("defect", ["missing", "extra", "wrong_version", "hash", "legacy"])
def test_workflow_rejects_invalid_pin_material(defect):
    spec = _spec(_definition())
    pin = spec["nodes"][0]["logic"]
    entries = spec["logic_definitions"]
    if defect == "missing":
        entries.clear()
    elif defect == "extra":
        other = _definition()
        other["label"] = "Other"
        key = definition_digest(other)
        entries[key] = {**pin, "digest": key, "definition": other}
    elif defect == "wrong_version":
        pin["version"] += 1
    elif defect == "hash":
        entries[pin["digest"]]["definition"]["label"] = "Changed"
    else:
        spec["schema_version"] = 3
    with pytest.raises(ValueError):
        Workflow.model_validate(spec)


def test_unavailable_evaluator_is_inspectable_offline():
    definition = _definition()
    definition["evaluator"] = "workflow-studio.eval/42"
    contract = _contract(definition)
    assert ReleaseContract.load(contract.dumps()) == contract
    assert "workflow-studio.eval/42" in generate_client(contract, "typescript")


class _Response:
    status_code = 200

    def __init__(self, value):
        self.value = value

    def json(self):
        return self.value


class _Transport:
    def __init__(self):
        self.requests = []

    def request(self, method, url, *, json, headers, follow_redirects):
        self.requests.append((method, url, json))
        if url == "/api/session":
            return _Response({"csrf": "synthetic"})
        if url == "/api/logic/definitions/support.duration":
            definition = json["definition"]
            return _Response(
                {
                    **json,
                    "id": definition["id"],
                    "digest": definition_digest(definition),
                    "revision": json["revision"] + 1,
                }
            )
        if url == "/api/logic/definitions/support.duration/publish":
            definition = _definition()
            return _Response(
                {
                    "id": definition["id"],
                    "version": 1,
                    "definition": definition,
                    "digest": definition_digest(definition),
                }
            )
        if url == "/api/logic/workflows/support":
            return _Response(
                {
                    "spec": json["spec"],
                    "revision": json["revision"] + 1,
                    "saved_at": "2026-11-17T00:00:00Z",
                }
            )
        raise AssertionError(url)


def test_sdk_uses_version_routes_and_checks_saved_definition():
    transport = _Transport()
    client = Client(transport)
    definition = _definition()
    saved = client.save_logic_definition(definition, revision=0, visibility="shared")
    assert saved.digest == definition_digest(definition)
    frozen = client.publish_logic_definition(saved.id, revision=saved.revision, digest=saved.digest)
    assert isinstance(frozen, FrozenLogic)
    assert frozen.definition == definition
    workflow = client.save(_spec(definition), revision=0)
    assert workflow["revision"] == 1
    assert transport.requests[-1][1] == "/api/logic/workflows/support"


def test_import_reason_map_canonical_limit_and_revision_match():
    contract = _contract(_definition())
    spec = contract.release.material.spec
    pin = next(iter(spec.logic_definitions.values()))
    draft = {"revision": 2, "spec": spec.model_dump(), "saved_at": "2026-11-17T00:00:00Z"}
    reasons = {pin.digest: {}}
    index = 0
    while len(encoded(reasons)) + 6100 < 256 * 1024:
        reasons[pin.digest][f"case-{index}"] = "é" * 1000
        index += 1
    while len(encoded(reasons)) + 1100 < 256 * 1024:
        reasons[pin.digest][f"case-{index}"] = "r" * 1000
        index += 1
    reasons[pin.digest]["last"] = "r"
    missing = 256 * 1024 - len(encoded(reasons))
    reasons[pin.digest]["last"] += "é" * (missing // 6) + "r" * (missing % 6)
    assert len(encoded(reasons)) == 256 * 1024

    class Transport(_Transport):
        def request(self, method, url, *, json, **kwargs):
            if url == "/api/session":
                return _Response({"csrf": "synthetic"})
            assert url == f"/api/logic/workflows/{spec.id}/qualify"
            if method == "GET":
                return _Response({"revision": 2, "comparisons": []})
            assert len(encoded(json["case_reasons"])) == 256 * 1024
            return _Response([pin.model_dump()])

    c = Client(Transport())
    assert c.logic_import_comparisons(draft).comparisons == []
    assert c.qualify_logic_import(draft, case_reasons=reasons) == [pin]
    reasons[pin.digest]["last"] += "r"
    with pytest.raises(ValueError, match="canonical byte limit"):
        c.qualify_logic_import(draft, case_reasons=reasons)
