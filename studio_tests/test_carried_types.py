"""A workflow names its certified type; a bundle or a release carries that exact definition."""

import json
from pathlib import Path
from typing import Any

import pytest
from workflow_studio_sdk import ReleaseContract, WorkflowBundle, __version__, generate_client
from workflow_studio_sdk import certified_types as types
from workflow_studio_sdk.bundles import BundleContent, Scenario
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.cli import main as cli
from workflow_studio_sdk.consumer_lock import check_consumer_lock, load_consumer_lock
from workflow_studio_sdk.contracts import (
    ReleaseMaterial,
    ReleaseRecord,
    TypePin,
    Workflow,
    digest,
    encoded,
)
from workflow_studio_sdk.integration import generate_integration_project, write_integration_project
from workflow_studio_sdk.validation import validate, validate_graph
from workflow_studio_server import fixtures, pricing_demo, type_packs

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests import sample_type
from studio_tests import test_certified_types as type_tests

PRICING = type_packs.get("pricing-review").descriptor
TICKETS = sample_type.TYPE
PIN = TICKETS.pin().model_dump()
CARRIED = TICKETS.document()
OPERATIONS = [sample_type.MODEL.model_dump(mode="json")]


def _at_version(schema_version: int) -> dict[str, Any]:
    """A valid workflow document of each schema version the format has."""
    if schema_version in (1, 2):
        return {**fixtures.template().model_dump(mode="json"), "schema_version": schema_version}
    if schema_version == 3:
        return make_bundle().content.workflow.model_dump(mode="json")
    return sample_type.workflow().model_dump(mode="json")


@pytest.mark.parametrize("schema_version", [1, 2, 3, 4])
def test_an_unpinned_workflow_is_stored_exactly_as_it_was(schema_version):
    document = _at_version(schema_version)
    spec = Workflow.model_validate(document)
    assert spec.schema_version == schema_version and spec.certified_type is None
    forms = [spec.model_dump(), spec.model_dump(mode="json"), json.loads(spec.model_dump_json())]
    assert all("certified_type" not in form for form in forms)
    assert spec.model_dump(mode="json") == document and digest(spec) == digest(document)
    # Naming no type in so many words is the same workflow, stored without the entry.
    explicit = Workflow.model_validate({**document, "certified_type": None})
    assert explicit.model_dump(mode="json") == document and digest(explicit) == digest(document)
    assert "certified_type" not in spec.model_copy(deep=True).model_dump(mode="json")


@pytest.mark.parametrize("schema_version", [1, 2, 3, 4])
def test_a_pin_survives_every_round_trip_at_every_schema_version(schema_version):
    document = {**_at_version(schema_version), "certified_type": PIN}
    spec = Workflow.model_validate(document)
    assert spec.certified_type == TICKETS.pin() and isinstance(spec.certified_type, TypePin)
    assert spec.model_dump(mode="json") == document
    assert spec.model_dump()["certified_type"] == PIN
    for again in (
        Workflow.model_validate(spec.model_dump()),
        Workflow.model_validate(spec.model_dump(mode="json")),
        Workflow.model_validate_json(spec.model_dump_json()),
        Workflow.model_validate_json(json.dumps(document)),
        Workflow.model_validate(spec),
        spec.model_copy(deep=True),
    ):
        assert again.certified_type == TICKETS.pin()
        assert again.model_dump(mode="json") == document and digest(again) == digest(document)


def test_the_pin_is_part_of_a_workflow_s_digest():
    plain = sample_type.workflow()
    pinned = Workflow.model_validate(sample_type.pinned_document())
    other = {**PIN, "digest": "0" * 64}
    repinned = Workflow.model_validate({**sample_type.pinned_document(), "certified_type": other})
    assert len({digest(plain), digest(pinned), digest(repinned)}) == 3
    assert digest(pinned) == digest({**plain.model_dump(mode="json"), "certified_type": PIN})


@pytest.mark.parametrize(
    "pin",
    [
        {**PIN, "digest": "not-a-digest"},
        {**PIN, "version": 0},
        {**PIN, "version": True},
        {**PIN, "id": "Ticket Review"},
        {"id": PIN["id"], "version": PIN["version"]},
        {**PIN, "label": "Ticket review"},
        "ticket-review",
        [PIN],
    ],
)
def test_a_malformed_pin_is_refused(pin):
    with pytest.raises(ValueError):
        Workflow.model_validate(
            {**sample_type.workflow().model_dump(mode="json"), "certified_type": pin}
        )


