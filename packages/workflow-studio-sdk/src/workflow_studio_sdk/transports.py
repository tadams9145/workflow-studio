"""HTTP transports for local Studio sessions and application access tokens."""

import http.client
import json as json_codec
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from threading import RLock, Timer
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

from .errors import StudioRequestError
from .event_models import EVENT_CURSOR_PATTERN
from .list_iterators import allowed_query

_MAX_RESPONSE = 8 * 1024 * 1024
_SESSION_PATHS = {"/api/session", "/api/session/identity"}
_EVENT_PATH = r"/api/(?:runs/run_[a-f0-9]{24}|finance/cases/ACR-[0-9]{1,24})/events"
_RECONCILE_PATH = r"/api/logic/runs/run_[a-f0-9]{24}/reconcile"
_RECONCILE_QUERY = r"node_id=[a-z][a-z0-9_.-]{0,63}"
_EVENT_QUERY = rf"limit=(?:[1-9][0-9]?|100)(?:&cursor={EVENT_CURSOR_PATTERN[1:-1]})?"
_RUN = r"/api/runs/run_[a-f0-9]{24}"
_PRICING_REQUESTS = "/api/pricing-review/v2/requests"
_PRICING_REFERENCE = r"adm-[a-f0-9]{32}"
_PRICING_KEY = r"[A-Za-z0-9_.:-]{1,128}"
# Use aliases for literal dot keys only in URLs. Tilde cannot occur in the original key.
_KEY_SEGMENT = rf"(?:~[12]|(?!\.{{1,2}}(?:/|$)){_PRICING_KEY})"
_BY_PRICING_KEY = rf"{_PRICING_REQUESTS}/by-key/{_KEY_SEGMENT}"
_PRICING_ITEM = rf"{_PRICING_REQUESTS}/{_PRICING_REFERENCE}"
_PINNED_READS = (
    rf"{_PRICING_ITEM}/result\?release_id=rel_[a-f0-9]{{24}}",
    r"/api/releases/rel_[a-f0-9]{24}/eligibility\?workflow_id=[a-z][a-z0-9_.-]{0,63}",
)
_APPLICATION_GET = (
    _RUN,
    rf"{_RUN}/events\?{_EVENT_QUERY}",
    r"/api/submissions/by-key/[A-Za-z0-9_-]{8,80}",
    _BY_PRICING_KEY,
    rf"{_PRICING_ITEM}/status",
    *_PINNED_READS,
)
_APPLICATION_POST = (
    "/api/submissions",
    "/api/submissions/by-key/give-up",
    _PRICING_REQUESTS,
    rf"{_BY_PRICING_KEY}/give-up",
)


_CASE_RUN_TIMEOUT = 60.0
_CASE_RUN_PATH = r"/api/workflows/[a-z][a-z0-9_.-]{0,63}/cases/test"


def _check_request_timeout(timeout: float) -> float:
    if type(timeout) not in (float, int) or not 0.01 <= timeout <= 300:
        raise ValueError("Use an HTTP timeout between 0.01 and 300 seconds.")
    return timeout


def _request_budget(method: str, path: str, override: float | None, default: float) -> float:
    if override is not None:
        return override
    if method == "POST" and re.fullmatch(_CASE_RUN_PATH, path):
        return _CASE_RUN_TIMEOUT
    return default


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError("Duplicate Studio response field.")
    return data


@dataclass(frozen=True)
class _Response:
    status_code: int
    body: bytes

    def json(self) -> Any:
        return json_codec.loads(self.body, object_pairs_hook=_unique_fields)


def _expiration(attributes: dict[str, str], now: float) -> float:
    age = attributes.get("max-age", "")
    if re.fullmatch(r"-?[0-9]+", age):
        try:
            return now + int(age)
        except (OverflowError, ValueError):
            return now
    if "expires" not in attributes:
        return float("inf")
    try:
        expiry = parsedate_to_datetime(attributes["expires"])
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        return expiry.timestamp()
    except (OverflowError, ValueError, OSError):
        return now


class _Deadline:
    def __init__(self, timeout: float):
        self.end = time.monotonic() + timeout
        self.socket: socket.socket | None = None
        self._expired = False

    def remaining(self) -> float:
        seconds = self.end - time.monotonic()
        if self._expired or seconds <= 0:
            raise TimeoutError("The Studio request timed out.")
        return seconds

    def _interrupt(self) -> None:
        self._expired = True
        if self.socket is not None:
            try:
                self.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def __enter__(self) -> Self:
        self._timer = Timer(self.remaining(), self._interrupt)
        self._timer.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._timer.cancel()
        self._timer.join()


