"""Load a strict lock manifest and verify that it pins the supplied release."""

import re

from pydantic import TypeAdapter

from .contracts import encoded, loads_document
from .logic_contract import LOGIC_MANIFEST_MAX_BYTES
from .release_contract import (
    LogicManifestEntry,
    ReleaseContract,
    ReleaseManifest,
    ReleaseManifestV1,
    ReleaseManifestV2,
)

_MANIFEST_V1 = TypeAdapter(ReleaseManifestV1)
_MANIFEST_V2 = TypeAdapter(ReleaseManifestV2)
_VERSION = r"(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})"
CONSUMER_LOCK_MAX_BYTES = 4096


def _validated_manifest(value: object) -> ReleaseManifest:
    if type(value) is not dict or type(value.get("schema_version")) is not int:
        raise ValueError("Invalid consumer lock manifest.")
    version = value["schema_version"]
    required = (
        ReleaseManifestV2.__required_keys__ if version == 2 else ReleaseManifestV1.__required_keys__
    )
    optional = ReleaseManifestV2.__optional_keys__ if version == 2 else frozenset()
    if (
        not required <= value.keys() <= required | optional
        or type(value["release_version"]) is not int
    ):
        raise ValueError("Invalid consumer lock manifest version.")
    manifest: ReleaseManifest = (
        _MANIFEST_V2.validate_python(value, strict=True)
        if version == 2
        else _MANIFEST_V1.validate_python(value, strict=True)
    )
    if manifest["schema_version"] == 2:
        entries = manifest["logic_digests"]
        if (
            len(entries) > 60
            or len(encoded(manifest).encode()) > LOGIC_MANIFEST_MAX_BYTES
            or any(
                set(value["logic_digests"][key]) != LogicManifestEntry.__required_keys__
                or type(value["logic_digests"][key]["version"]) is not int
                for key in entries
            )
        ):
            raise ValueError("Invalid consumer lock logic definitions.")
        for key in optional & value.keys():
            if not 1 <= len(value[key]) <= 60:
                raise ValueError("Invalid consumer lock dependency map.")
    if (
        re.fullmatch(_VERSION, manifest["generator_version"]) is None
        or len(manifest["operation_digests"]) > 20
    ):
        raise ValueError("Invalid consumer lock manifest.")
    return manifest


def load_consumer_lock(document: str | bytes) -> ReleaseManifest:
    """Parse a bounded closed consumer lock."""
    try:
        value = loads_document(document, max_bytes=LOGIC_MANIFEST_MAX_BYTES, max_depth=64)
        if (
            value.get("schema_version") != 2
            and len(document if isinstance(document, bytes) else document.encode())
            > CONSUMER_LOCK_MAX_BYTES
        ):
            raise ValueError("Consumer lock is too large.")
        return _validated_manifest(value)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Invalid consumer lock manifest.") from None


def check_consumer_lock(
    lock: ReleaseManifest,
    contract: ReleaseContract,
    *,
    generator_version: str | None = None,
    embedded_contract: str | None = None,
) -> ReleaseManifest:
    """Verify an offline pin, optionally against the generated module's frozen bytes."""
    if embedded_contract is not None and contract.dumps() != embedded_contract:
        raise ValueError("The generated client belongs to a different release contract.")
    lock = _validated_manifest(lock)
    expected = contract.manifest(
        lock["generator_version"] if generator_version is None else generator_version
    )
    if lock != expected:
        raise ValueError("The consumer lock does not match the supplied release contract.")
    return lock