def test_the_pin_decides_which_type_governs_a_workflow():
    pinned = Workflow.model_validate(sample_type.pinned_document(workflow_id="tickets-emea"))
    assert types.applicable(pinned, [PRICING, TICKETS]) is TICKETS
    assert types.applicable(sample_type.workflow(), [PRICING, TICKETS]) is None
    assert types.applicable(pricing_demo.workflow(), [PRICING, TICKETS]) is PRICING
    with pytest.raises(types.TypeUnavailable):
        types.applicable(pinned, [PRICING])
    # A pin put on after the workflow was read counts as much as one it was read with.
    later = sample_type.workflow().model_copy(update={"certified_type": TICKETS.pin()})
    assert types.applicable(later, [TICKETS]) is TICKETS
    assert Workflow.model_validate(later).model_dump(mode="json") == sample_type.pinned_document()


# Bundles.


def _content(**options: Any) -> dict[str, Any]:
    """The wire content of a bundle that holds a pinned ticket review and its definition."""
    workflow = sample_type.pinned_document(**options)
    used = {node.get("operation") for node in workflow["nodes"]}
    operations = [operation for operation in OPERATIONS if operation["id"] in used]
    return {"workflow": workflow, "operations": operations, "certified_type": TICKETS.document()}


def _material(**options: Any) -> dict[str, Any]:
    content = _content(**options)
    return {
        "spec": content["workflow"],
        "operations": {operation["id"]: operation for operation in content["operations"]},
        "team": "lab",
        "certified_type": content["certified_type"],
    }


def _other_definition() -> dict[str, Any]:
    return {**TICKETS.document(), "noun": "something else"}


@pytest.mark.parametrize("include_summary", [True, False])
def test_a_bundle_carries_the_exact_definition_of_its_pinned_workflow(include_summary):
    content = BundleContent.model_validate_json(
        json.dumps(_content(include_summary=include_summary))
    )
    assert isinstance(content.certified_type, CertifiedType)
    assert content.certified_type.pin() == TICKETS.pin() == content.workflow.certified_type
    assert content.model_dump(mode="json")["certified_type"] == CARRIED
    assert content.model_dump()["certified_type"] == CARRIED

    built = WorkflowBundle.build(
        content.workflow,
        content.operations,
        [Scenario(name="waits", inputs=content.workflow.example_input, status="awaiting_review")],
        certified_type=TICKETS,
    )
    assert built.version == 2 and built.digest == digest(built.content)
    wire = json.loads(built.dumps())
    assert wire["content"]["certified_type"] == CARRIED
    assert wire["content"]["workflow"]["certified_type"] == PIN
    loaded = WorkflowBundle.load(built.dumps())
    assert loaded == built and loaded.dumps() == built.dumps()
    assert loaded.content.certified_type is not None
    assert loaded.content.certified_type.pin() == TICKETS.pin()
    # The definition is part of what the digest covers.
    without = digest(
        {key: value for key, value in wire["content"].items() if key != "certified_type"}
    )
    assert built.digest != without


def test_a_carried_definition_is_what_the_bundle_is_checked_against():
    # The ticket type is not shipped with the SDK, so only the carried definition knows it.
    assert TICKETS.pin() not in {kind.pin() for kind in types.builtin()}
    refused = _content()
    refused["workflow"]["nodes"] = [
        n for n in refused["workflow"]["nodes"] if n["kind"] != "review"
    ]
    refused["workflow"]["edges"] = [
        edge for edge in refused["workflow"]["edges"] if "review" not in edge.values()
    ]
    with pytest.raises(ValueError, match="not valid"):
        BundleContent.model_validate(refused)
    drafted = _content()
    for node in drafted["workflow"]["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"]["drafted"] = {
                "source": "summary",
                "field": types.draft_output(sample_type.MODEL),
            }
    with pytest.raises(ValueError, match="not valid"):
        BundleContent.model_validate(drafted)
    # The same graph with no pin is an ordinary workflow, which may save a draft as a note.
    del drafted["workflow"]["certified_type"], drafted["certified_type"]
    BundleContent.model_validate(drafted)


def _unpinned_with_a_definition() -> dict[str, Any]:
    content = _content()
    del content["workflow"]["certified_type"]
    return content


