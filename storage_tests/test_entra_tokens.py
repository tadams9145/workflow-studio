"""Database sign-in with the managed identity's Entra token (06-SPECS 2.2 item 9).

Synthetic only: the platform's identity endpoint is a stand-in, and nothing leaves the
process.
"""

import email.message
import io
import json
import urllib.error
import urllib.request
import urllib.response

import pytest
from workflow_studio_server import hosted
from workflow_studio_server.store import entra
from workflow_studio_server.store.entra import (
    DATABASE_AUDIENCE,
    DatabaseTokens,
    Token,
    platform_fetch,
    token_opener,
    usable_endpoint,
)
from workflow_studio_server.store.postgres import StoreUnavailable

SECRET = "synthetic-token-value"
HEADER = "synthetic-identity-header"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def test_a_token_is_fetched_once_and_renewed_before_it_expires():
    clock, asked = Clock(), []

    def fetch(audience):
        asked.append(audience)
        return Token(f"{SECRET}-{len(asked)}", clock.now + 3600)

    tokens = DatabaseTokens(fetch, clock=clock)
    assert asked == []  # building one calls nothing
    assert tokens() == f"{SECRET}-1" and tokens() == f"{SECRET}-1"
    clock.now += 3600 - 301
    assert tokens() == f"{SECRET}-1"
    clock.now += 2  # now within five minutes of expiry
    assert tokens() == f"{SECRET}-2"
    assert asked == [DATABASE_AUDIENCE, DATABASE_AUDIENCE]


@pytest.mark.parametrize(
    "token",
    [Token("", 2_000_000.0), Token("two words", 2_000_000.0), Token(SECRET, 1_000_100.0)],
)
def test_an_unusable_token_fails_closed_and_is_not_kept(token):
    clock = Clock()
    tokens = DatabaseTokens(lambda _audience: token, clock=clock)
    with pytest.raises(StoreUnavailable) as refused:
        tokens()
    assert SECRET not in str(refused.value)
    with pytest.raises(StoreUnavailable):
        tokens()


class Network(urllib.request.BaseHandler):
    """An in-process stand-in for the network: it answers every request from ``replies``
    (status, headers, body) and records where each request went, with its headers."""

    handler_order = 100  # ahead of urllib's own handlers, so no socket is ever opened

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []
        self.timeouts = []

    def _answer(self, request):
        self.sent.append((request.full_url, dict(request.header_items())))
        self.timeouts.append(request.timeout)
        if not self.replies:
            raise urllib.error.URLError("no answer")
        status, headers, body = self.replies.pop(0)
        if isinstance(status, Exception):
            raise status
        message = email.message.Message()
        for name, value in headers.items():
            message[name] = value
        answer = urllib.response.addinfourl(io.BytesIO(body), message, request.full_url, status)
        answer.msg = "stand-in"
        return answer

    http_open = https_open = _answer


LOCAL = {"IDENTITY_ENDPOINT": "http://localhost:42356/msi/token", "IDENTITY_HEADER": HEADER}
SIDECAR = {"IDENTITY_ENDPOINT": "http://identity.example.test/msi/token", "IDENTITY_HEADER": HEADER}
TOKEN = json.dumps({"access_token": SECRET, "expires_on": "2000000"}).encode()


def fetch_with(network, environ=LOCAL):
    fetch = platform_fetch(environ, opener=token_opener(network))
    assert fetch is not None
    return fetch


