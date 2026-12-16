"""Portable integration exports retain exactly the selected immutable release."""

import json
from importlib.resources import files

import pytest
from workflow_studio_sdk import WorkflowBundle, __version__, generate_client
from workflow_studio_sdk.contracts import FieldSpec, ValueSchema, check_payload, digest
from workflow_studio_sdk.integration import generate_integration_project, write_integration_project
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_sdk.result_examples import result_examples


@pytest.fixture
def release():
    resource = files("workflow_studio_sdk").joinpath(
        "templates", "human-review", "workflow.bundle.json"
    )
    bundle = WorkflowBundle.load(resource.read_bytes()).content
    material = {
        "spec": bundle.workflow.model_dump(mode="json"),
        "operations": {
            operation.id: operation.model_dump(mode="json") for operation in bundle.operations
        },
        "team": "lab",
    }
    return ReleaseContract.model_validate(
        {
            "schema_version": 1,
            "release": {
                "id": "rel_" + "f" * 24,
                "workflow_id": bundle.workflow.id,
                "version": 2,
                "digest": digest(material),
                "material": material,
                "created_at": "2026-11-12T12:00:00Z",
            },
        }
    )


@pytest.mark.parametrize(
    ("language", "module", "worker", "guard", "dependency"),
    [
        ("python", "workflow.py", "worker.py", "_REQUIRES_REVIEW = True", "requirements.txt"),
        ("typescript", "workflow.ts", "worker.mjs", "const requiresReview = true;", "package.json"),
    ],
)
def test_export_contains_exact_bound_module_and_review_policy(
    release, tmp_path, language, module, worker, guard, dependency
):
    destination = tmp_path / "integration"
    project = generate_integration_project(release, language)
    assert project[module] == generate_client(release, language)
    assert project["release-contract.json"] == release.dumps()
    assert json.loads(project["consumer-lock.json"]) == release.manifest(__version__)
    assert json.loads(project["example-input.json"]) == release.release.material.spec.example_input
    assert json.loads(project["example-result.json"]) == {
        "publish": {"recommendation": "synthetic"}
    }
    assert "example-result.json" in project["README.md"]
    assert guard in project[worker]
    assert __version__ in project[dependency]
    assert write_integration_project(release, language, destination) == project
    assert {path.name: path.read_text() for path in destination.iterdir()} == project
    with pytest.raises(FileExistsError):
        write_integration_project(release, language, destination)


def test_writer_accepts_an_empty_directory_and_rejects_symlinks(release, tmp_path):
    destination = tmp_path / "empty"
    destination.mkdir()
    link = tmp_path / "link"
    link.symlink_to(destination)
    with pytest.raises(FileExistsError):
        write_integration_project(release, "python", link)
    assert list(destination.iterdir()) == []
    write_integration_project(release, "python", destination)
    assert (destination / "README.md").is_file()


@pytest.mark.parametrize(
    ("language", "caller"), [("python", "call.py"), ("typescript", "call.mjs")]
)
def test_application_export_keeps_the_same_pin_and_adds_the_id_caller(
    release, tmp_path, language, caller
):
    local = generate_integration_project(release, language)
    project = write_integration_project(release, language, tmp_path, application=True)
    assert caller in project and caller not in local
    assert "id-field" in project[caller]
    for path in (
        "release-contract.json",
        "consumer-lock.json",
        "example-input.json",
        "example-result.json",
    ):
        assert project[path] == local[path]
    assert "WorkflowCaller" in project["README.md"]
    assert (tmp_path / caller).read_text() == project[caller]


def test_result_examples_only_use_publish_schemas_and_constants(release):
    original = generate_integration_project(release, "python")["example-result.json"]
    document = json.loads(release.dumps())
    material = document["release"]["material"]
    material["spec"]["example_input"]["request_id"] = "different-source-id"
    document["release"]["digest"] = digest(material)
    changed = ReleaseContract.model_validate(document)
    for language in ("python", "typescript"):
        for application in (False, True):
            project = generate_integration_project(changed, language, application=application)
            assert project["example-result.json"] == original
            test = "test_worker.py" if language == "python" else "worker.test.mjs"
            assert "example-result.json" in project[test] and "_undeclared" in project[test]


def test_result_examples_cover_separate_publish_steps_and_nested_values():
    branches = {
        "first": [
            FieldSpec(
                name="alias",
                type="array",
                items=ValueSchema(
                    type="object",
                    properties=[
                        FieldSpec(name="posted", format="date"),
                        FieldSpec(name="amount", format="decimal"),
                        FieldSpec(name="approved", type="boolean", enum=[False]),
                        FieldSpec(name="count", type="integer", required=False),
                        FieldSpec(name="rate", type="number", enum=[1.25]),
                    ],
                ),
            ),
        ],
        "second": [FieldSpec(name="other", nullable=True, enum=["permitted"])],
    }
    examples = result_examples(branches)
    assert examples == {
        "first": {
            "alias": [
                {
                    "posted": "2026-01-01",
                    "amount": "1.00",
                    "approved": False,
                    "count": 1,
                    "rate": 1.25,
                }
            ]
        },
        "second": {"other": "permitted"},
    }
    for node, fields in branches.items():
        check_payload(fields, examples[node])
        with pytest.raises(ValueError):
            check_payload(fields, {**examples[node], "_undeclared": True})


def test_expansive_optional_enums_do_not_break_a_valid_export():
    fields = [FieldSpec(name=f"choice{i}", required=False, enum=["x" * 2000]) for i in range(9)]
    example = result_examples({"publish": fields})["publish"]
    assert len(example) == 1
    check_payload(fields, example)


def test_compact_decimal_result_fits_exact_wire_limit():
    from workflow_studio_sdk.contracts import encoded

    values = {f"f{i}": "a" * 2000 for i in range(7)}
    values.update(last="", amount="0.0")
    values["last"] = "a" * (16000 - len(encoded(values)))
    fields = [FieldSpec(name=k, enum=[v]) for k, v in values.items() if k != "amount"]
    fields.append(FieldSpec(name="amount", format="decimal"))
    check_payload(fields, values)
    assert len(encoded(values)) == 16000
    assert result_examples({"save": fields})["save"] == values
