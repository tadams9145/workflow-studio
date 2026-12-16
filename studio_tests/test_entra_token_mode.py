"""Lane 7C: `entra-token` sign-in through real in-process HTTP (`06-SPECS.md` 3; PC-08).

Every token is signed by the test with synthetic keys, and the key set is served in-process:
no tenant, key set or sign-in service is reached. Every identity is synthetic.
"""

import re
from contextlib import ExitStack

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from workflow_studio_server import callers, finance, hosted, pricing_demo, shipped_parts
from workflow_studio_server.demo_identities import PERMISSIONS
from workflow_studio_server.entra_token import parse_key_set
from workflow_studio_server.runtime import Studio

from studio_tests import entra_fixtures as fx

PUBLIC = "https://studio.example.test"
SETTINGS = {
    "STUDIO_SIGN_IN_MODE": "entra-token",
    "STUDIO_LISTEN_HOST": "0.0.0.0",
    "STUDIO_PORT": "8000",
    "STUDIO_PUBLIC_BASE_URL": PUBLIC,
    "STUDIO_ENTRA_TENANT_ID": fx.TENANT,
    "STUDIO_ENTRA_API_AUDIENCE": fx.API,
    "STUDIO_ENTRA_API_SCOPE": fx.SCOPE,
    "STUDIO_ENTRA_SPA_CLIENT_ID": fx.API,
}


def make(tmp_path, stack, **overrides):
    ui = tmp_path / "ui"
    ui.mkdir(exist_ok=True)
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    service = Studio(tmp_path / "token.sqlite", fixtures=False)
    stack.callback(service.close)
    config = hosted.load_config({**SETTINGS, **overrides})
    app = hosted.create_hosted_app(
        config,
        service,
        ui_directory=ui,
        worker=False,
        signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
    )
    return service, app


@pytest.fixture
def studio(tmp_path):
    with ExitStack() as stack:
        service, app = make(tmp_path, stack)

        def caller(token):
            client = stack.enter_context(TestClient(app, base_url=PUBLIC))
            client.headers["authorization"] = f"Bearer {token}"
            return client

        yield service, app, caller


def api_routes(app):
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/"):
            for method in sorted(route.methods - {"HEAD"}):
                yield method, re.sub(r"\{[^}]+\}", "x1", route.path)


BAD_TOKENS = {
    "none": None,
    "issuer": fx.person(fx.ANALYST, "Analyst", iss="https://login.microsoftonline.com/x/v2.0"),
    "audience": fx.person(fx.ANALYST, "Analyst", aud="api://another"),
    "signature": fx.person(fx.ANALYST, "Analyst", pair=fx.key_pair("synthetic-key-1", seed=3)),
    "expiry": fx.person(fx.ANALYST, "Analyst", exp=fx.NOW - 3600),
    "id token": fx.id_token(fx.ANALYST, "Analyst"),
}


def test_a_bad_token_is_refused_on_every_route_with_one_code(studio):
    _service, app, _caller = studio
    routes = list(api_routes(app))
    assert len(routes) > 60
    with TestClient(app, base_url=PUBLIC) as client:
        for name, token in BAD_TOKENS.items():
            headers = {"authorization": f"Bearer {token}"} if token else {}
            for method, path in [*routes, ("GET", "/api/openapi.json")]:
                response = client.request(
                    method, path, json={} if method != "GET" else None, headers=headers
                )
                assert response.status_code == 401, (name, method, path, response.text)
                assert response.json() == {
                    "code": "token_invalid",
                    "message": "Sign in again to use this studio.",
                }
                assert response.headers["www-authenticate"] == "Bearer"
                assert "set-cookie" not in response.headers
        for header in ("Basic abc", "Bearer", "bearer  ", f"Token {fx.person(fx.ANALYST)}"):
            refused = client.get("/api/session", headers={"authorization": header})
            assert refused.status_code == 401
        two = client.get(
            "/api/session",
            headers=[("authorization", f"Bearer {fx.person(fx.ANALYST, 'Analyst')}")] * 2,
        )
        assert two.status_code == 401
        assert client.get("/healthz").status_code == 200


