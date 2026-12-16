"""Validating an Entra token in `entra-token` mode (`06-SPECS.md` section 3.1).

`studio` requires a bearer token on every API request and checks, in this order: it is well
formed; its algorithm is RS256; its key ID is one of the tenant's published signing keys; the
signature verifies; the issuer is the tenant's version 2 issuer; the tenant ID matches; the
audience is the API's; it is within its validity period, allowing 60 seconds of clock
difference. Any failure is one refusal, with no detail about which check failed.

A person's token carries the API's delegated scope. An application's token is marked as issued
to an application with no person behind it: Entra's optional `idtyp` claim, which is `app` on
an application-only token and must be asked for in the registration. An ID token is neither,
and is refused like any other token that is not an access token for this API.

The RSA check is PKCS #1 v1.5 with SHA-256, written out here so that the Studio needs no new
dependency. It only verifies; nothing here signs. Signing keys come from a key source: in a
deployment, the tenant's published key set over HTTPS; in tests, a key set served in-process.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .interfaces.access import TOKEN_INVALID

CLOCK_SKEW = 60
REFETCH_SECONDS = 60
_MAX_TOKEN = 16 * 1024
_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")
_OBJECT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# DER prefix of a SHA-256 DigestInfo (RFC 8017 section 9.2, note 1).
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

KeySet = Mapping[str, tuple[int, int]]  # key ID -> (modulus, public exponent)
KeySource = Callable[[], KeySet]


class TokenRefused(Exception):
    """Any failed check. Its text never says which."""

    code = TOKEN_INVALID


@dataclass(frozen=True)
class Settings:
    tenant_id: str
    audience: str
    scope: str

    @property
    def issuer(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"

    @property
    def keys_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys"


@dataclass(frozen=True)
class Token:
    """A validated access token for this API."""

    object_id: str
    kind: Literal["person", "application"]
    roles: tuple[str, ...]
    valid_until: float | None = field(default=None, compare=False, repr=False)
    authorized_party: str | None = field(default=None, repr=False)


def _b64(segment: str) -> bytes:
    if not _SEGMENT.fullmatch(segment):
        raise TokenRefused()
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (binascii.Error, ValueError):
        raise TokenRefused() from None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def _json(segment: str) -> dict[str, Any]:
    try:
        value = json.loads(_b64(segment), object_pairs_hook=_unique)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise TokenRefused() from None
    if not isinstance(value, dict):
        raise TokenRefused()
    return value


def rsa_sha256_verifies(message: bytes, signature: bytes, modulus: int, exponent: int) -> bool:
    """PKCS #1 v1.5 signature verification with SHA-256 (RFC 8017 section 8.2.2)."""
    size = (modulus.bit_length() + 7) // 8
    if modulus.bit_length() < 2048 or len(signature) != size:
        return False
    value = int.from_bytes(signature, "big")
    if value >= modulus:
        return False
    encoded = pow(value, exponent, modulus).to_bytes(size, "big")
    suffix = _SHA256_PREFIX + hashlib.sha256(message).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(suffix) - 3) + b"\x00" + suffix
    return hmac.compare_digest(encoded, expected)


def parse_key_set(document: Any) -> dict[str, tuple[int, int]]:
    """The RSA signing keys of a published key set; anything else in it is ignored."""
    keys: dict[str, tuple[int, int]] = {}
    if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
        return keys
    for key in document["keys"]:
        if not isinstance(key, dict) or key.get("kty") != "RSA" or key.get("use", "sig") != "sig":
            continue
        kid, n, e = key.get("kid"), key.get("n"), key.get("e")
        if not (isinstance(kid, str) and isinstance(n, str) and isinstance(e, str)):
            continue
        if not (kid and n and e):
            continue
        try:
            keys[kid] = (int.from_bytes(_b64(n), "big"), int.from_bytes(_b64(e), "big"))
        except TokenRefused:
            continue
    return keys


