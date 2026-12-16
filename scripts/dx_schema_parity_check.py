"""Compare Python and TypeScript validation of the same canonical JSON payloads."""

import argparse
import json
import subprocess
from copy import deepcopy
from pathlib import Path
from typing import Any

from workflow_studio_sdk.bound_workflow import BoundWorkflow
from workflow_studio_sdk.client import Client
from workflow_studio_sdk.codegen import _published_fields
from workflow_studio_sdk.consumer_lock import check_consumer_lock, load_consumer_lock
from workflow_studio_sdk.contracts import FieldSpec, ValueSchema, Workflow, digest, encoded
from workflow_studio_sdk.errors import StudioRequestError
from workflow_studio_sdk.release_comparison import compare_releases
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_server.contracts import check_payload

ROOT = Path(__file__).resolve().parents[1]


def branch_contract(fields: list[FieldSpec], inputs: dict[str, Any]) -> ReleaseContract:
    workflow = Workflow.model_validate(
        {
            "schema_version": 2,
            "id": "parity",
            "name": "Parity fixture",
            "inputs": [item.model_dump() for item in fields],
            "example_input": inputs,
            "nodes": [
                {
                    "id": "choice",
                    "kind": "condition",
                    "label": "Choose",
                    "equals": "fast",
                    "bindings": {"value": {"source": "input", "field": "route"}},
                },
                {
                    "id": "fast",
                    "kind": "publish",
                    "label": "Fast",
                    "bindings": {"date": {"source": "input", "field": "profile", "path": ["date"]}},
                },
                {
                    "id": "slow",
                    "kind": "publish",
                    "label": "Slow",
                    "bindings": {"details": {"source": "input", "field": "profile"}},
                },
            ],
            "edges": [
                {"source": "choice", "target": "fast", "port": "yes"},
                {"source": "choice", "target": "slow", "port": "no"},
            ],
        }
    )
    return release({"spec": workflow.model_dump(), "operations": {}, "team": "fixture"})