def test_a_person_is_known_by_object_id_with_rights_from_the_token_and_no_session(studio):
    service, _app, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    response = analyst.get("/api/session")
    assert response.status_code == 200 and "set-cookie" not in response.headers
    session = response.json()
    assert session["subject"] == fx.ANALYST and session["sign_in_mode"] == "entra-token"
    assert session["roles"] == ["Analyst"] and session["permissions"] == [
        "author",
        "publish",
        "read",
    ]
    assert "Synthetic Person" not in response.text and "example.test" not in response.text
    # The rights come from this request's token, never from the stored copy.
    service.put("principal", fx.ANALYST, "lab", {"enabled": True, "permissions": ["read"]})
    assert analyst.get("/api/session").json()["permissions"] == ["author", "publish", "read"]
    auditor = caller(fx.person(fx.AUDITOR, "Auditor"))
    assert auditor.get("/api/session").json()["permissions"] == [
        "read",
        "read_audit",
        "read_evidence",
    ]
    assert auditor.get("/api/runs").status_code == 200


@pytest.mark.parametrize("roles", [(), ("Administrator",), ("Analyst", "ReleaseOwner")])
def test_a_person_with_no_role_can_do_nothing(studio, roles):
    service, app, caller = studio
    nobody = caller(fx.person(fx.NOBODY, *roles))
    assert nobody.get("/api/session").json()["permissions"] == []
    for method, path in [*api_routes(app), ("GET", "/api/openapi.json")]:
        if path == "/api/session":
            continue
        response = nobody.request(method, path, json={} if method != "GET" else None)
        assert response.status_code == 403, (method, path)
        assert response.json()["code"] == "role_required"


def test_broker_caller_gives_no_right_and_application_roles_never_reach_people(studio):
    service, _app, caller = studio
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    broker = caller(fx.application(fx.BROKER_APP, "BrokerCaller"))
    refused = broker.post("/api/submissions", json={})
    assert refused.status_code == 403 and refused.json()["code"] == "application_not_registered"
    # Even if registered by mistake, BrokerCaller alone opens nothing.
    registered = owner.put(
        f"/api/access/applications/{fx.BROKER_APP}",
        json={"display_name": "Synthetic broker", "workflow_ids": [pricing_demo.WORKFLOW_ID]},
    )
    assert registered.status_code == 200, registered.text
    refused = broker.post("/api/submissions", json={})
    assert refused.status_code == 403 and refused.json()["code"] == "role_required"
    # A person holding an application role gets no right from it.
    person = caller(fx.person(fx.NOBODY, "WorkflowCaller", "BrokerCaller"))
    assert person.get("/api/session").json()["permissions"] == []


def test_an_unregistered_application_is_refused_with_its_own_code(studio):
    _service, app, caller = studio
    smoke = caller(fx.application(fx.SMOKE_APP, "WorkflowCaller"))
    for method, path in [("GET", "/api/session"), ("POST", "/api/submissions"), *api_routes(app)]:
        response = smoke.request(method, path, json={} if method != "GET" else None)
        assert response.status_code == 403, (method, path)
        assert response.json()["code"] == "application_not_registered"