@pytest.mark.parametrize("environ", [LOCAL, SIDECAR])
def test_the_platform_endpoint_is_asked_for_the_database_audience(environ):
    network = Network((200, {"Content-Type": "application/json"}, TOKEN))
    fetch = fetch_with(network, environ)
    assert network.sent == []  # building a source calls nothing
    assert fetch(DATABASE_AUDIENCE) == Token(SECRET, 2_000_000.0)
    [(url, headers)] = network.sent
    assert url.startswith(environ["IDENTITY_ENDPOINT"] + "?")
    assert "resource=https%3A%2F%2Fossrdbms-aad.database.windows.net" in url
    assert "api-version=2019-08-01" in url
    assert headers["X-identity-header"] == HEADER
    assert network.timeouts == [5]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_refused_before_the_header_leaves_the_endpoint(status):
    network = Network(
        (status, {"Location": "http://elsewhere.example.test/collect"}, b""),
        (200, {}, TOKEN),  # what a followed redirect would have been given
    )
    with pytest.raises(StoreUnavailable) as refused:
        fetch_with(network)(DATABASE_AUDIENCE)
    # One request only, to the configured endpoint: the header went nowhere else.
    assert [url.split("?")[0] for url, _headers in network.sent] == [
        "http://localhost:42356/msi/token"
    ]
    assert HEADER not in str(refused.value) and "elsewhere" not in str(refused.value)


@pytest.mark.parametrize(
    "reply",
    [
        (500, {}, b"{}"),
        (401, {}, b"{}"),
        (404, {}, b""),
        (204, {}, b""),
        (urllib.error.URLError("refused"), {}, b""),
        (OSError("reset"), {}, b""),
        (200, {}, b"not json"),
        (200, {}, b"[]"),
        (200, {}, json.dumps({"expires_on": "2000000"}).encode()),
    ],
)
def test_a_bad_endpoint_answer_fails_closed_without_showing_values(reply, monkeypatch):
    network = Network(reply)
    monkeypatch.setattr(entra, "_OPENER", token_opener(network))
    tokens = entra.database_tokens(LOCAL)
    assert tokens is not None
    with pytest.raises(StoreUnavailable) as refused:
        tokens()
    assert HEADER not in str(refused.value) and "localhost" not in str(refused.value)
    assert len(network.sent) == 1


@pytest.mark.parametrize(
    ("endpoint", "usable"),
    [
        ("http://localhost:42356/msi/token", True),
        ("http://127.0.0.1:41000/msi/token", True),
        ("http://[::1]:41000/msi/token", True),
        ("https://identity.example.test/msi/token", True),
        ("http://identity.example.test/msi/token", True),
        ("https://user:pw@identity.example.test/token", False),
        ("https://identity.example.test/token?x=1", False),
        ("https://identity.example.test/token#f", False),
        ("ftp://localhost/token", False),
        ("http://localhost:bad/token", False),
        ("http://localhost/token\n", False),
        ("not a url", False),
    ],
)
def test_the_identity_endpoint_must_be_an_unambiguous_http_url(endpoint, usable):
    assert usable_endpoint(endpoint) is usable
    environ = {"IDENTITY_ENDPOINT": endpoint, "IDENTITY_HEADER": HEADER}
    assert (platform_fetch(environ) is not None) is usable


def test_without_the_platform_endpoint_entra_sign_in_is_refused_by_name():
    assert platform_fetch({}) is None and entra.database_tokens({}) is None
    base = {"STUDIO_DATABASE_URL": "postgresql://db.example.test/studio"}
    with pytest.raises(hosted.HostedConfigError) as refused:
        hosted.load_config({**base, "STUDIO_DATABASE_AUTH": "entra"})
    assert refused.value.code == "database_auth_unavailable"
    allowed = hosted.load_config(
        {
            **base,
            "STUDIO_DATABASE_AUTH": "entra",
            "IDENTITY_ENDPOINT": "http://identity.example.test/t",
            "IDENTITY_HEADER": HEADER,
        }
    )
    assert allowed.database_auth == "entra"
    # An invalid endpoint is refused the same way.
    with pytest.raises(hosted.HostedConfigError) as invalid:
        hosted.load_config(
            {
                **base,
                "STUDIO_DATABASE_AUTH": "entra",
                "IDENTITY_ENDPOINT": "ftp://identity.example.test/t",
                "IDENTITY_HEADER": HEADER,
            }
        )
    assert invalid.value.code == "database_auth_unavailable"
    assert hosted.load_config(base).database_auth == "none"