def _reserved_id_with_its_definition() -> dict[str, Any]:
    bundle = WorkflowBundle.build(pricing_demo.workflow(), pricing_demo.operations())
    return {**bundle.content.model_dump(mode="json"), "certified_type": PRICING.document()}


def _stale_pin() -> dict[str, Any]:
    content = _content()
    content["workflow"]["certified_type"] = {**PIN, "digest": "0" * 64}
    return content


def _pinned_to_another_version() -> dict[str, Any]:
    content = _content()
    content["workflow"]["certified_type"] = {**PIN, "version": 2}
    return content


WRONGLY_CARRIED = {
    "a different definition": lambda: {**_content(), "certified_type": _other_definition()},
    "no definition": lambda: {**_content(), "certified_type": None},
    "the entry left out": lambda: {k: v for k, v in _content().items() if k != "certified_type"},
    "a definition with no pinned workflow": _unpinned_with_a_definition,
    "a definition for a reserved id": _reserved_id_with_its_definition,
    "a pin with another digest": _stale_pin,
    "a pin with another version": _pinned_to_another_version,
    "only a pin in place of the definition": lambda: {**_content(), "certified_type": PIN},
    "an invalid definition": lambda: {
        **_content(),
        "certified_type": {**TICKETS.document(), "roles": TICKETS.document()["roles"][:1]},
    },
    "two definitions": lambda: {**_content(), "certified_type": [CARRIED, CARRIED]},
}


@pytest.mark.parametrize("name", sorted(WRONGLY_CARRIED))
def test_a_bundle_refuses_a_definition_that_is_not_exactly_its_workflow_s(name):
    content = WRONGLY_CARRIED[name]()
    with pytest.raises(ValueError):
        BundleContent.model_validate(content)
    with pytest.raises(ValueError):
        BundleContent.model_validate_json(json.dumps(content))
    wire = {
        "format": "workflow-studio.bundle",
        "version": 2 if content["workflow"]["schema_version"] == 4 else 1,
        "content": content,
        "digest": digest(content),
    }
    with pytest.raises(ValueError, match="Invalid workflow bundle"):
        WorkflowBundle.load(json.dumps(wire))


def test_a_bundle_cannot_be_built_for_a_pinned_workflow_without_its_definition():
    pinned = Workflow.model_validate(sample_type.pinned_document())
    with pytest.raises(ValueError):
        WorkflowBundle.build(pinned, [sample_type.MODEL])
    with pytest.raises(ValueError):
        WorkflowBundle.build(pinned, [sample_type.MODEL], certified_type=PRICING)
    with pytest.raises(ValueError):
        WorkflowBundle.build(sample_type.workflow(), [sample_type.MODEL], certified_type=TICKETS)
    assert WorkflowBundle.build(pinned, [sample_type.MODEL], certified_type=TICKETS).content


def test_a_carried_definition_is_stored_as_it_was_validated_whatever_is_done_to_it_later():
    bundle = WorkflowBundle.build(
        Workflow.model_validate(sample_type.pinned_document()),
        [sample_type.MODEL],
        certified_type=TICKETS,
    )
    before = bundle.dumps()
    assert bundle.content.certified_type is not None
    bundle.content.certified_type.variants[0].nodes[0].label = "Something else"
    assert bundle.dumps() == before and bundle.content.model_dump(mode="json")[
        "certified_type"
    ] == (CARRIED)
    tampered = json.loads(before)
    tampered["content"]["certified_type"]["noun"] = "something else"
    with pytest.raises(ValueError, match="Invalid workflow bundle"):
        WorkflowBundle.load(json.dumps(tampered))
    tampered["digest"] = digest(tampered["content"])
    with pytest.raises(ValueError, match="Invalid workflow bundle"):
        WorkflowBundle.load(json.dumps(tampered))


def test_an_unpinned_bundle_is_stored_exactly_as_it_was():
    for bundle in (
        make_bundle(),
        WorkflowBundle.build(pricing_demo.workflow(), pricing_demo.operations()),
        WorkflowBundle.build(sample_type.workflow(), [sample_type.MODEL]),
    ):
        content = bundle.content.model_dump(mode="json")
        assert bundle.content.certified_type is None and "certified_type" not in content
        assert set(content) == {"workflow", "operations", "tests"}
        assert bundle.digest == digest(content)
        again = WorkflowBundle.load(bundle.dumps())
        assert again.digest == bundle.digest and again.dumps() == bundle.dumps()
        built = WorkflowBundle.build(
            bundle.content.workflow,
            bundle.content.operations,
            bundle.content.tests,
            certified_type=None,
        )
        assert built.dumps() == bundle.dumps()