def test_a_blocked_caller_is_refused_at_once_and_unblocking_is_audited(studio):
    service, _app, caller = studio
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    assert analyst.get("/api/workflows").status_code == 200
    blocked = owner.put(f"/api/access/blocks/{fx.ANALYST}")
    assert blocked.status_code == 200 and blocked.json()["blocked"]
    for method, path in [("GET", "/api/session"), ("GET", "/api/workflows")]:
        response = analyst.request(method, path)
        assert response.status_code == 403 and response.json()["code"] == "caller_blocked"
    # The stored rights are off too, so a run resumed for this submitter is refused.
    assert not service.get("principal", fx.ANALYST, "lab")["enabled"]
    assert [b["object_id"] for b in owner.get("/api/access/blocks").json()] == [fx.ANALYST]
    assert owner.put(f"/api/access/blocks/{fx.OWNER}").json()["code"] == "self_block"
    assert owner.delete(f"/api/access/blocks/{fx.ANALYST}").status_code == 200
    assert analyst.get("/api/workflows").status_code == 200
    assert service.get("principal", fx.ANALYST, "lab")["enabled"]
    actions = [
        r["action"] for r in service.items("security_audit", "lab") if r["target"] == fx.ANALYST
    ]
    assert {"caller_blocked", "caller_unblocked"} <= set(actions)
    # Only a release owner blocks.
    refused = analyst.put(f"/api/access/blocks/{fx.OWNER}")
    assert refused.status_code == 403 and refused.json()["code"] == "permission_denied"


def test_signing_in_writes_nothing_unless_rights_changed(studio, monkeypatch):
    from workflow_studio_server import authority
    from workflow_studio_server import finance as finance_module

    service, _app, caller = studio
    reviewer = caller(fx.person(fx.REVIEWER, "Reviewer"))
    assert reviewer.get("/api/capabilities").status_code == 200
    audited = [r for r in service.items("security_audit", "lab") if r["actor"] == fx.REVIEWER]
    assert {r["action"] for r in audited} == {"rights_changed", "scope_applied"}
    # Counted at the write transaction and at the authority writer, whatever the store.
    opened, recorded = [], []
    transaction, record = finance_module.transaction, authority.record
    monkeypatch.setattr(
        finance_module, "transaction", lambda s: (opened.append(1), transaction(s))[1]
    )
    monkeypatch.setattr(
        authority, "record", lambda *a, **k: (recorded.append(a[3]), record(*a, **k))[1]
    )
    for path in ("/api/session", "/api/capabilities", "/api/reviews", "/api/runs"):
        assert reviewer.get(path).status_code == 200
    assert opened == [] and recorded == []
    # A changed role is stored once, with its audit record.
    both = caller(fx.person(fx.REVIEWER, "Reviewer", "Requester"))
    assert both.get("/api/capabilities").status_code == 200
    assert set(service.get("principal", fx.REVIEWER, "lab")["permissions"]) == {
        "read",
        "review",
        "submit",
    }
    changed = [
        r
        for r in service.items("security_audit", "lab")
        if r["actor"] == fx.REVIEWER and r["action"] == "rights_changed"
    ]
    assert len(changed) == 2


def test_no_fixture_identity_and_no_part_approved_until_a_release_owner_approves(studio):
    service, _app, caller = studio
    for fixture in PERMISSIONS:
        assert service.get("principal", fixture, "lab", required=False) is None
    deployment = service.get("principal", shipped_parts.DEPLOYMENT, "lab")
    assert not deployment["enabled"]
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    catalog = owner.get("/api/catalog").json()
    shipped = {r["operation"]["id"]: r["status"] for r in catalog}
    assert shipped and set(shipped.values()) == {"draft"}
    for operation_id in shipped:
        governance = service.get("operation_governance", operation_id, "lab")
        assert governance["registered_by"] == shipped_parts.DEPLOYMENT
    rules = owner.get("/api/logic/approvals").json()
    assert rules and all(not rule.get("approved_by") for rule in rules), rules
    operation_id = next(iter(shipped))
    approved = owner.post(f"/api/operations/{operation_id}/approve")
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    # A restart registers nothing twice and leaves the approval standing.
    shipped_parts.register_pending(service, "lab")
    assert service.get("operation", operation_id, "lab")["status"] == "approved"


