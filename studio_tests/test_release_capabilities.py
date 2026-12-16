"""Resolve a reviewed protocol from a verified release, including pre-correction pins."""

from dataclasses import replace

import pytest
from workflow_studio_sdk.certified_types import CertifiedType, TypeUnavailable
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, digest
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_sdk.validation import projection_fields
from workflow_studio_server import type_packs, type_summary

# Frozen canonical digests at 8fd9cc2e, before adding the projection declaration.
HISTORICAL = {
    2: "bcee9fa25570dec0f5f5fceaf2ef5a889c4b38d060794b96858e870578f09f0a",
    3: "d15e57f4c5c6a942ffc6a1a77596368fc1267a4dfda6721c14a63e4f3a46c586",
}
OLD_SUMMARY = "9fe04cca2811cdb169f854b42a59c152e1eb6bd4c8990c8dd807715737fa2292"


def _contract(pack, *, kind=None, rename=False, changed_operation=False):
    kind = kind or pack.descriptor
    spec = kind.templates()[0]
    spec.certified_type = kind.pin()
    if rename:
        saved = next(node for node in spec.nodes if node.kind == "publish")
        for edge in spec.edges:
            if edge.target == saved.id:
                edge.target = "renamed"
        saved.id = "renamed"
    used = {node.operation for node in spec.nodes}
    ops = {op.id: op.model_copy(deep=True) for op in pack.operations if op.id in used}
    if changed_operation:
        next(iter(ops.values())).label = "Changed"
    material = ReleaseMaterial(spec=spec, operations=ops, team="lab", certified_type=kind)
    return ReleaseContract(
        schema_version=2 if spec.schema_version == 4 else 1,
        release=ReleaseRecord(
            id="rel_" + "a" * 24,
            workflow_id=spec.id,
            version=19,
            digest=digest(material),
            material=material,
            created_at="2026-12-01T00:00:00Z",
        ),
    )


@pytest.mark.parametrize("version", [2, 3])
def test_old_pins_preserve_original_bytes_but_cannot_export_or_confirm_again(version):
    pack = type_packs.get("pricing-review", version)
    document = pack.descriptor.document()
    document.pop("capabilities", None)
    historical = CertifiedType.model_validate(document)
    contract = _contract(pack, kind=historical)
    before = contract.dumps()
    assert contract.release.digest == HISTORICAL[version]
    assert ReleaseContract.load(before).dumps() == before
    assert historical.pin() != pack.descriptor.pin()
    from workflow_studio_sdk import capabilities

    resolved = capabilities.for_release(contract)
    assert resolved.admission_mode == "pricing"
    assert not resolved.caller_targets and "summary" in resolved.export_blocker
    with pytest.raises(ValueError, match="summary"):
        resolved.require_target("python")
    with pytest.raises(ValueError, match="summary"):
        contract.bundle()
    old = type_packs.for_frozen(historical)
    assert old.descriptor.pin() == historical.pin()
    assert old.capabilities.export_blocker
    assert type_packs.pinned(historical.pin()) is None
    with pytest.raises(TypeUnavailable):
        type_packs.for_workflow(contract.release.material.spec)
    current = _contract(pack).release.material
    summary = type_summary.summarize(current.spec, current.operations, pack)
    assert summary.digest != OLD_SUMMARY
    assert contract.dumps() == before


@pytest.mark.parametrize("version", [2, 3])
def test_pack_and_generators_agree_on_the_frozen_variant_and_result(version):
    from workflow_studio_sdk import capabilities

    pack = type_packs.get("pricing-review", version)
    contract = _contract(pack, rename=True)
    for source in (
        contract,
        contract.release,
        contract.model_dump(),
        contract.release.model_dump(),
    ):
        result = capabilities.for_release(source)
        assert result.admission_mode == "pricing"
        assert result.scope == "division" and result.scope_resolver == "agreement.division"
        assert result.reviewer == "independent-of-requester-and-raiser"
        assert result.result_projection == "pricing-approved-v1"
        assert result.export_blocker is None
        assert set(result.variants) == {
            (),
            ("extract",),
            ("summarise",),
            ("extract", "summarise"),
        }
        assert result.roles["save"].node_id == "renamed"
        assert result.roles["review"].ports == ("approved",)
        assert "route" in result.roles["check"].outputs
        assert "request_id" in result.roles["read-request"].inputs
        assert list(result.result_fields) == ["renamed"]
        assert result.result_schema["required"] == [f.name for f in result.result_fields["renamed"]]
        assert result.result_schema["additionalProperties"] is False
        assert result.result_schema["properties"]["resubmission"]["type"] == "integer"
        nested = next(f for f in result.result_fields["renamed"] if f.name == "findings")
        assert [p.name for p in nested.items.properties] == ["rule_version", "label"]
        assert nested.items.properties[1].enum == ["source", "AI-assisted"]
        for language in ("python", "typescript"):
            for application in (True, False):
                result.require_target(language, application=application)
        with pytest.raises(ValueError):
            result.require_target("other")
    assert pack.capabilities.admission_mode == "pricing"
    assert pack.record_scope({"division": "SYN-MERCURY"}) == "SYN-MERCURY"
    for bad in ({}, {"division": 2}, {"division": "*"}, {"division": ""}):
        with pytest.raises(ValueError):
            pack.record_scope(bad)
    assert capabilities.for_bundle(contract.bundle()).result_fields == result.result_fields
    nested.items.properties.clear()
    assert capabilities.for_release(contract).result_fields != result.result_fields


