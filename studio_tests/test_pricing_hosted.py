"""Item 11 D1-D3: Entra sign-in mode through real in-process HTTP with synthetic platform headers.

The headers are set by the test, standing in for the platform's built-in sign-in. Nothing
here proves a live tenant or deployment.
"""

import base64
import json
import re
from contextlib import ExitStack

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from workflow_studio_server import entra, finance, hosted, pricing_demo
from workflow_studio_server.runtime import Studio

PUBLIC = "https://studio.example.test"
OID = "http://schemas.microsoft.com/identity/claims/objectidentifier"
ROLE = "http://schemas.microsoft.com/ws/2008/06/identity/claims/role"
# Synthetic object IDs. Several begin with a digit, as real ones often do.
ANALYST = "0c4f1a52-7d3e-4b8a-9f21-5e6d7c8b9a01"
OWNER = "7a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d"
REQUESTER = "3f9e8d7c-6b5a-4c3d-9e2f-1a0b9c8d7e6f"
REVIEWER = "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e"
DEVELOPER = "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"
NOBODY = "5e5e5e5e-1111-4222-8333-444455556666"


def principal(oid, *roles, name="Synthetic Person", extra=None, idp="aad"):
    claims = [
        {"typ": OID, "val": oid},
        {"typ": "name", "val": name},
        {"typ": "preferred_username", "val": "person@example.test"},
        *({"typ": ROLE, "val": role} for role in roles),
    ]
    body = {"auth_typ": "aad", "name_typ": "name", "role_typ": ROLE, "claims": claims}
    body.update(extra or {})
    encoded = base64.b64encode(json.dumps(body).encode()).decode()
    return {
        "X-MS-CLIENT-PRINCIPAL": encoded,
        "X-MS-CLIENT-PRINCIPAL-ID": oid,
        "X-MS-CLIENT-PRINCIPAL-IDP": idp,
        "X-MS-CLIENT-PRINCIPAL-NAME": "person@example.test",
    }


@pytest.fixture
def studio(tmp_path):
    with ExitStack() as stack:
        ui = tmp_path / "ui"
        ui.mkdir()
        (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
        service = Studio(tmp_path / "hosted.sqlite")
        stack.callback(service.close)
        config = hosted.load_config(
            {
                "STUDIO_SIGN_IN_MODE": "entra",
                "STUDIO_LISTEN_HOST": "0.0.0.0",
                "STUDIO_PORT": "8000",
                "STUDIO_PUBLIC_BASE_URL": PUBLIC,
            }
        )
        app = hosted.create_hosted_app(config, service, ui_directory=ui, worker=False)

        def sign_in(oid, *roles):
            client = stack.enter_context(TestClient(app, base_url=PUBLIC))
            client.headers.update(principal(oid, *roles))
            session = client.get("/api/session")
            assert session.status_code == 200, session.text
            client.headers["x-studio-csrf"] = session.json()["csrf"]
            return client

        yield service, app, sign_in


def api_routes(app):
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/"):
            for method in sorted(route.methods - {"HEAD"}):
                path = re.sub(r"\{[^}]+\}", "x", route.path)
                yield method, path


def test_every_api_route_refuses_a_request_without_the_principal(studio):
    _service, app, sign_in = studio
    routes = list(api_routes(app))
    assert len(routes) > 50 and ("POST", "/api/session/identity") not in routes
    signed = sign_in(ANALYST, "Analyst")
    with TestClient(app, base_url=PUBLIC) as anonymous:
        for method, path in routes + [("GET", "/api/openapi.json"), ("GET", "/api/nothing")]:
            response = anonymous.request(method, path, json={} if method != "GET" else None)
            assert response.status_code == 401, (method, path, response.text)
            assert response.json()["code"] == "sign_in_required"
            # A valid session cookie without the header is refused too.
            anonymous.cookies.set("studio_session", signed.cookies.get("studio_session"))
            response = anonymous.request(
                method,
                path,
                json={} if method != "GET" else None,
                headers={"x-studio-csrf": signed.headers["x-studio-csrf"]},
            )
            assert response.status_code == 401, (method, path)
            anonymous.cookies.clear()
        assert anonymous.get("/").status_code == 401
        health = anonymous.get("/healthz")
        assert health.status_code == 200 and health.content == b""
    assert signed.get("/").status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        principal(ANALYST, "Analyst", idp="github"),
        {**principal(ANALYST, "Analyst"), "X-MS-CLIENT-PRINCIPAL-ID": OWNER},
        {k: v for k, v in principal(ANALYST, "Analyst").items() if k != "X-MS-CLIENT-PRINCIPAL-ID"},
        {**principal(ANALYST, "Analyst"), "X-MS-CLIENT-PRINCIPAL": "not base64!"},
        principal("Synthetic Analyst", "Analyst"),
        principal("analyst", "Analyst"),
        principal(ANALYST, "Analyst", extra={"auth_typ": "github"}),
        principal(ANALYST, "Analyst", extra={"claims": [{"typ": ROLE, "val": "Analyst"}]}),
    ],
)
def test_untrusted_or_malformed_principals_are_refused(studio, headers):
    _service, app, _sign_in = studio
    with TestClient(app, base_url=PUBLIC) as client:
        response = client.get("/api/session", headers=headers)
        assert response.status_code == 401 and response.json()["code"] == "sign_in_required"
        assert "set-cookie" not in response.headers


