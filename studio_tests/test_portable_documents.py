"""What the SDK holds a certified type and its carrier to so that every client reads them alike.

A definition, and a bundle or a release that carries one, holds no number outside the range
every client reads exactly. A condition value is compared as the engine compares it: 1 and
1.0 are one number, and a boolean equals only the same boolean. A document that carries no
type is read exactly as it was before.
"""

import json
import math
from typing import Any

import pytest
from workflow_studio_sdk import ReleaseContract, WorkflowBundle
from workflow_studio_sdk import certified_types as types
from workflow_studio_sdk.bundles import BundleContent
from workflow_studio_sdk.certified_types import CertifiedType, portable
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, Workflow, digest, encoded

from examples.supplier_approval.build_bundle import make_bundle
from scripts import build_type_parity as table
from studio_tests import test_certified_types as type_tests

LARGEST = 2**53 - 1
# The last two are whole numbers too long for any fraction to hold.
OUT_OF_RANGE = [2**53, -(2**53), 2**53 + 1, 2**63, 1e16, -1e16, 1.5e300, 10**309, -(10**309)]
NAMED = ["2^53", "-2^53", "2^53+1", "2^63", "1e16", "-1e16", "1.5e300", "10^309", "-10^309"]
GATE = table._gate_type()
LOOKUP = {"score.lookup.v1": table._score_lookup("integer", 1)}


def test_a_number_every_client_reads_exactly_is_within_two_to_the_53rd():
    for value in (0, 1, -1, 1.5, LARGEST, -LARGEST, float(LARGEST), True, False, None, "9" * 30):
        portable(value)
        portable({"a": [value, {"b": [[value]]}]})
    for value in (*OUT_OF_RANGE, math.inf, -math.inf, math.nan):
        for holder in (value, [value], {"a": value}, {"a": [1, {"b": [[value]]}]}):
            with pytest.raises(ValueError, match="outside the portable JSON range"):
                portable(holder)


def _definition(equals: Any) -> dict[str, Any]:
    """The gate type with this value in the graph that has its optional condition."""
    definition = GATE.document()
    table._node(definition["variants"][0], id="gate")["equals"] = equals
    return definition


@pytest.mark.parametrize("value", OUT_OF_RANGE, ids=NAMED)
def test_a_definition_holds_no_number_outside_that_range(value):
    # The condition reads an operation the definition cannot see, so nothing else has
    # held the value it compares with to the range.
    with pytest.raises(ValueError, match="outside the portable JSON range"):
        CertifiedType.model_validate(_definition(value))
    for kept in (LARGEST, -LARGEST, 1.5, "text", True):
        assert CertifiedType.model_validate(_definition(kept)).pin().digest == digest(
            _definition(kept)
        )


def _supplier(pinned: bool, amount: Any) -> dict[str, Any]:
    kind = type_tests._supplier_type()
    workflow = make_bundle().content.workflow.model_dump(mode="json")
    scenario = {
        "name": "expects",
        "inputs": workflow["example_input"],
        "status": "completed",
        "expected_fields": {"amount": [amount]},
    }
    content = {
        "workflow": workflow,
        "operations": [op.model_dump(mode="json") for op in make_bundle().content.operations],
        "tests": [scenario],
    }
    if pinned:
        workflow["certified_type"] = kind.pin().model_dump()
        content["certified_type"] = kind.document()
    return content


@pytest.mark.parametrize("value", OUT_OF_RANGE, ids=NAMED)
def test_a_bundle_that_carries_a_type_expects_no_number_outside_that_range(value):
    with pytest.raises(ValueError, match="outside the portable JSON range"):
        BundleContent.model_validate(_supplier(True, value))
    content = _supplier(True, value)
    wire = {"format": "workflow-studio.bundle", "version": 1, "content": content}
    with pytest.raises(ValueError, match="Invalid workflow bundle"):
        WorkflowBundle.load(json.dumps({**wire, "digest": digest(content)}))
    # A bundle with no type is read as it always was.
    plain = _supplier(False, value)
    kept = BundleContent.model_validate(plain)
    assert kept.tests[0].expected_fields == {"amount": [value]}
    assert WorkflowBundle.load(json.dumps({**wire, "content": plain, "digest": digest(kept)}))