def release(material: dict[str, Any], version: int = 1) -> ReleaseContract:
    material_digest = digest(material)
    return ReleaseContract.model_validate(
        {
            "schema_version": 1,
            "release": {
                "id": "rel_" + material_digest[:24],
                "workflow_id": material["spec"]["id"],
                "version": version,
                "digest": material_digest,
                "material": material,
                "created_at": "2026-11-12T00:00:00Z",
            },
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dist",
        type=Path,
        default=ROOT / "packages/workflow-studio-client/dist",
        help="Compiled TypeScript SDK directory.",
    )
    parser.add_argument(
        "--compatibility", action="store_true", help="Compare release and lock reports."
    )
    parser.add_argument("--events", action="store_true", help="Compare run event page validation.")
    args = parser.parse_args()
    rich = [
        FieldSpec(name="route", enum=["fast", "slow"]),
        FieldSpec(
            name="profile",
            type="object",
            properties=[
                FieldSpec(name="date", format="date"),
                FieldSpec(name="amount", format="decimal", nullable=True),
                FieldSpec(
                    name="counts",
                    type="array",
                    required=False,
                    items=ValueSchema(type="integer"),
                    max_items=2,
                ),
            ],
        ),
    ]
    inputs = {
        "route": "fast",
        "profile": {"date": "2024-02-29", "amount": "0.01", "counts": [0, 1]},
    }
    contract = branch_contract(rich, inputs)
    if args.compatibility:
        compare_contracts(contract, args.dist)
        return
    if args.events:
        compare_events(contract, args.dist)
        return
    published = _published_fields(contract.bundle())
    properties = [FieldSpec(name=f"field_{number}", required=False) for number in range(12)]
    groups = [
        FieldSpec(name=f"group_{number}", type="object", properties=properties, required=False)
        for number in range(5)
    ]
    # Four groups have 52 nodes. Two six-node groups reach the bound.
    additional = [
        FieldSpec(name=f"item_{number}", type="object", properties=properties[:5], required=False)
        for number in range(2)
    ]
    schemas = {
        "rich": rich,
        "text": [FieldSpec(name="value")],
        "number": [FieldSpec(name="value", type="number", enum=[0, 1.0])],
        "portable": [FieldSpec(name="value", type="number")],
        "array": [FieldSpec(name="value", type="array", items=ValueSchema(type="string"))],
        "schema64": groups[:4] + additional,
        "schema65": groups,
    }
    cases: list[dict[str, Any]] = []
    expected: dict[str, bool] = {}

    def add(name: str, schema: str, value: Any, valid: bool, *, branch: str | None = None) -> None:
        if name in expected:
            raise AssertionError("Duplicate fixture name.")
        fields = published[branch] if branch else schemas[schema]
        try:
            check_payload(fields, value)
            accepted = True
        except (TypeError, ValueError):
            accepted = False
        if accepted != valid:
            raise AssertionError(f"Python disagrees with the declared result for {name}.")
        cases.append({"name": name, "schema": schema, "value": value, "branch": branch})
        expected[name] = valid

    def profile(**changes: Any) -> dict[str, Any]:
        return {**inputs, "profile": {**inputs["profile"], **changes}}

    add("nested-valid", "rich", inputs, True)
    add(
        "optional-missing-nullable-present",
        "rich",
        {"route": "fast", "profile": {"date": "0001-01-01", "amount": None}},
        True,
    )
    add(
        "required-nullable-missing",
        "rich",
        {"route": "fast", "profile": {"date": "2024-02-29"}},
        False,
    )
    add("closed-root", "rich", {**inputs, "extra": None}, False)
    add("closed-nested", "rich", profile(extra=None), False)
    add("wrong-root-type", "rich", [], False)
    add("nonnull-object", "rich", {**inputs, "profile": None}, False)
    add("enum-unknown", "rich", {**inputs, "route": "other"}, False)
    add("date-century-leap", "rich", profile(date="2000-02-29"), True)
    add("date-century-invalid", "rich", profile(date="1900-02-29"), False)
    add("date-february-overflow", "rich", profile(date="2025-02-29"), False)
    add("date-zero-year", "rich", profile(date="0000-01-01"), False)
    add("date-trailing-newline", "rich", profile(date="2024-02-29\n"), False)
    add("decimal-exact", "rich", profile(amount="-999999999999999999.123456"), True)
    add("decimal-float", "rich", profile(amount=0.01), False)
    add("decimal-leading-zero", "rich", profile(amount="01.20"), False)
    add("decimal-exponent", "rich", profile(amount="1.0e2"), False)
    add("decimal-long-fraction", "rich", profile(amount="0.1234567"), False)
    add("array-length", "rich", profile(counts=[1, 2, 3]), False)
    add("integer-wire-float", "rich", profile(counts=[1.0]), False)
    add("integer-wire-bool", "rich", profile(counts=[True]), False)
    add("number-enum-integer", "number", {"value": 1}, True)
    add("number-enum-float", "number", {"value": 1.0}, True)
    add("number-enum-negative-zero", "number", {"value": -0.0}, True)
    add("number-enum-bool", "number", {"value": True}, False)
    add("number-enum-miss", "number", {"value": 0.1}, False)
    add("number-portable-limit", "portable", {"value": 2**53 - 1}, True)
    add("number-portable-overflow", "portable", {"value": 2**53}, False)
    add("number-small-float", "portable", {"value": 1e-50}, True)
    add("string-codepoint-limit", "text", {"value": "🧪" * 2000}, False)
    add("string-unicode-under-wire-limit", "text", {"value": "🧪" * 1300}, True)
    add("string-character-limit", "text", {"value": "a" * 2000}, True)
    add("string-character-overflow", "text", {"value": "a" * 2001}, False)
    add("array-default-limit", "array", {"value": [""] * 50}, True)
    add("array-default-overflow", "array", {"value": [""] * 51}, False)
    exact = {"value": ["a" * 2000] * 7 + ["b" * 1965]}
    assert len(encoded(exact)) == 16000
    add("payload-exact-limit", "array", exact, True)
    add("payload-over-limit", "array", {"value": [*exact["value"][:-1], "b" * 1966]}, False)
    add("schema-exact-limit", "schema64", {}, True)
    add("schema-over-limit", "schema65", {}, False)
    add("publish-fast-valid", "", {"date": "2024-02-29"}, True, branch="fast")
    add("publish-fast-wrong-branch", "", {"details": inputs["profile"]}, False, branch="fast")
    add("publish-fast-format", "", {"date": "2024-02-30"}, False, branch="fast")
    add("publish-slow-valid", "", {"details": inputs["profile"]}, True, branch="slow")
    add(
        "publish-slow-extra-field",
        "",
        {"details": inputs["profile"], "date": "2024-02-29"},
        False,
        branch="slow",
    )
    add(
        "publish-slow-nested-float",
        "",
        {"details": {**inputs["profile"], "counts": [1.0]}},
        False,
        branch="slow",
    )

    document = {
        "contract": contract.dumps(),
        "cases": cases,
        "schemas": {
            name: [field.model_dump() for field in fields] for name, fields in schemas.items()
        },
    }
    actual = run_node(document, args.dist)
    if actual != expected:
        disagreements = sorted(name for name in expected if expected[name] != actual.get(name))
        raise AssertionError(f"Cross-language validation disagreement: {', '.join(disagreements)}")
    print(
        json.dumps(
            {
                "schema_version": 1,
                "cases": len(expected),
                "accepted": sum(expected.values()),
                "rejected": len(expected) - sum(expected.values()),
                "branch_cases": sum(case["branch"] is not None for case in cases),
                "disagreements": [],
                "results": expected,
            },
            indent=2,
            sort_keys=True,
        )
    )


def run_node(document: dict[str, Any], dist: Path) -> Any:
    result = subprocess.run(
        ["node", str(ROOT / "scripts/dx_schema_parity_check.mjs"), str(dist.resolve())],
        input=encoded(document),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def compare_contracts(base: ReleaseContract, dist: Path) -> None:
    material = base.release.material.model_dump()
    comparisons: list[dict[str, str]] = []
    locks: list[dict[str, Any]] = []
    expected_reports: dict[str, Any] = {}
    expected_locks: dict[str, bool] = {}

    def candidate(edit: Any, original: ReleaseContract = base) -> ReleaseContract:
        data = deepcopy(original.release.material.model_dump())
        edit(data["spec"], data)
        return release(data, version=2)

    def compare(
        name: str, after: ReleaseContract, status: str, before: ReleaseContract = base
    ) -> None:
        report = compare_releases(before, after)
        if report.status != status:
            raise AssertionError(f"Unexpected comparison status for {name}.")
        comparisons.append({"name": name, "before": before.dumps(), "after": after.dumps()})
        expected_reports[name] = report.model_dump()

    def lock(
        name: str, wire: str, contract: ReleaseContract, valid: bool, version: str | None = None
    ) -> None:
        try:
            check_consumer_lock(load_consumer_lock(wire), contract, generator_version=version)
            accepted = True
        except ValueError:
            accepted = False
        if accepted != valid:
            raise AssertionError(f"Unexpected lock result for {name}.")
        locks.append({"name": name, "wire": wire, "contract": contract.dumps(), "version": version})
        expected_locks[name] = valid

    def require_input(spec: dict[str, Any], _data: dict[str, Any]) -> None:
        spec["inputs"].append(FieldSpec(name="tenant").model_dump())
        spec["example_input"]["tenant"] = "example"

    def tighten_nested_array(spec: dict[str, Any], _data: dict[str, Any]) -> None:
        spec["inputs"][1]["properties"][2]["max_items"] = 1
        spec["example_input"]["profile"]["counts"] = [0]

    def rename_branch(spec: dict[str, Any], _data: dict[str, Any]) -> None:
        spec["nodes"][2]["id"] = "replacement"
        spec["edges"][1]["target"] = "replacement"

    def add_review(spec: dict[str, Any], _data: dict[str, Any]) -> None:
        spec["schema_version"] = 3
        spec["nodes"] = [
            {
                **spec["nodes"][1],
                "id": "approval",
                "kind": "review",
                "review": {"expires_after_seconds": 3600, "evidence_max_age_seconds": 3600},
            },
            spec["nodes"][1],
        ]
        spec["edges"] = [{"source": "approval", "target": "fast", "port": "approved"}]

    def add_operation(spec: dict[str, Any], data: dict[str, Any]) -> None:
        data["operations"]["fixture.v1"] = {
            "schema_version": 2,
            "id": "fixture.v1",
            "label": "Fixture",
            "description": "",
            "connection": "synthetic-fixture",
            "inputs": [],
            "outputs": [FieldSpec(name="count", type="number").model_dump()],
            "example_input": {},
            "fixture_response": {"count": 1.0},
            "fixture_cases": [],
        }
        spec["nodes"].insert(
            0,
            {
                **spec["nodes"][0],
                "id": "lookup",
                "kind": "operation",
                "operation": "fixture.v1",
                "bindings": {},
                "equals": None,
            },
        )
        spec["edges"].insert(0, {"source": "lookup", "target": "choice", "port": "next"})

    compare("same-material-new-version", release(material, version=2), "compatible")
    optional = candidate(
        lambda spec, _: spec["inputs"].append(FieldSpec(name="extra", required=False).model_dump())
    )
    compare("optional-input-added", optional, "compatible")
    compare("optional-input-removed", base, "breaking", optional)
    compare("required-input-added", candidate(require_input), "breaking")
    compare("metadata-only", candidate(lambda spec, _: spec.update(name="Renamed")), "compatible")
    compare(
        "condition-behavior",
        candidate(lambda spec, _: spec["nodes"][0].update(equals="slow")),
        "review_required",
    )
    compare(
        "workspace-changed", candidate(lambda _, data: data.update(team="separate")), "breaking"
    )
    compare("workflow-changed", candidate(lambda spec, _: spec.update(id="different")), "breaking")
    compare("publish-branch-replaced", candidate(rename_branch), "breaking")
    output = candidate(
        lambda spec, _: spec["nodes"][1]["bindings"].update(
            route={"source": "input", "field": "route", "path": []}
        )
    )
    compare("output-field-added", output, "breaking")
    compare("output-field-removed", base, "breaking", output)
    tightened = candidate(tighten_nested_array)
    compare("input-array-tightened", tightened, "breaking")
    compare("output-array-widened", base, "breaking", tightened)
    review = candidate(add_review)
    compare("approval-gate-added", review, "breaking")
    compare(
        "review-policy-change",
        candidate(
            lambda spec, _: spec["nodes"][0]["review"].update(expires_after_seconds=7200), review
        ),
        "review_required",
        review,
    )
    operation = candidate(add_operation)
    compare("operation-added", operation, "review_required")
    changed = candidate(
        lambda _, data: data["operations"]["fixture.v1"]["fixture_response"].update(count=1),
        operation,
    )
    compare("operation-number-token-changed", changed, "review_required", operation)
    lock_wire = encoded(operation.manifest("0.7.0"))
    lock("exact-operation-digests", lock_wire, operation, True, "0.7.0")
    lock("optional-generator-version", lock_wire, operation, True)
    lock("generator-version-mismatch", lock_wire, operation, False, "0.8.0")
    lock("candidate-lock-mismatch", lock_wire, changed, False)
    bad_operation = operation.manifest("0.7.0")
    bad_operation["operation_digests"]["fixture.v1"] = "f" * 64
    lock("operation-digest-mismatch", encoded(bad_operation), operation, False)
    lock(
        "lock-float-version",
        lock_wire.replace('"schema_version":1', '"schema_version":1.0'),
        operation,
        False,
    )
    lock(
        "lock-duplicate-version",
        lock_wire.replace('"schema_version":1', '"schema_version":1,"schema_version":1'),
        operation,
        False,
    )
    lock("lock-unknown-key", '{"extra":null,' + lock_wire[1:], operation, False)
    lock("lock-too-large", " " * 4096 + lock_wire, operation, False)
    actual = run_node({"comparisons": comparisons, "locks": locks}, dist)
    expected = {"comparisons": expected_reports, "locks": expected_locks}
    if actual != expected:
        for kind in expected:
            for name, report in expected[kind].items():
                if report != actual[kind].get(name):
                    raise AssertionError(f"Python and TypeScript disagree on {kind} case {name}.")
        raise AssertionError("The TypeScript comparison returned unexpected results.")
    print(
        json.dumps(
            {
                "schema_version": 1,
                "comparison_cases": len(comparisons),
                "lock_cases": len(locks),
                "disagreements": [],
                "results": expected,
            },
            indent=2,
            sort_keys=True,
        )
    )


class FixtureResponse:
    def __init__(self, body: dict[str, Any], status: int):
        self.status_code = status
        self._wire = encoded(body)

    def json(self) -> Any:
        return json.loads(self._wire)


class FixtureTransport:
    def __init__(self, replies: list[dict[str, Any]]):
        self._replies = iter(replies)
        self.paths: list[str] = []

    def request(self, method: str, url: str, **_kwargs: Any) -> FixtureResponse:
        if method != "GET":
            raise AssertionError("The event reader attempted a write.")
        if url == "/api/session":
            return FixtureResponse({"csrf": "fixture"}, 200)
        self.paths.append(url)
        reply = next(self._replies)
        return FixtureResponse(reply["body"], reply["status"])


def compare_events(contract: ReleaseContract, dist: Path) -> None:
    run_id = "run_" + "2" * 24
    release_record = contract.release
    identity = {
        "run_id": run_id,
        "release_id": release_record.id,
        "release_digest": release_record.digest,
    }

    def event(sequence: int, **overrides: Any) -> dict[str, Any]:
        return {
            **identity,
            "event_id": f"evt_{sequence:024x}",
            "sequence": sequence,
            "time": "2026-11-12T01:02:03.456789+00:00",
            "type": "worker_started",
            "status": "running",
            **overrides,
        }

    def page(
        events: list[dict[str, Any]], cursor: str = "next", **overrides: Any
    ) -> dict[str, Any]:
        return {
            **identity,
            "schema_version": 1,
            "events": events,
            "next_cursor": cursor,
            "has_more": False,
            **overrides,
        }

    cases: list[dict[str, Any]] = []
    expected: dict[str, Any] = {}

    def add(
        name: str,
        pages: list[dict[str, Any]],
        valid: bool,
        *,
        mode: str = "read",
        cursor: str | None = None,
        limit: int = 100,
        max_pages: int = 10,
        status: int = 200,
    ) -> None:
        replies = [{"status": status, "body": item} for item in pages]
        transport = FixtureTransport(replies)
        output = []
        code = None
        accepted = True
        try:
            with Client(transport) as client:
                if mode == "bound":
                    observed = [
                        BoundWorkflow[Any, Any](client, contract)
                        .reopen(run_id)
                        .get_events(cursor=cursor, limit=limit)
                    ]
                elif mode == "iterate":
                    observed = client.event_pages(
                        run_id, cursor=cursor, limit=limit, max_pages=max_pages
                    )
                else:
                    observed = [client.get_run_events(run_id, cursor=cursor, limit=limit)]
                output = [item.model_dump(mode="json") for item in observed]
        except (StudioRequestError, ValueError) as error:
            accepted = False
            if status != 200 and isinstance(error, StudioRequestError):
                code = error.code
        if accepted != valid:
            raise AssertionError(f"Unexpected Python event validation result for {name}.")
        cases.append(
            {
                "name": name,
                "mode": mode,
                "cursor": cursor,
                "limit": limit,
                "maxPages": max_pages,
                "replies": replies,
            }
        )
        expected[name] = {
            "accepted": accepted,
            "paths": transport.paths,
            "pages": output,
            "code": code,
        }

    first = page([event(7), event(8)], "next_8", has_more=True)
    last = page([event(9, status="completed", type="completed")], "next_9")
    valid = page([event(1), event(2)])
    add("contiguous-page", [valid], True)
    add("earliest-retained-sequence", [page([event(1500)])], True)
    add("safe-sequence-limit", [page([event(2**53 - 1)])], True)
    add("reconciled-snapshot", [page([event(9, type="reconciled", status="completed")])], True)
    add("empty-tail-unchanged", [page([], "stable")], True, cursor="stable")
    add("empty-retained-boundary", [page([])], True)
    add("empty-tail-changed", [page([], "new")], False, cursor="stable")
    add("empty-has-more", [page([], has_more=True)], False)
    add("nonempty-cursor-unchanged", [valid], False, cursor="next")
    add("bound-empty-valid", [page([])], True, mode="bound")
    add("bound-empty-wrong-release", [page([], release_id="rel_" + "a" * 24)], False, mode="bound")
    add("bound-empty-wrong-digest", [page([], release_digest="a" * 64)], False, mode="bound")
    add("wrong-request-run", [page([], run_id="run_" + "a" * 24)], False)
    add("malformed-envelope-release-id", [page([], release_id="release")], False)
    add("malformed-envelope-digest", [page([], release_digest="A" * 64)], False)
    add(
        "missing-envelope-identity",
        [{key: value for key, value in valid.items() if key != "release_id"}],
        False,
    )
    add("envelope-payload-field", [{**valid, "payload": {}}], False)
    add("event-payload-field", [page([event(1, payload={})])], False)
    add("event-mismatched-run", [page([event(1, run_id="run_" + "a" * 24)])], False)
    add("event-mismatched-release", [page([event(1, release_id="rel_" + "a" * 24)])], False)
    add("event-mismatched-digest", [page([event(1, release_digest="a" * 64)])], False)
    add("event-malformed-id", [page([event(1, event_id="evt_bad")])], False)
    add("event-type-unknown", [page([event(1, type="new_state")])], False)
    add("event-status-unknown", [page([event(1, status="new_state")])], False)
    add("schema-unsupported", [{**valid, "schema_version": 2}], False)
    add("schema-float-token", [{**valid, "schema_version": 1.0}], False)
    add("schema-boolean", [{**valid, "schema_version": True}], False)
    add("boolean-has-more", [{**valid, "has_more": 1}], False)
    add("sequence-float-token", [page([{**event(1), "sequence": 1.0}])], False)
    add("sequence-boolean", [page([{**event(1), "sequence": True}])], False)
    add("sequence-zero", [page([event(0)])], False)
    add("sequence-overflow", [page([event(2**53)])], False)
    add("date-valid-leap", [page([event(1, time="2024-02-29T01:02:03Z")])], True)
    add("date-invalid-calendar", [page([event(1, time="2026-02-29T01:02:03Z")])], False)
    add("date-invalid-offset", [page([event(1, time="2026-01-01T01:02:03+24:00")])], False)
    add("date-missing-timezone", [page([event(1, time="2026-01-01T01:02:03")])], False)
    add("date-excess-precision", [page([event(1, time="2026-01-01T01:02:03.1234567Z")])], False)
    add("response-limit-exceeded", [valid], False, limit=1)
    add("request-limit-outside", [], False, limit=101)
    add("request-limit-boolean", [], False, limit=True)
    add("request-cursor-outside", [], False, cursor="a" * 129)
    add("response-cursor-outside", [page([], "a" * 129)], False)
    add("response-cursor-unsafe", [page([], "a&limit=1")], False)
    add("duplicate-event-id", [page([event(1), event(2, event_id=event(1)["event_id"])])], False)
    add("in-page-sequence-gap", [page([event(1), event(3)])], False)
    add(
        "in-page-sequence-duplicate",
        [page([event(1), event(1, event_id=event(2)["event_id"])])],
        False,
    )
    add("in-page-out-of-order", [page([event(2), event(1)])], False)
    add("iterate-continue", [first, last], True, mode="iterate", limit=2)
    add("iterate-page-bound", [first], True, mode="iterate", max_pages=1)
    add("iterate-invalid-page-bound", [], False, mode="iterate", max_pages=101)
    add("iterate-resume-saved-boundary", [last], True, mode="iterate", cursor="next_8")
    add("iterate-gap", [first, page([event(10)], "next_10")], False, mode="iterate")
    add(
        "iterate-duplicate-event",
        [first, page([event(9, event_id=event(7)["event_id"])], "next_9")],
        False,
        mode="iterate",
    )
    add(
        "iterate-cursor-cycle",
        [first, page([event(9)], "initial")],
        False,
        mode="iterate",
        cursor="initial",
    )
    add("iterate-empty-after-has-more", [first, page([], "next_8")], False, mode="iterate")
    other = "rel_" + "a" * 24
    add(
        "iterate-release-changed",
        [first, page([event(9, release_id=other)], "next_9", release_id=other)],
        False,
        mode="iterate",
    )
    add("cursor-expired", [{"code": "cursor_expired"}], False, cursor="old", status=410)
    add("cursor-invalid-scope", [{"code": "invalid_cursor"}], False, cursor="wrong", status=422)

    actual = run_node({"event_cases": cases, "contract": contract.dumps(), "run_id": run_id}, dist)
    if actual != expected:
        disagreements = sorted(name for name in expected if expected[name] != actual.get(name))
        raise AssertionError(f"Cross-language event disagreement: {', '.join(disagreements)}")
    accepted = sum(result["accepted"] for result in expected.values())
    print(
        json.dumps(
            {
                "schema_version": 1,
                "cases": len(cases),
                "accepted": accepted,
                "rejected": len(cases) - accepted,
                "disagreements": [],
                "results": {name: result["accepted"] for name, result in expected.items()},
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
