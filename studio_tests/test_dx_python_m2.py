"""Offline compatibility CI, lock verification, and explicitly bounded doctor checks."""

import io
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import (
    ReleaseContract,
    __version__,
    check_consumer_lock,
    compare_releases,
    load_consumer_lock,
)
from workflow_studio_sdk.cli import main
from workflow_studio_sdk.contracts import Binding, FieldSpec, Node, ValueSchema, Workflow, digest
from workflow_studio_sdk.doctor import live_readiness
from workflow_studio_server.api import create_app
from workflow_studio_server.fixtures import template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active

REVIEWER = "synthetic-reviewer-access-code"


def release(spec, *, ops=None, version=1, team="lab"):
    material = {"spec": spec.model_dump(), "operations": ops or {}, "team": team}
    return ReleaseContract.model_validate(
        {
            "schema_version": 1,
            "release": {
                "id": f"rel_{version:024x}",
                "workflow_id": spec.id,
                "version": version,
                "digest": digest(material),
                "material": material,
                "created_at": "2026-11-12T00:00:00+00:00",
            },
        }
    )


def one_result():
    return Workflow(
        schema_version=2,
        id="fixture",
        name="Fixture",
        inputs=[FieldSpec(name="answer"), FieldSpec(name="note", required=False)],
        example_input={"answer": "yes", "note": "example"},
        nodes=[
            Node(
                id="save",
                kind="publish",
                label="Save",
                bindings={
                    "answer": Binding(source="input", field="answer"),
                    "note": Binding(source="input", field="note"),
                },
            )
        ],
        edges=[],
    )


def test_compatibility_distinguishes_closed_wire_and_behavior():
    original = one_result()
    before = release(original)

    compatible = deepcopy(original)
    compatible.name = "Renamed"
    compatible.inputs.append(FieldSpec(name="extra", required=False))
    assert compare_releases(before, release(compatible, version=2)).status == "compatible"

    changed = deepcopy(compatible)
    changed.inputs[-1].required = True
    changed.example_input["extra"] = "value"
    changed.nodes[0].bindings.pop("note")
    report = compare_releases(before, release(changed, version=2))
    assert report.status == "breaking"
    assert {(item.kind, item.code, item.path) for item in report.changes} == {
        ("breaking", "field_removed", "/published/save/fields/note"),
        ("breaking", "field_added", "/workflow/inputs/extra"),
        ("review_required", "mapping_changed", "/workflow/nodes/save/bindings/note"),
    }
    assert all("adopting this release" in item.remediation for item in report.changes)

    different_workspace = compare_releases(before, release(original, team="other"))
    assert [item.code for item in different_workspace.changes] == ["workspace_changed"]


def test_nested_directionality_and_type_ranges():
    original = one_result()
    original.inputs.append(
        FieldSpec(
            name="objects",
            type="array",
            max_items=4,
            items=ValueSchema(
                type="object",
                properties=[FieldSpec(name="count", type="integer", enum=[1, 2])],
            ),
        )
    )
    original.example_input["objects"] = [{"count": 1}]
    before = release(original)
    candidate = deepcopy(original)
    items = candidate.inputs[-1].items
    items.properties[0].enum = [1]
    items.properties[0].type = "number"
    candidate.inputs[-1].max_items = 3
    report = compare_releases(before, release(candidate, version=2))
    assert [(item.code, item.path) for item in report.changes] == [
        ("array_limit_changed", "/workflow/inputs/objects"),
        ("enum_changed", "/workflow/inputs/objects/items/properties/count"),
    ]
    assert compare_releases(release(candidate, version=2), before).changes[0].code == "type_changed"


def test_review_only_change_and_no_condition_literal_leak(tmp_path):
    studio = Studio(tmp_path / "test.sqlite")
    try:
        rel = publish_active(studio, "lab", "service-brief", 1)
        old = ReleaseContract.model_validate({"schema_version": 1, "release": rel})
        changed = template()
        next(node for node in changed.nodes if node.kind == "condition").equals = "canary-value"
        new = release(changed, ops=rel["material"]["operations"], version=2)
        report = compare_releases(old, new)
        assert report.status == "review_required"
        assert [(item.code, item.path) for item in report.changes] == [
            ("condition_changed", "/workflow/nodes/priority/equals")
        ]
        assert "canary-value" not in report.model_dump_json()
    finally:
        studio.close()


