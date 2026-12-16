"""The ACR rehearsal compares evidence while Finance independently controls all decisions."""

import json
import sys

import pytest
from workflow_studio_server import logic_engine

from examples.custom_logic import acr_comparison


def test_synthetic_acr_rehearsal_writes_metadata_once(tmp_path, monkeypatch):
    output = tmp_path / "evidence.json"
    monkeypatch.setattr(sys, "argv", ["acr_comparison", str(output)])
    acr_comparison.main()
    original_bytes = output.read_bytes()
    report = json.loads(original_bytes)
    assert report["synthetic"] and report["transport"] == "in_process"
    assert report["authority_release_id"] != report["candidate_release_id"]
    assert report["authority_release_digest"] != report["candidate_release_digest"]
    rows = report["scenarios"]
    for key in (
        "approved_continue",
        "approved_return",
        "rejected_return",
        "opa_hold",
        "corrected_source_review",
    ):
        row = rows[key]
        assert row["comparison"] == "match"
        assert row["candidate_output_digest"] == row["authority_line_output_digest"]
        assert row["finance_run_id"] != row["candidate_run_id"]
        assert len(row["finance_receipt_digest"]) == len(row["finance_output_digest"]) == 64
        assert row["finance_receipt_digest"] != row["finance_output_digest"]
        assert row["candidate_claim_denial"] == "finance_claim_unavailable"
    assert rows["approved_continue"]["local_claim_id"].startswith("clm_")
    assert rows["approved_continue"]["recommendation"] == "continue"
    assert (
        rows["approved_return"]["recommendation"]
        == rows["rejected_return"]["recommendation"]
        == "return"
    )
    assert rows["approved_return"]["finance_status"] == "completed"
    assert rows["approved_return"]["verdict"] == "approve"
    assert rows["approved_return"]["local_claim_id"].startswith("clm_")
    assert rows["rejected_return"]["finance_status"] == "rejected"
    assert rows["rejected_return"]["verdict"] == "reject"
    assert rows["rejected_return"]["claim_denial"] == "finance_claim_unavailable"
    assert rows["opa_hold"]["calculation"] == "skipped"
    assert rows["opa_hold"]["candidate_selected_row"] == "in-flight-machine-price"
    assert rows["superseded_generation"]["review_denial"] == "finance_case_superseded"
    assert rows["superseded_generation"]["new_claim_denial"] == "finance_case_superseded"
    assert rows["superseded_generation"]["historical_claim_current"] is False
    assert rows["superseded_generation"]["historical_candidate_unchanged"] is True
    superseded = rows["superseded_generation"]
    assert superseded["previous_generation"] == 1 and superseded["current_generation"] == 2
    assert superseded["previous_source_revision"] == superseded["current_source_revision"] == 1
    assert rows["stale_source"]["admission_denial"] == "stale_source"
    assert rows["stale_source"]["run_created"] is False
    missing, corrected = rows["missing_source_facts"], rows["corrected_source_review"]
    assert missing["reason"] == "missing_facts"
    assert not missing["review_created"] and not missing["candidate_created"]
    assert missing["claim_denial"] == "finance_claim_unavailable"
    assert missing["case_id"] == corrected["case_id"]
    assert missing["source_revision"] == corrected["source_revision"]
    assert missing["generation"] == 1 and corrected["generation"] == 2
    assert missing["dossier_digest"] != corrected["dossier_digest"]
    for forbidden in (b"100.00", b"120.00", b"105.00", b"CHANGE|", b"synthetic-acr-author-local"):
        assert forbidden not in original_bytes
    with pytest.raises(SystemExit) as refused:
        acr_comparison.main()
    assert refused.value.code == 2
    assert output.read_bytes() == original_bytes


def test_acr_rehearsal_fails_closed_on_candidate_divergence(tmp_path, monkeypatch):
    real_evaluate = logic_engine.evaluate_definition

    def different(definition, inputs):
        result = real_evaluate(definition, inputs)
        if definition["id"] == "demo-machine-price-line-v1" and result["kind"] == "output":
            result["outputs"]["meets_preferred"] = False
        return result

    monkeypatch.setattr(logic_engine, "evaluate_definition", different)
    output = tmp_path / "must-not-exist.json"
    monkeypatch.setattr(sys, "argv", ["acr_comparison", str(output)])
    with pytest.raises(acr_comparison.RehearsalMismatch, match="did not match"):
        acr_comparison.main()
    assert not output.exists()
