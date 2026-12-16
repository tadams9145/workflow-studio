"""An actual Studio page binds the canvas session, even after an API-first visit."""

import io
import json
import runpy
import sys
from contextlib import nullcontext, redirect_stdout
from email.message import Message
from http.cookies import SimpleCookie
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import fixtures, hosted, server, type_packs
from workflow_studio_server.runtime import Studio

from studio_tests.test_pricing_hosted import ANALYST, principal
from studio_tests.test_pricing_hosted import studio as studio

CANVAS = {"x-studio-authoring-surface": "canvas"}


def test_header_identity_moves_to_canvas_only_on_the_page(studio, tmp_path):
    service, app, sign_in = studio
    (tmp_path / "ui" / "asset.js").write_text("// synthetic")
    client = sign_in(ANALYST, "Analyst")
    original = client.cookies["studio_session"]
    old_csrf = client.headers["x-studio-csrf"]
    path = "/api/workflow-types/pricing-review/workflows?version=2"
    body = {"id": "test-page-entry", "name": "Synthetic pricing", "optional": []}
    assert (
        client.post(path, headers=CANVAS, json=body).json()["code"] == "authoring_surface_mismatch"
    )
    assert client.get("/asset.js", headers=CANVAS).is_success
    assert client.get("/", headers={"origin": "https://other.example.test"}).status_code == 403
    assert client.cookies["studio_session"] == original
    assert app.state.sessions.lookup(original)["authoring_surface"] == "python"

    page = client.get("/")
    assert page.status_code == 200
    current = client.cookies["studio_session"]
    assert current != original
    assert app.state.sessions.find(original) is None
    assert app.state.sessions.lookup(current)["authoring_surface"] == "canvas"
    assert client.post(path, headers=CANVAS, json=body).json()["code"] == "csrf_denied"
    session = client.get("/api/session").json()
    assert session["subject"] == ANALYST and session["csrf"] != old_csrf
    client.headers["x-studio-csrf"] = session["csrf"]
    assert client.post(path, headers=CANVAS, json=body).status_code == 201
    assert service.get("draft", body["id"], "lab")["authoring_surface"] == "canvas"
    client.headers.update(principal(ANALYST))
    assert "set-cookie" not in client.get("/index.html").headers
    assert client.cookies["studio_session"] == current
    assert client.get("/api/session").json()["permissions"] == []


