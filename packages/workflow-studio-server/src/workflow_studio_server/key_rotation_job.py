"""Secret-version job logic. The job identity only needs the key ring secret."""

from collections.abc import Mapping
from typing import Protocol

from .row_auth import KeyRing


class SecretVersions(Protocol):
    def read(self) -> tuple[str, str]:
        """Return a secret version identifier and its value."""
        ...

    def write(self, value: str, *, replacing: str) -> None:
        """Write a new version only if the version read is still current."""
        ...


def add_key(secret: SecretVersions) -> str:
    version, value = secret.read()
    ring = (
        KeyRing.initialize() if value.strip() == "uninitialized" else KeyRing.load(value).rotated()
    )
    secret.write(ring.document(), replacing=version)
    return ring.current


def remove_key(
    secret: SecretVersions, key_id: str, zero_since: Mapping[str, str], *, backup_days: int
) -> None:
    version, value = secret.read()
    ring = KeyRing.load(value).without(key_id, zero_since, backup_days=backup_days)
    secret.write(ring.document(), replacing=version)
