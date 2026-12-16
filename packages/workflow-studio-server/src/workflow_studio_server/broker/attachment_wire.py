"""Closed JSON shapes and size checks for Pricing's remote attachment operations."""

import base64
import binascii
import json
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)

from .attachment_parser import UNREAD
from .pricing_source import (
    FILE_LIMIT,
    JSON_LIMIT,
    Amount,
    Currency,
    Fields,
    Identifier,
    Sha256,
    SourceError,
)

ENVELOPE_BYTES = 64 * 1024
EXTRACTION_OUTPUT_BYTES = JSON_LIMIT
FieldStatus = Literal["value", "pending", "non_numeric"]
ExtractionStatus = Literal[
    "ok", "skipped", "limited", "malformed", "refused", "unavailable", "timeout"
]
UNREAD_REASONS = UNREAD | {
    "restricted",
    "file_count_limit",
    "request_timeout",
    "source_changed",
    "source_malformed",
    "source_refused",
    "source_unavailable",
}
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _printable(value: str) -> str:
    if not value.strip() or not value.isprintable():
        raise ValueError("invalid attachment metadata")
    return value


def _filename(value: str) -> str:
    if "/" in value or "\\" in value or value.strip() in {".", ".."}:
        raise ValueError("invalid filename")
    return _printable(value)


def _unread_reason(value: str) -> str:
    if value not in UNREAD_REASONS:
        raise ValueError("invalid file finding")
    return value


Filename = Annotated[
    str, StringConstraints(min_length=1, max_length=255), AfterValidator(_filename)
]
MediaType = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-z0-9][a-z0-9!#$&^_.+\-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+\-]{0,126}$",
    ),
]
DisplayName = Annotated[
    str, StringConstraints(min_length=1, max_length=200), AfterValidator(_printable)
]
_VALUE_TYPES = {
    "item": TypeAdapter(Identifier),
    "requested_price": TypeAdapter(Amount),
    "currency": TypeAdapter(Currency),
}


def _limit(configured: int, ceiling: int) -> int:
    if type(configured) is not int or configured < 0:
        raise SourceError("malformed")
    return min(configured, ceiling)