def test_hosted_local_page_rotates_only_the_initial_api_session(tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html>")
    service = Studio(tmp_path / "local.sqlite")
    try:
        app = hosted.create_hosted_app(
            hosted.load_config({}), service, ui_directory=tmp_path, worker=False
        )
        with TestClient(app, base_url="http://127.0.0.1:8787") as client:
            assert client.get("/api/session").json()["permissions"] == []
            original = client.cookies["studio_session"]
            assert client.get("/").is_success
            current = client.cookies["studio_session"]
            assert current != original and app.state.sessions.find(original) is None
            record = app.state.sessions.lookup(current)
            assert record["authoring_surface"] == "canvas" and record["subject"] == "anonymous"
            assert "set-cookie" not in client.get("/").headers
    finally:
        service.close()


@pytest.mark.parametrize("expired", [False, True])
def test_delayed_first_page_cannot_replace_the_workspace_after_sign_in(tmp_path, expired):
    from fastapi.responses import HTMLResponse

    service = Studio(tmp_path / "opening.sqlite")
    try:
        code = "synthetic-first-load-author"
        app = server.create_app(
            service,
            fixture_access={code: ("lab", "author")},
            boundary=hosted.load_config({}).boundary(None),
        )

        @app.get("/", response_class=HTMLResponse)
        def page():
            return "<!doctype html>"

        with TestClient(app, base_url="http://127.0.0.1:8787") as client:
            # Both navigations leave before either response arrives.
            if expired:
                old = client.get("/api/session")
                record = app.state.sessions.lookup(client.cookies["studio_session"])
                app.state.sessions.clock = lambda: record["expires"] + 1
            slow = client.get("/")
            client.cookies.clear()
            if expired:
                client.cookies.extract_cookies(old)
            first = client.get("/")
            assert slow.is_success and first.is_success
            assert "studio_session" not in first.cookies
            assert not app.state.sessions.records
            opening = client.get("/api/session", headers=CANVAS)
            assert opening.json()["subject"] == "anonymous" and opening.json()["team"] == "lab"
            if expired:
                assert opening.json()["csrf"] != old.json()["csrf"]
            assert (
                app.state.sessions.lookup(client.cookies["studio_session"])["authoring_surface"]
                == "canvas"
            )
            signed_in = client.post(
                "/api/session/identity",
                headers={**CANVAS, "x-studio-csrf": opening.json()["csrf"]},
                json={"access_code": code},
            )
            assert signed_in.is_success
            current = client.cookies["studio_session"]
            client.cookies.extract_cookies(slow)
            assert client.cookies["studio_session"] == current
            second = client.get("/api/session", headers=CANVAS)
            assert "set-cookie" not in second.headers
            assert second.json()["subject"] == "author"
            assert second.json()["csrf"] == signed_in.json()["csrf"]
            assert app.state.sessions.lookup(current)["authoring_surface"] == "canvas"
    finally:
        service.close()


def test_parallel_workspace_startup_cannot_replace_the_page_identity(tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html>")
    service = Studio(tmp_path / "concurrent.sqlite")
    try:
        app = hosted.create_hosted_app(
            hosted.load_config({}), service, ui_directory=tmp_path, worker=False
        )
        with TestClient(app, base_url="http://127.0.0.1:8787") as client:
            now = [1000.0]
            app.state.sessions.clock = lambda: now[0]
            token, _ = app.state.sessions.mint("lab", "author")
            opening = {"cookie": f"studio_session={token}"}
            page = client.get("/", headers=opening)
            assert page.is_success
            assert "set-cookie" not in client.get("/", headers=opening).headers
            # A second tab starts loading before the first response reaches the browser.
            for seconds in (0, 3, 16, 61):
                now[0] = 1000.0 + seconds
                waiting = client.get("/api/session", headers={**opening, **CANVAS})
                assert "set-cookie" not in waiting.headers
                assert waiting.status_code == 401 and waiting.json()["code"] == "session_expired"
                if seconds == 16:
                    assert "set-cookie" not in client.get("/", headers=opening).headers
            assert client.get("/api/session", headers=CANVAS).json()["subject"] == "author"
    finally:
        service.close()


def _page(handler_type, token, *, expect_start=False):
    """Exercise the loopback handler with an in-memory request and no listener."""
    handler = object.__new__(handler_type)
    handler.path, handler.command = "/", "GET"
    handler.requestline, handler.request_version = "GET / HTTP/1.1", "HTTP/1.1"
    handler.headers = Message()
    handler.headers["Host"] = "127.0.0.1:8788"
    if token is not None:
        handler.headers["Cookie"] = f"studio_session={token}"
    handler.rfile, handler.wfile = io.BytesIO(), io.BytesIO()
    handler.handle_request()
    response = handler.wfile.getvalue().decode()
    assert " 200 OK" in response
    for line in response.split("\r\n"):
        if line.startswith("Set-Cookie: "):
            cookie = SimpleCookie(line.removeprefix("Set-Cookie: "))
            if expect_start:
                assert "studio_canvas_start" in cookie and "Path=/api/session" in line
                assert "studio_session" not in cookie
                return None
            return cookie["studio_session"].value
    assert not expect_start
    return None


@pytest.fixture
def local_entry(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<!doctype html>")
    context = {}
    build = server.create_app

    def capture(service, **options):
        app = build(service, **options)
        monkeypatch.setattr(service.audit_chain, "maintenance", nullcontext)
        context["draft"] = service.get("draft", fixtures.review_template().id, "lab")
        context["sessions"] = app.state.sessions
        return app

    class NoListener:
        def __init__(self, address, handler, bind_and_activate):
            assert not bind_and_activate
            context["handler"] = handler

        def server_bind(self):
            pass

        def server_activate(self):
            pass

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.delenv("STUDIO_DATABASE_URL", raising=False)
    monkeypatch.setattr(server, "create_app", capture)
    monkeypatch.setattr(server, "ThreadingHTTPServer", NoListener)
    with redirect_stdout(io.StringIO()):
        server.run_server(
            8788, tmp_path, None, review_fixtures=True, new_database=True, no_worker=True
        )
    return context


def test_fixture_draft_is_editable_in_builder(local_entry):
    assert local_entry["draft"]["authoring_surface"] == "canvas"


def test_fresh_loopback_documents_defer_the_anonymous_session(local_entry):
    sessions, handler = local_entry["sessions"], local_entry["handler"]
    assert _page(handler, None, expect_start=True) is None
    assert _page(handler, None, expect_start=True) is None
    assert not sessions.records


def test_concurrent_page_loads_do_not_overwrite_the_signed_in_canvas(local_entry):
    sessions, handler = local_entry["sessions"], local_entry["handler"]
    token, _ = sessions.mint("lab", "author")
    first = _page(handler, token)
    assert first and sessions.lookup(first)["subject"] == "author"
    assert _page(handler, token) is None
    assert sessions.find(token) is None
    assert _page(handler, first) is None


@pytest.mark.parametrize("expired", [False, True])
def test_local_page_binds_the_existing_identity_only_while_valid(local_entry, expired):
    sessions, handler = local_entry["sessions"], local_entry["handler"]
    token, original = sessions.mint("other", "author")
    if expired:
        sessions.clock = lambda: original["expires"] + 1
    rotated = _page(handler, token, expect_start=expired)
    assert sessions.find(token) is None
    if expired:
        assert rotated is None and not sessions.records
        return
    assert rotated and rotated != token
    current = sessions.lookup(rotated)
    assert current["authoring_surface"] == "canvas" and current["csrf"] != original["csrf"]
    assert (current["team"], current["subject"]) == ("other", "author")
    assert current["expires"] == original["expires"]
    assert _page(handler, rotated) is None


@pytest.mark.parametrize("mode", ["single", "missing-header", "wrong-session"])
def test_certified_fixture_uses_the_canvas_session_and_header(tmp_path, monkeypatch, capsys, mode):
    root = Path(__file__).resolve().parents[1]
    script = root / "studio-ui/tests/certified-type-fixture.py"
    path = "/api/workflow-types/ticket-review/workflows"
    body = {"id": "one-call-ticket", "name": "Synthetic ticket", "optional": []}
    monkeypatch.setenv("STUDIO_WORKTREE", str(root))
    args = ["analyst", "POST", path]
    content = json.dumps(body)
    if mode != "single":
        headers = [None, "canvas"] if mode == "missing-header" else ["canvas", "python"]
        content = json.dumps([*args, content, *headers]) + "\n"
        args = ["--stream"]
    monkeypatch.setattr(sys, "argv", [str(script), str(tmp_path), *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(content))
    monkeypatch.setattr(sys, "path", list(sys.path))
    # The in-process fixture temporarily adds the ticket pack to the registry.
    monkeypatch.setattr(type_packs, "_registry", type_packs._registry)
    runpy.run_path(str(script))
    response = json.loads(capsys.readouterr().out)
    if mode == "single":
        assert response["status"] == 201, response
        assert response["body"]["authoring_surface"] == "canvas"
    else:
        assert response["status"] == 409, response
        assert response["body"]["code"] == "authoring_surface_mismatch"
