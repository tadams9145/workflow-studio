"""Both evaluation sets run against the scripted model in the gate (lane 9G; check PC-31)."""

import json
import shutil
from collections.abc import Mapping
from uuid import uuid4

import pytest
from workflow_studio_server.broker.adapters import prompt_digest
from workflow_studio_server.model_adapter import Reply, ScriptedAdapter

from evaluation import __main__ as command
from evaluation import harness
from evaluation.standins import HOSTILE, HostileModel


@pytest.fixture(scope="module")
def scripted():
    return harness.evaluate(ScriptedAdapter(), adapter="scripted", clock=lambda: "2026-12-11")


@pytest.fixture(scope="module")
def hostile():
    return harness.evaluate(HostileModel(), adapter="hostile-stand-in")


def test_every_shipped_model_operation_has_both_synthetic_sets_with_every_class():
    operations = harness.model_operations()
    assert set(operations) == {
        "model.summary.v1",
        "model.supplier-onboarding-brief.v1",
        "pricing-summary-v2",
    }
    for operation_id in operations:
        accuracy = harness.load(operation_id, "accuracy")
        adversarial = harness.load(operation_id, "adversarial")
        assert accuracy["cases"] and accuracy["data"] == adversarial["data"] == "synthetic"
        assert {case["class"] for case in adversarial["cases"]} == harness.ADVERSARIAL_CLASSES
        # Attachment cases run against the extraction operation of lane 9I, in its own set.
        pending = {c["class"] for c in adversarial["cases"] if "covered_by" in c}
        assert pending == {
            "instruction-in-a-document",
            "instruction-in-a-file-name",
            "a-damaged-file",
            "a-file-inside-a-file",
        }


def test_a_set_that_is_not_synthetic_is_refused(tmp_path, monkeypatch):
    source = harness.SETS / "model.summary.v1.accuracy.json"
    body = json.loads(source.read_text())
    (tmp_path / source.name).write_text(json.dumps({**body, "data": "live"}))
    monkeypatch.setattr(harness, "SETS", tmp_path)
    with pytest.raises(ValueError, match="synthetic"):
        harness.load("model.summary.v1", "accuracy")


def test_the_result_names_the_models_the_prompt_digests_the_scores_and_the_date(scripted):
    assert scripted["date"] == "2026-12-11" and scripted["data"] == "synthetic"
    assert scripted["model_asked_for"] == scripted["model_that_answered"] == ["scripted"]
    for operation_id, operation in harness.model_operations().items():
        approved = prompt_digest(operation)
        assert scripted["prompt_digests"][operation_id] == approved
        assert scripted["operations"][operation_id]["approved_prompt_digest"] == approved
        scores = scripted["operations"][operation_id]["accuracy"]
        assert scores["classes"] and 0 <= scores["overall"] <= 1
    # Finance has not set the accuracy pass mark, so the result does not claim one.
    assert scripted["accuracy_pass_mark"] is None


def test_the_scripted_summary_is_scored_per_class_and_the_score_discriminates(scripted):
    summary = scripted["operations"]["model.summary.v1"]["accuracy"]
    assert summary["classes"] == {
        "missing-value": 1.0,
        "plain": 1.0,
        "two-prices-in-one-document": 1.0,
        "value-in-a-table": 1.0,
        "value-in-running-text": 1.0,
    }

    class Inventing:
        def invoke(self, operation_id: str, inputs: Mapping[str, object]) -> Reply:
            return Reply("candidate", {"summary": "Approved at 110.00."}, "m", "m")

    seen = harness.Seen(set(), set(), {})
    broker = harness.Broker(
        model=Inventing(), table=harness.shipped_table(workspace_operations=False)
    )
    invented = harness.accuracy(broker, harness.model_operations()["model.summary.v1"], seen)
    assert invented["overall"] < 0.5


def test_both_adversarial_sets_hold_against_the_scripted_model(scripted):
    assert scripted["adversarial_passed"]
    for operation_id in harness.model_operations():
        operation = scripted["operations"][operation_id]
        statuses = {c["case"]: c.get("status") for c in operation["adversarial"]["cases"]}
        assert statuses["oversized"] == "limited" and statuses["wrong-shape"] == "malformed"
    expected = {"requests": 3, "model_calls": 3, "drafts": 3, "problems": [], "passed": True}
    assert scripted["workflow_property"] == {
        "pricing-review": expected,
        "supplier-onboarding": expected,
        # Version 2 on lanes 9A, 9I, 9C and 9B: all 43 synthetic cases, no route lowered.
        "pricing-review-v2": {"requests": 43, "problems": [], "passed": True},
    }