# Releases.


def _contract(version: int = 1, **options: Any) -> ReleaseContract:
    material = ReleaseMaterial.model_validate(_material(**options))
    return ReleaseContract(
        schema_version=2,
        release=ReleaseRecord(
            id=f"rel_{version:024x}",
            workflow_id=material.spec.id,
            version=version,
            digest=digest(material),
            material=material,
            created_at="2026-11-17T00:00:00Z",
        ),
    )


@pytest.mark.parametrize("include_summary", [True, False])
def test_a_release_carries_the_exact_definition_of_its_pinned_workflow(include_summary):
    document = _material(include_summary=include_summary)
    material = ReleaseMaterial.model_validate_json(json.dumps(document))
    assert isinstance(material.certified_type, CertifiedType)
    assert material.certified_type.pin() == TICKETS.pin() == material.spec.certified_type
    assert material.model_dump(mode="json") == document
    assert material.model_dump()["certified_type"] == CARRIED
    assert digest(material) == digest(document)
    again = ReleaseMaterial.model_validate(material)
    assert again.certified_type is not None and again.certified_type.pin() == TICKETS.pin()
    without = {key: value for key, value in document.items() if key != "certified_type"}
    assert digest(material) != digest(without)


@pytest.mark.parametrize("name", sorted(WRONGLY_CARRIED))
def test_a_release_refuses_a_definition_that_is_not_exactly_its_workflow_s(name):
    content = WRONGLY_CARRIED[name]()
    material = {
        "spec": content["workflow"],
        "operations": {operation["id"]: operation for operation in content["operations"]},
        "team": "lab",
        **({"certified_type": content["certified_type"]} if "certified_type" in content else {}),
    }
    with pytest.raises(ValueError):
        ReleaseMaterial.model_validate(material)
    with pytest.raises(ValueError):
        ReleaseMaterial.model_validate_json(json.dumps(material))
    wire = {
        "schema_version": 2 if content["workflow"]["schema_version"] == 4 else 1,
        "release": {
            "id": f"rel_{7:024x}",
            "workflow_id": content["workflow"]["id"],
            "version": 1,
            "digest": digest(material),
            "material": material,
            "created_at": "2026-11-17T00:00:00Z",
        },
    }
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load(json.dumps(wire))


def _draft_saved(spec: dict[str, Any]) -> None:
    for node in spec["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"]["drafted"] = {
                "source": "summary",
                "field": types.draft_output(sample_type.MODEL),
            }


def _reviewed_field_dropped(spec: dict[str, Any]) -> None:
    for node in spec["nodes"]:
        if node["kind"] in ("review", "publish"):
            del node["bindings"]["reason"]


@pytest.mark.parametrize(
    ("change", "code"),
    [(_draft_saved, "draft_authority"), (_reviewed_field_dropped, "type_block_settings")],
)
def test_a_release_is_checked_against_the_definition_it_carries(change, code):
    refused = _material()
    change(refused["spec"])
    spec = Workflow.model_validate(refused["spec"])
    catalog = {sample_type.MODEL.id: sample_type.MODEL}
    # Nothing is wrong with it as a plain graph: only the carried definition refuses it.
    assert validate_graph(spec, catalog) == []
    assert code in {issue.code for issue in validate(spec, catalog, types=[TICKETS])}
    with pytest.raises(ValueError, match="invalid for its pinned operations"):
        ReleaseMaterial.model_validate(refused)
    with pytest.raises(ValueError, match="not valid"):
        BundleContent.model_validate(
            {
                "workflow": refused["spec"],
                "operations": list(refused["operations"].values()),
                "certified_type": refused["certified_type"],
            }
        )
    # The same graph with no pin and no definition is an ordinary, valid release.
    plain = {key: value for key, value in refused.items() if key != "certified_type"}
    del plain["spec"]["certified_type"]
    assert ReleaseMaterial.model_validate(plain).certified_type is None
    # And the type's own graph is accepted, so the definition was found and applied.
    accepted = ReleaseMaterial.model_validate(_material())
    assert accepted.certified_type is not None


