"""Qualify a generic certified pack offline. Report schema, versions and case names only."""

import argparse
import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from workflow_studio_sdk import Scenario, WorkflowBundle
from workflow_studio_sdk.contracts import FieldSpec, Operation, Workflow, fields_map
from workflow_studio_sdk.starter import STARTER_BUNDLE, STARTER_REVIEW_CASES
from workflow_studio_sdk.testkit import ReviewCase, ReviewSuite
from workflow_studio_sdk.validation import projection_fields

from . import type_case_runner, type_packs
from .contracts import Denied
from .type_packs import TypePack


def _variants(pack: TypePack) -> list[tuple[Workflow, list[Operation]]]:
    kind = pack.descriptor
    variants = []
    for spec in kind.templates():
        used = {node.operation for node in spec.nodes if node.operation}
        variants.append(
            (
                spec.model_copy(update={"certified_type": kind.pin()}),
                [op for op in pack.operations if op.id in used],
            )
        )
    return variants


def _check_observations(pack: TypePack, result: list[FieldSpec]) -> None:
    for field in pack.observed:
        schema = fields_map(result).get(field.path[0])
        for part in field.path[1:]:
            if schema is None or schema.type != "object":
                raise ValueError("An observed path is absent from the reviewed result.")
            schema = fields_map(schema.properties).get(part)
        if schema is None or schema.type != "string":
            raise ValueError("An observed value must be a reviewed string.")
        if schema.enum and any(choice.value not in schema.enum for choice in field.choices):
            raise ValueError("The observed choices must be possible in the result.")


def describe(pack: TypePack) -> dict[str, Any]:
    """Resolve a portable pack's declarations from the same bindings as the clients."""
    type_packs.check(pack)
    if pack.policy.admission != "generic" or not type_packs.can_freeze_case_inputs(pack):
        raise ValueError("This pack needs its installed domain qualification.")
    if any(not case.expected for case in pack.cases):
        raise ValueError("Each case must check a business observation.")
    result = None
    for spec, operations in _variants(pack):
        save = next(node for node in spec.nodes if node.kind == "publish")
        projected = projection_fields(spec, {op.id: op for op in operations}, save)
        if result is not None and result != projected:
            raise ValueError("The variants must agree on the approved result schema.")
        _check_observations(pack, projected)
        result = projected
    assert result is not None
    return {
        "pin": pack.descriptor.pin().model_dump(),
        **asdict(pack.policy),
        "observations": {field.name: field.path for field in pack.observed},
        "conditions": [
            {"id": rule.id, "version": rule.version, "digest": rule.digest} for rule in pack.rules
        ],
        "branches": [role.role for role in pack.descriptor.roles if role.kind == "condition"],
        "result": [field.model_dump(mode="json") for field in result],
    }


def qualify(pack: TypePack) -> dict[str, Any]:
    """Run each accepted variant with the original cases. Never rewrite expectations."""
    report = describe(pack)
    variants = []
    for spec, operations in _variants(pack):
        # The distribution kit permits a subset of declared observations.
        # Publication and activation still require their complete submitted cases.
        results = type_case_runner.run_cases(
            spec, operations, list(pack.cases), pack, allow_partial=True
        )
        variants.append(
            {
                "steps": [node.id for node in spec.nodes],
                "total": len(results),
                "failed": [case.name for case in results if not case.passed],
            }
        )
    return {**report, "variants": variants, "passed": all(not v["failed"] for v in variants)}


def starter_documents(pack: TypePack) -> tuple[WorkflowBundle, ReviewSuite]:
    """The first generic variant and its synthetic cases for a portable SDK starter."""
    describe(pack)
    if any(len(field.path) != 1 for field in pack.observed):
        raise ValueError("The generic starter needs top-level observations.")
    spec, operations = _variants(pack)[0]
    cases = []
    for case in pack.cases:
        expected = {
            field.path[0]: case.expected[field.name]
            for field in pack.observed
            if field.name in case.expected
        }
        cases.append(
            ReviewCase(
                name=case.name,
                inputs=type_packs.build(pack, case, "2026-01-01T00:00:00+00:00"),
                exercise=case.action,
                expected_packet_fields=expected,
                expected_fields=expected if case.action == "approve" else {},
            )
        )
    bundle = WorkflowBundle.build(
        spec,
        operations,
        [Scenario(name=item.name, inputs=item.inputs, status="awaiting_review") for item in cases],
        certified_type=pack.descriptor,
    )
    return bundle, ReviewSuite(cases=cases)


def starter_files(pack: TypePack) -> dict[str, str]:
    """Use the same serialization for SDK packaging and byte-for-byte drift checks."""
    bundle, suite = starter_documents(pack)
    return {
        STARTER_BUNDLE: bundle.dumps(),
        STARTER_REVIEW_CASES: suite.model_dump_json(indent=2) + "\n",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("type_id")
    parser.add_argument("--version", type=int)
    parser.add_argument("--starter", type=Path, help="Write the checked starter to a new directory")
    args = parser.parse_args(argv)
    try:
        pack = type_packs.get(args.type_id, args.version)
        report = qualify(pack)
        if report["passed"] and args.starter is not None:
            files = starter_files(pack)
            args.starter.mkdir(parents=True)
            for name, document in files.items():
                (args.starter / name).write_text(document, encoding="utf-8")
    except (Denied, KeyError, OSError, ValueError) as error:
        print(json.dumps({"passed": False, "error": type(error).__name__}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
