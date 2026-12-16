"""Exercise installed dispatch through the synthetic source and approved per-line checker."""

from dataclasses import replace

import pytest
from workflow_studio_sdk.certified_types import CertifiedType

# This test composes the case runner with the pricing source, attachments and guideline lanes.
real = pytest.importorskip("workflow_studio_server.pricing_v2.real")

from workflow_studio_server import custom_logic, demo_identities, type_cases, type_packs  # noqa: E402
from workflow_studio_server.contracts import Denied, Workflow  # noqa: E402
from workflow_studio_server.pricing_v2 import case_runner  # noqa: E402
from workflow_studio_server.row_auth import disposable_store_key  # noqa: E402
from workflow_studio_server.runtime import Studio  # noqa: E402
from workflow_studio_synthetic.cases import build_corpus  # noqa: E402

from studio_tests.pricing_v2_stand_in import installed_table  # noqa: E402
from studio_tests.sample_type import PACK, workflow  # noqa: E402

TEAM = "lab"


@pytest.fixture
def approved(tmp_path, monkeypatch):
    with monkeypatch.context() as patches:
        service = Studio(tmp_path / "pricing-case.sqlite", key_provider=disposable_store_key())
        try:
            demo_identities.seed_demo(service, TEAM)
            # The pack's shipped table, installed and approved by two people at seeding.
            pin = installed_table()
            frozen = custom_logic.version(service, TEAM, "release-owner", pin.id, pin.version)
            operation = {"kind": "per_line", "trigger": "check", "context": "pricing_line"}
            spec = workflow(include_summary=False).model_dump()
            spec["logic_definitions"] = {pin.digest: frozen}
            spec["nodes"][0].update(
                id="check", logic=pin.model_dump(), bindings={}, guideline_operation=operation
            )
            spec["edges"][0]["source"] = "check"
            for node in spec["nodes"][1:]:
                node["bindings"] = {"request_id": {"source": "input", "field": "request_id"}}
            spec["inputs"] = [{"name": "request_id", "type": "string"}]
            spec["example_input"] = {"request_id": "synthetic"}
            document = {
                **PACK.descriptor.document(),
                "id": "pricing-review",
                "version": 2,
                "variants": [spec],
            }
            document["roles"] = [role for role in document["roles"] if role["kind"] != "operation"]
            document["roles"][0].update(
                node="check", logic_id=pin.id, guideline_operation=operation
            )
            certified = CertifiedType.model_validate(document)
            installed = replace(
                PACK,
                descriptor=certified,
                policy=type_packs.get("pricing-review", 2).policy,
                case_runner=case_runner.prepare,
                form=(
                    type_packs.FormField(
                        name="request_id", label="Request ID", kind="text", default="synthetic"
                    ),
                ),
                build_input=lambda form, _now: dict(form),
                observed=(
                    type_packs.ObservedField(name="outcome", label="Outcome", path=["outcome"]),
                    type_packs.ObservedField(name="route", label="Route", path=["route", "id"]),
                ),
            )
            packages, pins = type_packs._registry()
            patches.setattr(
                type_packs,
                "_registry",
                lambda: ((*packages, installed), {**pins, certified.pin(): installed}),
            )
            spec = {**spec, "certified_type": certified.pin().model_dump()}
            yield service, Workflow.model_validate(spec), installed, pin
        finally:
            service.close()


def test_pinned_table_runs_per_line_with_a_real_case_decision(approved, monkeypatch):
    service, spec, installed, pin = approved
    # Case 13: one of the type's recorded examples (``case_examples``), a senior review.
    request = build_corpus().cases[12].request
    cases = [
        type_packs.ExampleCase(
            name=action,
            form={"request_id": request.acr_id},
            action=action,
            expected_outcome=outcome,
            expected={"outcome": "additional_review", "route": "senior-review"},
        )
        for action, outcome in (("approve", "approved"), ("reject", "returned"))
    ]
    loader = case_runner.guidelines.load_approved_table
    calls = []
    lines = []
    evaluate = case_runner.guidelines._ApprovedTable.evaluate

    def track(store, team, actor, table, *, workflow_id):
        calls.append((store is service, table.digest, workflow_id))
        return loader(store, team, actor, table, workflow_id=workflow_id)

    def track_line(self, **values):
        lines.append(values["source"])
        return evaluate(self, **values)

    monkeypatch.setattr(case_runner.guidelines, "load_approved_table", track)
    monkeypatch.setattr(case_runner.guidelines._ApprovedTable, "evaluate", track_line)
    result = type_cases.run_installed_cases(
        service, TEAM, spec, [], cases, installed, actor="release-owner"
    )
    assert all(case.passed for case in result), result
    assert calls == [(workspace, pin.digest, spec.id) for workspace in (True, False, False)]
    assert len(lines) == 2 * len(request.lines) > 0
    assert {row.actual_outcome for row in result} == {"approved", "returned"}
    assert service.keys("pricing_v2_run", TEAM) == []
    assert service.keys("pricing_v2_result", TEAM) == []


def test_a_case_naming_a_request_with_no_recorded_example_fails_without_reading(
    approved, monkeypatch
):
    # Case 22 is in the evaluation corpus but is not one of the type's recorded examples. The
    # case is not run: it fails with its own code, and nothing is read or evaluated for it.
    service, spec, installed, _pin = approved
    request = build_corpus().cases[21].request
    reads = []
    monkeypatch.setattr(
        case_runner.case_source.RecordedPricingSource,
        "read",
        lambda self, operation, **params: reads.append(operation),
    )
    case = type_packs.ExampleCase(
        name="unrecorded",
        form={"request_id": request.acr_id},
        action="approve",
        expected_outcome="approved",
        expected={"outcome": "additional_review", "route": "senior-review"},
    )
    (result,) = type_cases.run_installed_cases(
        service, TEAM, spec, [], [case], installed, actor="release-owner"
    )
    assert not result.passed and result.actual_outcome is None
    assert any("pricing_case_unrecorded" in failure for failure in result.failures)
    assert result.observed == {"outcome": None, "route": None}
    assert reads == []


def test_frozen_table_digest_must_still_be_approved(approved):
    service, spec, installed, pin = approved
    key = f"{pin.id}:{pin.version}"
    approval = service.get("logic_approval", key, TEAM)
    service.put("logic_approval", key, TEAM, {**approval, "digest": "0" * 64})
    with pytest.raises(Denied) as refusal:
        type_cases.run_installed_cases(
            service, TEAM, spec, [], [], installed, actor="release-owner"
        )
    assert refusal.value.code == "rule_unapproved"


def test_guard_uses_the_certified_special_operation_even_if_its_canvas_id_changes(approved):
    service, spec, installed, pin = approved
    document = spec.model_dump()
    document["nodes"][0]["id"] = "renamed-check"
    document["edges"][0]["source"] = "renamed-check"
    renamed = Workflow.model_validate(document)
    assert case_runner.guideline_pin(renamed, installed.descriptor) == pin
    assert callable(case_runner.prepare(service, TEAM, "release-owner", renamed, ()))

    document["nodes"][0].pop("guideline_operation")
    ordinary = Workflow.model_validate(document)
    with pytest.raises(Denied) as refusal:
        case_runner.prepare(service, TEAM, "release-owner", ordinary, ())
    assert refusal.value.code == "case_artifacts_unavailable"