def test_the_session_is_bound_to_the_principal_on_every_request(studio):
    _service, app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    cookie = analyst.cookies.get("studio_session")
    set_cookie = analyst.get("/api/session").headers["set-cookie"].lower()
    assert "secure" in set_cookie and "httponly" in set_cookie and "samesite=strict" in set_cookie
    assert analyst.get("/api/capabilities").status_code == 200
    # Another person's header with this session cookie is refused, and the session ends.
    changed = analyst.get("/api/capabilities", headers=principal(OWNER, "ReleaseOwner"))
    assert changed.status_code == 401 and changed.json()["code"] == "session_principal_changed"
    assert cookie not in app.state.sessions.records
    assert analyst.get("/api/capabilities").status_code == 401
    # Reloading the session for the platform's person starts a fresh session.
    fresh = analyst.get("/api/session").json()
    assert fresh["subject"] == ANALYST and analyst.cookies.get("studio_session") != cookie


def test_sessions_expire_when_idle(studio):
    _service, app, sign_in = studio
    now = [1000.0]
    app.state.sessions.clock = lambda: now[0]
    analyst = sign_in(ANALYST, "Analyst")
    idle = app.state.sessions.idle
    assert 0 < idle <= 3600
    for _ in range(3):
        now[0] += idle - 1
        assert analyst.get("/api/capabilities").status_code == 200
    now[0] += idle + 1
    expired = analyst.get("/api/capabilities")
    assert expired.status_code == 401 and expired.json()["code"] == "session_expired"


def test_the_subject_is_the_object_id_and_roles_are_read_on_every_request(studio):
    service, _app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    session = analyst.get("/api/session").json()
    assert session["subject"] == ANALYST and session["sign_in_mode"] == "entra"
    assert session["roles"] == ["Analyst"] and not session["fixture_sign_in"]
    assert set(session["permissions"]) == {"read", "author", "publish"}
    assert "Synthetic Person" not in json.dumps(session)
    assert "person@example.test" not in json.dumps(session)
    assert service.get("principal", ANALYST, "lab")["permissions"] == ["author", "publish", "read"]
    assert service.get("finance_grant", ANALYST, "lab")["approval_levels"] == []
    reviewer = sign_in(REVIEWER, "Reviewer")
    assert service.get("finance_grant", REVIEWER, "lab")["approval_levels"] == [
        finance.APPROVAL_LEVEL
    ]
    assert reviewer.get("/api/session").json()["roles"] == ["Reviewer"]
    # The platform drops the role: the next request has no rights, without a new session.
    analyst.headers.update(principal(ANALYST))
    spec = pricing_demo.workflow()
    saved = analyst.put(
        f"/api/workflows/{spec.id}", json={"spec": spec.model_dump(mode="json"), "revision": 0}
    )
    assert saved.status_code == 403
    assert analyst.get("/api/session").json()["permissions"] == []
    assert not service.get("principal", ANALYST, "lab")["enabled"]
    analyst.headers.update(principal(ANALYST, "Analyst"))
    assert analyst.put(
        f"/api/workflows/{spec.id}", json={"spec": spec.model_dump(mode="json"), "revision": 0}
    ).is_success