def test_a_bundle_that_carries_a_type_may_expect_the_largest_such_number():
    for value in (LARGEST, -LARGEST, 0.5):
        assert BundleContent.model_validate(_supplier(True, value)).certified_type is not None


def _release(pinned: bool, version: int) -> str:
    content = _supplier(pinned, 1)
    material = {
        "spec": content["workflow"],
        "operations": {operation["id"]: operation for operation in content["operations"]},
        "team": "lab",
        **({"certified_type": content["certified_type"]} if pinned else {}),
    }
    record = {
        "id": f"rel_{7:024x}",
        "workflow_id": content["workflow"]["id"],
        "version": version,
        "digest": digest(material),
        "material": material,
        "created_at": "2026-11-17T00:00:00Z",
    }
    return json.dumps({"schema_version": 1, "release": record})


@pytest.mark.parametrize("version", [2**53, 2**53 + 1, 2**63])
def test_a_release_that_carries_a_type_has_a_version_every_client_reads(version):
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load(_release(True, version))
    wire = json.loads(_release(True, version))["release"]
    with pytest.raises(ValueError, match="outside the portable JSON range"):
        ReleaseRecord.model_validate(wire)
    assert ReleaseContract.load(_release(True, LARGEST)).release.version == LARGEST
    # A release with no type is read as it always was.
    assert ReleaseContract.load(_release(False, version)).release.version == version
    assert ReleaseMaterial.model_validate(wire["material"]).certified_type is not None


def _gate(equals: Any, kind: str, score: Any) -> list[str]:
    """The refusal codes for a gate whose condition compares with this value."""
    spec = Workflow.model_validate({**table._gate(equals, [1, 2]), "certified_type": None})
    lookup = table._score_lookup(kind, score)
    assert encoded(spec)  # the workflow itself is well formed
    return [issue.code for issue in types.structure(spec, GATE)] + [
        issue.code
        for issue in types.check_parts(GATE, {lookup["id"]: types.Operation.model_validate(lookup)})
    ]


def test_a_condition_value_is_compared_as_the_engine_compares_it():
    assert _gate(1, "integer", 1) == []
    assert _gate(1.0, "number", 1.0) == []  # one number, written two ways
    assert _gate(True, "boolean", True) == ["type_block_settings"]  # true is not 1
    assert _gate(2, "integer", 2) == ["type_block_settings"]
    assert _gate("1", "string", "1") == ["type_block_settings"]

    yes = table._gate_type(True)
    for equals, expected in (
        (True, []),
        (1, ["type_block_settings"]),
        (1.0, ["type_block_settings"]),
    ):
        spec = Workflow.model_validate(table._gate(equals, [1, 2]))
        assert [issue.code for issue in types.structure(spec, yes)] == expected
    zero = table._gate_type(0)
    for equals, expected in ((0, []), (0.0, []), (False, ["type_block_settings"])):
        spec = Workflow.model_validate(table._gate(equals, [1, 2]))
        assert [issue.code for issue in types.structure(spec, zero)] == expected


def test_the_same_request_fields_are_compared_with_no_looser_rule():
    # A request field's values are held to its type when it is read, so the only two
    # written forms that can meet here are a whole number with and without a fraction.
    for levels, expected in (([1, 2], []), ([1.0, 2.0], []), ([1, 3], ["type_inputs"])):
        spec = Workflow.model_validate(table._gate(1, levels))
        assert [issue.code for issue in types.structure(spec, GATE)] == expected
    with pytest.raises(ValueError):
        Workflow.model_validate(table._gate(1, [True, 2]))
    assert LOOKUP["score.lookup.v1"]["outputs"][0]["type"] == "integer"
