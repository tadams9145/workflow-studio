"""A development Studio session using authorization code with PKCE."""

from __future__ import annotations

import base64
import http.cookiejar
import json as json_codec
import re
import secrets
import socket
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from .transports import _BY_PRICING_KEY, _check_request_timeout, _request_budget, _Response

_MAX_BODY = 8 * 1024 * 1024


def _https_url(value: str, *, origin: bool = False) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or any(not char.isascii() or char.isspace() or not char.isprintable() for char in value)
        or (origin and url.path not in ("", "/"))
        or (not origin and not re.fullmatch(r"/[A-Za-z0-9_./-]+/?", url.path))
        or any(part in {".", ".."} for part in url.path.split("/"))
    ):
        raise ValueError("Use an explicit HTTPS development origin and authorization authority.")
    if url.port is not None and not 1 <= url.port <= 65535:
        raise ValueError("Invalid HTTPS port.")
    return value.rstrip("/")


@dataclass(frozen=True)
class PersonSignIn:
    authority: str
    client_id: str
    scope: str
    redirect_port: int

    def __post_init__(self) -> None:
        _https_url(self.authority)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", self.client_id):
            raise ValueError("Use the development public-client ID.")
        if (
            not self.scope
            or len(self.scope) > 512
            or not self.scope.isascii()
            or not self.scope.isprintable()
        ):
            raise ValueError("Use the development delegated API scope.")
        if type(self.redirect_port) is not int or not 1024 <= self.redirect_port <= 65535:
            raise ValueError("Use the registered loopback redirect port.")

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.redirect_port}/oauth/callback"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), *handlers)


def _receive_code(url: str, config: PersonSignIn, state: str, timeout: float) -> str:
    accepted: str | None = None
    refused = False

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            nonlocal accepted, refused
            try:
                path = urlsplit(self.path)
            except ValueError:
                self.send_error(400, "Invalid Studio sign-in callback.")
                return
            status, text = 400, b"Invalid Studio sign-in callback."
            if (
                self.headers.get_all("Host") == [f"127.0.0.1:{config.redirect_port}"]
                and path.path == "/oauth/callback"
                and not path.netloc
                and len(path.query) <= 4096
            ):
                try:
                    query = parse_qs(path.query, max_num_fields=12)
                except ValueError:
                    query = {}
                returned = query.get("state", [""])
                codes = query.get("code", [])
                if (
                    len(returned) == 1
                    and returned[0].isascii()
                    and secrets.compare_digest(state, returned[0])
                ):
                    if "error" in query:
                        refused = True
                    elif len(codes) == 1 and len(codes[0]) <= 3072:
                        accepted = codes[0]
                        status, text = 200, b"Studio sign-in received. Return to the command line."
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

    class LoopbackCallback(HTTPServer):
        def get_request(self) -> tuple[socket.socket, Any]:
            connection, address = super().get_request()
            connection.settimeout(min(2, self.timeout if self.timeout is not None else 2))
            return connection, address

    with LoopbackCallback(("127.0.0.1", config.redirect_port), Callback) as listener:
        if not webbrowser.open(url, new=1):
            raise OSError("The system browser could not open Studio sign-in.")
        deadline = time.monotonic() + timeout
        while accepted is None and not refused:
            listener.timeout = deadline - time.monotonic()
            if listener.timeout <= 0:
                raise TimeoutError("Studio sign-in timed out.")
            listener.handle_request()
    if accepted is None:
        raise ValueError("Studio sign-in was declined.")
    return accepted


def _exchange(authority: str, data: dict[str, str], timeout: float) -> str:
    request = urllib.request.Request(
        f"{authority}/token",
        data=urlencode(data).encode("ascii"),
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Token response is too large.")
        document = json_codec.loads(raw)
        if not isinstance(document, dict) or str(document.get("token_type")).lower() != "bearer":
            raise ValueError("Expected a bearer access token.")
        token = document.get("access_token")
        if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,2}", token) is None:
            raise ValueError("Invalid access token.")
    except (OSError, ValueError):
        raise ValueError("Studio sign-in did not return a valid access token.") from None
    return token


class PersonTransport:
    """Keep the access token and the Studio session cookie in this client only."""

    def __init__(self, origin: str, token: str, *, request_timeout: float | None = None):
        self._origin = _https_url(origin, origin=True)
        self._token = token
        self._request_timeout = (
            None if request_timeout is None else _check_request_timeout(request_timeout)
        )
        self._cookies = http.cookiejar.CookieJar()
        self._http = _opener(urllib.request.HTTPCookieProcessor(self._cookies))

    @classmethod
    def login(
        cls,
        origin: str,
        config: PersonSignIn,
        *,
        timeout: float = 120,
        request_timeout: float | None = None,
    ) -> PersonTransport:
        origin = _https_url(origin, origin=True)
        if type(timeout) not in (int, float) or not 1 <= timeout <= 300:
            raise ValueError("Use a sign-in timeout between 1 and 300 seconds.")
        if request_timeout is not None:
            _check_request_timeout(request_timeout)
        authority = _https_url(config.authority)
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(32)
        challenge = (
            base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
        )
        common = {
            "client_id": config.client_id,
            "scope": config.scope,
            "redirect_uri": config.redirect_uri,
        }
        query = urlencode(
            {
                **common,
                "response_type": "code",
                "response_mode": "query",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        code = _receive_code(f"{authority}/authorize?{query}", config, state, timeout)
        token = _exchange(
            authority,
            {
                **common,
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
            },
            min(15, timeout),
        )
        return cls(origin, token, request_timeout=request_timeout)

    def is_token_session(self, session: dict[str, Any]) -> bool:
        """Only a bearer response with no session cookie can omit the CSRF value."""
        return (
            bool(self._token)
            and not any(cookie.name == "studio_session" for cookie in self._cookies)
            and session.get("sign_in_mode") == "entra-token"
            and session.get("fixture_sign_in") is False
            and isinstance(session.get("subject"), str)
            and bool(session["subject"].strip())
            and session.get("csrf") == ""
        )

    def close(self) -> None:
        self._token = ""
        self._cookies.clear()

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool = False,
    ) -> _Response:
        if not self._token:
            raise ValueError("The Studio sign-in session is closed.")
        path, _, _query = url.partition("?")
        if (
            follow_redirects
            or method not in {"GET", "POST", "PUT"}
            or not (
                re.fullmatch(r"/api/[A-Za-z0-9_./-]+(?:\?[A-Za-z0-9_.=&%-]+)?", url)
                or (method == "GET" and re.fullmatch(_BY_PRICING_KEY, url))
                or (method == "POST" and re.fullmatch(rf"{_BY_PRICING_KEY}/give-up", url))
            )
            or any(part in {"", ".", ".."} for part in path[1:].split("/"))
        ):
            raise ValueError("Use a Studio API path without redirects.")
        csrf = headers.get("x-studio-csrf", "")
        if re.fullmatch(r"[A-Za-z0-9_-]{0,256}", csrf) is None:
            raise ValueError("Invalid Studio CSRF header.")
        request = urllib.request.Request(
            self._origin + url,
            method=method,
            data=None if json is None else json_codec.dumps(json, allow_nan=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "x-studio-csrf": csrf,
            },
        )
        try:
            response = self._http.open(
                request, timeout=_request_budget(method, path, self._request_timeout, 15)
            )
        except urllib.error.HTTPError as error:
            response = error
        with response:
            raw = response.read(_MAX_BODY + 1)
            if len(raw) > _MAX_BODY:
                raise ValueError("The Studio response exceeded the transport limit.")
            return _Response(response.code, raw)