@pytest.mark.parametrize(
    # The Auditor is a specified role from lane 7C; unknown and application roles take its
    # place as roles that grant nothing.
    "roles",
    [(), ("UnrecognizedRole",), ("BrokerCaller",), ("Administrator",), ("Analyst", "ReleaseOwner")],
)
def test_no_role_or_a_conflicting_role_set_can_do_nothing(studio, roles):
    service, app, sign_in = studio
    nobody = sign_in(NOBODY, *roles)
    session = nobody.get("/api/session").json()
    assert session["permissions"] == [] and session["subject"] == NOBODY
    for method, path in [*api_routes(app), ("GET", "/api/openapi.json")]:
        if path == "/api/session":
            continue
        response = nobody.request(method, path, json={} if method != "GET" else None)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["code"] == "role_required"
    assert service.get("finance_grant", NOBODY, "lab", required=False) is None
    assert service.get("draft", pricing_demo.WORKFLOW_ID, "lab", required=False) is None
    assert not service.items("release", "lab")


def test_hosted_auditor_can_read_and_verify_audit_without_operator_rights(studio):
    service, _app, sign_in = studio
    auditor = sign_in(NOBODY, "Auditor")
    # 06-SPECS.md sections 5 and 14: the Auditor reads the audit record and, within scope,
    # request content, and holds no right that acts on a request.
    assert auditor.get("/api/session").json()["permissions"] == [
        "read",
        "read_audit",
        "read_evidence",
    ]
    assert auditor.get("/api/audit").is_success
    assert auditor.post("/api/audit/verify").json()["status"] == "ok"
    assert auditor.post("/api/audit/reconcile").status_code == 403
    assert auditor.post("/api/audit/acknowledge").status_code == 403
    assert auditor.get("/api/audit/key-status").status_code == 403
    assert service.get("finance_grant", NOBODY, "lab", required=False) is None


def test_fixture_sign_in_and_grant_routes_are_absent(studio):
    _service, app, sign_in = studio
    owner = sign_in(OWNER, "ReleaseOwner")
    assert owner.get("/api/session").json()["fixture_sign_in"] is False
    response = owner.post("/api/session/identity", json={"access_code": "x" * 32})
    assert response.status_code == 404
    paths = {path for _method, path in api_routes(app)}
    assert not {p for p in paths if "grant" in p or "identity" in p}


def test_origin_and_host_are_checked_against_the_public_address(studio):
    _service, _app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    body = {"spec": pricing_demo.workflow().model_dump(mode="json"), "revision": 0}
    path = f"/api/workflows/{pricing_demo.WORKFLOW_ID}"
    other = analyst.put(path, json=body, headers={"origin": "https://other.example.test"})
    assert other.status_code == 403 and other.json()["code"] == "origin_denied"
    # Behind TLS termination the request scheme is http; the public origin still applies.
    assert analyst.get("/api/capabilities", headers={"host": "internal:8000"}).status_code == 403
    assert analyst.put(path, json=body, headers={"origin": PUBLIC}).is_success


def test_developer_role_reads_submits_and_builds_but_cannot_release(studio):
    _service, _app, sign_in = studio
    developer = sign_in(DEVELOPER, "Developer")
    session = developer.get("/api/session").json()
    assert session["roles"] == ["Developer"] and set(session["permissions"]) == {
        "read",
        "submit",
        "author",
        "author_uncertified",
        "author_rule",
        "publish",
    }


