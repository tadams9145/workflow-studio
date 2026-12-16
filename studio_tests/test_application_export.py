"""The Python application transport uses HTTPS and sends only caller requests."""

import pytest
from workflow_studio_sdk import BoundWorkflow, Client, StudioRequestError
from workflow_studio_sdk.transports import ApplicationTransport

from studio_tests.test_typed_drafts import DRAFTED, ORIGINS, REVIEWED, _approved, _contract, _ticket


@pytest.mark.parametrize(
    "url",
    [
        "http://studio.invalid",
        "https://user@studio.invalid",
        "https://studio.invalid/api",
        "https://studio.invalid?target=elsewhere",
        "http://127.0.0.1:8817",
    ],
)
def test_application_requires_secure_origin(url):
    with pytest.raises(ValueError):
        ApplicationTransport(url, lambda: "synthetic")


def test_application_skips_session_and_blocks_access_outside_caller_routes():
    calls = []

    def token():
        calls.append("token")
        return "synthetic"

    with Client.application("https://studio.invalid", token) as client:
        assert client.uses_application_identity
        with pytest.raises(ValueError):
            client.transport.request("GET", "/api/reviews/review", json=None, headers={})
    assert calls == []


def test_application_checks_approved_origins_without_requesting_the_packet():
    contract = _contract(_ticket())
    with Client.application("https://studio.invalid", lambda: "synthetic") as client:
        bound = BoundWorkflow(client, contract)
        _, good = _approved(contract, DRAFTED, (REVIEWED, ORIGINS))
        assert bound._validate_run(good)
        wrong_origins = {**ORIGINS, "queue": "ai_draft"}
        _, bad = _approved(contract, DRAFTED, (REVIEWED, wrong_origins))
        with pytest.raises(StudioRequestError, match="did not match the recorded approval"):
            bound._validate_run(bad)


def test_application_ignores_session_headers_and_refuses_redirects(monkeypatch):
    calls = []

    class Redirect:
        status = 302

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    class HttpsConnection:
        sock = None

        def __init__(self, host, port, *, timeout):
            assert (host, port) == ("studio.invalid", 443)

        def connect(self):
            pass

        def request(self, method, path, *, body, headers):
            calls.append((method, path, headers))

        def getresponse(self):
            return Redirect()

        def close(self):
            pass

    monkeypatch.setattr("http.client.HTTPSConnection", HttpsConnection)
    transport = ApplicationTransport("https://studio.invalid", lambda: "synthetic")
    with pytest.raises(OSError, match="cannot be redirected"):
        transport.request(
            "POST",
            "/api/submissions",
            json={},
            headers={"Cookie": "discarded", "x-studio-csrf": "discarded"},
        )
    assert calls == [
        (
            "POST",
            "/api/submissions",
            {
                "Accept": "application/json",
                "Authorization": "Bearer synthetic",
                "Content-Type": "application/json",
            },
        )
    ]