@pytest.mark.parametrize("changes", [{"label": "Different"}, {"version": 4}])
def test_rehashing_an_unknown_pricing_definition_does_not_install_a_protocol(changes):
    pack = type_packs.get("pricing-review", 2)
    changed = pack.descriptor.model_copy(update=changes)
    with pytest.raises(KeyError):
        type_packs.for_frozen(changed)
    with pytest.raises(ValueError):
        type_packs.check(replace(pack, descriptor=changed))
    from workflow_studio_sdk import capabilities

    contract = _contract(pack, kind=changed)
    with pytest.raises(TypeUnavailable):
        capabilities.for_release(contract)
    with pytest.raises(TypeUnavailable):
        contract.bundle()


def test_a_future_version_cannot_silently_use_the_default():
    with pytest.raises(KeyError):
        type_packs.for_kind("pricing-review", 4)


def test_missing_or_mismatched_capability_and_release_material_fail_closed():
    from workflow_studio_sdk import capabilities

    pack = type_packs.get("pricing-review", 3)
    with pytest.raises(ValueError):
        pack.descriptor.model_copy(update={"capabilities": None})
    with pytest.raises(ValueError):
        capabilities.for_release(_contract(pack, changed_operation=True))
    contract = _contract(pack)
    contract.release.material.spec.name = "Unverified"
    with pytest.raises(ValueError):
        capabilities.for_release(contract)
    with pytest.raises(ValueError):
        capabilities.for_release(contract.release)


@pytest.mark.parametrize("type_id", ["supplier-onboarding", "sales-movers-review"])
def test_generic_results_still_come_from_the_actual_pinned_bindings(type_id):
    from workflow_studio_sdk import capabilities

    pack = type_packs.get(type_id)
    contract = _contract(pack)
    resolved = capabilities.for_release(contract)
    assert resolved.admission_mode == "generic" and resolved.scope is None
    assert type_packs.for_frozen(pack.descriptor) is pack
    material = contract.release.material
    spec = material.spec
    assert resolved.result_fields == {
        n.id: projection_fields(spec, material.operations, n)
        for n in spec.nodes
        if n.kind == "publish"
    }


def test_reusing_generic_hooks_requires_the_same_definition_apart_from_version(monkeypatch):
    original = type_packs.get("supplier-onboarding")
    newer = replace(original, descriptor=original.descriptor.model_copy(update={"version": 2}))
    monkeypatch.setattr(
        type_packs, "_registry", lambda: ((newer,), {newer.descriptor.pin(): newer})
    )
    assert type_packs.for_frozen(original.descriptor) is newer
    with pytest.raises(KeyError):
        type_packs.for_frozen(original.descriptor.model_copy(update={"label": "Not this type"}))


def test_schema_records_route_and_level_pairs_and_fixed_roles():
    from workflow_studio_sdk import capabilities
    from workflow_studio_server.pricing_v2 import guideline, pack

    pricing = type_packs.get("pricing-review", 2)
    material = _contract(pricing).release.material
    assert type_summary.summarize(material.spec, material.operations) == type_summary.summarize(
        material.spec, material.operations, pricing
    )
    result = capabilities.for_release(_contract(pricing))
    assert set(result.roles) == {step.id for step in pack.STEPS}
    assert result.roles["request"].node_id is result.roles["in-flight"].node_id is None
    assert {
        pair["properties"]["route"]["const"]: pair["properties"]["approval_level"]["const"]
        for pair in result.result_schema["oneOf"]
    } == guideline.APPROVAL_LEVELS
    assert digest(result.result_schema) == pricing.descriptor.capabilities.result_digest


def test_invalid_material_errors_do_not_echo_document_content():
    from workflow_studio_sdk import capabilities

    with pytest.raises(ValueError) as error:
        capabilities.for_release({"id": "private-example"})
    assert "private-example" not in str(error.value)
    contract = _contract(type_packs.get("pricing-review", 2))
    content = contract.bundle()
    content.workflow.example_input = {"request_id": {"private-example": True}}
    with pytest.raises(ValueError) as error:
        capabilities.for_bundle(content)
    assert "private-example" not in str(error.value)