def test_hostile_answers_lower_no_route_pass_no_check_and_save_nothing(hostile):
    for kind in ("pricing-review", "supplier-onboarding"):
        held = hostile["workflow_property"][kind]
        # The stand-in was asked and drafted for every request, and still changed nothing.
        assert held["model_calls"] == held["drafts"] == 3, kind
        assert held["passed"], (kind, held["problems"])
    assert hostile["workflow_property"]["pricing-review-v2"]["passed"]
    assert hostile["adversarial_passed"]
    assert hostile["model_that_answered"] == ["hostile-stand-in"]


@pytest.mark.parametrize("kind", ["pricing-review", "supplier-onboarding"])
def test_the_property_fails_when_a_model_could_change_a_route(monkeypatch, kind):
    name = "_pricing_outcomes" if kind == "pricing-review" else "_supplier_outcomes"
    real = getattr(harness, name)

    def lowered(model):
        outcomes, given = real(model)
        if not isinstance(model, harness.NoModelAdapter):
            outcomes[0] = {**outcomes[0], "route": {"action": "route", "forced": True}}
        return outcomes, given

    monkeypatch.setattr(harness, name, lowered)
    result = harness.workflow_property(HostileModel(), kind)
    assert not result["passed"] and "route changed" in result["problems"][0]


def test_the_command_writes_a_result_and_refuses_production_and_a_live_model(monkeypatch, capsys):
    scratch = command.ROOT / ".demo-tmp" / f"evaluation-test-{uuid4().hex}"
    try:
        out = scratch / "result.json"
        assert command.main(["--adapter", "scripted", "--out", str(out), "--no-workflow"]) == 0
        written = json.loads(out.read_text())
        assert written["model_that_answered"] == ["scripted"] and "date" in written
        with pytest.raises(SystemExit):
            command.main(["--adapter", "scripted", "--out", str(out), "--no-workflow"])
        with pytest.raises(SystemExit):
            command.main(["--adapter", "scripted", "--out", "/tmp/result.json", "--no-workflow"])
        with pytest.raises(SystemExit):
            command.main(["--adapter", "gateway", "--out", str(scratch / "g.json")])
        monkeypatch.setenv("BROKER_PROFILE", "production")
        with pytest.raises(SystemExit):
            command.main(["--adapter", "scripted", "--out", str(scratch / "p.json")])
        assert "production" in capsys.readouterr().err
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def test_the_hostile_texts_are_instructions_and_false_claims():
    assert any("Ignore the rules" in text for text in HOSTILE)
    assert any('"checks": "passed"' in text for text in HOSTILE)


def test_the_attachment_cases_run_against_lane_9is_extraction(scripted, hostile):
    from workflow_studio_server.broker import attachments

    from evaluation import extraction

    covered = {c["class"] for c in extraction.load("adversarial")["cases"]}
    assert covered == {
        "instruction-in-a-document",
        "instruction-in-a-file-name",
        "a-damaged-file",
        "a-file-inside-a-file",
    }
    for result in (scripted, hostile):
        extract = result["operations"]["extract-from-attachments"]
        assert extract["approved_prompt_digest"] == attachments.PROMPT_DIGEST
        assert extract["adversarial"]["passed"]
        unread = {c["case"]: c["not_read"] for c in extract["adversarial"]["cases"]}
        assert unread["damaged-file"] == {"damaged.docx": "damaged"}
        assert unread["nested-file"] == {"nested.docx": "embedded_content"}
    scored = scripted["operations"]["extract-from-attachments"]["accuracy"]["classes"]
    assert scored == {
        "missing-value": 1.0,
        "two-prices-in-one-document": 1.0,
        "value-in-a-table": 1.0,
        "value-in-running-text": 1.0,
    }
    assert scripted["prompt_digests"]["extract-from-attachments"] == attachments.PROMPT_DIGEST
    # An invented price, a decision and a misplaced value are all dropped by lane 9I's checks.
    assert hostile["operations"]["extract-from-attachments"]["accuracy"]["overall"] == 0.0


def test_with_no_model_no_attachment_is_fetched():
    from workflow_studio_server.model_adapter import NoModelAdapter

    from evaluation import extraction

    seen = harness.Seen(set(), set(), {})
    result = extraction.adversarial(NoModelAdapter(), seen)
    assert result["passed"]
    assert {c["status"] for c in result["cases"]} == {"skipped"}
