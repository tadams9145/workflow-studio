"""Deterministic boundary checks without opening sockets or running processes."""

from io import BytesIO

import pytest
from workflow_studio_sdk import ReleaseContract, Workflow, WorkflowBundle
from workflow_studio_sdk.consumer_lock import load_consumer_lock
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, digest, encoded
from workflow_studio_sdk.logic_contract import validate_case_batch, validate_definition_shape
from workflow_studio_server.logic_engine import evaluate_definition, parse_expression
from workflow_studio_server.server import _BodyError, _request_body
from workflow_studio_server.strict_json import check_depth

from scripts.verify_logic_limits import KIB, MIB, logic_definition, workflow_spec


def test_loopback_defers_body_reads_until_framing_is_accepted():
    payload = BytesIO(b"test")
    for lengths, transfer in [(["1", "1"], []), (["1"], ["chunked"]), ([], ["gzip", "chunked"])]:
        with pytest.raises(_BodyError) as failure:
            _request_body(payload, lengths, transfer, 4)
        assert failure.value.status == 400
        assert payload.tell() == 0

    with pytest.raises(_BodyError) as failure:
        _request_body(payload, ["5"], [], 4)
    assert failure.value.status == 413
    assert payload.tell() == 0
    assert _request_body(payload, ["4"], [], 4) == b"test"

    framed = BytesIO(b"2\r\nte\r\n3\r\nXXX\r\n0\r\n\r\n")
    with pytest.raises(_BodyError) as failure:
        _request_body(framed, [], ["chunked"], 4)
    assert failure.value.status == 413
    assert framed.read() == b"XXX\r\n0\r\n\r\n"


def test_json_depth_ceiling_ignores_quoted_delimiters():
    check_depth("[" * 64 + '"literal []{}\\""' + "]" * 64)
    with pytest.raises(ValueError, match="json_depth"):
        check_depth("[" * 65 + "0" + "]" * 65)


def base_rule():
    return logic_definition(1024, fill="a")


def literal(clause, value, kind="integer"):
    return {"id": clause, "op": "literal", "type": kind, "value": value}


def test_ast_node_count_at_and_over():
    rule = base_rule()
    rule["cases"] = []
    rule["output_fields"] = [{"name": "answer", "type": "string"}]
    args = [literal(f"term-{i}", "x", "string") for i in range(511)]
    rule["outputs"]["answer"] = {"id": "concat", "op": "concat", "args": args}
    assert evaluate_definition(rule, {})["outputs"] == {"answer": "x" * 511}
    args.append(literal("overflow", "x", "string"))
    with pytest.raises(ValueError, match="depth limit"):
        validate_definition_shape(rule)


def test_ast_depth_at_and_over():
    rule = base_rule()
    rule["cases"] = []
    result = literal("initial", 0)

    def add(i, arg):
        return {"id": f"add-{i}", "op": "add", "args": [arg, literal(f"increment-{i}", 1)]}

    for i in range(15):
        result = add(i, result)
    rule["outputs"]["answer"] = result
    assert evaluate_definition(rule, {})["outputs"] == {"answer": 15}
    rule["outputs"]["answer"] = add(15, result)
    with pytest.raises(ValueError, match="depth limit"):
        validate_definition_shape(rule)


def test_table_rows_at_and_over():
    rule = base_rule()
    rule["cases"] = []
    rule["outputs"] = {}
    rows = [
        {
            "id": f"r-{i}",
            "when": literal(f"when-{i}", i == 49, "boolean"),
            "outputs": {"answer": literal(f"out-{i}", i)},
        }
        for i in range(50)
    ]
    rule["table"] = {"rows": rows, "otherwise": {"answer": literal("else", -1)}}
    assert evaluate_definition(rule, {})["outputs"] == {"answer": 49}
    rows.append(
        {
            "id": "extra-row",
            "when": literal("extra-condition", False, "boolean"),
            "outputs": {"answer": literal("extra-answer", -1)},
        }
    )
    with pytest.raises(ValueError, match="collection"):
        validate_definition_shape(rule)


