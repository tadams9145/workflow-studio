"""The server applies a certified type by reading it, never by a workflow's ID."""

import inspect
from contextlib import closing
from dataclasses import replace

import pytest
from workflow_studio_sdk import validation as sdk_validation
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.logic_contract import FrozenLogic
from workflow_studio_server import custom_logic, pricing_demo, pricing_validation, type_packs
from workflow_studio_server import validation as server_validation
from workflow_studio_server.contracts import Denied, Operation
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.packs import pricing as pricing_pack
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests import sample_type
from studio_tests import test_pricing_validation as pricing_tests


def _dumped(issues):
    return [issue.model_dump() for issue in issues]


def test_the_server_check_is_the_sdk_check_with_the_same_signature():
    server = inspect.signature(server_validation.validate)
    assert server == inspect.signature(sdk_validation.validate)
    model = pricing_tests.CATALOG["model.summary.v1"]
    plain = model.model_copy(update={"connection": "snowflake-fixture"})
    catalog = {**pricing_tests.CATALOG, model.id: plain}
    spec = pricing_demo.workflow()
    # The server once left this to the release pin; it now answers as the SDK does.
    found = server_validation.validate(spec, catalog)
    assert _dumped(found) == _dumped(sdk_validation.validate(spec, catalog))
    assert [issue.code for issue in found] == ["pricing_part_origin"]


def test_the_server_check_applies_the_types_and_rule_approvals_it_is_given():
    spec = sample_type.workflow(version=2).model_copy(
        update={"certified_type": sample_type.TYPE.pin()}
    )
    catalog = {sample_type.MODEL.id: sample_type.MODEL}
    unknown = server_validation.validate(spec, catalog)
    assert [issue.code for issue in unknown] == ["certified_type_unavailable"]
    approved = {(sample_type.RULE_ID, 1): sample_type.rule(1).digest}
    found = server_validation.validate(
        spec, catalog, types=[sample_type.TYPE], approved_rules=approved
    )
    assert [issue.code for issue in found] == ["rule_unapproved"]
    assert server_validation.validate(spec, catalog, types=[sample_type.TYPE]) == []


def test_the_pricing_pack_reads_its_wording_from_the_pricing_tables():
    roles = {role.role: role for role in pricing_pack.DESCRIPTOR.roles}
    assert {name: role.label for name, role in roles.items()} == pricing_validation._PLAIN
    assert {name: role.node for name, role in roles.items()} == pricing_validation._BLUEPRINT_IDS
    assert {name: role.connect for name, role in roles.items()} == pricing_validation._CONNECT
    assert {
        name: role.draft_use for name, role in roles.items()
    } == pricing_validation._DRAFT_TARGET
    assert type_packs.get("pricing-review").descriptor is pricing_pack.DESCRIPTOR


def _moved_on_pricing():
    """The pricing pack after an edit the SDK's shipped copy has not caught up with."""
    pack = type_packs.get("pricing-review")
    data = pack.descriptor.document()
    for variant in data["variants"]:
        variant["inputs"].append({"name": "note", "type": "string", "required": False})
    return replace(pack, descriptor=CertifiedType.model_validate(data))


def test_a_pack_is_checked_against_its_own_definition_not_the_shipped_copy():
    moved = _moved_on_pricing()
    assert moved.descriptor.pin() != type_packs.get("pricing-review").descriptor.pin()
    type_packs.check(moved)
    type_packs.check(sample_type.PACK)


def test_loading_a_reserving_pack_that_differs_from_the_shipped_one_names_the_script(
    monkeypatch,
):
    monkeypatch.setattr(pricing_pack, "PACK", _moved_on_pricing())
    with pytest.raises(ValueError) as refused:
        type_packs._registry.__wrapped__()
    message = str(refused.value)
    assert "scripts/build_certified_types.py" in message and message.count(".") == 2


@pytest.fixture
def seeded(tmp_path):
    with closing(Studio(tmp_path / "packs.sqlite", key_provider=disposable_store_key())) as studio:
        seed_demo(studio, "lab")
        yield studio


def _installed(studio):
    operation = studio.get("operation", sample_type.MODEL.id, "lab")
    owner = studio.get("operation_governance", sample_type.MODEL.id, "lab")
    return operation["status"], owner["registered_by"], owner.get("approved_by")


def test_installing_a_pack_registers_and_approves_its_parts_as_two_people(seeded):
    type_packs.install(
        seeded, "lab", sample_type.PACK, author="developer", approver="release-owner"
    )
    assert _installed(seeded) == ("approved", "developer", "release-owner")
    rule = sample_type.rule(1)
    assert custom_logic.approved_rules(seeded, "lab")[(rule.id, rule.version)] == rule.digest
    with seeded.lock:
        before = set(seeded.db.execute("SELECT kind, id, digest FROM documents").fetchall())
    type_packs.install(
        seeded, "lab", sample_type.PACK, author="developer", approver="release-owner"
    )
    with seeded.lock:
        after = set(seeded.db.execute("SELECT kind, id, digest FROM documents").fetchall())
    assert after == before


def test_installing_a_pack_refuses_one_person_in_both_roles(seeded):
    with pytest.raises(Denied) as refused:
        type_packs.install(
            seeded, "lab", sample_type.PACK, author="developer", approver="developer"
        )
    assert refused.value.code == "independent_approver_required"
    assert seeded.get("operation", sample_type.MODEL.id, "lab", required=False) is None


def test_installing_a_pack_refuses_a_part_already_present_with_other_content(seeded):
    other = sample_type.MODEL.model_copy(update={"label": "Another brief"})
    seeded.register("lab", Operation.model_validate(other.model_dump()), actor="developer")
    with pytest.raises(Denied) as refused:
        type_packs.install(
            seeded, "lab", sample_type.PACK, author="developer", approver="release-owner"
        )
    assert refused.value.code == "operation_exists"


def test_installing_a_pack_refuses_a_rule_version_already_present_with_other_content(seeded):
    second = sample_type.rule(2)
    clash = FrozenLogic.model_validate({**second.model_dump(), "version": 1})
    custom_logic.install_version(seeded, "lab", clash, author="developer", approver="release-owner")
    with pytest.raises(Denied) as refused:
        type_packs.install(
            seeded, "lab", sample_type.PACK, author="developer", approver="release-owner"
        )
    assert refused.value.code == "logic_conflict"


def test_the_demo_seeds_the_pricing_pack_with_the_identities_it_always_used(seeded):
    for operation in type_packs.get("pricing-review").operations:
        owner = seeded.get("operation_governance", operation.id, "lab")
        assert seeded.get("operation", operation.id, "lab")["status"] == "approved"
        assert owner["approved_by"] == "release-owner"