def test_lock_is_closed_exact_and_never_rewritten(tmp_path, capsys):
    spec = one_result()
    original = release(spec)
    lock = original.manifest(__version__)
    document = json.dumps(lock)
    assert load_consumer_lock(document) == lock
    assert check_consumer_lock(lock, original) == lock
    for field, invalid in [
        ("schema_version", True),
        ("release_version", 1.0),
        ("generator_version", "00.7.0"),
        ("release_digest", "A" * 64),
        ("unknown", 1),
    ]:
        with pytest.raises(ValueError, match="Invalid consumer lock"):
            load_consumer_lock(json.dumps({**lock, field: invalid}))
    with pytest.raises(ValueError):
        load_consumer_lock('{"schema_version":1,' + document[1:])

    before = tmp_path / "before.json"
    before.write_text(original.dumps())
    lock_path = tmp_path / "consumer-lock.json"
    lock_path.write_text(document)
    assert main(["check-lock", str(lock_path), str(before)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": 1,
        "status": "compatible",
        "changes": [],
    }
    assert main(["check-lock", str(lock_path), str(before), "--generator-version", "9.0.0"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "invalid"

    changed = deepcopy(spec)
    changed.nodes[0].bindings.pop("note")
    after = tmp_path / "after.json"
    after.write_text(release(changed, version=2).dumps())
    assert main(["compare-releases", str(before), str(after), "--lock", str(lock_path)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == 1 and report["status"] == "breaking"
    assert main(["check-lock", str(lock_path), str(after)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "invalid"
    assert lock_path.read_text() == document


def test_doctor_offline_never_opens_transport_and_live_is_explicit(monkeypatch, capsys):
    from workflow_studio_sdk import cli

    def unexpected(**_kwargs):
        pytest.fail("Offline doctor attempted a live check.")

    monkeypatch.setattr(cli, "live_readiness", unexpected)
    assert main(["doctor"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["live"]["status"] == "not_requested"
    assert main(["doctor", "--release", "rel_" + "0" * 24]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "origin_required"


def test_doctor_live_uses_session_reads_and_exact_digest(tmp_path, monkeypatch, capsys):
    from workflow_studio_sdk import doctor

    studio = Studio(tmp_path / "test.sqlite")
    try:
        release = publish_active(studio, "lab", "service-brief", 1)
        app = create_app(studio, fixture_access={REVIEWER: ("lab", "reviewer")})
        with TestClient(app) as client:
            seen = []

            class Transport:
                def __init__(self, origin, *, timeout, _budget_end):
                    assert origin == "http://127.0.0.1:8765"
                    assert timeout == 0.5
                    assert _budget_end > doctor.time.monotonic()

                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    pass

                def request(self, method, path, **kwargs):
                    seen.append((method, path))
                    return client.request(method, path, **kwargs)

            monkeypatch.setattr(doctor, "LoopbackTransport", Transport)
            monkeypatch.setattr("sys.stdin", io.StringIO(REVIEWER + "\n"))
            request = [
                "doctor",
                "--origin",
                "http://127.0.0.1:8765",
                "--release",
                release["id"],
                "--timeout",
                "0.5",
                "--release-digest",
                release["digest"],
            ]
            before = studio.db.total_changes
            assert main([*request, "--access-code-stdin"]) == 0
            output = capsys.readouterr().out
            assert REVIEWER not in output and "csrf" not in output
            result = json.loads(output)["live"]
            assert result["ready"] and result["session"] == "read_authorized"
            assert result["release"] == "verified" and result["release_digest"] == release["digest"]
            assert seen == [
                ("GET", "/api/session"),
                ("POST", "/api/session/identity"),
                ("GET", "/api/capabilities"),
                ("GET", f"/api/releases/{release['id']}/contract"),
            ]
            assert studio.db.total_changes == before
            result = live_readiness(
                "http://127.0.0.1:8765",
                sdk_version=__version__,
                timeout=0.5,
                release_id=release["id"],
                release_digest="0" * 64,
                access_code=None,
            )
            assert result["release"] == "digest_mismatch" and not result["ready"]
    finally:
        studio.close()


def test_starter_faults_and_branch_cases_are_explicit_opt_in(tmp_path, capsys):
    assert main(["init", str(tmp_path)]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "test",
                str(tmp_path / "workflow.bundle.json"),
                "--review-cases",
                str(tmp_path / "fault-cases.json"),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["forbidden_attempts"] == 0
    results = {case["exercise"]: case for case in report["review_cases"]}
    assert set(results) == {
        "malformed_ack",
        "pre_dispatch_timeout",
        "post_dispatch_timeout",
        "expired_review",
        "unavailable_operation",
    }
    for exercise in ("malformed_ack", "pre_dispatch_timeout", "post_dispatch_timeout"):
        assert results[exercise]["application_outcome"] == "unknown"
        assert results[exercise]["admitted_before_replay"] == (exercise != "pre_dispatch_timeout")
    assert (
        results["expired_review"]["status"]
        == results["unavailable_operation"]["status"]
        == "blocked"
    )
    assert main(["test", str(tmp_path / "branch-workflow.bundle.json")]) == 0
    branches = json.loads(capsys.readouterr().out)
    assert branches["forbidden_attempts"] == 0
    assert {case["name"] for case in branches["cases"] if case["passed"]} == {
        "expedited",
        "routine",
    }
