"""Liveness, readiness and the health detail in every sign-in mode (06-SPECS 6; 7C's rules).

The platform's two probes share the one public path the shared access rule admits, so the
route's declaration and the gate's predicate agree in every mode. Each probe answers with a
status and no data; any detail needs a signed-in person with the read right.
"""

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from workflow_studio_server import route_rights
from workflow_studio_server.interfaces import access

from studio_tests.test_pricing_hosted import PUBLIC
from studio_tests.test_route_rights import app  # noqa: F401


def test_every_public_declaration_is_admitted_by_the_shared_predicate(app):  # noqa: F811
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        declared = route_rights.required(route)
        for method in route.methods:
            admitted = access.admits_without_sign_in(declared, method, route.path)
            if declared == access.PUBLIC:
                assert admitted, (method, route.path)
                assert route.path == access.HEALTH_PATH
            elif declared != access.PUBLIC_ASSET:
                assert not admitted, (method, route.path)


def test_the_probes_answer_anonymously_with_no_data(app):  # noqa: F811
    hosted = any(getattr(r, "path", "") == "/healthz" for r in app.routes)
    with TestClient(app, base_url=PUBLIC) as anonymous:
        if not hosted:
            # The local Studio publishes no probes, and nothing else answers anonymously there.
            assert anonymous.get("/healthz").status_code == 404
            return
        for query in ("", "?probe=ready"):
            for method in ("GET", "HEAD"):
                answer = anonymous.request(method, "/healthz" + query)
                assert answer.status_code in (200, 503), (method, query)
                assert answer.content == b""
                assert "set-cookie" not in answer.headers
        # The manual test app runs no worker, so it is live and not yet ready.
        assert anonymous.get("/healthz").status_code == 200
        assert anonymous.get("/healthz?probe=ready").status_code == 503
        assert anonymous.get("/healthz?probe=other").status_code == 404
        assert anonymous.get("/healthz?probe=other").content == b""
        # Readiness has no path of its own beside the one public health check.
        assert "/readyz" not in {getattr(r, "path", "") for r in app.routes}
        detail = anonymous.get("/api/health")
        assert detail.status_code == 401 and "ready" not in detail.text


def test_the_health_detail_needs_the_read_right(app):  # noqa: F811
    detail = next((r for r in app.routes if getattr(r, "path", "") == "/api/health"), None)
    if detail is None:
        return  # the local Studio has no health detail
    assert route_rights.required(detail) == "read"
    reader = access.Caller("synthetic-reader", "person", frozenset({"read"}))
    nobody = access.Caller("synthetic-nobody", "person", frozenset())
    assert access.allows("read", reader) and not access.allows("read", nobody)