def test_the_content_security_policy_is_on_every_response(studio):
    _service, _app, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    with TestClient(_app, base_url=PUBLIC) as anonymous:
        responses = [
            analyst.get("/api/session"),
            analyst.get("/api/nothing-here"),
            analyst.post("/api/operations", json={}),
            anonymous.get("/api/session"),
            anonymous.get("/"),
            anonymous.get("/healthz"),
            analyst.get("/api/session", headers={"origin": "https://other.example.test"}),
        ]
    for response in responses:
        policy = response.headers.get("content-security-policy", "")
        assert "connect-src 'self' https://login.microsoftonline.com;" in policy, response.url
        assert "frame-ancestors 'none'" in policy
        assert "set-cookie" not in response.headers
    assert responses[-1].status_code == 403 and responses[-1].json()["code"] == "origin_denied"
    # The interface's files load before sign-in; they hold no data.
    assert responses[4].status_code == 200


def test_scopes_and_calling_applications_end_to_end(studio):
    service, _app, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    requester = caller(fx.person(fx.REQUESTER, "Requester"))
    reviewer = caller(fx.person(fx.REVIEWER, "Reviewer"))
    app_token = fx.application(fx.CALLER_APP, "WorkflowCaller")

    # Approve the shipped pricing parts, then grant the pricing scope.
    for record in owner.get("/api/catalog").json():
        if record["status"] == "draft":
            assert owner.post(f"/api/operations/{record['operation']['id']}/approve").is_success
    # Scopes apply to everyone in token mode, the release owner included.
    for person in (fx.OWNER, fx.ANALYST, fx.REQUESTER, fx.REVIEWER, fx.CALLER_APP):
        granted = owner.put(
            f"/api/access/scope-grants/pricing-review/{person}", json={"values": ["*"]}
        )
        assert granted.status_code == 200, granted.text

    spec = pricing_demo.workflow()
    path = f"/api/workflows/{spec.id}"
    saved = analyst.put(path, json={"spec": spec.model_dump(mode="json"), "revision": 0})
    assert saved.is_success, saved.text
    draft = {"revision": saved.json()["revision"]}
    cases = [c.model_dump(mode="json") for c in pricing_demo.example_cases()]
    tested = analyst.post(f"{path}/pricing-cases/test", json={**draft, "cases": cases}).json()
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
    activated = owner.post(f"/api/releases/{release['id']}/activate")
    assert activated.json().get("status") == "active", activated.text

    inputs = pricing_demo.fresh_input(service.clock(), acr_id="ACR-1201")
    case = requester.put(
        "/api/finance/cases/ACR-1201",
        json={"dossier": inputs["dossier"], "expected_generation": 0, "request_key": "src-1201"},
    )
    assert case.is_success, case.text
    body = {"release_id": release["id"], "inputs": inputs, "idempotency_key": "app-1201"}

    application = caller(app_token)
    refused = application.post("/api/submissions", json=body)
    assert refused.json()["code"] == "application_not_registered"
    # The status of a key is the caller's own, so an unregistered application gets none.
    keyed = application.get("/api/submissions/by-key/app-1201")
    assert keyed.json()["code"] == "application_not_registered"
    registered = owner.put(
        f"/api/access/applications/{fx.CALLER_APP}",
        json={"display_name": "Synthetic caller", "workflow_ids": ["another-workflow"]},
    )
    assert registered.status_code == 200
    refused = application.post("/api/submissions", json=body)
    assert refused.status_code == 403
    assert refused.json()["code"] == "application_workflow_denied"
    owner.put(
        f"/api/access/applications/{fx.CALLER_APP}",
        json={"display_name": "Synthetic caller", "workflow_ids": [spec.id]},
    )
    submitted = application.post("/api/submissions", json=body)
    assert submitted.status_code == 202, submitted.text
    run_id = submitted.json()["id"]
    assert application.get(f"/api/runs/{run_id}").status_code == 200
    # It can do nothing else.
    for method, other in [("GET", "/api/runs"), ("GET", "/api/workflows"), ("GET", "/api/session")]:
        response = application.request(method, other)
        assert response.status_code == 403, other

    assert service.work_next()
    # The requester did not submit the application's request: in scope it sees the run's
    # outline, and its content goes only to the submitter, reviewers and auditors (ID-14).
    outline = requester.get(f"/api/runs/{run_id}/outline")
    assert outline.status_code == 200 and outline.json()["content"]["visible"] is False
    run = requester.get(f"/api/runs/{run_id}")
    assert (run.status_code, run.json()["code"]) == (403, "content_not_permitted")
    # A requester's own run is not the application's to read.
    other = pricing_demo.fresh_input(service.clock(), acr_id="ACR-1202")
    assert requester.put(
        "/api/finance/cases/ACR-1202",
        json={"dossier": other["dossier"], "expected_generation": 0, "request_key": "src-1202"},
    ).is_success
    own = requester.post(
        "/api/submissions",
        json={"release_id": release["id"], "inputs": other, "idempotency_key": "person-1202"},
    )
    assert own.status_code == 202, own.text
    hidden = application.get(f"/api/runs/{own.json()['id']}")
    assert hidden.status_code == 404 and hidden.json()["code"] == "unavailable"
    events = application.get(f"/api/runs/{own.json()['id']}/events")
    assert events.status_code == 404

    # A registered application reads the status of its own key, and recovers it, and nothing
    # more: the two keyed routes confer no global read.
    own_status = application.get("/api/submissions/by-key/app-1201")
    assert own_status.status_code == 200, own_status.text
    assert own_status.json()["state"] == "accepted" and own_status.json()["run_id"] == run_id
    # Its key is not the person's, and the person's key is not its own: each is hashed with
    # the caller, and each caller sees the other's key as one never recorded.
    assert application.get("/api/submissions/by-key/person-1202").json() == {"state": "unrecorded"}
    assert requester.get("/api/submissions/by-key/app-1201").json() == {"state": "unrecorded"}
    persons = requester.get("/api/submissions/by-key/person-1202").json()
    assert persons["state"] == "accepted" and persons["run_id"] == own.json()["id"]
    # An application gives up a key it never sent, and only for itself.
    gave_up = application.post("/api/submissions/by-key/give-up", json={"key": "app-unsent"})
    assert gave_up.status_code == 200, gave_up.text
    assert gave_up.json() == {"state": "abandoned"}
    assert application.get("/api/submissions/by-key/app-unsent").json() == {"state": "abandoned"}
    assert requester.get("/api/submissions/by-key/app-unsent").json() == {"state": "unrecorded"}
    # Giving up a key that was accepted abandons nothing: it reports the run it made.
    kept = application.post("/api/submissions/by-key/give-up", json={"key": "app-1201"})
    assert kept.json()["state"] == "accepted" and kept.json()["run_id"] == run_id
    # The existing refusals stand: every other read is still refused to an application.
    for other in ("/api/reviews", "/api/review-status", "/api/audit", "/api/finance/policy"):
        assert application.get(other).status_code == 403, other
    assert application.get("/api/runs").status_code == 403

    # A reviewer whose scope is removed sees none of the type's requests.
    assert reviewer.get("/api/reviews").json()
    owner.delete(f"/api/access/scope-grants/pricing-review/{fx.REVIEWER}")
    assert reviewer.get("/api/reviews").json() == []
    assert service.get("finance_grant", fx.REVIEWER, "lab")["divisions"] == []
    owner.put(f"/api/access/scope-grants/pricing-review/{fx.REVIEWER}", json={"values": ["*"]})
    assert reviewer.get("/api/reviews").json()
    assert service.get("finance_grant", fx.REVIEWER, "lab")["divisions"] == [finance.DIVISION]
    actions = {r["action"] for r in service.items("security_audit", "lab", limit=500)}
    assert {
        "application_registered",
        "application_changed",
        "scope_granted",
        "scope_removed",
    } <= actions
    assert callers.registration(service, "lab", fx.CALLER_APP)["workflow_ids"] == [spec.id]