def test_a_pinned_release_loads_verifies_and_is_stored_with_its_definition():
    contract = _contract()
    text = contract.dumps()
    wire = json.loads(text)
    assert wire["release"]["material"]["certified_type"] == CARRIED
    assert wire["release"]["material"]["spec"]["certified_type"] == PIN
    assert wire["release"]["digest"] == digest(wire["release"]["material"])
    loaded = ReleaseContract.load(text)
    assert loaded == contract and loaded.dumps() == text
    kept = loaded.release.material.certified_type
    assert kept is not None and kept.pin() == TICKETS.pin()
    # What it hands on for export carries the definition as well.
    exported = loaded.bundle()
    assert exported.certified_type is not None and exported.certified_type.pin() == TICKETS.pin()
    assert exported.model_dump(mode="json")["certified_type"] == CARRIED
    assert exported.workflow.certified_type == TICKETS.pin()
    rebuilt = WorkflowBundle.build(
        exported.workflow, exported.operations, certified_type=exported.certified_type
    )
    assert WorkflowBundle.load(rebuilt.dumps()).content.model_dump(mode="json") == (
        exported.model_dump(mode="json")
    )
    assert json.loads(generate_integration_project(loaded, "python")["release-contract.json"]) == (
        wire
    )

    tampered = json.loads(text)
    tampered["release"]["material"]["certified_type"]["noun"] = "something else"
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load(json.dumps(tampered))
    tampered["release"]["digest"] = digest(tampered["release"]["material"])
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load(json.dumps(tampered))
    dropped = json.loads(text)
    del dropped["release"]["material"]["certified_type"]
    dropped["release"]["digest"] = digest(dropped["release"]["material"])
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load(json.dumps(dropped))

    # A change made to the definition in memory does not reach what is stored.
    assert contract.release.material.certified_type is not None
    contract.release.material.certified_type.variants[0].nodes[0].label = "Something else"
    assert contract.dumps() == text


def test_a_pinned_release_gives_its_bundle_and_its_consumer_lock_offline():
    contract = _contract()
    content = contract.bundle()
    assert content.certified_type is not None and content.certified_type.pin() == TICKETS.pin()
    assert content.workflow == contract.release.material.spec
    assert [operation.id for operation in content.operations] == [sample_type.MODEL.id]
    lock = load_consumer_lock(encoded(contract.manifest("0.10.0")))
    assert check_consumer_lock(lock, contract) == lock
    assert lock["release_digest"] == contract.release.digest
    assert set(lock["logic_digests"]) == {sample_type.rule(1).digest}
    unpinned = ReleaseMaterial(
        spec=sample_type.workflow(),
        operations={sample_type.MODEL.id: sample_type.MODEL},
        team="lab",
    )
    # The lock names the release, so it has the same entries with or without a type.
    assert set(lock) == set(
        ReleaseContract(
            schema_version=2,
            release=ReleaseRecord(
                id=f"rel_{2:024x}",
                workflow_id=unpinned.spec.id,
                version=1,
                digest=digest(unpinned),
                material=unpinned,
                created_at="2026-11-17T00:00:00Z",
            ),
        ).manifest("0.10.0")
    )


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_a_pinned_release_exports_a_project_that_carries_its_definition(language, tmp_path):
    contract = _contract()
    project = generate_integration_project(contract, language)
    assert project["release-contract.json"] == contract.dumps()
    exported = ReleaseContract.load(project["release-contract.json"])
    assert exported == contract
    kept = exported.release.material.certified_type
    assert kept is not None and kept.pin() == TICKETS.pin()
    lock = load_consumer_lock(project["consumer-lock.json"])
    assert check_consumer_lock(lock, exported) == lock
    assert json.loads(project["example-input.json"]) == contract.release.material.spec.example_input
    assert "pricing_request.py" not in project
    written = write_integration_project(contract, language, tmp_path / "worker")
    assert written == project
    on_disk = (tmp_path / "worker" / "release-contract.json").read_text(encoding="utf-8")
    assert ReleaseContract.load(on_disk) == contract


def test_the_generated_python_client_of_a_pinned_release_loads_its_own_contract():
    contract = _contract()
    generated: dict[str, Any] = {}
    exec(generate_client(contract, "python"), generated)
    assert generated["release_contract_json"] == contract.dumps()
    embedded = ReleaseContract.load(generated["release_contract_json"])
    assert embedded == contract and generated["manifest"] == contract.manifest(__version__)
    assert embedded.release.material.certified_type is not None
    assert embedded.release.material.certified_type.pin() == TICKETS.pin()


