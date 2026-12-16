"""Pricing review versions 2 and 3 are type versions of their own; version 1 is unchanged.

Version 3 is version 2 with its extraction made by the broker service: the one operation each
approves for extraction is the difference, so each is certified on its own."""

import pytest
from workflow_studio_server import type_packs
from workflow_studio_server.contracts import digest
from workflow_studio_server.pricing_v2 import pack


def test_version_1_stays_the_default_and_versions_2_and_3_are_offered_beside_it():
    assert type_packs.get("pricing-review").descriptor.version == 1
    assert type_packs.get("pricing-review", 2).descriptor.version == 2
    assert type_packs.get("pricing-review", 3).descriptor.version == 3
    offered = sorted(
        p.descriptor.version for p in type_packs.packs() if p.descriptor.id == "pricing-review"
    )
    assert offered == [1, 2, 3]
    with pytest.raises(KeyError):
        type_packs.get("pricing-review", 4)


def test_version_3_differs_from_version_2_only_in_the_extraction_it_approves():
    from workflow_studio_server.broker.attachment_operations import EXTRACT_REF

    two, three = pack.document(2), pack.document(3)
    assert {k: v for k, v in two.items() if k not in ("version", "operations")} == {
        k: v for k, v in three.items() if k not in ("version", "operations")
    }
    assert two["operations"][pack.SUMMARY] == three["operations"][pack.SUMMARY]
    assert two["operations"][pack.EXTRACT] == pack.OPERATION_DIGESTS[pack.EXTRACT]
    assert (
        three["operations"][pack.EXTRACT] == EXTRACT_REF.digest != two["operations"][pack.EXTRACT]
    )
    v2, v3 = (type_packs.get("pricing-review", n) for n in (2, 3))
    assert v2.operations == v3.operations and v2.cases == v3.cases and v2.rules == v3.rules
    assert v2.descriptor.pin().digest != v3.descriptor.pin().digest


def test_both_pricing_versions_are_registered_with_their_digests():
    versions = {v.version: v for v in type_packs.type_versions("pricing-review")}
    assert sorted(versions) == [1, 2, 3]
    assert all(item.offered for item in versions.values())
    for number, item in versions.items():
        kind = type_packs.get("pricing-review", number).descriptor
        assert item.digest == digest(kind.document())
    assert type_packs.type_version("pricing-review", 2) == versions[2]


def test_version_2_reserves_no_workflow_id_and_names_its_parts():
    document = pack.document()
    assert document["id"] == "pricing-review" and document["version"] == 2
    assert document["reserved_workflow_ids"] == []
    assert set(document["operations"]) == {pack.EXTRACT, pack.SUMMARY}
    assert document["outcome_routes"] == pack.OUTCOME_ROUTES
    assert [step["id"] for step in document["steps"]] == [step.id for step in pack.STEPS]


def test_an_unknown_type_version_is_refused():
    with pytest.raises(KeyError):
        type_packs.type_version("pricing-review", 4)
    with pytest.raises(KeyError):
        type_packs.type_version("no-such-type", 1)


def test_supplier_onboarding_keeps_its_one_version():
    assert [v.version for v in type_packs.type_versions("supplier-onboarding")] == [
        type_packs.get("supplier-onboarding").descriptor.version
    ]