def test_rehearsal_applications_are_off_unless_set_and_refused_in_production(tmp_path):
    rehearsal = fx.application(fx.CALLER_APP, "Analyst")
    with ExitStack() as stack:
        (tmp_path / "off").mkdir()
        _service, app = make(tmp_path / "off", stack)
        with TestClient(app, base_url=PUBLIC) as client:
            client.headers["authorization"] = f"Bearer {rehearsal}"
            assert client.get("/api/workflows").json()["code"] == "application_not_registered"
    with ExitStack() as stack:
        (tmp_path / "on").mkdir()
        _service, app = make(tmp_path / "on", stack, STUDIO_ALLOW_ROLE_APPLICATIONS="true")
        with TestClient(app, base_url=PUBLIC) as client:
            client.headers["authorization"] = f"Bearer {rehearsal}"
            assert client.get("/api/session").json()["roles"] == ["Analyst"]
            assert client.get("/api/workflows").status_code == 200
            two = fx.application(fx.CALLER_APP, "Analyst", "ReleaseOwner")
            client.headers["authorization"] = f"Bearer {two}"
            assert client.get("/api/workflows").status_code == 403
    with pytest.raises(hosted.HostedConfigError) as refused:
        hosted.load_config(
            {**SETTINGS, "STUDIO_ALLOW_ROLE_APPLICATIONS": "true", "STUDIO_PROFILE": "production"}
        )
    assert refused.value.code == "role_applications_refused"