class _LoopbackConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, *, deadline: _Deadline):
        super().__init__(host, port, timeout=deadline.remaining())
        self.deadline = deadline

    def connect(self) -> None:
        # The origin is already a numeric loopback address. No resolver is needed.
        family = socket.AF_INET6 if self.host == "::1" else socket.AF_INET
        connection = socket.socket(family, socket.SOCK_STREAM)
        self.sock = self.deadline.socket = connection
        connection.settimeout(self.deadline.remaining())
        connection.connect((self.host, self.port))
        self.deadline.remaining()


class _ApplicationNotSent(StudioRequestError):
    def __init__(self) -> None:
        super().__init__(
            "Check application sign-in and connectivity before sending.",
            code="application_not_sent",
            outcome="not_sent",
        )


class ApplicationTransport:
    """Send an application access token to one configured Studio origin."""

    def __init__(
        self,
        base_url: str,
        token: Callable[[], str],
        *,
        timeout: float = 5,
        allow_insecure_loopback: bool = False,
    ):
        secure = re.fullmatch(
            r"https://(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?/?", base_url
        )
        loopback = allow_insecure_loopback and re.fullmatch(
            r"http://(?:127\.0\.0\.1|\[::1\]):[0-9]{1,5}/?", base_url
        )
        if not (secure or loopback):
            raise ValueError("Use a Studio HTTPS origin.")
        origin = urlsplit(base_url)
        port = origin.port
        if not origin.hostname or port == 0 or (loopback and (port is None or port < 1024)):
            raise ValueError("Use a Studio HTTPS origin.")
        if not callable(token) or type(timeout) not in (float, int) or not 0.01 <= timeout <= 300:
            raise ValueError("Supply a token provider and a bounded timeout.")
        self._host = origin.hostname
        self._port = port if port is not None else 443
        self._secure = secure is not None
        self._token = token
        self._timeout = timeout

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool = False,
    ) -> _Response:
        if follow_redirects or not (
            (method == "POST" and any(re.fullmatch(route, url) for route in _APPLICATION_POST))
            or (
                method == "GET"
                and json is None
                and any(re.fullmatch(route, url) for route in _APPLICATION_GET)
            )
        ):
            raise ValueError("Use a supported Studio application request path.")
        dispatched = False
        try:
            token = self._token()
            if (
                not isinstance(token, str)
                or len(token) > 16384
                or not re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,2}", token)
            ):
                raise ValueError("Supply a valid application access token.")
            outgoing = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
            body = None if json is None else json_codec.dumps(json, allow_nan=False).encode("utf-8")
            if body is not None:
                outgoing["Content-Type"] = "application/json"
            with _Deadline(self._timeout) as deadline:
                connection: http.client.HTTPConnection
                if self._secure:
                    connection = http.client.HTTPSConnection(
                        self._host, self._port, timeout=deadline.remaining()
                    )
                else:
                    connection = _LoopbackConnection(self._host, self._port, deadline=deadline)
                try:
                    connection.connect()
                    deadline.socket = connection.sock
                    deadline.remaining()
                    # Even a failed request() can have transmitted the whole intent.
                    dispatched = True
                    connection.request(method, url, body=body, headers=outgoing)
                    with connection.getresponse() as response:
                        if 300 <= response.status < 400:
                            raise OSError("Studio application requests cannot be redirected.")
                        raw = response.read(_MAX_RESPONSE + 1)
                        deadline.remaining()
                        if len(raw) > _MAX_RESPONSE:
                            raise ValueError("The Studio response exceeded the transport limit.")
                        return _Response(response.status, raw)
                finally:
                    connection.close()
        except Exception:
            if dispatched:
                raise
        # Avoid retaining a token provider's exception or its private text as context.
        raise _ApplicationNotSent()


