"""Offline evidence for preflight cost controls and the operator's GET-only checks."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from deploy.tests.test_vm_pipeline import observation
from pipelines.scripts import cost_plan, hosted_acceptance, platform_plan

NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)
ORIGIN = "https://labdemo-studio.example.eastus.azurecontainerapps.io"


def quote(target="sandbox"):
    profile = platform_plan.example(target)
    card = cost_plan.template(target, profile, 24)
    card.update(
        valid_until="2026-12-16T13:00:00+00:00",
        quoted_at=NOW.isoformat(),
        limit_usd="80",
        accrued_usd="5",
        reserve_percent=25,
        reviewed=True,
    )
    for meter in card["meters"].values():
        meter["usd"] = "0.00001"
    card["meters"]["postgres_b1ms_hour"]["usd"] = "1.00"
    return profile, card


def test_full_day_cost_uses_running_capacity_and_independent_headroom():
    data, card = quote()
    report = cost_plan.assess("sandbox", data, card, NOW)
    assert report["status"] == "within_limit"
    assert report["items_usd"]["postgres_b1ms_hour"] == "24.00"
    assert Decimal(report["forecast_usd"]) > 35
    assert Decimal(report["remaining_usd"]) + Decimal(report["forecast_usd"]) == 80
    assert card["meters"]["vcpu_second"]["units"] == "151800"
    assert card["meters"]["gib_second"]["units"] == "303600"
    assert card["meters"]["private_endpoint_hour"]["units"] == "0"
    data, card = quote("vm")
    assert card["meters"]["private_endpoint_hour"]["units"] == "72"
    assert "registry_premium_day" in card["meters"]
    assert cost_plan.assess("vm", data, card, NOW)["status"] == "within_limit"


@pytest.mark.parametrize(
    "bad",
    [
        "target",
        "region",
        "expired",
        "stale",
        "negative",
        "missing",
        "nan",
        "low",
        "over",
        "quantity",
        "unreviewed",
        "free",
        "precision",
    ],
)
def test_cost_plan_blocks_unreliable_inputs_or_overruns(bad):
    data, card = quote()
    if bad == "target":
        card["target"] = "vm"
    if bad == "region":
        data["location"] = "westus"
    if bad == "expired":
        card["valid_until"] = (NOW + timedelta(hours=23)).isoformat()
    if bad == "stale":
        card["quoted_at"] = (NOW - timedelta(days=32)).isoformat()
    if bad == "negative":
        card["accrued_usd"] = "-1"
    if bad == "missing":
        del card["meters"]["registry_basic_day"]
    if bad == "nan":
        card["meters"]["vcpu_second"]["usd"] = "NaN"
    if bad == "low":
        card["limit_usd"] = "42"
    if bad == "over":
        card["limit_usd"] = "3"
    if bad == "quantity":
        card["meters"]["vcpu_second"]["units"] = "1"
    if bad == "unreviewed":
        card["reviewed"] = False
    if bad == "free":
        card["meters"]["postgres_b1ms_hour"]["usd"] = "0"
    if bad == "precision":
        card["limit_usd"] = "45.001"
    if bad in ("low", "over"):
        assert cost_plan.assess("sandbox", data, card, NOW)["status"] == "stop"
    else:
        with pytest.raises(ValueError):
            cost_plan.assess("sandbox", data, card, NOW)


def test_acceptance_is_read_only_with_separate_identities_and_no_response_leaks():
    evidence, answers = observation()
    seen = []

    def read(url, token):
        assert url.startswith(ORIGIN + "/")
        path = url.removeprefix(ORIGIN)
        seen.append(path)
        if path.startswith("/healthz"):
            assert token is None
            return 200, ""
        if path == "/api/capabilities":
            return (403, '{"code":"application_not_registered"}') if token == "smoke" else (401, "")
        assert token == "registered"
        status, body = answers.pop(path)
        return status, json.dumps(body)

    report = hosted_acceptance.verify(ORIGIN, evidence, "smoke", "registered", read)
    assert not answers and len(seen) == 10
    assert report["reads"] == 10 and report["passed"]
    assert all(v not in json.dumps(report) for v in (ORIGIN, "registered", "SYN-ACR-", "INV-"))


@pytest.mark.parametrize(
    "bad", ["http", "host", "path", "reuse", "malformed", "extra", "duplicate", "origin"]
)
def test_acceptance_preflight_sends_nothing_on_bad_target_or_record(bad):
    evidence, _ = observation()
    origin = ORIGIN
    if bad == "http":
        origin = ORIGIN.replace("https", "http")
    if bad == "host":
        origin += ".example.invalid"
    if bad == "path":
        origin += "/admin"
    if bad == "origin":
        origin = "https://user@" + ORIGIN[8:]
    if bad == "malformed":
        evidence["invoice"]["returned"]["run_id"] = "../secret"
    if bad == "extra":
        evidence["pricing"]["approved"]["value"] = "secret"
    if bad == "duplicate":
        evidence["pricing"]["returned"]["reference"] = evidence["pricing"]["approved"]["reference"]
    with pytest.raises(ValueError):
        hosted_acceptance.verify(
            origin,
            evidence,
            "smoke",
            "smoke" if bad == "reuse" else "registered",
            lambda *_: pytest.fail("unexpected read"),
        )


@pytest.mark.parametrize("failure", ["readiness", "anonymous", "caller", "redirect", "tamper"])
def test_acceptance_stops_on_an_unhealthy_or_mismatched_response(failure):
    evidence, answers = observation()

    def read(url, token):
        path = url.removeprefix(ORIGIN)
        if failure == "redirect":
            return 302, ""
        if path.startswith("/healthz"):
            return (503 if "?" in path and failure == "readiness" else 200), ""
        if path == "/api/capabilities":
            if token is None:
                return (200 if failure == "anonymous" else 401), ""
            return 403, json.dumps(
                {"code": "wrong" if failure == "caller" else "application_not_registered"}
            )
        status, body = answers[path]
        if failure == "tamper" and "route" in body:
            body["route"] = "other"
        return status, json.dumps(body)

    with pytest.raises(ValueError):
        hosted_acceptance.verify(ORIGIN, evidence, "smoke", "registered", read)


def test_signed_identities_verify_all_ten_routes_against_the_application(tmp_path, monkeypatch):
    from workflow_studio_server import hosted
    from workflow_studio_server.telemetry import Telemetry

    from pipelines.scripts.rehearsal_readback import result_digest
    from studio_tests import entra_fixtures as fx
    from studio_tests import test_invoice_journey as invoice
    from studio_tests import test_pricing_application_api as pricing
    from studio_tests.test_certified_journey import Lab

    # The fixture drives worker turns explicitly. Exercise both sides of readiness.
    watch = hosted.WorkerWatch(Telemetry())
    monkeypatch.setattr(hosted, "WorkerWatch", lambda _: watch)
    with pricing._desk(tmp_path, 3) as (service, caller, analyst, owner, reviewer, app, release):
        space = Lab(
            service,
            {"analyst": analyst, "release-owner": owner, "requester": app, "reviewer": reviewer},
        )
        other = invoice.canvas_release(space)
        assert space.activate(other["id"]).status_code == 200
        pricing._register(owner, fx.CALLER_APP, pricing.WORKFLOW, invoice.WORKFLOW)
        for subject in (fx.CALLER_APP, fx.REVIEWER):
            invoice.grant(space, subject, "OPS")
        evidence = {
            k: {"release_id": v["id"], "release_digest": v["digest"]}
            for k, v in (("pricing", release), ("invoice", other))
        }
        for decision, source, ref in (
            ("approved", pricing.REQUEST_ID, "INV-100"),
            ("returned", pricing.SECOND.acr_id, "INV-107"),
        ):
            approved = decision == "approved"
            key = pricing._post(app, release, decision, source)
            run = pricing._status(app, key)["run_id"]
            saved = pricing._decision(reviewer, run, "approve" if approved else "return")
            expected = {"reference": key, "run_id": run, "request_id": source}
            if approved:
                expected["result_sha256"] = result_digest(saved)
            evidence["pricing"][decision] = expected
            reply = space.submit(other["id"], {"invoice_id": ref}, "check-" + decision)
            assert reply.status_code == 202, reply.text
            job = reply.json()["id"]
            packet = invoice.review_run(space, job)
            invoice.decide(space, packet, "approve" if approved else "reject")
            expected = {"run_id": job, "invoice_id": ref}
            if approved:
                expected["result_sha256"] = result_digest(packet["packet"]["fields"])
            evidence["invoice"][decision] = expected
        smoke = fx.application(fx.BROKER_APP, "WorkflowCaller")
        registered = fx.application(fx.CALLER_APP, "WorkflowCaller")
        anonymous = caller("")
        del anonymous.headers["authorization"]

        def read(url, token):
            client = {None: anonymous, smoke: caller_smoke, registered: app}[token]
            r = client.get(url.removeprefix(ORIGIN))
            return r.status_code, r.text

        caller_smoke = caller(smoke)
        assert anonymous.get("/healthz?probe=ready").status_code == 503
        space.work()
        watch.report()
        assert hosted_acceptance.verify(ORIGIN, evidence, smoke, registered, read)["reads"] == 10


def test_budget_preview_is_local_and_rejects_wrong_scope_or_currency_basis():
    data, card = quote()
    payload = cost_plan.budget_preview("sandbox", data, card, NOW)
    props = payload["properties"]
    assert props["amount"] == 80 and props["timeGrain"] == "Monthly"
    assert props["timePeriod"]["startDate"] == "2026-12-01T00:00:00Z"
    assert props["timePeriod"]["endDate"] == "2027-01-01T00:00:00Z"
    alerts = props["notifications"].values()
    assert {(x["thresholdType"], x["threshold"]) for x in alerts} == {
        ("Actual", 50),
        ("Actual", 80),
        ("Actual", 100),
        ("Forecasted", 100),
    }
    assert all(x["contactEmails"] == ["operator@example.invalid"] for x in alerts)
    card["limit_usd"] = "1.50"
    with pytest.raises(ValueError):
        cost_plan.budget_preview("sandbox", data, card, NOW)


def test_default_acceptance_cli_never_acquires_tokens_or_reads_endpoints(
    tmp_path, monkeypatch, capsys
):
    evidence, _ = observation()
    path = tmp_path / "record.json"
    path.write_text(
        json.dumps({"origin": ORIGIN, "environment": "development", "decisions": evidence})
    )
    monkeypatch.setattr(hosted_acceptance.support, "_request", lambda *_: pytest.fail("network"))
    monkeypatch.setattr(hosted_acceptance.support, "_token", lambda *_: pytest.fail("credentials"))
    assert hosted_acceptance.main(["--record", str(path)]) == 0
    assert "offline" in capsys.readouterr().out
    assert (
        hosted_acceptance.main(
            [
                "--record",
                str(path),
                "--read-development",
                "--expected-origin",
                "https://wrong.invalid",
            ]
        )
        == 1
    )
    assert ORIGIN not in capsys.readouterr().err


def test_estimate_cli_reports_dollars_and_never_prints_input_details(tmp_path, capsys):
    card = tmp_path / "card.json"
    data, prices = quote()
    current = datetime.now(UTC) - timedelta(minutes=1)
    prices.update(
        quoted_at=current.isoformat(), valid_until=(current + timedelta(days=2)).isoformat()
    )
    args = ["--target", "sandbox", "--card", str(card)]
    for amount, code in (("80", 0), ("3", 2), ("private-invalid", 1)):
        prices["limit_usd"] = amount
        card.write_text(json.dumps(prices))
        assert cost_plan.main(args) == code
        output = capsys.readouterr()
        assert (
            "private-invalid" not in output.err + output.out
            and data["subscription"] not in output.out
        )
        if code != 1:
            assert json.loads(output.out)["limit_usd"] == amount + ".00"


def test_explicit_hosted_cli_uses_supplied_tokens_once_and_emits_only_counts(
    tmp_path, monkeypatch, capsys
):
    import io

    evidence, answers = observation()
    path = tmp_path / "record.json"
    path.write_text(
        json.dumps({"origin": ORIGIN, "environment": "development", "decisions": evidence})
    )

    def read(url, token):
        path = url.removeprefix(ORIGIN)
        if path.startswith("/healthz"):
            return 200, ""
        if path == "/api/capabilities":
            return (401, "") if token is None else (403, '{"code":"application_not_registered"}')
        assert token == "registered"
        status, body = answers.pop(path)
        return status, json.dumps(body)

    monkeypatch.setattr(hosted_acceptance.support, "_request", read)
    monkeypatch.setattr(
        hosted_acceptance.sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO(b'{"smoke":"smoke","registered":"registered"}')),
    )
    assert (
        hosted_acceptance.main(
            ["--record", str(path), "--read-development", "--expected-origin", ORIGIN]
        )
        == 0
    )
    assert not answers and json.loads(capsys.readouterr().out) == {
        "passed": True,
        "reads": 10,
        "decisions_checked": 4,
    }


def test_cost_meter_quantities_track_the_templates():
    import re

    modules = platform_plan.PLATFORM / "modules"
    alerts = (modules / "alerts.bicep").read_text()
    for frequency, count in (("PT1M", 3), ("PT5M", 9), ("PT15M", 4), ("PT1H", 1)):
        assert alerts.count("frequency: '" + frequency + "'") == count
    for filename, cpu, memory in (("job", "0.5", "1Gi"), ("mock-source", "0.25", "0.5Gi")):
        text = (modules / (filename + ".bicep")).read_text()
        assert f"param cpu string = '{cpu}'" in text
        assert f"param memory string = '{memory}'" in text
    assert "param replicaTimeoutSeconds int = 600" in (modules / "job.bicep").read_text()
    for app in ("studio-app", "mock-source"):
        assert re.search(r"maxReplicas: 1\b", (modules / (app + ".bicep")).read_text())