@pytest.mark.parametrize(
    "name",
    [
        "STUDIO_ENTRA_TENANT_ID",
        "STUDIO_ENTRA_API_AUDIENCE",
        "STUDIO_ENTRA_API_SCOPE",
        "STUDIO_ENTRA_SPA_CLIENT_ID",
    ],
)
def test_each_token_setting_is_required_and_named_without_its_value(name):
    for value in (None, "", "not a value; ok"):
        environ = {k: v for k, v in SETTINGS.items() if k != name}
        if value is not None:
            environ[name] = value
        with pytest.raises(hosted.HostedConfigError) as refused:
            hosted.load_config(environ)
        assert refused.value.code == "token_setting_required"
        assert name in refused.value.message
        assert fx.TENANT not in refused.value.message and fx.API not in refused.value.message


def test_token_mode_needs_https_and_refuses_fixture_codes(tmp_path):
    with pytest.raises(hosted.HostedConfigError):
        hosted.load_config({**SETTINGS, "STUDIO_PUBLIC_BASE_URL": "http://studio.example.test"})
    config = hosted.load_config(SETTINGS)
    assert config.sign_in_mode == "entra-token" and config.token is not None
    assert "entra-token" in repr(hosted.MODES)
    from workflow_studio_server.api import create_app

    with ExitStack() as stack:
        service = Studio(tmp_path / "codes.sqlite")
        stack.callback(service.close)
        with pytest.raises(ValueError):
            create_app(
                service,
                fixture_access={"x" * 32: ("lab", "analyst")},
                boundary=config.boundary(lambda: {}),
            )


def test_each_request_names_its_caller_in_the_shared_contract(studio):
    service, app, caller = studio
    seen = []

    @app.middleware("http")
    async def observe(request, call_next):  # registered last, so outermost: read after
        response = await call_next(request)
        seen.append(getattr(request.state, "caller", None))
        return response

    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    for application in (fx.CALLER_APP, fx.SMOKE_APP):
        owner.put(
            f"/api/access/applications/{application}",
            json={"display_name": "Synthetic caller", "workflow_ids": ["any-workflow"]},
        )
    seen.clear()
    caller(fx.application(fx.CALLER_APP, "WorkflowCaller")).get("/api/runs/run-x")
    caller(fx.application(fx.SMOKE_APP, "WorkflowCaller")).get("/api/runs/run-x")
    owner.get("/api/session")
    assert [(c.object_id, c.kind, sorted(c.rights)) for c in seen] == [
        (fx.CALLER_APP, "application", ["read", "submit"]),
        (fx.SMOKE_APP, "application", ["read", "submit"]),
        (fx.OWNER, "person", ["activate", "approve_tool", "manage_releases", "read", "read_audit"]),
    ]


