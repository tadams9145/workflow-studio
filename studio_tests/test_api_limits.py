"""PC-12 checks through Studio's authenticated request entry points."""

from fastapi.testclient import TestClient
from workflow_studio_sdk import Client
from workflow_studio_server.api import create_app
from workflow_studio_server.interfaces.access import Caller
from workflow_studio_server.interfaces.limits import LIMITS

from studio_tests.test_type_cases_api import (
    CASES,
    TEAM,
    create,
    panel,
    rehearse,
    release,
)
from studio_tests.test_type_cases_api import (
    lab as lab,
)
from studio_tests.test_type_cases_api import (
    open_lab as open_lab,
)


def test_body_limit_streams_and_uses_policy(lab, monkeypatch):
    monkeypatch.setenv(LIMITS["request_body_bytes"].setting, "48")
    with TestClient(create_app(lab.studio)) as transport:
        response = transport.post("/api/submissions", content=iter([b" " * 24, b" " * 25]))
        assert response.status_code == 413
        assert response.json()["code"] == "request_too_large"
        response = transport.post("/api/submissions", content=b" " * 48)
        assert response.status_code != 413


def test_api_quota_uses_verified_caller_across_sessions(lab, monkeypatch):
    monkeypatch.setenv(LIMITS["api_calls_per_minute"].setting, "2")
    app = create_app(lab.studio, fixture_access={"local-quota-requester": (TEAM, "requester")})
    with TestClient(app) as one, TestClient(app) as two:
        Client(one).sign_in_fixture("local-quota-requester")
        Client(two).sign_in_fixture("local-quota-requester")
        assert one.get("/api/capabilities").status_code == 200
        assert two.get("/api/capabilities").status_code == 200
        refuse = one.get("/api/capabilities")
        assert refuse.status_code == 429 and refuse.json()["code"] == "api_rate_limited"


def test_case_quota_covers_activation_alias_and_has_no_partial_write(lab, monkeypatch):
    create(lab)
    cases = panel(lab)["cases"]
    published = release_for_created(lab, cases)
    monkeypatch.setenv(LIMITS["case_runs_per_hour"].setting, str(len(cases) - 1))
    app = create_app(lab.studio)
    with TestClient(app) as transport:
        response = authorized(transport, app, "analyst").post(
            f"{CASES}/test", json={"revision": 1, "cases": cases}
        )
        assert response.status_code == 429 and response.json()["code"] == "case_run_limited"
        response = authorized(transport, app, "release-owner").post(
            f"/api/releases/{published['id']}/activate"
        )
        assert response.status_code == 429 and response.json()["code"] == "case_run_limited"
    assert lab.studio.get("release_governance", published["id"], TEAM)["status"] == "published"


def authorized(transport, app, subject):
    token, record = app.state.sessions.mint(TEAM, subject)
    transport.cookies.set("studio_session", token)
    transport.headers["x-studio-csrf"] = record["csrf"]
    return transport


def release_for_created(lab, cases):
    from studio_tests.test_type_cases_api import confirm, rehearse

    confirm(lab, rehearse(lab, cases))
    response = lab.publish("analyst-ticket", 1)
    assert response.status_code == 200
    return response.json()


def test_admission_rate_queue_and_replay_across_request_routes(lab, monkeypatch):
    published = release(lab)
    release_id = published["id"]
    assert lab["release-owner"].post(f"/api/releases/{release_id}/activate").status_code == 200
    monkeypatch.setenv(LIMITS["person_requests_per_hour"].setting, "1")
    monkeypatch.setenv(LIMITS["application_requests_per_hour"].setting, "2")
    monkeypatch.setenv(LIMITS["queued_runs"].setting, "2")
    app = create_app(lab.studio)

    @app.middleware("http")
    async def test_application(request, call_next):
        if request.headers.get("x-test-application") == "true":
            request.state.caller = Caller("synthetic-app", "application", frozenset({"submit"}))
        return await call_next(request)

    path = f"/api/releases/{release_id}/requests"
    with TestClient(app) as transport:
        authorized(transport, app, "requester")

        def form(key):
            return transport.post(path, json={"form": {}, "idempotency_key": key})

        first = form("limit-first")
        assert first.status_code == 202, first.text
        assert form("limit-first").json()["id"] == first.json()["id"]
        raw = {
            "release_id": release_id,
            "inputs": first.json()["inputs"],
            "idempotency_key": "limit-raw",
        }
        refuse = transport.post("/api/submissions", json=raw)
        assert refuse.status_code == 429 and refuse.json()["code"] == "request_rate_limited"
        transport.headers["x-test-application"] = "true"
        assert form("limit-second").status_code == 202
        stopped = form("limit-queue")
        assert stopped.status_code == 409 and stopped.json()["code"] == "queue_full"
        scoped = lab.studio.request_key("requester", "limit-queue")
        assert lab.studio.get("type_request", scoped, TEAM, required=False) is None
        lab.studio.work_next()
        assert form("limit-queue").status_code == 202
        lab.studio.work_next()
        refused = form("limit-app-hours")
        assert refused.status_code == 429 and refused.json()["code"] == "request_rate_limited"


def test_review_cases_and_activation_do_not_use_the_full_worker_queue(lab, monkeypatch):
    published = release(lab)
    release_id = published["id"]
    assert lab.activate(release_id).status_code == 200
    monkeypatch.setenv(LIMITS["queued_runs"].setting, "1")
    app = create_app(lab.studio)
    path = f"/api/releases/{release_id}/requests"

    with TestClient(app) as client:
        authorized(client, app, "requester")
        accepted = client.post(path, json={"form": {}, "idempotency_key": "fills-queue"})
        assert accepted.status_code == 202, accepted.text
        release_owner = lab["release-owner"]
        for transition in ("quarantine", "restore"):
            result = release_owner.post(f"/api/releases/{release_id}/{transition}")
            assert result.status_code == 200, result.text
        assert all(case["passed"] for case in rehearse(lab)["run"]["results"])
        activated = lab.activate(release_id)
        assert activated.status_code == 200, activated.text

        refused = client.post(path, json={"form": {}, "idempotency_key": "queue-still-full"})
        assert refused.status_code == 409 and refused.json()["code"] == "queue_full"
        assert lab.studio.keys("run", TEAM) == [accepted.json()["id"]]
        key = lab.studio.request_key("requester", "queue-still-full")
        assert lab.studio.get("type_request", key, TEAM, required=False) is None