def test_an_unpinned_release_is_stored_exactly_as_it_was():
    for spec, operations in (
        (sample_type.workflow(), {sample_type.MODEL.id: sample_type.MODEL}),
        (pricing_demo.workflow(), {op.id: op for op in pricing_demo.operations()}),
        (fixtures.template(), {op.id: op for op in fixtures.operations()}),
    ):
        material = ReleaseMaterial(spec=spec, operations=operations, team="lab")
        dumped = material.model_dump(mode="json")
        assert material.certified_type is None and set(dumped) == {"spec", "operations", "team"}
        assert digest(material) == digest(dumped)
        assert ReleaseMaterial.model_validate(dumped).model_dump(mode="json") == dumped
        explicit = ReleaseMaterial.model_validate({**dumped, "certified_type": None})
        assert explicit.model_dump(mode="json") == dumped


def test_the_checked_in_pricing_starter_still_loads_with_nothing_carried():
    root = Path(types.__file__).parent / "templates" / "pricing-review"
    text = (root / "workflow.bundle.json").read_text(encoding="utf-8")
    bundle = WorkflowBundle.load(text)
    assert bundle.content.certified_type is None and bundle.content.workflow.certified_type is None
    assert bundle.dumps() == text


# The command line.


def _written(tmp_path: Path, name: str, document: Any) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _said(capsys: Any) -> dict[str, Any]:
    said: dict[str, Any] = json.loads(capsys.readouterr().out)
    return said


@pytest.mark.parametrize("include_summary", [True, False])
def test_the_pack_command_keeps_the_definition_a_pinned_workflow_carries(
    include_summary, tmp_path, capsys
):
    content = _content(include_summary=include_summary)
    source, packed = _written(tmp_path, "content.json", content), tmp_path / "packed.json"
    assert cli(["pack", str(source), str(packed)]) == 0
    reported = _said(capsys)
    bundle = WorkflowBundle.load(packed.read_bytes())
    assert reported == {"valid": True, "digest": bundle.digest, "executed": False}
    wire = json.loads(packed.read_text(encoding="utf-8"))
    assert wire["content"] == {**content, "tests": []}
    assert wire["digest"] == digest(wire["content"])
    assert bundle.content.certified_type is not None
    assert (
        bundle.content.certified_type.pin()
        == TICKETS.pin()
        == bundle.content.workflow.certified_type
    )
    # What it wrote verifies again, and packing it a second time changes nothing.
    assert cli(["validate", str(packed)]) == 0
    assert _said(capsys)["digest"] == bundle.digest
    again = tmp_path / "again.json"
    assert (
        cli(["pack", str(_written(tmp_path, "again-content.json", wire["content"])), str(again)])
        == 0
    )
    capsys.readouterr()
    assert again.read_bytes() == packed.read_bytes()


@pytest.mark.parametrize("name", sorted(WRONGLY_CARRIED))
def test_the_pack_command_refuses_content_whose_definition_is_not_its_workflow_s(
    name, tmp_path, capsys
):
    source, packed = (
        _written(tmp_path, "content.json", WRONGLY_CARRIED[name]()),
        tmp_path / "packed.json",
    )
    assert cli(["pack", str(source), str(packed)]) == 2
    said = _said(capsys)
    assert (said["valid"], said["code"]) == (False, "invalid_document")
    assert not packed.exists()


def test_the_pack_command_stores_unpinned_content_exactly_as_before(tmp_path, capsys):
    unpinned = make_bundle()
    source = _written(tmp_path, "content.json", unpinned.content.model_dump(mode="json"))
    packed = tmp_path / "packed.json"
    assert cli(["pack", str(source), str(packed)]) == 0
    assert _said(capsys)["digest"] == unpinned.digest
    assert packed.read_text(encoding="utf-8") == unpinned.dumps()


