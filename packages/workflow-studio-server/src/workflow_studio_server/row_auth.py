"""Authenticate store rows against the external signing ring."""

import hmac
import json
import os
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .contracts import encoded

_KEY_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def legacy_key_id(key: bytes) -> str:
    return "legacy-" + hmac.digest(key, b"studio.row.key-id.v1", "sha256").hex()[:24]


@dataclass(frozen=True)
class KeyRing:
    current: str
    keys: Mapping[str, bytes]

    def __post_init__(self) -> None:
        if (
            self.current not in self.keys
            or not 1 <= len(self.keys) <= 16
            or any(
                not _KEY_ID.fullmatch(name) or not isinstance(key, bytes) or len(key) < 32
                for name, key in self.keys.items()
            )
        ):
            raise ValueError("The external store MAC key ring is invalid.")
        object.__setattr__(self, "keys", MappingProxyType(dict(self.keys)))

    def __repr__(self) -> str:
        return f"KeyRing(current={self.current!r}, key_count={len(self.keys)})"

    @classmethod
    def load(cls, value: str) -> "KeyRing":
        if value.lstrip().startswith("{"):

            def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
                result = dict(pairs)
                if len(result) != len(pairs):
                    raise ValueError("Duplicate store MAC key field.")
                return result

            document = json.loads(value, object_pairs_hook=unique)
            if set(document) != {"current", "keys"} or not isinstance(document["keys"], dict):
                raise ValueError("Invalid store MAC key ring document.")
            return cls(
                document["current"],
                {name: bytes.fromhex(key) for name, key in document["keys"].items()},
            )
        return as_ring(bytes.fromhex(value))

    @classmethod
    def initialize(cls) -> "KeyRing":
        """Generate the first key inside the named-secret job."""
        name = "key-" + secrets.token_hex(12)
        return cls(name, {name: secrets.token_bytes(32)})

    def rotated(self) -> "KeyRing":
        """Generate a key inside the key rotation job."""
        fresh = self.initialize()
        return KeyRing(fresh.current, {**self.keys, **fresh.keys})

    def without(
        self,
        name: str,
        zero_since: Mapping[str, str],
        *,
        backup_days: int,
        now: datetime | None = None,
    ) -> "KeyRing":
        if name == self.current or name not in self.keys:
            raise ValueError("Choose a known inactive store MAC key.")
        if (
            backup_days < 1
            or name not in zero_since
            or (
                (now or datetime.now(UTC))
                < datetime.fromisoformat(zero_since[name]) + timedelta(days=backup_days)
            )
        ):
            raise ValueError("The store must report zero rows for the full backup period.")
        return replace(self, keys={key: value for key, value in self.keys.items() if key != name})

    def document(self) -> str:
        """Serialize only for writing a replacement to the configured secret provider."""
        return encoded(
            {"current": self.current, "keys": {k: v.hex() for k, v in self.keys.items()}}
        )

    def sign(
        self, kind: str, identity: str, team: str, body: Any, namespace: str, sequence: int = 0
    ) -> str:
        message = encoded(
            ["studio.store.row.v2", namespace, kind, identity, team, self.current, sequence, body]
        )
        mac = hmac.digest(self.keys[self.current], message.encode(), "sha256").hex()
        return f"hmac-sha256-v2:{self.current}:{sequence}:{mac}"

    def verify(
        self, kind: str, identity: str, team: str, body: Any, namespace: str, signature: str
    ) -> tuple[str, int]:
        parts = signature.split(":")
        if len(parts) == 4 and parts[0] == "hmac-sha256-v2" and parts[1] in self.keys:
            key_id, number = parts[1:3]
            if re.fullmatch(r"0|[1-9][0-9]{0,18}", number):
                sequence = int(number)
                signer = replace(self, current=key_id)
                if hmac.compare_digest(
                    signer.sign(kind, identity, team, body, namespace, sequence), signature
                ):
                    return key_id, sequence
        if len(parts) == 2 and parts[0] == "hmac-sha256-v1":
            for key_id, key in self.keys.items():
                if hmac.compare_digest(
                    row_mac(key, kind, identity, team, body, namespace), signature
                ):
                    return key_id, 0
        raise ValueError("Invalid row authentication.")


def as_ring(key: bytes | KeyRing) -> KeyRing:
    if isinstance(key, KeyRing):
        return key
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("The external store MAC key is invalid.")
    name = legacy_key_id(key)
    return KeyRing(name, {name: key})


def disposable_store_key() -> Callable[[], bytes | KeyRing]:
    """Keep one key for the lifetime of a disposable store, including its rehearsal restart."""
    if any(name in os.environ for name in ("STUDIO_STORE_MAC_KEY", "STUDIO_STORE_MAC_KEY_FILE")):
        return environment_key
    key = secrets.token_bytes(32)
    return lambda: key


class UninitializedKeyRing(ValueError):
    """The named secret exists and its first version still needs provisioning."""


def environment_key() -> bytes | KeyRing:
    value = os.environ.get("STUDIO_STORE_MAC_KEY")
    filename = os.environ.get("STUDIO_STORE_MAC_KEY_FILE")
    if bool(value) == bool(filename):
        raise ValueError("Configure exactly one external store MAC key provider.")
    try:
        if filename:
            path = Path(filename)
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                raise ValueError()
            value = path.read_text().strip()
        assert value is not None
        if value.strip() == "uninitialized":
            raise UninitializedKeyRing("Initialize the store MAC key ring before starting Studio.")
        if value.lstrip().startswith("{"):
            return KeyRing.load(value)
        key = bytes.fromhex(value)
        as_ring(key)
        return key
    except UninitializedKeyRing:
        raise
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError("The external store MAC key is unavailable or invalid.") from None


def row_mac(key: bytes, kind: str, identity: str, team: str, body: Any, namespace: str = "") -> str:
    message = encoded(
        ["workflow-studio.store.row.v1", namespace, kind, identity, team, body]
    ).encode()
    return "hmac-sha256-v1:" + hmac.digest(key, message, "sha256").hex()


def cursor_key(key: bytes, namespace: str) -> bytes:
    return hmac.digest(
        key, encoded(["workflow-studio.store.event-cursor.v1", namespace]).encode(), "sha256"
    )
