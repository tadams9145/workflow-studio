"""Offline 7F checks against the real HTTP boundary and the hosted worker."""

import json
from contextlib import ExitStack
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import hosted, pricing_demo
from workflow_studio_server.model_adapter import Reply
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.test_pricing_hosted import PUBLIC, REQUESTER, REVIEWER, principal


def app_fixture(tmp_path, stack, *, settings=None, adapter=None, worker=False):
    (tmp_path / "index.html").write_text("<title>Synthetic studio</title>")
    service = Studio(tmp_path / "studio.sqlite", model_adapter=adapter)
    stack.callback(service.close)
    config = hosted.load_config(
        {"STUDIO_SIGN_IN_MODE": "entra", "STUDIO_PUBLIC_BASE_URL": PUBLIC, **(settings or {})}
    )
    app = hosted.create_hosted_app(config, service, ui_directory=tmp_path, worker=worker)
    return service, app


def signed_in(stack, app, identity, role, *, name="Synthetic Person"):
    client = stack.enter_context(TestClient(app, base_url=PUBLIC))
    client.headers.update(principal(identity, role, name=name))
    session = client.get("/api/session")
    assert session.is_success
    client.headers["x-studio-csrf"] = session.json()["csrf"]
    return client


def test_full_synthetic_review_exports_only_metadata(tmp_path, capsys):
    from workflow_studio_server.demo_identities import seed_local_roles

    marker = "private-review-marker"

    class MarkerModel:
        def invoke(self, operation_id, inputs):
            return Reply("candidate", {"summary": marker}, marker, marker)

    with ExitStack() as stack:
        service, app = app_fixture(
            tmp_path, stack, settings={"STUDIO_TELEMETRY": "azure-monitor"}, adapter=MarkerModel()
        )
        seed_local_roles(service, "lab")
        spec = pricing_demo.workflow()
        service.save("lab", spec, 0, actor="analyst")
        qualify_pricing_draft(service, 1)
        release = service.publish("lab", spec.id, 1, actor="analyst")
        service.activate("lab", release["id"], actor="release-owner")
        requester = signed_in(stack, app, REQUESTER, "Requester", name=f"{marker}@example.test")
        reviewer = signed_in(stack, app, REVIEWER, "Reviewer")

        route = "/api/finance/cases/ACR-7001"
        inputs = pricing_demo.fresh_input(service.clock(), acr_id="ACR-7001")
        # The current workflow accepts source documents inline with the submitted dossier.
        dossier = inputs["dossier"]
        old_id = dossier["changes"][0]["id"]
        dossier["changes"][0]["id"] = marker
        dossier["documents"][0]["text"] = dossier["documents"][0]["text"].replace(
            f"CHANGE|{old_id}|", f"CHANGE|{marker}|"
        )
        case = requester.put(
            route,
            json={
                "dossier": inputs["dossier"],
                "expected_generation": 0,
                "request_key": "case-701",
            },
        )
        assert case.is_success, case.text
        request_id = str(uuid4())
        submitted = requester.post(
            "/api/submissions",
            params={"excluded": marker},
            headers={"x-request-id": request_id},
            json={"release_id": release["id"], "inputs": inputs, "idempotency_key": marker},
        )
        assert submitted.status_code == 202, submitted.text
        assert submitted.headers["x-request-id"] == request_id
        assert service.work_next()
        run = requester.get("/api/runs/" + submitted.json()["id"]).json()
        assert run["status"] == "awaiting_review", run["reason"]
        review_id = run["approval"]["review_id"]
        packet = reviewer.get(f"/api/reviews/{review_id}").json()
        assert marker in json.dumps(packet)
        decision = {
            "packet_digest": packet["packet_digest"],
            "decision": "approve",
            "reason": marker,
            "idempotency_key": "marker-decision",
        }
        path = f"/api/reviews/{review_id}/decisions"
        assert requester.post(path, json=decision).status_code == 403
        assert reviewer.post(path, json=decision).is_success
        assert service.work_next()
        assert requester.get("/api/runs/" + run["id"]).json()["status"] == "completed"
        assert (
            requester.get("/api/unknown/" + marker, headers={"x-request-id": marker}).status_code
            == 404
        )
        assert (
            requester.get("/healthz?probe=ready").status_code == 503
        )  # Manual worker has no heartbeat.

    output = capsys.readouterr()
    assert "private-review-marker" not in output.out + output.err
    rows = [json.loads(line) for line in output.out.splitlines()]
    assert any(
        row["event"] == "request"
        and row["request_id"] == request_id
        and row["route"] == "/api/submissions"
        and row["status"] == 202
        and row["roles"] == ["requester"]
        for row in rows
    )
    assert any(row["event"] == "refusal" and row["code"] == "permission_denied" for row in rows)
    steps = {row["call_id"]: row for row in rows if row["event"] == "step"}
    calls = [row for row in rows if row["event"] == "broker_call"]
    assert calls and all(row["call_id"] in steps for row in calls)
    assert any(row["operation_id"] == pricing_demo.MODEL_OPERATION for row in calls)
    assert any(row["event"] == "queue" for row in rows)
    assert any(row["event"] == "writer" and row["writer"] is True for row in rows)