def published_keys(settings: Settings, *, timeout: float = 5.0) -> KeySource:
    """The tenant's published key set over HTTPS. Never called by the tests."""

    def fetch() -> KeySet:
        from urllib.request import Request, urlopen

        request = Request(settings.keys_url, headers={"Accept": "application/json"})
        with urlopen(request, timeout=timeout) as response:  # noqa: S310  (fixed https URL)
            return parse_key_set(json.loads(response.read(1024 * 1024)))

    return fetch


class SigningKeys:
    """A cached key set, fetched again for an unknown key ID at most once a minute."""

    def __init__(self, source: KeySource, clock: Callable[[], float] = time.monotonic) -> None:
        self.source = source
        self.clock = clock
        self.lock = threading.Lock()
        self.keys: KeySet = {}
        self.fetched_at: float | None = None

    def find(self, kid: str) -> tuple[int, int] | None:
        with self.lock:
            if kid in self.keys:
                return self.keys[kid]
            now = self.clock()
            if self.fetched_at is not None and now - self.fetched_at < REFETCH_SECONDS:
                return None
            self.fetched_at = now
            try:
                self.keys = dict(self.source())
            except Exception:
                # An unreachable key source refuses the token; the cache is kept.
                return None
            return self.keys.get(kid)


class Validator:
    def __init__(
        self,
        settings: Settings,
        keys: SigningKeys,
        *,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.keys = keys
        self.now = now

    def validate(self, token: str) -> Token:
        """The caller a bearer token names, or TokenRefused."""
        if len(token) > _MAX_TOKEN or not token.isascii():
            raise TokenRefused()
        parts = token.split(".")
        if len(parts) != 3:
            raise TokenRefused()
        header, claims = _json(parts[0]), _json(parts[1])
        signature = _b64(parts[2])
        if header.get("alg") != "RS256" or header.get("crit") is not None:
            raise TokenRefused()
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise TokenRefused()
        key = self.keys.find(kid)
        if key is None:
            raise TokenRefused()
        signed = f"{parts[0]}.{parts[1]}".encode("ascii")
        if not rsa_sha256_verifies(signed, signature, *key):
            raise TokenRefused()
        settings = self.settings
        if claims.get("iss") != settings.issuer or claims.get("tid") != settings.tenant_id:
            raise TokenRefused()
        if claims.get("aud") != settings.audience:
            raise TokenRefused()
        expires, starts = claims.get("exp"), claims.get("nbf", claims.get("iat"))
        if type(expires) is not int or type(starts) is not int:
            raise TokenRefused()
        now = self.now()
        if not starts - CLOCK_SKEW <= now < expires + CLOCK_SKEW:
            raise TokenRefused()
        return replace(self._caller(claims), valid_until=expires + CLOCK_SKEW)

    def _caller(self, claims: Mapping[str, Any]) -> Token:
        oid = claims.get("oid")
        if not isinstance(oid, str) or not _OBJECT_ID.fullmatch(oid):
            raise TokenRefused()
        roles = claims.get("roles", [])
        if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
            raise TokenRefused()
        scopes = claims.get("scp")
        kind = claims.get("idtyp")
        if scopes is not None:
            # A person's token: delegated, and carrying this API's own scope.
            if kind not in (None, "user") or not isinstance(scopes, str):
                raise TokenRefused()
            if self.settings.scope not in scopes.split(" "):
                raise TokenRefused()
            party = claims.get("azp")
            if party is not None and (
                not isinstance(party, str) or not _OBJECT_ID.fullmatch(party.lower())
            ):
                raise TokenRefused()
            return Token(
                oid,
                "person",
                tuple(sorted(set(roles))),
                authorized_party=party.lower() if party else None,
            )
        if kind == "app":
            return Token(oid, "application", tuple(sorted(set(roles))))
        # Neither: an ID token, or an access token whose kind cannot be told.
        raise TokenRefused()
