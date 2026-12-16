"""Desk cookies point to in-memory, explicitly signed-in Studio clients."""

import re
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from workflow_studio_sdk import Client, StudioRequestError

from .web import DeskError

COOKIE = "finance_desk_session"
SESSION_AGE = 3600
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,256}")
_PERMISSIONS = {"read", "author", "submit", "review", "finance_assign"}


@dataclass(frozen=True)
class Identity:
    subject: str
    team: str
    permissions: tuple[str, ...]


@dataclass
class Session:
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    expires: float = field(default_factory=lambda: time.monotonic() + SESSION_AGE)
    lock: Lock = field(default_factory=Lock)
    client: Client | None = None
    identity: Identity | None = None

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
        self.client = None
        self.identity = None


def _read(client: Client, path: str) -> Any:
    try:
        response = client.transport.request(
            "GET",
            path,
            json=None,
            headers={"x-studio-csrf": client.csrf},
            follow_redirects=False,
        )
        if response.status_code in (401, 403):
            raise DeskError(403, "permission_denied", "Studio denied access for this identity.")
        if response.status_code != 200:
            raise ValueError("Session read failed.")
        return response.json()
    except (StudioRequestError, AttributeError, ValueError, TypeError, OSError, RecursionError):
        raise DeskError(
            502, "studio_unavailable", "Studio session authority is unavailable."
        ) from None


def identity(client: Client) -> Identity:
    metadata = _read(client, "/api/session")
    if not isinstance(metadata, dict):
        raise DeskError(502, "invalid_response", "Studio returned invalid session metadata.")
    subject, team, csrf, permissions = (
        metadata.get(key) for key in ("subject", "team", "csrf", "permissions")
    )
    if (
        type(subject) is not str
        or _IDENTIFIER.fullmatch(subject) is None
        or type(team) is not str
        or _IDENTIFIER.fullmatch(team) is None
        or type(csrf) is not str
        or _TOKEN.fullmatch(csrf) is None
        or type(permissions) is not list
        or len(permissions) > 32
        or any(type(permission) is not str or len(permission) > 64 for permission in permissions)
    ):
        raise DeskError(502, "invalid_response", "Studio returned invalid session metadata.")
    if not secrets.compare_digest(csrf, client.csrf):
        raise DeskError(401, "session_expired", "Sign in again with a current fixture code.")
    if "read" not in permissions:
        raise DeskError(403, "permission_denied", "Studio denied access for this identity.")
    # The metadata endpoint can mint a session and does not check the principal's
    # enabled flag. A protected read enforces the current server-side grant.
    _read(client, "/api/capabilities")
    return Identity(subject, team, tuple(sorted(_PERMISSIONS.intersection(permissions))))


class Sessions:
    def __init__(self, factory: Callable[[], Client]):
        self.factory = factory
        self.records: dict[str, Session] = {}
        self.lock = Lock()

    @contextmanager
    def access(self, token: str | None, *, create: bool = False) -> Iterator[Session]:
        expired = []
        with self.lock:
            for key, record in tuple(self.records.items()):
                if record.expires <= time.monotonic() and record.lock.acquire(blocking=False):
                    expired.append(self.records.pop(key))
                    record.lock.release()
            session = self.records.get(token or "")
            if session is None and create:
                if len(self.records) >= 512:
                    raise DeskError(503, "desk_busy", "The desk has reached its session limit.")
                session = Session()
                self.records[session.token] = session
                token = session.token
        for record in expired:
            record.close()
        if session is None:
            raise DeskError(
                401, "sign_in_required", "Open the desk and sign in with a fixture code."
            )
        with session.lock:
            if session.token != token:
                raise DeskError(401, "session_expired", "Reload the desk session.")
            if session.expires <= time.monotonic():
                session.close()
                raise DeskError(401, "session_expired", "Reload the desk session.")
            yield session

    def sign_in(self, session: Session, code: str) -> Identity:
        client = self.factory()
        try:
            bootstrap_csrf = client.csrf
            client.sign_in_fixture(code)
            if client.csrf == bootstrap_csrf:
                raise DeskError(
                    502, "invalid_response", "Studio did not establish a fixture session."
                )
            principal = identity(client)
        except BaseException:
            client.close()
            raise
        session.close()
        session.client, session.identity = client, principal
        with self.lock:
            self.records.pop(session.token, None)
            session.token = secrets.token_urlsafe(32)
            self.records[session.token] = session
        session.csrf = secrets.token_urlsafe(32)
        session.expires = time.monotonic() + SESSION_AGE
        return principal

    def current(self, session: Session) -> tuple[Client, Identity]:
        client, previous = session.client, session.identity
        if client is None or previous is None:
            raise DeskError(401, "sign_in_required", "Sign in with a current fixture code.")
        try:
            principal = identity(client)
            if (principal.subject, principal.team) != (previous.subject, previous.team):
                raise DeskError(
                    401, "session_expired", "Sign in again with a current fixture code."
                )
        except DeskError as error:
            if error.status in (401, 403):
                session.close()
            raise
        session.identity = principal
        return client, principal

    def close(self) -> None:
        with self.lock:
            records = tuple(self.records.values())
            self.records.clear()
        for record in records:
            with record.lock:
                record.close()