def test_an_auditor_may_read_and_nothing_else(studio):
    """The Auditor's exact access in token mode: every read route, and no other right."""
    from workflow_studio_server import route_rights

    service, app, caller = studio
    auditor = caller(fx.person(fx.AUDITOR, "Auditor"))
    session = auditor.get("/api/session").json()
    assert session["roles"] == ["Auditor"]
    assert session["permissions"] == ["read", "read_audit", "read_evidence"]
    allowed, refused = [], []
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        right = route_rights.required(route)
        path = re.sub(r"\{[^}]+\}", "x1", route.path)
        for method in sorted(route.methods - {"HEAD"}):
            response = auditor.request(method, path, json={} if method != "GET" else None)
            code = response.json().get("code") if response.status_code >= 400 else None
            # Allowed exactly when the declared right is one the Auditor holds.
            if right == route_rights.SIGNED_IN or right in session["permissions"]:
                # The gate lets it through; the domain may still refuse a record it guards.
                assert code != "role_required", (method, path, code)
                allowed.append((method, path))
            else:
                assert response.status_code == 403, (method, path, response.text)
                assert code in ("permission_denied", "finance_role_denied"), (method, path)
                refused.append((method, path))
    for path in [
        "/api/runs",
        "/api/reviews",
        "/api/review-status",
        "/api/audit",
        "/api/workflows",
        "/api/catalog",
        "/api/releases",
        "/api/workflow-types",
        "/api/capabilities",
        "/api/openapi.json",
    ]:
        assert auditor.get(path).status_code == 200, path
    # Every declared right other than read is refused, and nothing else is.
    assert len(allowed) + len(refused) > 60 and not set(allowed) & set(refused)
    for denied in [
        ("POST", "/api/submissions"),
        ("POST", "/api/reviews/x1/decisions"),
        ("POST", "/api/releases/x1/activate"),
        ("POST", "/api/operations/x1/approve"),
        ("PUT", "/api/workflows/x1"),
        ("PUT", "/api/access/scope-grants/x1/x1"),
        ("PUT", "/api/access/blocks/x1"),
        ("PUT", "/api/access/applications/x1"),
    ]:
        assert denied in refused, denied
    # Never a reviewer: no approval level, and its stored rights match the token exactly.
    stored = service.get("principal", fx.AUDITOR, "lab")
    assert stored == {"enabled": True, "permissions": ["read", "read_audit", "read_evidence"]}
    # Audit rights alone give no Finance division.
    assert service.get("finance_grant", fx.AUDITOR, "lab", required=False) is None


def test_an_auditor_reads_pricing_requests_only_within_scope(studio):
    service, _app, caller = studio
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    auditor = caller(fx.person(fx.AUDITOR, "Auditor"))
    # Without a pricing scope the type's records are not the auditor's to read.
    refused = auditor.get("/api/finance/policy")
    assert refused.status_code == 403 and refused.json()["code"] == "finance_role_denied"
    assert service.get("finance_grant", fx.AUDITOR, "lab", required=False) is None
    owner.put(f"/api/access/scope-grants/pricing-review/{fx.AUDITOR}", json={"values": ["*"]})
    assert auditor.get("/api/finance/policy").status_code == 200
    grant = service.get("finance_grant", fx.AUDITOR, "lab")
    # Scoped reading only: the division, and never an approval level.
    assert grant == {"divisions": [finance.DIVISION], "approval_levels": []}
    # Removing the scope takes the division away again.
    owner.delete(f"/api/access/scope-grants/pricing-review/{fx.AUDITOR}")
    refused = auditor.get("/api/finance/policy")
    assert refused.status_code == 403 and refused.json()["code"] == "finance_role_denied"
    assert service.get("finance_grant", fx.AUDITOR, "lab")["divisions"] == []
    # A scope never lends a right: still no decision, submission or assignment.
    for method, path in [
        ("PUT", "/api/finance/cases/ACR-1401"),
        ("POST", "/api/finance/cases/ACR-1401/assignment"),
    ]:
        assert auditor.request(method, path, json={}).status_code in (403, 422)
        assert auditor.request(method, path, json={}).json().get("code") != "ok"


