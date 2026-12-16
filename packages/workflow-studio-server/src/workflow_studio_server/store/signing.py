"""How the store signs and verifies rows.

A store signs every row it writes and verifies every row it reads. It takes either one key
(bytes) or a signer with the key ring's interface (lane 7E): ``sign`` with an optional audit
sequence bound into the check, and ``verify`` that names the key and the sequence.
"""

import hmac
from typing import Any

from ..interfaces.storage import Signer
from ..row_auth import row_mac


class SingleKey:
    """One hex key, as built: no key name and no sequence in the check."""

    def __init__(self, key: bytes):
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("The external store MAC key is invalid.")
        self._key = key

    @property
    def key(self) -> bytes:
        return self._key

    def sign(
        self, kind: str, identity: str, team: str, body: Any, namespace: str, sequence: int = 0
    ) -> str:
        if sequence:
            raise ValueError("A single key cannot bind an audit sequence.")
        return row_mac(self._key, kind, identity, team, body, namespace)

    def verify(
        self, kind: str, identity: str, team: str, body: Any, namespace: str, signature: str
    ) -> tuple[str, int]:
        if not hmac.compare_digest(self.sign(kind, identity, team, body, namespace), signature):
            raise ValueError("The row's check does not verify.")
        return "", 0


def as_signer(key: bytes | Signer) -> Signer:
    return key if isinstance(key, Signer) else SingleKey(key)