def test_case_count_and_payload_canonical_bytes_at_and_over():
    rule = base_rule()
    cases = [{**rule["cases"][0], "id": f"case-{i}"} for i in range(100)]
    validate_case_batch(cases, rule)
    with pytest.raises(ValueError, match="collection"):
        validate_case_batch([*cases, {**cases[0], "id": "extra"}], rule)

    payload = {"notes": [""] * 8}
    # Each non-ASCII character expands from two raw bytes to six canonical bytes.
    count, tail = divmod(16000 - len(encoded(payload)), 6)
    for i in range(len(payload["notes"])):
        payload["notes"][i] = "é" * min(count, 1000)
        count -= min(count, 1000)
    payload["notes"][-1] += "x" * tail
    assert len(encoded(payload)) == 16000
    assert evaluate_definition(rule, payload)["outputs"] == {"answer": 3}
    payload["notes"][-1] += "x"
    result = evaluate_definition(rule, payload)
    assert result["kind"] == "input_error" and result["code"] == "invalid_input"


def test_operation_count_at_and_over():
    rule = base_rule()
    rule["inputs"][0]["required"] = True
    padding = ",".join(['""'] * 294)
    rule["derived"] = [
        {
            "id": "mapping",
            "name": "mapped",
            "expr": parse_expression(
                'map(notes,map(notes,to_decimal(length(concat(""))),"inner"),"outer")',
                id_prefix="mapping",
            ),
        },
        {
            "id": "padding",
            "name": "padded",
            "expr": parse_expression(f"concat({padding})", id_prefix="padding"),
        },
    ]
    result = evaluate_definition(rule, {"notes": ["x"] * 49})
    assert result["outputs"] == {"answer": 3}
    assert result["budget"] == {"operations": 10_000}
    rule["outputs"]["answer"] = parse_expression('length("")', id_prefix="out")
    result = evaluate_definition(rule, {"notes": ["x"] * 49})
    assert result["kind"] == "evaluation_error" and result["code"] == "budget_exceeded"
    assert result["budget"] == {"operations": 10_000}


def frozen_rule(label, size):
    rule = logic_definition(size, identifier=label, fill="a")
    return {"id": label, "version": 1, "digest": digest(rule), "definition": rule}


def release_record(workflow, version):
    material = ReleaseMaterial(spec=workflow, operations={}, team="lab")
    return ReleaseRecord(
        id=f"rel_{version:024x}",
        workflow_id=workflow.id,
        version=1,
        digest=digest(material),
        material=material,
        created_at="2026-11-17T00:00:00Z",
    )


@pytest.fixture(scope="module")
def largest():
    """The most one workflow can hold: 19 rules at the size limit and a publish block fill the
    20 blocks. No workflow embeds another (BU-06), so no artifact carries more rules."""
    rules = [frozen_rule(f"full-{i}", 256 * KIB) for i in range(19)]
    return Workflow.model_validate(workflow_spec("largest", rules))


def padded(text, size):
    """The same document with spaces before its closing brace, at exactly ``size`` bytes."""
    return text[:-1] + b" " * (size - len(text)) + b"}"


def test_bundle_canonical_artifact_at_and_over(largest):
    bundle = WorkflowBundle.build(largest, [])
    text = bundle.dumps().encode()
    # The canonical form of the largest workflow stays under the ceiling; the ceiling holds for
    # any text that is loaded.
    assert len(text) < 8 * MIB
    assert WorkflowBundle.load(padded(text, 8 * MIB)).digest == bundle.digest
    with pytest.raises(ValueError, match="Invalid workflow bundle"):
        WorkflowBundle.load(padded(text, 8 * MIB + 1))


def test_release_contract_canonical_artifact_and_manifest_at_and_over(largest):
    accepted = ReleaseContract(schema_version=2, release=release_record(largest, 3))
    text = accepted.dumps().encode()
    assert len(text) < 8 * MIB
    loaded = ReleaseContract.load(padded(text, 8 * MIB))
    assert loaded.release.digest == accepted.release.digest
    with pytest.raises(ValueError, match="Invalid release contract"):
        ReleaseContract.load(padded(text, 8 * MIB + 1))

    manifest = accepted.manifest("0.10.0")
    assert len(manifest["logic_digests"]) == 19
    maximum = encoded(manifest).ljust(256 * KIB)
    assert load_consumer_lock(maximum) == manifest
    with pytest.raises(ValueError, match="Invalid consumer lock manifest"):
        load_consumer_lock(maximum + " ")