def test_health_probes_offer_no_detail_and_a_standby_is_ready(tmp_path, capsys, monkeypatch):
    from workflow_studio_server.health import StoreHealth

    with ExitStack() as stack:
        service, app = app_fixture(tmp_path, stack)
        monkeypatch.setattr(service, "store_health", lambda: StoreHealth(0, True, False))
        anonymous = stack.enter_context(TestClient(app, base_url=PUBLIC))
        for path in ("/healthz", "/healthz?probe=ready"):
            response = anonymous.get(path)
            assert response.status_code == 200 and response.content == b""
            assert "set-cookie" not in response.headers
        assert anonymous.get("/api/health").status_code == 401
        signed = signed_in(stack, app, REQUESTER, "Requester")
        assert signed.get("/api/health").json() == {
            "live": True,
            "ready": True,
            "writer": False,
            "schema": 0,
        }
        monkeypatch.setattr(service, "store_health", lambda: StoreHealth(1, False, False))
        assert anonymous.get("/healthz?probe=ready").status_code == 503
        monkeypatch.setattr(service, "store_health", lambda: StoreHealth(None, False, None))
        assert anonymous.get("/healthz?probe=ready").status_code == 503
    assert capsys.readouterr().out == ""


def test_hosted_worker_restarts_then_fails_liveness(tmp_path, monkeypatch, capsys):
    stopped = Event()
    attempts = 0

    def failing_work(_service):
        nonlocal attempts
        attempts += 1
        raise RuntimeError("private-worker-marker")

    monkeypatch.setattr(Studio, "work_next", failing_work)
    from workflow_studio_server.health import WorkerWatch

    original = WorkerWatch.supervise

    def observe(watch, *args):
        try:
            original(watch, *args)
        finally:
            stopped.set()

    monkeypatch.setattr(WorkerWatch, "supervise", observe)
    with ExitStack() as stack:
        _service, app = app_fixture(
            tmp_path, stack, settings={"STUDIO_TELEMETRY": "azure-monitor"}, worker=True
        )
        client = stack.enter_context(TestClient(app, base_url=PUBLIC))
        assert stopped.wait(4)
        assert client.get("/healthz").status_code == 503
        assert client.get("/healthz?probe=ready").status_code == 503
    assert attempts == 3
    output = capsys.readouterr().out
    assert "private-worker-marker" not in output
    assert sum(json.loads(line)["event"] == "worker_restart" for line in output.splitlines()) == 2


def test_writer_requires_a_recent_worker_heartbeat():
    from workflow_studio_server.health import Health, StoreHealth, WorkerWatch
    from workflow_studio_server.telemetry import Telemetry

    now = 100.0
    telemetry = Telemetry()
    watch = WorkerWatch(telemetry, clock=lambda: now)
    health = Health(lambda: StoreHealth(0, True, True), watch, telemetry)
    assert not health.details().ready
    watch.report()
    now += 30
    assert health.details().ready
    now += 0.001
    assert not health.details().ready


def test_malformed_telemetry_setting_names_only_the_setting():
    with pytest.raises(hosted.HostedConfigError, match="STUDIO_TELEMETRY") as error:
        hosted.load_config({"STUDIO_TELEMETRY": "private-configuration-value"})
    assert "private-configuration-value" not in str(error.value)
