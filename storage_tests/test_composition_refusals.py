"""A refusal while the hosted sign-in re-reads a person's roles is answered, not raised.

The 7E/7F composition met here: 7E refuses inside the role sync, and 7F's refusal answer
takes the request. A standby is the everyday case: a first sign-in needs a write.
"""

from workflow_studio_server import entra
from workflow_studio_server.contracts import Denied

from studio_tests.test_pricing_hosted import ANALYST, PUBLIC, principal, studio  # noqa: F401


def test_a_refused_role_sync_is_answered_with_its_code(studio, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    _service, app, _sign_in = studio

    def refuse(_service, _person):
        raise Denied("not_writer", "This Studio is a standby. Try again shortly.", 503)

    monkeypatch.setattr(entra, "sync", refuse)
    with TestClient(app, base_url=PUBLIC) as client:
        answer = client.get("/api/session", headers=principal(ANALYST, "Analyst"))
    assert answer.status_code == 503 and answer.json()["code"] == "not_writer"
