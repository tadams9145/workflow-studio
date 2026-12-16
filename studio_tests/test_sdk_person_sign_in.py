"""Exercise the SDK's authorization-code flow with a synthetic browser and provider."""

import asyncio
import base64
import json
from email.message import Message
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request

import pytest
from workflow_studio_sdk import (
    AsyncClient,
    Client,
    PersonSignIn,
    StudioRequestError,
    person_sign_in,
)
from workflow_studio_sdk.cli import main

from studio_tests import entra_fixtures as fx
from studio_tests.test_entra_token_mode import PUBLIC
from studio_tests.test_pricing_v2_token_mode import _approve_shipped_parts
from studio_tests.test_pricing_v2_token_mode import studio as studio


@pytest.fixture
def login_flow(studio, monkeypatch):
    _, caller = studio
    token = fx.person(fx.ANALYST, "Developer")
    author = caller(token)
    author.headers.pop("authorization")  # Only the SDK can supply the bearer header.
    redirects = []
    callback_status = []
    requests = []
    listener_closed = []

    class Listener:
        def __init__(self, address, handler):
            assert address == ("127.0.0.1", 8809)
            self.handler = handler

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            listener_closed.append(True)

        def handle_request(self):
            query = redirects[-1]
            state = "wrong-state" if not callback_status else query["state"][0]
            request = SimpleNamespace(
                path="/oauth/callback?" + urlencode({"code": "synthetic-code", "state": state}),
                headers=SimpleNamespace(get_all=lambda _name: ["127.0.0.1:8809"]),
                wfile=BytesIO(),
                send_response=callback_status.append,
                send_header=lambda *_: None,
                end_headers=lambda: None,
            )
            self.handler.do_GET(request)
            assert b"synthetic-code" not in request.wfile.getvalue()

    def browser(url, *, new):
        redirect = urlsplit(url)
        assert redirect.geturl().startswith("https://issuer.invalid/development/authorize?")
        redirects.append(parse_qs(redirect.query))
        return True

    class Reply(BytesIO):
        code = 200

    class Transport:
        def open(self, request, *, timeout):
            requests.append((request, timeout))
            if request.full_url.endswith("/token"):
                return Reply(json.dumps({"token_type": "Bearer", "access_token": token}).encode())
            assert request.get_header("Authorization") == f"Bearer {token}"
            response = author.request(
                request.get_method(),
                request.full_url,
                headers=dict(request.header_items()),
                content=request.data,
            )
            assert "set-cookie" not in response.headers
            result = Reply(response.content)
            result.code = response.status_code
            return result

    monkeypatch.setattr(person_sign_in, "HTTPServer", Listener)
    monkeypatch.setattr(person_sign_in.webbrowser, "open", browser)
    monkeypatch.setattr(person_sign_in, "_opener", lambda *_: Transport())
    config = PersonSignIn("https://issuer.invalid/development", "studio", "api://studio/edit", 8809)
    return config, requests, redirects, callback_status, listener_closed