def test_the_seven_step_choreography_runs_with_object_id_subjects(studio):
    service, _app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    owner = sign_in(OWNER, "ReleaseOwner")
    requester = sign_in(REQUESTER, "Requester")
    reviewer = sign_in(REVIEWER, "Reviewer")

    spec = pricing_demo.workflow()
    path = f"/api/workflows/{spec.id}"
    saved = analyst.put(path, json={"spec": spec.model_dump(mode="json"), "revision": 0})
    assert saved.is_success, saved.text
    draft = {"revision": saved.json()["revision"]}
    cases = [c.model_dump(mode="json") for c in pricing_demo.example_cases()]
    tested = analyst.post(f"{path}/pricing-cases/test", json={**draft, "cases": cases}).json()
    assert tested["run"]["ran_by"] == ANALYST
    confirmed = analyst.post(
        f"{path}/pricing-cases/confirm",
        json={
            **draft,
            "results_digest": tested["run"]["results_digest"],
            "summary_digest": tested["summary"]["digest"],
        },
    )
    assert confirmed.json()["ready"], confirmed.text
    release = analyst.post(f"{path}/publish", json=draft).json()
    root = f"/api/releases/{release['id']}"
    denied = analyst.post(f"{root}/activate")
    assert denied.status_code == 403
    assert owner.post(f"{path}/publish", json=draft).status_code == 403
    evidence = owner.get(f"{root}/pricing-cases").json()
    assert evidence["confirmation"]["confirmed_by"] == ANALYST
    active = owner.post(f"{root}/activate").json()
    assert active["status"] == "active" and active["changed_by"] == OWNER
    assert active["authors"] == [ANALYST] and active["publisher"] == ANALYST

    inputs = pricing_demo.fresh_input(service.clock(), acr_id="ACR-1101")
    case = requester.put(
        "/api/finance/cases/ACR-1101",
        json={"dossier": inputs["dossier"], "expected_generation": 0, "request_key": "src-1101-a"},
    )
    assert case.is_success, case.text
    submitted = requester.post(
        "/api/submissions",
        json={"release_id": release["id"], "inputs": inputs, "idempotency_key": "hosted-1101"},
    )
    assert submitted.status_code == 202, submitted.text
    run_id = submitted.json()["id"]
    assert service.work_next()
    run = requester.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "awaiting_review", (run.get("reason"), run.get("error"))
    review_id = run["approval"]["review_id"]

    inbox = reviewer.get("/api/reviews").json()
    packet = next(r for r in inbox if r["packet"]["id"] == review_id)
    assert packet["packet"]["submitter"] == REQUESTER
    decision = {
        "packet_digest": packet["packet_digest"],
        "decision": "approve",
        "reason": "Checked the synthetic findings.",
        "idempotency_key": "hosted-decision-1",
    }
    assert requester.post(f"/api/reviews/{review_id}/decisions", json=decision).status_code == 403
    assert analyst.post(f"/api/reviews/{review_id}/decisions", json=decision).status_code == 403
    decided = reviewer.post(f"/api/reviews/{review_id}/decisions", json=decision)
    assert decided.is_success, decided.text
    assert decided.json()["decision"]["reviewer"] == REVIEWER
    assert service.work_next()
    done = requester.get(f"/api/runs/{run_id}").json()
    assert done["status"] == "completed" and done["result"]["review"] == "approved"

    claim = requester.post(
        f"/api/finance/runs/{run_id}/consume", json={"request_key": "claim-1101"}
    )
    assert claim.is_success, claim.text
    assert reviewer.get("/api/finance/cases/ACR-1101").json()["current_disposition"]
    policy = reviewer.get("/api/finance/policy").json()
    subjects = {role["subject"] for role in policy["roles"]}
    assert REVIEWER in subjects
    actors = {row["actor"] for row in service.items("security_audit", "lab")}
    assert {ANALYST, OWNER} <= actors
    assert entra.ROLE_LABELS["release-owner"] == "Release owner"


def test_the_first_page_load_binds_a_secure_session_and_refreshes_roles(studio):
    service, app, _sign_in = studio
    with TestClient(app, base_url=PUBLIC) as client:
        client.headers.update(principal(ANALYST, "Analyst"))
        page = client.get("/")
        assert page.status_code == 200 and page.text.startswith("<!doctype html>")
        cookie = page.headers["set-cookie"].lower()
        assert "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie
        token = client.cookies.get("studio_session")
        assert app.state.sessions.records[token]["subject"] == ANALYST
        assert service.get("principal", ANALYST, "lab")["enabled"]
        session = client.get("/api/session").json()
        assert session["subject"] == ANALYST and client.cookies.get("studio_session") == token
        # A later page load re-reads roles and reuses the bound session.
        client.headers.update(principal(ANALYST))
        again = client.get("/")
        assert again.status_code == 200 and "set-cookie" not in again.headers
        assert not service.get("principal", ANALYST, "lab")["enabled"]
        assert client.get("/api/session").json()["permissions"] == []


