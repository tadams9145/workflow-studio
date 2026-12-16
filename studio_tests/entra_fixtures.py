"""Synthetic Entra identities for `entra-token` tests (`06-SPECS.md` section 3.8, proof).

Tokens the tests sign themselves, and a key set they serve in-process. The RSA keys are made
from a fixed seed each run, so nothing secret is kept in the repository, and no tenant, key
set or sign-in service is ever reached. Every identifier here is synthetic.
"""

import base64
import functools
import hashlib
import json
import random
import time
from dataclasses import dataclass
from typing import Any

TENANT = "00000000-0000-4000-8000-00000000a11d"
API = "11111111-2222-4333-8444-555555555555"  # the one registration: API and interface
SCOPE = "Studio.Use"
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
# Tokens are issued now, so that a Studio checking them against its own clock accepts them.
NOW = int(time.time())

# Synthetic object IDs.
ANALYST = "0c4f1a52-7d3e-4b8a-9f21-5e6d7c8b9a01"
OWNER = "7a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d"
REQUESTER = "3f9e8d7c-6b5a-4c3d-9e2f-1a0b9c8d7e6f"
REVIEWER = "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e"
AUDITOR = "a0d1e2f3-0000-4111-8222-333344445555"
NOBODY = "5e5e5e5e-1111-4222-8333-444455556666"
CALLER_APP = "c0ffee00-1111-4222-8333-444455556666"
SMOKE_APP = "5a0e0000-1111-4222-8333-444455556666"
BROKER_APP = "b0b0b0b0-1111-4222-8333-444455556666"


def _probably_prime(n: int, rng: random.Random) -> bool:
    if n < 2:
        return False
    for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % p == 0:
            return n == p
    d, s = n - 1, 0
    while d % 2 == 0:
        d, s = d // 2, s + 1
    for _ in range(24):
        x = pow(rng.randrange(2, n - 1), d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int, rng: random.Random) -> int:
    while True:
        candidate = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
        if _probably_prime(candidate, rng):
            return candidate


@dataclass(frozen=True)
class KeyPair:
    kid: str
    n: int
    e: int
    d: int

    def public(self) -> dict[str, str]:
        size = (self.n.bit_length() + 7) // 8
        return {
            "kty": "RSA",
            "use": "sig",
            "kid": self.kid,
            "n": _b64(self.n.to_bytes(size, "big")),
            "e": _b64(self.e.to_bytes(3, "big")),
        }


@functools.cache
def key_pair(kid: str = "synthetic-key-1", seed: int = 7) -> KeyPair:
    rng = random.Random(f"{kid}:{seed}")
    e = 65537
    while True:
        p, q = _prime(1024, rng), _prime(1024, rng)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e and (p * q).bit_length() == 2048:
            return KeyPair(kid, p * q, e, pow(e, -1, phi))


def key_set(*pairs: KeyPair) -> dict[str, Any]:
    return {"keys": [pair.public() for pair in pairs]}


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _segment(value: dict[str, Any]) -> str:
    return _b64(json.dumps(value, separators=(",", ":")).encode())


def sign(header: dict[str, Any], claims: dict[str, Any], pair: KeyPair) -> str:
    signed = f"{_segment(header)}.{_segment(claims)}"
    size = (pair.n.bit_length() + 7) // 8
    digest_info = (
        bytes.fromhex("3031300d060960864801650304020105000420")
        + hashlib.sha256(signed.encode()).digest()
    )
    padded = b"\x00\x01" + b"\xff" * (size - len(digest_info) - 3) + b"\x00" + digest_info
    signature = pow(int.from_bytes(padded, "big"), pair.d, pair.n).to_bytes(size, "big")
    return f"{signed}.{_b64(signature)}"


def claims(oid: str, /, *roles: str, **overrides: Any) -> dict[str, Any]:
    """A person's access token for the API, unless overridden."""
    body: dict[str, Any] = {
        "iss": ISSUER,
        "tid": TENANT,
        "aud": API,
        "iat": NOW - 10,
        "nbf": NOW - 10,
        "exp": NOW + 3600,
        "oid": oid,
        "sub": "synthetic-pairwise-subject",
        "ver": "2.0",
        "scp": SCOPE,
        "name": "Synthetic Person",
        "preferred_username": "person@example.test",
    }
    if roles:
        body["roles"] = list(roles)
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


def person(oid: str, /, *roles: str, pair: KeyPair | None = None, **overrides: Any) -> str:
    pair = pair or key_pair()
    return sign(
        {"alg": "RS256", "typ": "JWT", "kid": pair.kid}, claims(oid, *roles, **overrides), pair
    )


def application(oid: str, /, *roles: str, pair: KeyPair | None = None, **overrides: Any) -> str:
    """An application-only token: no delegated scope, and marked as an application's."""
    return person(
        oid,
        *roles,
        pair=pair,
        scp=None,
        idtyp="app",
        name=None,
        preferred_username=None,
        **overrides,
    )


def id_token(oid: str, /, *roles: str, pair: KeyPair | None = None) -> str:
    """A validly signed ID token for the same registration: no scope, no application mark."""
    return person(oid, *roles, pair=pair, scp=None, nonce="synthetic-nonce")