def test_login_uses_pkce_and_keeps_the_session_only_for_its_command(login_flow, capsys):
    config, requests, redirects, callback_status, listener_closed = login_flow
    with Client.login(PUBLIC, config) as client:
        assert client.csrf == ""
    assert client._owned_transport._token == ""
    assert callback_status == [400, 200] and listener_closed == [True]
    token_request, session_request = [request for request, _ in requests]
    assert token_request.full_url == "https://issuer.invalid/development/token"
    exchange = parse_qs(token_request.data.decode())
    assert exchange["redirect_uri"] == [config.redirect_uri]
    assert exchange["code"] == ["synthetic-code"]
    assert exchange["grant_type"] == ["authorization_code"]
    assert redirects[0]["code_challenge_method"] == ["S256"]
    challenge = sha256(exchange["code_verifier"][0].encode()).digest()
    assert redirects[0]["code_challenge"] == [
        base64.urlsafe_b64encode(challenge).decode().rstrip("=")
    ]
    assert session_request.full_url == PUBLIC + "/api/session"
    assert requests[0][1] <= 15
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("studio_cookie", [False, True])
def test_token_login_ignores_affinity_but_rejects_a_studio_cookie(
    login_flow, monkeypatch, studio_cookie
):
    config, *_ = login_flow
    opener = person_sign_in._opener
    jars = []

    def with_affinity(*handlers):
        if handlers:
            jar = handlers[0].cookiejar
            jars.append(jar)
            headers = Message()
            headers.add_header("Set-Cookie", "proxy_affinity=synthetic; Path=/; Secure")
            if studio_cookie:
                headers.add_header("Set-Cookie", "studio_session=synthetic; Path=/; Secure")
            jar.extract_cookies(
                SimpleNamespace(info=lambda: headers), Request(PUBLIC + "/api/session")
            )
            assert len(jar) == 1 + studio_cookie
        return opener(*handlers)

    monkeypatch.setattr(person_sign_in, "_opener", with_affinity)
    if studio_cookie:
        with pytest.raises(StudioRequestError, match="Invalid Studio session response"):
            Client.login(PUBLIC, config)
    else:
        with Client.login(PUBLIC, config) as client:
            assert client.csrf == ""
    assert len(jars) == 1 and not jars[0]


@pytest.mark.parametrize("key", ["legacy:1", "~1", "~2"])
@pytest.mark.parametrize(("method", "suffix"), [("GET", ""), ("POST", "/give-up")])
def test_person_transport_reaches_legacy_pricing_keys(monkeypatch, key, method, suffix):
    transport = person_sign_in.PersonTransport(PUBLIC, "synthetic")
    path = f"/api/pricing-review/v2/requests/by-key/{key}{suffix}"

    def respond(request, *, timeout):
        assert request.get_method() == method
        assert request.full_url == PUBLIC + path
        reply = BytesIO(b"{}")
        reply.code = 200
        return reply

    monkeypatch.setattr(transport._http, "open", respond)
    try:
        assert transport.request(method, path, json=None, headers={}).status_code == 200
    finally:
        transport.close()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/workflows/legacy:1"),
        ("GET", "/api/pricing-review/v2/requests/by-key/~3"),
        ("GET", "/api/pricing-review/v2/requests/by-key/~1?extra=1"),
        ("GET", "/api/pricing-review/v2/requests/by-key/legacy:1/give-up"),
        ("POST", "/api/pricing-review/v2/requests/by-key/~1"),
        ("PUT", "/api/pricing-review/v2/requests/by-key/legacy:1"),
    ],
)
def test_person_transport_limits_extra_key_characters_to_supported_routes(
    monkeypatch, method, path
):
    transport = person_sign_in.PersonTransport(PUBLIC, "synthetic")
    monkeypatch.setattr(transport._http, "open", lambda *_a, **_kw: pytest.fail("unexpected call"))
    try:
        with pytest.raises(ValueError, match="Studio API path"):
            transport.request(method, path, json=None, headers={})
    finally:
        transport.close()