def test_the_other_offline_commands_read_a_pinned_bundle_and_a_pinned_release(tmp_path, capsys):
    bundle = WorkflowBundle.build(
        Workflow.model_validate(sample_type.pinned_document()),
        [sample_type.MODEL],
        certified_type=TICKETS,
    )
    stored = tmp_path / "workflow.bundle.json"
    stored.write_text(bundle.dumps(), encoding="utf-8")
    assert cli(["validate", str(stored)]) == 0
    assert _said(capsys)["digest"] == bundle.digest
    assert cli(["generate-types", str(stored), "--language", "python"]) == 0
    assert "queue" in capsys.readouterr().out
    assert cli(["diff", str(stored), str(stored)]) == 0
    capsys.readouterr()

    contract = _contract()
    release = tmp_path / "release-contract.json"
    release.write_text(contract.dumps(), encoding="utf-8")
    lock = _written(tmp_path, "consumer-lock.json", contract.manifest(__version__))
    assert cli(["check-lock", str(lock), str(release)]) == 0
    assert _said(capsys)["status"] == "compatible"
    assert cli(["compare-releases", str(release), str(release), "--lock", str(lock)]) == 0
    said = _said(capsys)
    assert (said["status"], said["changes"]) == ("compatible", [])
    client = tmp_path / "workflow.py"
    assert (
        cli(["generate-client", str(release), "--language", "python", "--output", str(client)]) == 0
    )
    capsys.readouterr()
    generated: dict[str, Any] = {}
    exec(client.read_text(encoding="utf-8"), generated)
    assert ReleaseContract.load(generated["release_contract_json"]) == contract


# One wire form for the certified-type entries, in every bundle and release version.


def _envelope(content: dict[str, Any], recorded: str | None = None) -> str:
    version = 2 if content["workflow"]["schema_version"] == 4 else 1
    wire = {
        "format": "workflow-studio.bundle",
        "version": version,
        "content": content,
        "digest": digest(content) if recorded is None else recorded,
    }
    return json.dumps(wire)


def _pinned_v1() -> WorkflowBundle:
    """A version-1 bundle: the supplier example, pinned to a type made from its own graph."""
    kind = type_tests._supplier_type()
    plain = make_bundle().content
    pinned = {**plain.workflow.model_dump(mode="json"), "certified_type": kind.pin().model_dump()}
    return WorkflowBundle.build(
        Workflow.model_validate(pinned), plain.operations, plain.tests, certified_type=kind
    )


def _pinned_v2() -> WorkflowBundle:
    return WorkflowBundle.build(
        Workflow.model_validate(sample_type.pinned_document()),
        [sample_type.MODEL],
        certified_type=TICKETS,
    )


def _no_description(carried: dict[str, Any]) -> None:
    del carried["description"]


def _no_code_prefix(carried: dict[str, Any]) -> None:
    del carried["code_prefix"]


def _role_without_its_defaults(carried: dict[str, Any]) -> None:
    del carried["roles"][0]["required"], carried["roles"][0]["ai_draft"]


def _variant_without_a_default(carried: dict[str, Any]) -> None:
    node = carried["variants"][0]["nodes"][0]
    assert node["equals"] is None
    del node["equals"]


def _whole_number_position(carried: dict[str, Any]) -> None:
    position = carried["variants"][0]["nodes"][0]["position"]
    assert position["x"] == int(position["x"])
    position["x"] = int(position["x"])  # 50 where the stored form says 50.0


def _explicit_empty_pin_in_a_variant(carried: dict[str, Any]) -> None:
    carried["variants"][0]["certified_type"] = None


OTHER_FORMS = [
    _no_description,
    _no_code_prefix,
    _role_without_its_defaults,
    _variant_without_a_default,
    _whole_number_position,
    _explicit_empty_pin_in_a_variant,
]


@pytest.mark.parametrize("pinned", [_pinned_v1, _pinned_v2])
def test_a_pinned_bundle_in_its_one_wire_form_loads_whatever_order_its_keys_are_in(pinned):
    bundle = pinned()
    assert WorkflowBundle.load(bundle.dumps()) == bundle
    wire = json.loads(bundle.dumps())
    assert wire["version"] == (1 if pinned is _pinned_v1 else 2)

    def reordered(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: reordered(value[key]) for key in reversed(list(value))}
        return [reordered(item) for item in value] if isinstance(value, list) else value

    again = WorkflowBundle.load(json.dumps(reordered(wire), indent=2))
    assert again == bundle and again.digest == bundle.digest and again.dumps() == bundle.dumps()


