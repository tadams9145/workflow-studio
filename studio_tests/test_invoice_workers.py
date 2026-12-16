"""Synthetic invoice worker qualification. The actual installed CLIs run outside pytest."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def test_invoice_receipt_requires_both_languages_profiles_and_all_the_evidence():
    from scripts.q01.invoice_checks import cells, complete, expected, fingerprint

    matrix = list(cells())
    assert {(cell.profile, cell.language) for cell in matrix} == {
        ("local", "python"),
        ("local", "typescript"),
        ("application", "python"),
        ("application", "typescript"),
    }
    rows = []
    for index, cell in enumerate(matrix):
        rows.append(
            {
                "cell": cell.label,
                "passed": True,
                "release_digest": fingerprint("release"),
                "equivalent_digest": fingerprint("equivalent"),
                "type_digest": "a" * 64,
                "lock_sha256": fingerprint(["lock", index]),
                "project_sha256": fingerprint(["project", index]),
                "cases": 10,
                "lock_verified": True,
                "certification_verified": True,
                "other_department_denied": True,
                "invalid_quantity_refused": True,
                "worker_submissions": 2,
                "results": {
                    outcome: {
                        "recovered_by_key": True,
                        "reviewed_fields_sha256": fingerprint(expected(cell, outcome)),
                        "effects": int(outcome == "approved"),
                        "revoked_access_denied": True,
                        "duplicate_refused": True,
                    }
                    for outcome in ("approved", "returned")
                },
            }
        )
    assert complete(rows)
    assert not complete(rows[:-1])
    assert not complete(rows + rows[:1])
    for change in (
        {"worker_submissions": 3},
        {"cases": 9},
        {"passed": 1},
        {"certification_verified": False},
        {"lock_verified": False},
        {"other_department_denied": False},
        {"invalid_quantity_refused": False},
        {"lock_sha256": "unverified"},
        {"lock_sha256": rows[1]["lock_sha256"]},
        {"project_sha256": rows[1]["project_sha256"]},
        {"release_digest": rows[0]["equivalent_digest"]},
        {"type_digest": "b" * 64},
        {"extra": "unexpected"},
    ):
        assert not complete([{**rows[0], **change}, *rows[1:]])
    for change in (
        {"recovered_by_key": False},
        {"effects": 1},
        {"duplicate_refused": False},
        {"revoked_access_denied": False},
        {"reviewed_fields_sha256": "0" * 64},
    ):
        results = dict(rows[0]["results"])
        results["returned"] = {**results["returned"], **change}
        assert not complete([{**rows[0], "results": results}, *rows[1:]])


def test_lock_probe_rejects_unrelated_crashes_and_always_restores_bytes(tmp_path):
    from scripts.q01.invoice import verify_lock

    target = tmp_path / "consumer-lock.json"
    original = json.dumps({"release_digest": "1" * 64}).encode() + b"\n"
    target.write_bytes(original)
    release = {"id": "synthetic-release"}
    consumer = SimpleNamespace(
        project=tmp_path, release=release, cell=SimpleNamespace(language="python")
    )
    good = SimpleNamespace(
        stdout=json.dumps({"release_id": release["id"], "state": "verified"}), returncode=0
    )
    bad = SimpleNamespace(stdout="", stderr="unrelated crash", returncode=1)
    with patch("scripts.q01.invoice.subprocess.run", side_effect=[good, bad]):
        with pytest.raises(AssertionError):
            verify_lock(consumer)
    assert target.read_bytes() == original
    with patch(
        "scripts.q01.invoice.subprocess.run", side_effect=[good, RuntimeError("interrupted")]
    ):
        with pytest.raises(RuntimeError):
            verify_lock(consumer)
    assert target.read_bytes() == original


def test_malformed_quantity_only_alters_the_installed_read():
    from scripts.q01.bridge import Consumer
    from scripts.q01.invoice import InvoiceConsumer

    consumer = object.__new__(InvoiceConsumer)
    consumer.fault = "malformed"
    consumer.injected = False
    body = {"result": {"fields": {"received_units": 10}}}
    original = {"status": 200, "headers": [], "text": json.dumps(body)}
    with patch.object(Consumer, "exchange", return_value=original):
        response = consumer.exchange({"method": "GET", "path": "/api/runs/run_synthetic"})
    assert consumer.injected
    assert json.loads(response["text"])["result"]["fields"]["received_units"] == "10"
    assert json.loads(original["text"]) == body


def test_invoice_qualification_uses_real_frozen_evidence_and_duplicate_fences(
    tmp_path, monkeypatch
):
    from scripts.q01 import invoice
    from scripts.q01.checks import Cell
    from scripts.q01.invoice_checks import expected
    from scripts.q01.studio import TEAM, ok

    monkeypatch.setenv("STUDIO_CERTIFICATION", "required")
    cell = Cell("invoice-discrepancy", 1, (), "python", "local")
    with invoice.InvoiceLab(tmp_path, cell) as lab:
        release = lab.analyst_release()
        assert release["cases"] == 10
        invoice.prepare_scopes(lab, release)
        requester = lab.as_role("requester")
        for index, outcome in enumerate(("approved", "returned"), 1):
            fields = expected(cell, outcome)
            inputs = {"invoice_id": fields["invoice_id"]}
            key = f"synthetic-{outcome}"
            body = {"inputs": inputs, "release_id": release["id"], "idempotency_key": key}
            run_id = ok(requester.post("/api/submissions", json=body))["id"]
            lab.work()
            approved = invoice.decide(lab, release, run_id, inputs, outcome)
            assert approved == (fields if outcome == "approved" else None)
            invoice.duplicate(lab, release, run_id, key, inputs, outcome)
            assert len(lab.service.keys("run", TEAM)) == index


def test_invoice_launcher_does_not_issue_receipts_for_drift_or_untrusted_failures(
    tmp_path, monkeypatch
):
    from scripts import qualify_invoice_workers as launcher

    archive = tmp_path / "sdk.whl"
    archive.write_bytes(b"synthetic")
    before = {"source_tree": "1" * 40, "package_sha256": {archive.name: launcher.q01.sha(archive)}}
    args = SimpleNamespace(artifacts=tmp_path, wheelhouse=tmp_path)
    monkeypatch.setattr(launcher, "inputs", lambda _: before)
    monkeypatch.setattr(launcher.q01, "install", lambda *_: {archive.name: archive})
    monkeypatch.setattr(launcher, "exercise", lambda *_: archive.write_bytes(b"changed"))
    with pytest.raises(ValueError, match="archive"):
        launcher.run(tmp_path, {}, args)
    archive.write_bytes(b"synthetic")
    monkeypatch.setattr(launcher, "exercise", lambda *_: None)
    with patch.object(
        launcher, "inputs", side_effect=[before, {**before, "source_tree": "2" * 40}]
    ):
        with pytest.raises(ValueError, match="inputs"):
            launcher.run(tmp_path, {}, args)
    (tmp_path / "invoice-results.json").write_text(
        json.dumps(
            [
                {
                    "cell": "unexpected",
                    "passed": False,
                    "failed_at": "unbounded text",
                    "body": "untrusted",
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="evidence"):
        launcher.run(tmp_path, {}, args)