def _encoded_size(size: int) -> int:
    return 4 * ((size + 2) // 3)


def download_encoded_limit(max_bytes: int = FILE_LIMIT) -> int:
    """Maximum full JSON response size including the broker observation and envelope."""
    return _encoded_size(_limit(max_bytes, FILE_LIMIT)) + ENVELOPE_BYTES


class _File(Fields):
    attachment_id: Identifier
    name: Filename
    media_type: MediaType
    size: Annotated[int, Field(ge=0)]
    bytes_digest: Sha256 | None
    text_digest: Sha256 | None
    reason: Annotated[str, AfterValidator(_unread_reason)] | None
    document_type: Identifier | None
    restricted: bool

    @model_validator(mode="after")
    def proof_matches_state(self) -> Self:
        if self.reason is None:
            if self.bytes_digest is None or self.text_digest is None:
                raise ValueError("read file has no digest")
        elif self.text_digest is not None:
            raise ValueError("unread file has text evidence")
        return self


class _Location(Fields):
    attachment_id: Identifier
    page: Annotated[int, Field(ge=1, le=50)] | None
    sheet: (
        Annotated[str, StringConstraints(min_length=1, max_length=31), AfterValidator(_printable)]
        | None
    )
    cell: Annotated[str, StringConstraints(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")] | None
    line: Annotated[int, Field(ge=1, le=FILE_LIMIT)] | None

    @model_validator(mode="after")
    def supported_coordinates(self) -> Self:
        if self.page is not None:
            valid = self.line is None and self.sheet is None and self.cell is None
        elif self.sheet is not None:
            valid = self.cell is not None and self.line is None
        else:
            valid = self.line is not None
        if not valid:
            raise ValueError("invalid file location")
        return self


class _Value(Fields):
    field: Literal["item", "requested_price", "currency"]
    value: str | None
    status: FieldStatus
    location: _Location

    @model_validator(mode="after")
    def typed_value(self) -> Self:
        if self.status != "value":
            if self.field != "requested_price" or self.value is not None:
                raise ValueError("invalid value status")
            return self
        _VALUE_TYPES[self.field].validate_python(self.value, strict=True)
        return self


class _Source(Fields):
    source: Identifier
    version: Identifier
    synthetic: bool
    as_of: Annotated[str, StringConstraints(min_length=20, max_length=40)]

    @field_validator("as_of")
    @classmethod
    def zoned_timestamp(cls, value: str) -> str:
        if datetime.fromisoformat(value).utcoffset() is None:
            raise ValueError("source timestamp has no time zone")
        return value


class ExtractionWire(Fields):
    status: ExtractionStatus
    files: list[_File]
    values: Annotated[list[_Value], Field(max_length=256)]
    source: _Source | None
    requested_model: DisplayName | None
    served_model: DisplayName | None
    prompt_digest: Sha256 | None

    @model_validator(mode="after")
    def bound_values(self) -> Self:
        listed = {item.attachment_id for item in self.files}
        readable = {item.attachment_id for item in self.files if item.reason is None}
        if (
            len(listed) != len(self.files)
            or (self.values and self.status != "ok")
            or any(value.location.attachment_id not in readable for value in self.values)
        ):
            raise ValueError("invalid attachment evidence")
        return self


def checked_extraction(output: object, max_output_bytes: int) -> ExtractionWire:
    limit = _limit(max_output_bytes, EXTRACTION_OUTPUT_BYTES)
    try:
        parsed = ExtractionWire.model_validate(output)
        encoded_size = len(json.dumps(output, ensure_ascii=False, separators=(",", ":")).encode())
    except (ValueError, TypeError, RecursionError):
        raise SourceError("malformed") from None
    if encoded_size > limit:
        raise SourceError("limited")
    return parsed


class _DownloadMetadata(Fields):
    name: Filename
    media_type: MediaType
    size: Annotated[int, Field(ge=0)]
    bytes_digest: Sha256


class _DownloadWire(_DownloadMetadata):
    data_b64: str


def encode_download(name: str, media_type: str, data: bytes, max_bytes: int) -> dict[str, object]:
    limit = _limit(max_bytes, FILE_LIMIT)
    if type(data) is not bytes:
        raise SourceError("malformed")
    if len(data) > limit:
        raise SourceError("limited")
    try:
        metadata = _DownloadMetadata(
            name=name,
            media_type=media_type,
            size=len(data),
            bytes_digest=sha256(data).hexdigest(),
        )
    except ValueError:
        raise SourceError("malformed") from None
    return {**metadata.model_dump(), "data_b64": base64.b64encode(data).decode("ascii")}


def decode_download(
    output: object,
    *,
    expected_digest: str,
    expected_size: int,
    expected_media_type: str,
    max_bytes: int,
) -> tuple[str, str, bytes]:
    limit = _limit(max_bytes, FILE_LIMIT)
    if type(expected_size) is not int or expected_size < 0:
        raise SourceError("malformed")
    if expected_size > limit:
        raise SourceError("limited")
    try:
        wire = _DownloadWire.model_validate(output)
    except ValueError:
        raise SourceError("malformed") from None
    encoded = wire.data_b64
    if wire.size > limit:
        raise SourceError("limited")
    if (
        wire.size != expected_size
        or wire.bytes_digest != expected_digest
        or wire.media_type != expected_media_type
    ):
        raise SourceError("malformed")
    data = decode_attachment_bytes(encoded, max_bytes=limit, expected_size=wire.size)
    if sha256(data).hexdigest() != wire.bytes_digest:
        raise SourceError("malformed")
    return wire.name, wire.media_type, data


def decode_attachment_bytes(
    encoded: str,
    *,
    max_bytes: int = FILE_LIMIT,
    expected_size: int | None = None,
) -> bytes:
    """Check the actual padded length before asking the decoder to allocate bytes."""
    limit = _limit(max_bytes, FILE_LIMIT)
    if type(encoded) is not str:
        raise SourceError("malformed")
    length = len(encoded)
    if length > _encoded_size(limit):
        raise SourceError("limited")
    if length % 4:
        raise SourceError("malformed")
    padding = 2 if encoded.endswith("==") else int(encoded.endswith("="))
    size = length // 4 * 3 - padding
    if size > limit:
        raise SourceError("limited")
    if expected_size is not None and size != expected_size:
        raise SourceError("malformed")
    if padding:
        # The final sextet must have zero pad bits. Strict b64decode alone accepts
        # noncanonical encodings.
        if _ALPHABET.find(encoded[-padding - 1]) % (1 << (2 * padding)):
            raise SourceError("malformed")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise SourceError("malformed") from None
    if len(data) != size:
        raise SourceError("malformed")
    return data
