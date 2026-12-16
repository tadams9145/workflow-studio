"""Sign in to PostgreSQL with the service's managed identity (06-SPECS 2.2 item 9; C-05).

With ``STUDIO_DATABASE_AUTH=entra`` each new connection uses a fresh Entra token as its
password, renewed before it expires. No password exists anywhere. The token comes from the
container platform's identity endpoint, read from the environment the platform sets, at the
moment of the call. The token and the endpoint's header are never logged or kept beyond
their lifetime.

Everything fails closed: no endpoint, an endpoint that does not answer, or an answer without
a usable token, is ``StoreUnavailable`` with a message that names the cause and no value.
Building a source calls nothing.
"""

import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .postgres import StoreUnavailable

# The audience Azure Database for PostgreSQL accepts for Entra sign-in.
DATABASE_AUDIENCE = "https://ossrdbms-aad.database.windows.net"
# A token is renewed when it has less than this long left, so a connection never starts
# with a token about to expire.
RENEW_BEFORE_SECONDS = 300
_MAX_ANSWER = 64 * 1024


@dataclass(frozen=True)
class Token:
    value: str
    expires_at: float


# A fetch asks the platform for a token for an audience.
Fetch = Callable[[str], Token]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The identity header goes to the configured endpoint only. urllib would follow a
    redirect to any address the answer names and send the header there; here a redirect is
    an answer like any other non-200 (the broker's credentialed calls follow the same rule)."""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


def token_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    """urllib's opener with redirects refused. Tests add an in-process network stand-in."""
    return urllib.request.build_opener(_NoRedirect(), *handlers)


_OPENER = token_opener()


def usable_endpoint(endpoint: str) -> bool:
    # The platform supplies the trusted endpoint. Its internal HTTP address can vary.
    if any(character.isspace() or ord(character) < 32 for character in endpoint):
        return False
    try:
        parts = urllib.parse.urlsplit(endpoint)
        host = parts.hostname
        parts.port  # noqa: B018 - a malformed port raises here
    except ValueError:
        return False
    if not host or parts.username is not None or parts.password is not None:
        return False
    if parts.query or parts.fragment:
        return False
    return parts.scheme in {"http", "https"}


def platform_fetch(
    environ: Mapping[str, str],
    *,
    seconds: float = 5,
    opener: urllib.request.OpenerDirector | None = None,
    client_id: str | None = None,
) -> Fetch | None:
    """The container platform's identity endpoint, or None when the platform set none or set
    one the identity header may not be sent to; the caller then refuses to start by name."""
    endpoint = environ.get("IDENTITY_ENDPOINT")
    header = environ.get("IDENTITY_HEADER")
    if not endpoint or not header or not usable_endpoint(endpoint):
        return None
    send = opener or _OPENER

    def fetch(audience: str) -> Token:
        parameters = {"resource": audience, "api-version": "2019-08-01"}
        if client_id is not None:
            parameters["client_id"] = client_id
        query = urllib.parse.urlencode(parameters)
        request = urllib.request.Request(
            f"{endpoint}?{query}", headers={"X-IDENTITY-HEADER": header}
        )
        try:
            with send.open(request, timeout=seconds) as answer:
                if answer.status != 200:
                    raise ValueError("Only a 200 answer carries a token.")
                body = json.loads(answer.read(_MAX_ANSWER))
        except (urllib.error.URLError, OSError, ValueError):
            # A redirect, an error status, no answer or a malformed one: never a token.
            raise StoreUnavailable("The platform's identity endpoint did not answer.") from None
        token = body.get("access_token") if isinstance(body, dict) else None
        expires = body.get("expires_on") if isinstance(body, dict) else None
        try:
            expires_at = float(expires) if expires is not None else 0.0
        except (TypeError, ValueError):
            expires_at = 0.0
        return Token(token if isinstance(token, str) else "", expires_at)

    return fetch


class DatabaseTokens:
    """The password callable a PostgreSQL connection asks for: a current token, cached
    until it nears expiry. Thread-safe; one fetch at a time."""

    def __init__(
        self,
        fetch: Fetch,
        *,
        audience: str = DATABASE_AUDIENCE,
        clock: Callable[[], float] = time.time,
        renew_before: float = RENEW_BEFORE_SECONDS,
    ) -> None:
        self._fetch = fetch
        self._audience = audience
        self._clock = clock
        self._renew_before = renew_before
        self._lock = threading.Lock()
        self._token: Token | None = None

    def __call__(self) -> str:
        with self._lock:
            now = self._clock()
            if self._token is None or self._token.expires_at - now <= self._renew_before:
                self._token = None
                token = self._fetch(self._audience)
                if not token.value or any(c.isspace() for c in token.value):
                    raise StoreUnavailable("The identity endpoint gave no usable token.")
                if (
                    not math.isfinite(token.expires_at)
                    or token.expires_at - now <= self._renew_before
                ):
                    raise StoreUnavailable("The identity endpoint gave a token about to expire.")
                self._token = token
            return self._token.value


def database_tokens(environ: Mapping[str, str]) -> DatabaseTokens | None:
    """The token source for ``STUDIO_DATABASE_AUTH=entra``, or None when the platform has
    no identity endpoint; the caller refuses to start by name."""
    fetch = platform_fetch(environ, client_id=environ.get("AZURE_CLIENT_ID") or None)
    return None if fetch is None else DatabaseTokens(fetch)