def test_a_page_load_with_a_switched_or_missing_principal_is_refused(studio):
    _service, app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    token = analyst.cookies.get("studio_session")
    switched = analyst.get("/", headers=principal(OWNER, "ReleaseOwner"))
    assert switched.status_code == 401 and switched.json()["code"] == "session_principal_changed"
    assert token not in app.state.sessions.records
    other = sign_in(REQUESTER, "Requester")
    token = other.cookies.get("studio_session")
    with TestClient(app, base_url=PUBLIC) as bare:
        bare.cookies.set("studio_session", token)
        assert bare.get("/").status_code == 401
    assert token not in app.state.sessions.records
    assert other.get("/api/capabilities").status_code == 401


def test_persisted_rights_never_lend_a_request_more_than_its_own_roles(studio, monkeypatch):
    service, _app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    assert "author" in service.get("principal", ANALYST, "lab")["permissions"]
    # An overlapping request left the analyst's rights persisted; this request is a reviewer's.
    monkeypatch.setattr(entra, "sync", lambda _service, _person: ["read", "review"])
    analyst.headers.update(principal(ANALYST, "Reviewer"))
    spec = pricing_demo.workflow()
    response = analyst.put(
        f"/api/workflows/{spec.id}", json={"spec": spec.model_dump(mode="json"), "revision": 0}
    )
    assert response.status_code == 403 and response.json()["code"] == "permission_denied"
    assert service.get("draft", spec.id, "lab", required=False) is None
    assert analyst.get("/api/session").json()["permissions"] == ["read", "review"]


def test_csrf_stays_and_forwarded_addresses_are_ignored(studio):
    _service, _app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    body = {"spec": pricing_demo.workflow().model_dump(mode="json"), "revision": 0}
    path = f"/api/workflows/{pricing_demo.WORKFLOW_ID}"
    csrf = analyst.headers.pop("x-studio-csrf")
    assert analyst.put(path, json=body).json()["code"] == "csrf_denied"
    analyst.headers["x-studio-csrf"] = csrf
    forwarded = {
        "x-forwarded-host": "evil.example.test",
        "x-forwarded-proto": "https",
        "forwarded": "host=evil.example.test;proto=https",
        "origin": "https://evil.example.test",
    }
    refused = analyst.put(path, json=body, headers=forwarded)
    assert refused.status_code == 403 and refused.json()["code"] == "origin_denied"
    assert (
        analyst.put(path, json=body, headers={"origin": "http://studio.example.test"}).status_code
        == 403
    )


def test_hosted_refusals_use_deployment_neutral_messages(studio):
    _service, _app, sign_in = studio
    analyst = sign_in(ANALYST, "Analyst")
    refusals = [
        analyst.post("/api/releases/rel_000000000000000000000000/activate"),
        analyst.post("/api/submissions", json={}),
        analyst.get("/api/capabilities", headers={"origin": "https://other.example.test"}),
    ]
    with TestClient(_app, base_url=PUBLIC) as anonymous:
        refusals.append(anonymous.get("/api/session"))
    for response in refusals:
        assert response.status_code in (401, 403), response.text
        message = response.json()["message"].lower()
        assert "fixture" not in message and "local" not in message, message


def test_outside_local_mode_the_synchronous_route_refuses_at_entry(studio):
    service, _app, sign_in = studio
    requester = sign_in(REQUESTER, "Requester")
    before = service.db.total_changes
    for body in ({}, {"release_id": "rel_000000000000000000000000", "inputs": {}}):
        refused = requester.post("/api/runs", json=body)
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "durable_required"
        assert "local" not in refused.json()["message"].lower()
    assert service.db.total_changes == before
    # Reading run history on the same path is unchanged.
    assert requester.get("/api/runs").status_code == 200
