"""Lane 7C: every route declares the right it needs, in its own definition (PC-08).

The declarations replace the matching of paths to rights by their text. The legacy matcher is
kept here, word for word, so that the declarations are shown to ask for exactly what it asked.
"""

from contextlib import ExitStack

import pytest
from fastapi.routing import APIRoute
from starlette.routing import Route
from workflow_studio_server import hosted, route_rights
from workflow_studio_server.api import create_app
from workflow_studio_server.interfaces import access
from workflow_studio_server.runtime import Studio

from studio_tests.test_entra_token_mode import SETTINGS as TOKEN_SETTINGS
from studio_tests.test_pricing_hosted import PUBLIC


def legacy_right(method: str, path: str, template: str) -> str:
    """Today's `principal()` matcher, before lane 7C, applied to a concrete path."""
    if path == "/api/session/identity":
        return route_rights.SIGNED_IN
    if method == "GET":
        return "read"
    return (
        "read"
        if path == "/api/pricing-review/example-input"
        else "approve_tool"
        if method == "POST"
        and template == "/api/logic/definitions/{logic_id}/versions/{version}/approval"
        else "author_rule"
        if path.startswith(("/api/logic/definitions/", "/api/logic/assistance/"))
        or path == "/api/logic/parse"
        or (path.startswith("/api/logic/workflows/") and path.endswith("/qualify"))
        else "approve_tool"
        if path.startswith("/api/operations/") and path.endswith("/approve")
        else "activate"
        if path.startswith("/api/releases/") and path.endswith("/activate")
        else "manage_releases"
        if path.startswith("/api/releases/")
        and path.endswith(("/quarantine", "/restore", "/decline", "/retire"))
        or path == "/api/certifications"
        else "publish"
        if path.endswith("/publish")
        else "review"
        if path.startswith("/api/reviews/")
        or template == "/api/pricing-review/v2/runs/{run_id}/decision"
        else "finance_assign"
        if path.startswith("/api/finance/") and path.endswith("/assignment")
        else "submit"
        if path in ("/api/runs", "/api/submissions", "/api/submissions/by-key/give-up")
        or path == "/api/pricing-review/v2/requests"
        or path.startswith("/api/finance/")
        or template == "/api/releases/{release_id}/requests"
        else "author"
    )


def concrete(template: str) -> str:
    # A placeholder value no legacy rule keys on.
    import re

    return re.sub(r"\{[^}]+\}", "x1", template)


