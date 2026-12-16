"""Offline checks for opt-in synthetic development and operator evidence."""

import json
from pathlib import Path

import pytest
import yaml

from pipelines.scripts import pipeline_support as support
from pipelines.scripts import rehearsal_readback as reader
from pipelines.scripts.storage_check import check_report

ROOT = Path(__file__).resolve().parents[2]


def config():
    return json.loads((ROOT / "deploy/platform/parameters/development.json").read_text())


def test_derived_profile_requires_mock_image_and_agrees_with_templates():
    original = config()
    data = support.synthetic_profile(original, {})
    assert original == config()
    assert data["shared"]["deployMockSource"] is True
    assert data["applications"]["sources"] == [
        {"name": "pricing", "adapter": "http-contract", "data": "synthetic"}
    ]
    assert support.source_problems(data, "development", {}, {"studio": "fake"})
    assert (
        support.source_problems(data, "development", {}, {"studio": "fake", "mockSource": "other"})
        == []
    )
    for path in ("azure-pipelines.yml", "pipelines/environment.yml"):
        spec = yaml.safe_load((ROOT / path).read_text())
        assert (
            next(p for p in spec["parameters"] if p["name"] == "developmentSyntheticPricing")[
                "default"
            ]
            is False
        )
    release = (ROOT / "pipelines/release-stages.yml").read_text()
    assert release.count("developmentSyntheticPricing:") == 1
    assert (
        "developmentSyntheticPricing:"
        in release.split("stageName: DeployDevelopment")[1].split("stageName: DeployTest")[0]
    )
    stage = (ROOT / "pipelines/templates/deploy-stage.yml").read_text()
    assert "eq(parameters.environmentKey, 'development')" in stage
    assert "rehearsal_readback.py --environment development" in stage
    assert "azureSubscription: ${{ parameters.rehearsalConnection }}" in stage


@pytest.mark.parametrize("bad", ["test", "production", "gateway", "external", "existing"])
def test_refuse_mixed_profiles(bad):
    data = config()
    if bad in {"test", "production"}:
        data["environment"] = bad
    if bad == "gateway":
        data["applications"]["modelAdapter"] = bad
    if bad == "existing":
        data["applications"]["sources"] = [{}]
    with pytest.raises(ValueError):
        support.synthetic_profile(
            data,
            {"sourceUrls": {"pricing": "https://external.invalid"}} if bad == "external" else {},
        )


def test_smoke_uses_current_caller_contract(monkeypatch):
    calls = []

    def read(path, token):
        calls.append(path)
        return (403, '{"code":"application_not_registered"}') if token else (401, "")

    monkeypatch.setattr(support, "_request", read)
    monkeypatch.setattr(support, "_token", lambda audience: "test")
    assert support.main(["smoke", "--base-url", "https://test.invalid/", "--audience", "test"]) == 0
    assert calls == ["https://test.invalid/api/capabilities"] * 2


def observation():
    answers = {}
    evidence = {}
    for kind in ("pricing", "invoice"):
        release = {
            "release_id": "rel_" + ("f" if kind == "pricing" else "e") * 24,
            "release_digest": "e" * 64,
        }
        pair = evidence[kind] = dict(release)
        for digit, decision in enumerate(("approved", "returned")):
            key = str(digit)
            if kind == "pricing":
                item = {
                    "run_id": "pr2-" + key * 32,
                    "reference": "adm-" + key * 32,
                    "request_id": "SYN-ACR-" + key * 20,
                }
                path = "/api/pricing-review/v2/requests/" + item["reference"]
                packet = {
                    "request_id": item["request_id"],
                    "packet_digest": "b" * 64,
                    "resubmission": 0,
                }
                answers[path + "/status"] = (
                    200,
                    release | item | packet | {"state": "admitted", "run_status": decision},
                )
                fields = packet | {
                    "findings": [],
                    "route": "standard-review",
                    "approval_level": "standard",
                }
                answers[path + "/result?release_id=" + release["release_id"]] = (
                    (409, {"code": "pricing_result_unavailable"}) if digit else (200, fields)
                )
            else:
                from scripts.q01.invoice_checks import cells, expected

                fields = expected(next(cells()), decision)
                item = {"run_id": "run_" + key * 24, "invoice_id": fields["invoice_id"]}
                result = {"review": "approved", "fields": fields, "receipt_id": "example"}
                answers["/api/runs/" + item["run_id"]] = (
                    200,
                    release
                    | {
                        "id": item["run_id"],
                        "status": "rejected" if digit else "completed",
                        "result": None if digit else result,
                        "inputs": {"invoice_id": item["invoice_id"]},
                        "receipts": {"test": "example"},
                    },
                )
            if not digit:
                item["result_sha256"] = reader.result_digest(fields)
            pair[decision] = item
    return evidence, answers


@pytest.mark.parametrize(
    "change",
    ["none", "release", "digest", "saved", "signature", "status", "wrong-return", "missing"],
)
def test_readback_requires_both_independent_decisions(monkeypatch, change):
    evidence, answers = observation()
    origin = "https://development.invalid"
    if change == "release":
        evidence["pricing"]["release_id"] = "rel_" + "a" * 24
    if change == "digest":
        evidence["invoice"]["approved"]["result_sha256"] = "c" * 64
    if change == "saved":
        list(answers.values())[-1][1]["result"] = {}
    if change == "signature":
        list(answers.values())[0][1]["packet_digest"] = "f" * 64
    if change == "status":
        list(answers.values())[2][1]["run_status"] = "expired"
    if change == "wrong-return":
        list(answers.values())[3][1]["code"] = "unknown"
    if change == "missing":
        del evidence["invoice"]

    def read(url, token):
        assert token == "synthetic" and url.startswith(origin + "/api/")
        status, body = answers.pop(url.removeprefix(origin))
        return status, json.dumps(body)

    monkeypatch.setattr(reader, "_request", read)
    if change == "none":
        reader.readback_decisions(origin, "synthetic", evidence)
        assert not answers
    else:
        with pytest.raises(ValueError):
            reader.readback_decisions(origin, "synthetic", evidence)


def test_storage_report_refuses_partial_and_skipped_runs(tmp_path):
    report = tmp_path / "run.xml"
    for count, extra in (
        (98, ""),
        (99, "<skipped/>"),
        (99, "<failure/>"),
        (99, "<error/>"),
        (99, ""),
    ):
        report.write_text(
            "<testsuite>" + ("<testcase>" + extra + "</testcase>") * count + "</testsuite>"
        )
        if count < 99 or extra:
            with pytest.raises(RuntimeError):
                check_report(report)
        else:
            assert check_report(report) == 99
