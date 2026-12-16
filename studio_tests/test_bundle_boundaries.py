"""Portable bundle limits apply to the bytes read by the next client."""

import json

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, Operation, WorkflowBundle, compatibility
from workflow_studio_sdk.bundles import Scenario
from workflow_studio_sdk.contracts import digest, encoded
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from examples.supplier_review.build_bundle import make_bundle
from studio_tests.security_fixtures import approve_fixture, enroll_test_principal, publish_active


def _document(size):
    base = make_bundle().content
    tests = [
        Scenario(
            name=f"example-{index}",
            status="completed",
            inputs=base.workflow.example_input,
            expected_fields={"text": "Résumé 🧾"},
        )
        for index in range(5)
    ]
    data = WorkflowBundle.build(base.workflow, base.operations, tests).model_dump(mode="json")
    remaining = size - len(encoded(data).encode())
    for test in data["content"]["tests"]:
        amount = min(remaining, 13500)
        test["expected_fields"]["text"] += "x" * amount
        remaining -= amount
    assert remaining == 0
    data["digest"] = digest(data["content"])
    text = encoded(data)
    assert len(text.encode()) == size
    return text


@pytest.mark.parametrize("size", [65534, 65535, 65536])
def test_v1_final_bytes_and_round_trip(size):
    document = _document(size)
    bundle = WorkflowBundle.load(document)
    expected = document + ("\n" if size < 65536 else "")
    assert bundle.dumps() == expected
    assert WorkflowBundle.load(bundle.dumps().encode()) == bundle
    assert bundle.digest == digest(bundle.content)


def test_v1_limit_precedes_parsing_and_survives_unicode():
    document = _document(65536)
    with pytest.raises(ValueError):
        WorkflowBundle.load(document + "\n")
    with pytest.raises(ValueError):
        WorkflowBundle.model_validate(json.loads(_document(65537)))
    # Literal non-ASCII characters occupy more than one UTF-8 byte.
    plain = json.dumps(json.loads(document), ensure_ascii=False, separators=(",", ":"))
    assert WorkflowBundle.load(plain).dumps() == document
    with pytest.raises(ValueError):
        WorkflowBundle.load(plain.ljust(65536))


def test_exact_limit_import_export_and_publish(tmp_path):
    bundle = WorkflowBundle.load(_document(65536))
    studio = Studio(tmp_path / "limit.sqlite")
    try:
        with TestClient(create_app(studio)) as transport:
            enroll_test_principal(transport)
            client = Client(transport)
            draft = client.import_bundle(bundle)
            for op in bundle.content.operations:
                approve_fixture(client, op.id)
            workflow_id = bundle.content.workflow.id
            assert client.export_bundle(workflow_id).dumps() == bundle.dumps()
            release = publish_active(client, workflow_id, draft["revision"])
            assert release["workflow_id"] == workflow_id
    finally:
        studio.close()


def _operation(fields):
    return Operation(
        schema_version=2,
        id="limits.v1",
        label="Bounds",
        connection="synthetic-fixture",
        inputs=fields,
        outputs=fields,
        example_input={},
        fixture_response={},
    )


def _deep(leaf):
    result = {"type": leaf}
    for _ in range(4):
        result = {"type": "array", "items": result}
    return dict(result, name="nested", required=False)


def test_maximum_depth_compares_leaf_in_both_directions():
    op = _operation([_deep("integer")])
    assert compatibility(op, op)["compatible"]
    changed = _operation([_deep("boolean")])
    assert compatibility(op, changed)["reasons"] == ["input_contract", "output_contract"]


def test_maximum_aggregate_field_count_and_missing_optional_field():
    fields = [
        {
            "type": "object",
            "name": f"group{index}",
            "required": False,
            "properties": [{"name": f"item{n}"} for n in range(7)],
        }
        for index in range(8)
    ]
    full, smaller = _operation(fields), _operation(fields[:-1])
    assert compatibility(full, full)["compatible"]
    assert compatibility(full, smaller)["reasons"] == ["input_contract"]
    assert compatibility(smaller, full)["reasons"] == ["output_contract"]


def test_cli_boundary_framing_on_windows(tmp_path, monkeypatch):
    from pathlib import Path

    from workflow_studio_sdk.cli import _bundle, _write

    native_open = Path.open

    def windows_open(self, mode="r", *args, **kwargs):
        if mode == "x" and kwargs.get("newline") is None:
            kwargs["newline"] = "\r\n"
        return native_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", windows_open)
    for size in (65534, 65535, 65536):
        target = tmp_path / f"bundle-{size}.json"
        bundle = WorkflowBundle.load(_document(size))
        _write(target, bundle.dumps())
        assert len(target.read_bytes()) <= 65536
        assert _bundle(target) == bundle


@pytest.mark.parametrize("nested", [False, True])
def test_reject_unreadable_scenarios_before_export(nested):
    content = make_bundle().content
    value = "sample"
    if nested:
        for _ in range(65):
            value = [value]
    case = Scenario(
        name="negative",
        inputs=content.workflow.example_input,
        status="completed",
        expected_fields={"result" if nested else "constructor": value},
    )
    with pytest.raises(ValueError):
        WorkflowBundle.build(content.workflow, content.operations, [case])


def test_certified_scenarios_validate_the_serialized_number_range():
    from workflow_studio_sdk import Workflow

    from studio_tests import sample_type

    spec = Workflow.model_validate(sample_type.pinned_document())
    scenario = Scenario(
        name="range",
        inputs=spec.example_input,
        status="completed",
        expected_fields={"value": (2**53,)},
    )
    with pytest.raises(ValueError, match="portable JSON range"):
        WorkflowBundle.build(spec, [sample_type.MODEL], [scenario], certified_type=sample_type.TYPE)


def test_exclusive_sdk_export_keeps_exact_lf_bytes(tmp_path):
    path = tmp_path / "example.json"
    bundle = WorkflowBundle.load(_document(65535))
    bundle.write(path)
    assert path.read_bytes() == bundle.dumps().encode()
    assert WorkflowBundle.load(path.read_bytes()) == bundle
    with pytest.raises(FileExistsError):
        bundle.write(path)