@pytest.fixture(params=["local", "entra", "entra-token"])
def app(request, tmp_path):
    with ExitStack() as stack:
        service = Studio(tmp_path / "rights.sqlite", fixtures=request.param != "entra-token")
        stack.callback(service.close)
        if request.param == "local":
            yield create_app(service, fixture_access={"x" * 32: ("lab", "analyst")})
        else:
            ui = tmp_path / "ui"
            ui.mkdir()
            (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
            config = hosted.load_config(
                {
                    **(TOKEN_SETTINGS if request.param == "entra-token" else {}),
                    "STUDIO_SIGN_IN_MODE": request.param,
                    "STUDIO_LISTEN_HOST": "0.0.0.0",
                    "STUDIO_PORT": "8000",
                    "STUDIO_PUBLIC_BASE_URL": PUBLIC,
                }
            )
            yield hosted.create_hosted_app(
                config, service, ui_directory=ui, worker=False, signing_keys=lambda: {}
            )


def test_every_route_declares_a_right(app):
    undeclared = []
    for route in app.routes:
        try:
            right = route_rights.required(route)
        except LookupError:
            undeclared.append(getattr(route, "path", route))
            continue
        assert right in access.RIGHTS | access.ACCESS, route
        if not isinstance(route, APIRoute):
            # Only the framework's own API reference has no definition of ours.
            assert isinstance(route, Route) and route.path in route_rights.FRAMEWORK_ROUTES
    assert undeclared == []


def test_only_the_health_check_is_public_and_few_routes_need_only_a_sign_in(app):
    public, assets, signed_in = set(), set(), set()
    for route in app.routes:
        right = route_rights.required(route)
        if right == access.PUBLIC:
            public.add(route.path)
        elif right == access.PUBLIC_ASSET:
            assets.add(route.path)
        elif right == route_rights.SIGNED_IN:
            signed_in.add(route.path)
    assert public <= {"/healthz"}
    # Only in token mode do the interface's files load before sign-in (06-SPECS 3.2).
    assert assets <= {"/{asset:path}"}
    if assets:
        assert any(getattr(r, "path", "") == "/api/access/blocks" for r in app.routes)
    assert signed_in <= {"/api/session", "/api/session/identity", "/{asset:path}"}
    assert not assets & signed_in
    # Every API route declares a right or a sign-in; none is open.
    for route in app.routes:
        if getattr(route, "path", "").startswith("/api"):
            assert route_rights.required(route) not in (access.PUBLIC, access.PUBLIC_ASSET)


def test_a_route_without_a_declaration_is_refused_by_the_check():
    bare = APIRoute("/api/bare", lambda: None, methods=["GET"])
    with pytest.raises(LookupError):
        route_rights.required(bare)
    with pytest.raises(LookupError):
        route_rights.declared({access.ROUTE_RIGHT_KEY: "everything"})


def test_declarations_ask_for_exactly_what_the_path_matcher_asked(app):
    """Session and pages are new declarations; every other route keeps its right."""
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        # Routes the path matcher never served: the access routes, and lane 7E's audit routes.
        if route.path in ("/api/session",) or route.path.startswith(
            ("/api/access/", "/api/audit/")
        ):
            continue
        # Rights the path matcher never knew, such as lane 7E's audit right, are new routes'.
        if route_rights.required(route) in ("read_audit", "read_evidence"):
            continue
        for method in route.methods - {"HEAD"}:
            # Pricing key abandonment was introduced after the legacy matcher. Like
            # generic give-up, it consumes a key and must require submit permission.
            if (method, route.path) == (
                "POST",
                "/api/pricing-review/v2/requests/by-key/{key}/give-up",
            ):
                expected = "submit"
            else:
                expected = legacy_right(method, concrete(route.path), route.path)
            assert route_rights.required(route) == expected, (method, route.path)


def test_locally_the_api_reference_needs_the_right_its_route_declares(tmp_path):
    """The framework's API reference is declared `read` (FRAMEWORK_ROUTES), and locally it is
    held to that as every other route is. Hosted gates already require a role for it."""
    from fastapi.testclient import TestClient
    from workflow_studio_server import callers
    from workflow_studio_server.demo_identities import seed_demo

    from studio_tests.security_fixtures import enroll_test_principal

    assert route_rights.FRAMEWORK_ROUTES == {"/api/openapi.json": "read"}
    with ExitStack() as stack:
        service = Studio(tmp_path / "reference.sqlite")
        stack.callback(service.close)
        seed_demo(service, "lab")
        app = create_app(service)
        anonymous = stack.enter_context(TestClient(app))
        refused = anonymous.get("/api/openapi.json")
        assert refused.status_code == 401 and refused.json()["code"] == "session_expired"
        # A session with nobody's rights behind it is refused like any read.
        anonymous.get("/api/session")
        refused = anonymous.get("/api/openapi.json")
        assert refused.status_code == 403 and refused.json()["code"] == "permission_denied"
        reader = stack.enter_context(TestClient(app))
        enroll_test_principal(reader, "analyst")
        allowed = reader.get("/api/openapi.json")
        assert allowed.status_code == 200 and allowed.json() == app.openapi()
        # A blocked reader is refused at once, as on every other route.
        callers.change_block(service, "lab", "release-owner", "analyst", True)
        blocked = reader.get("/api/openapi.json")
        assert blocked.status_code == 403 and blocked.json()["code"] == "caller_blocked"