def test_the_interface_page_carries_its_sign_in_settings_and_nothing_secret(studio):
    import html as html_module
    import json as json_module

    _service, app, _caller = studio
    with TestClient(app, base_url=PUBLIC) as anonymous:
        for path in ("/", "/runs/run_x", "/index.html"):
            page = anonymous.get(path)
            assert page.status_code == 200 and "set-cookie" not in page.headers
            found = re.search(r'<meta name="studio-sign-in" content="([^"]+)">', page.text)
            assert found, path
            assert page.text.startswith("<!doctype html>"), "the doctype stays first"
            settings = json_module.loads(html_module.unescape(found.group(1)))
            assert settings == {
                "mode": "entra-token",
                "authority": f"https://login.microsoftonline.com/{fx.TENANT}",
                "clientId": fx.API,
                "scope": f"api://{fx.API}/{fx.SCOPE}",
            }
        # The page holds no data and no token: the API still needs one.
        assert anonymous.get("/api/session").status_code == 401


def test_header_and_local_pages_carry_no_sign_in_settings(tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><head><title>Studio</title></head>")
    with ExitStack() as stack:
        service = Studio(tmp_path / "header.sqlite")
        stack.callback(service.close)
        config = hosted.load_config({**SETTINGS, "STUDIO_SIGN_IN_MODE": "entra"})
        app = hosted.create_hosted_app(config, service, ui_directory=ui, worker=False)
        with TestClient(app, base_url=PUBLIC) as client:
            from studio_tests.test_pricing_hosted import ANALYST, principal

            page = client.get("/", headers=principal(ANALYST, "Analyst"))
            assert page.status_code == 200 and "studio-sign-in" not in page.text


@pytest.mark.parametrize(
    ("method", "path", "admitted"),
    [
        ("GET", "/healthz", True),
        ("HEAD", "/healthz", True),
        ("GET", "/", True),
        ("GET", "/assets/app.js", True),
        ("GET", "/runs/run_x", True),
        ("HEAD", "/", True),
        ("POST", "/", False),
        ("PUT", "/assets/app.js", False),
        ("GET", "/api", False),
        ("GET", "/api/", False),
        ("GET", "/API/session", False),
        ("GET", "/api/nothing-here", False),
        ("GET", "/api/openapi.json", False),
        ("GET", "/api/session", False),
        ("POST", "/healthz", False),
    ],
)
def test_without_a_token_only_the_health_check_and_shell_files_answer(
    studio, method, path, admitted
):
    _service, app, _caller = studio
    with TestClient(app, base_url=PUBLIC) as anonymous:
        response = anonymous.request(method, path)
        if admitted:
            assert response.status_code == 200, (method, path, response.status_code)
        else:
            assert response.status_code in (401, 405), (method, path, response.status_code)
            if response.status_code == 401:
                assert response.json()["code"] == "token_invalid"
        assert "set-cookie" not in response.headers


def test_ready_probe_is_public_only_for_get_and_head(studio):
    _service, app, _caller = studio
    with TestClient(app, base_url=PUBLIC) as anonymous:
        for method in ("GET", "HEAD"):
            response = anonymous.request(method, "/healthz?probe=ready")
            assert response.status_code == 503
            assert response.content == b""
            assert "set-cookie" not in response.headers
        wrong_probe = anonymous.get("/healthz?probe=unknown")
        assert wrong_probe.status_code == 404 and wrong_probe.content == b""
        assert anonymous.post("/healthz?probe=ready").status_code == 401
        assert anonymous.get("/api/health").status_code == 401


def test_shell_files_never_serve_api_or_data(studio):
    _service, _app, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    # With a token, a non-GET to the shell is still refused, and the API stays the API.
    assert analyst.post("/", json={}).status_code == 404
    assert analyst.get("/api/nothing-here").status_code == 404
    applicant = caller(fx.application(fx.SMOKE_APP, "WorkflowCaller"))
    assert applicant.get("/api/session").json()["code"] == "application_not_registered"
