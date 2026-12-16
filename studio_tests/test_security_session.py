"""ST-05, ported from review sandbox/02/t1_studio_authz.py session checks."""

from fastapi.testclient import TestClient
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

CODE = "explicit-synthetic-author-code"


def test_st05_anonymous_has_no_permissions_and_cannot_mutate(tmp_path):
    s = Studio(tmp_path / "session.sqlite")
    try:
        with TestClient(create_app(s)) as c:
            session = c.get("/api/session").json()
            assert session["permissions"] == []
            assert session["subject"] != "author"
            c.headers["x-studio-csrf"] = session["csrf"]
            response = c.post("/api/workflows/service-brief/publish", json={"revision": 1})
            assert response.status_code in (401, 403)
            assert not s.items("release", "lab")
            assert c.post("/api/session/identity", json={"access_code": CODE}).status_code == 403
    finally:
        s.close()


def test_st05_explicit_sign_in_rotates_and_invalidates_old_session(tmp_path):
    s = Studio(tmp_path / "rotate.sqlite")
    try:
        app = create_app(s, fixture_access={CODE: ("lab", "author")})
        with TestClient(app) as c:
            session = c.get("/api/session").json()
            old = c.cookies.get("studio_session")
            response = c.post(
                "/api/session/identity",
                json={"access_code": CODE},
                headers={"x-studio-csrf": session["csrf"]},
            )
            assert response.status_code == 200
            assert c.cookies.get("studio_session") != old
            assert old not in app.state.sessions.records
            assert "author" in c.get("/api/session").json()["permissions"]
            # Old cookie plus old CSRF must not regain the author principal.
            c.cookies.clear()
            c.cookies.set("studio_session", old)
            assert c.post(
                "/api/workflows/service-brief/publish",
                json={"revision": 1},
                headers={"x-studio-csrf": session["csrf"]},
            ).status_code in (401, 403)
    finally:
        s.close()