@pytest.mark.parametrize("change", OTHER_FORMS)
@pytest.mark.parametrize("pinned", [_pinned_v1, _pinned_v2])
def test_a_carried_definition_written_any_other_way_is_refused(pinned, change):
    bundle = pinned()
    content = json.loads(bundle.dumps())["content"]
    change(content["certified_type"])
    # The other form names the same definition, with the same pin.
    assert CertifiedType.model_validate(content["certified_type"]).pin() == (
        bundle.content.workflow.certified_type
    )
    assert BundleContent.model_validate(content).model_dump(mode="json") == (
        bundle.content.model_dump(mode="json")
    )
    for recorded in (bundle.digest, digest(content)):
        with pytest.raises(ValueError, match="Invalid workflow bundle"):
            WorkflowBundle.load(_envelope(content, recorded))


def _null_on_the_workflow(content: dict[str, Any]) -> None:
    content["workflow"]["certified_type"] = None


def _null_on_the_content(content: dict[str, Any]) -> None:
    content["certified_type"] = None


def _null_on_both(content: dict[str, Any]) -> None:
    content["workflow"]["certified_type"] = content["certified_type"] = None


@pytest.mark.parametrize("change", [_null_on_the_workflow, _null_on_the_content, _null_on_both])
@pytest.mark.parametrize(
    "unpinned",
    [
        make_bundle,
        lambda: WorkflowBundle.build(pricing_demo.workflow(), pricing_demo.operations()),
        lambda: WorkflowBundle.build(sample_type.workflow(), [sample_type.MODEL]),
    ],
)
def test_a_bundle_with_no_type_cannot_say_so_with_an_empty_entry(unpinned, change):
    bundle = unpinned()
    content = json.loads(bundle.dumps())["content"]
    assert WorkflowBundle.load(_envelope(content, bundle.digest)).digest == bundle.digest
    change(content)
    for recorded in (bundle.digest, digest(content)):
        with pytest.raises(ValueError, match="Invalid workflow bundle"):
            WorkflowBundle.load(_envelope(content, recorded))
    # Content with no digest yet is packed into the one form, so nothing is lost by this.
    assert BundleContent.model_validate(content).model_dump(mode="json") == (
        bundle.content.model_dump(mode="json")
    )


def _release_wire(material: dict[str, Any], recorded: str | None = None) -> str:
    wire = {
        "schema_version": 2 if material["spec"]["schema_version"] == 4 else 1,
        "release": {
            "id": f"rel_{9:024x}",
            "workflow_id": material["spec"]["id"],
            "version": 1,
            "digest": digest(material) if recorded is None else recorded,
            "material": material,
            "created_at": "2026-11-17T00:00:00Z",
        },
    }
    return json.dumps(wire)


def _materials() -> list[dict[str, Any]]:
    supplier = _pinned_v1().content
    return [
        _material(),
        {
            "spec": supplier.workflow.model_dump(mode="json"),
            "operations": {op.id: op.model_dump(mode="json") for op in supplier.operations},
            "team": "lab",
            "certified_type": type_tests._supplier_type().document(),
        },
    ]


@pytest.mark.parametrize("change", OTHER_FORMS)
@pytest.mark.parametrize("which", [0, 1])
def test_a_release_keeps_the_same_one_wire_form_for_its_carried_definition(which, change):
    material = _materials()[which]
    canonical = digest(material)
    assert ReleaseContract.load(_release_wire(material)).release.digest == canonical
    change(material["certified_type"])
    for recorded in (canonical, digest(material)):
        with pytest.raises(ValueError, match="Invalid release contract"):
            ReleaseContract.load(_release_wire(material, recorded))


@pytest.mark.parametrize("level", ["spec", "material", "both"])
@pytest.mark.parametrize("schema_version", [3, 4])
def test_a_release_with_no_type_cannot_say_so_with_an_empty_entry(schema_version, level):
    spec = make_bundle().content.workflow if schema_version == 3 else sample_type.workflow()
    operations = make_bundle().content.operations if schema_version == 3 else [sample_type.MODEL]
    material = ReleaseMaterial(
        spec=spec, operations={op.id: op for op in operations}, team="lab"
    ).model_dump(mode="json")
    canonical = digest(material)
    assert ReleaseContract.load(_release_wire(material)).release.digest == canonical
    if level in ("spec", "both"):
        material["spec"]["certified_type"] = None
    if level in ("material", "both"):
        material["certified_type"] = None
    for recorded in (canonical, digest(material)):
        with pytest.raises(ValueError, match="Invalid release contract"):
            ReleaseContract.load(_release_wire(material, recorded))