class LoopbackTransport:
    """A private Studio cookie and a fresh connection for each request."""

    def __init__(
        self, base_url: str, *, timeout: float | None = None, _budget_end: float | None = None
    ):
        if (
            re.fullmatch(r"http://(?:127\.0\.0\.1|\[::1\]|localhost):[0-9]{1,5}/?", base_url)
            is None
        ):
            raise ValueError("Use an explicit HTTP loopback origin and port.")
        origin = urlsplit(base_url)
        try:
            port = origin.port
        except ValueError:
            raise ValueError("Use an explicit HTTP loopback origin and port.") from None
        if port is None or not 1024 <= port <= 65535:
            raise ValueError("Use an explicit HTTP loopback origin and port.")
        hostname = origin.hostname
        assert hostname is not None
        self._host = "127.0.0.1" if hostname == "localhost" else hostname
        self._port = port
        self._timeout = None if timeout is None else _check_request_timeout(timeout)
        self._budget_end = _budget_end
        self._cookie: tuple[str, float] | None = None
        self._closed = False
        self._lock = RLock()

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool = False,
    ) -> _Response:
        path, marker, query = url.partition("?")
        if (
            follow_redirects
            or method not in {"GET", "POST", "PUT"}
            or (
                re.fullmatch(r"/api/[a-zA-Z0-9_./-]+", path) is None
                and not re.fullmatch(rf"{_BY_PRICING_KEY}(?:/give-up)?", path)
            )
            or any(part in {"", ".", ".."} for part in path[1:].split("/"))
            or (
                marker
                and not (
                    (
                        method == "GET"
                        and (
                            (re.fullmatch(_EVENT_PATH, path) and re.fullmatch(_EVENT_QUERY, query))
                            or any(re.fullmatch(route, url) for route in _PINNED_READS)
                            or (
                                re.fullmatch(r"/api/workflow-types/[a-z][a-z0-9_.-]{0,63}", path)
                                and re.fullmatch(r"version=[1-9][0-9]{0,9}", query)
                                and int(query[8:]) < 2**31
                            )
                            or (path == "/api/logic/approvals" and query == "include_context=true")
                            or allowed_query(path, query)
                            or (
                                re.fullmatch(r"/api/workflows/[a-z][a-z0-9_.-]{0,63}/cases", path)
                                and re.fullmatch(r"revision=[1-9][0-9]*", query)
                            )
                            or (
                                re.fullmatch(_RECONCILE_PATH, path)
                                and re.fullmatch(_RECONCILE_QUERY, query)
                            )
                            or (
                                re.fullmatch(
                                    r"/api/pricing-review/v2/runs/pr2-[a-f0-9]{32}/result", path
                                )
                                and re.fullmatch(r"release_id=rel_[a-f0-9]{24}", query)
                            )
                        )
                    )
                    or (
                        method == "POST"
                        and re.fullmatch(
                            r"/api/workflow-types/[a-z][a-z0-9_.-]{0,63}/workflows", path
                        )
                        and re.fullmatch(r"version=[1-9][0-9]{0,9}", query)
                    )
                )
            )
        ):
            raise ValueError("Use a local Studio API path without redirects.")
        timeout = _request_budget(method, path, self._timeout, 5)
        if self._budget_end is not None:
            timeout = min(timeout, self._budget_end - time.monotonic())
        deadline = _Deadline(timeout)
        csrf = headers.get("x-studio-csrf", "")
        if re.fullmatch(r"[A-Za-z0-9_-]{0,256}", csrf) is None:
            raise ValueError("Invalid Studio CSRF header.")
        body = None if json is None else json_codec.dumps(json, allow_nan=False).encode("utf-8")
        outgoing = {"Accept": "application/json", "x-studio-csrf": csrf}
        if body is not None:
            outgoing["Content-Type"] = "application/json"
        if not self._lock.acquire(timeout=deadline.remaining()):
            raise TimeoutError("The Studio request timed out.")
        try:
            if self._closed:
                raise StudioRequestError(
                    "The Studio transport is closed.", code="client_closed", outcome="not_sent"
                )
            if self._cookie is not None:
                token, expiration = self._cookie
                if expiration > time.time():
                    outgoing["Cookie"] = f"studio_session={token}"
                else:
                    self._cookie = None
            with deadline:
                connection = _LoopbackConnection(self._host, self._port, deadline=deadline)
                response = None
                timed_out = False
                try:
                    connection.request(method, url, body=body, headers=outgoing)
                    response = connection.getresponse()
                    raw = response.read(_MAX_RESPONSE + 1)
                    deadline.remaining()
                    if len(raw) > _MAX_RESPONSE:
                        raise ValueError("The Studio response exceeded the transport limit.")
                    if 200 <= response.status < 300 and url in _SESSION_PATHS:
                        self._accept_cookie(response)
                    return _Response(response.status, raw)
                except TimeoutError:
                    timed_out = True
                except (OSError, http.client.HTTPException):
                    pass
                finally:
                    if response is not None:
                        response.close()
                    connection.close()
                if timed_out:
                    raise TimeoutError("The Studio request timed out.")
                deadline.remaining()
                raise OSError("The local Studio HTTP request failed.")
        finally:
            self._lock.release()

    def _accept_cookie(self, response: http.client.HTTPResponse) -> None:
        for name, header in response.getheaders():
            if name.lower() != "set-cookie":
                continue
            cookie, *parts = (part.strip() for part in header.split(";"))
            match = re.fullmatch(r"studio_session=([A-Za-z0-9_-]{0,256})", cookie)
            attributes = {}
            for part in parts:
                name, _, value = part.partition("=")
                attributes[name.strip().lower()] = value.strip()
            if (
                match is None
                or "domain" in attributes
                or "secure" in attributes
                or attributes.get("path", "/") != "/"
            ):
                continue
            now = time.time()
            expiration = _expiration(attributes, now)
            token = match[1]
            self._cookie = (token, expiration) if token and expiration > now else None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._cookie = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