@pytest.mark.parametrize("caller_kind", ["sync", "async", "cli"])
def test_person_can_rehearse_confirm_and_submit(studio, login_flow, caller_kind, tmp_path, capsys):
    _, caller = studio
    _approve_shipped_parts(caller(fx.person(fx.OWNER, "ReleaseOwner")))
    config, requests, *_ = login_flow
    workflow_id = "new-intake"
    create = ("supplier-onboarding", workflow_id, "Synthetic supplier")

    async def author():
        async with await AsyncClient.login(PUBLIC, config) as client:
            draft = await client.create_from_type(*create)
            revision = draft["revision"]
            examples = (await client.read_cases(workflow_id, revision)).cases
            panel = await client.run_cases(workflow_id, revision, examples)
            assert panel.can_confirm and all(row["passed"] for row in panel.run.results)
            assert (await client.confirm_cases(workflow_id, panel)).ready
            return await client.submit_for_activation(workflow_id, revision)

    def command(*args):
        arguments = [
            "login",
            "--origin",
            PUBLIC,
            "--authority",
            config.authority,
            "--client-id",
            config.client_id,
            "--scope",
            config.scope,
            "--redirect-port",
            str(config.redirect_port),
            "--",
            *args,
        ]
        assert main(arguments) == 0
        return json.loads(capsys.readouterr().out)

    if caller_kind == "async":
        release = asyncio.run(author())
    elif caller_kind == "cli":
        draft = command("create-from-type", *create)
        revision = str(draft["revision"])
        examples = command("cases", workflow_id, revision, "--definitions")
        path = tmp_path / "examples.json"
        path.write_text(json.dumps(examples))
        panel = command("run-cases", workflow_id, revision, str(path))
        assert panel["can_confirm"] and all(row["passed"] for row in panel["run"]["results"])
        saved = tmp_path / "panel.json"
        saved.write_text(json.dumps(panel))
        assert command("confirm-cases", workflow_id, str(saved))["ready"]
        release = command("submit-for-activation", workflow_id, revision)
    else:
        with Client.login(PUBLIC, config) as client:
            draft = client.create_from_type(*create)
            revision = draft["revision"]
            examples = client.read_cases(workflow_id, revision).cases
            panel = client.run_cases(workflow_id, revision, examples)
            assert panel.can_confirm and all(row["passed"] for row in panel.run.results)
            assert client.confirm_cases(workflow_id, panel).ready
            release = client.submit_for_activation(workflow_id, revision)
    assert release["workflow_id"] == workflow_id and release["version"] == 1
    studio_calls = [request for request, _ in requests if request.full_url.startswith(PUBLIC)]
    assert all(not call.has_header("Cookie") for call in studio_calls)
    assert sum(call.full_url.endswith("/api/session") for call in studio_calls) == (
        5 if caller_kind == "cli" else 1
    )


@pytest.mark.parametrize("mode", ["local", "entra", "entra-token"])
@pytest.mark.parametrize("csrf", ["", " ", "a" * 257, None])
def test_cookie_transport_always_requires_a_valid_csrf(mode, csrf):
    response = {"csrf": csrf, "sign_in_mode": mode, "fixture_sign_in": False, "subject": fx.ANALYST}
    transport = SimpleNamespace(
        request=lambda *_args, **kwargs: SimpleNamespace(status_code=200, json=lambda: response)
    )
    with pytest.raises(StudioRequestError):
        Client(transport)
    response["csrf"] = "synthetic-csrf"
    with Client(transport) as client:
        response["csrf"] = csrf
        with pytest.raises(StudioRequestError):
            client.sign_in_fixture("synthetic-code")
        assert client.csrf == "synthetic-csrf"


@pytest.mark.parametrize(
    "change",
    [
        {"sign_in_mode": "local"},
        {"sign_in_mode": "entra"},
        {"sign_in_mode": None},
        {"subject": ""},
        {"fixture_sign_in": True},
        {"fixture_sign_in": 0},
        {"csrf": " "},
    ],
)
def test_person_transport_does_not_excuse_malformed_or_cookie_sessions(change, monkeypatch):
    session = {
        "csrf": "",
        "sign_in_mode": "entra-token",
        "fixture_sign_in": False,
        "subject": fx.ANALYST,
        **change,
    }
    transport = person_sign_in.PersonTransport(PUBLIC, "synthetic")
    monkeypatch.setattr(
        transport,
        "request",
        lambda *_a, **_kw: SimpleNamespace(status_code=200, json=lambda: session),
    )
    monkeypatch.setattr(person_sign_in.PersonTransport, "login", lambda *_a, **_kw: transport)
    config = PersonSignIn("https://issuer.invalid/development", "studio", "api://studio/edit", 8809)
    with pytest.raises(StudioRequestError):
        Client.login(PUBLIC, config)
    assert transport._token == ""
