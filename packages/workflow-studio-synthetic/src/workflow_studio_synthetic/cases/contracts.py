"""Closed input and candidate contracts for the disconnected ACR fixture."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Literal, Self, cast

_CASE_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_DECIMAL = re.compile(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,6})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_KIND = frozenset({"pdf", "image", "text"})


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def content_digest(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _object(value: object, fields: str) -> dict[str, object]:
    if type(value) is not dict or value.keys() != set(fields.split()):
        raise ValueError("fixture_object_fields")
    return cast(dict[str, object], value)


def _array(value: object, limit: int) -> list[object]:
    if type(value) is not list or len(value) > limit:
        raise ValueError("fixture_array_bound")
    return value


def _field(value: object, pattern: re.Pattern[str]) -> str:
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise ValueError("fixture_field_format")
    return value


def is_case_id(value: object) -> bool:
    """Match the reviewed input field shared by fixture admission and source decoding."""

    return type(value) is str and _CASE_ID.fullmatch(value) is not None


def _item(value: object) -> str:
    if type(value) is not str or not 1 <= len(value) <= 80:
        raise ValueError("fixture_item_format")
    return value


def _unique(values: list[str]) -> None:
    if len(set(values)) != len(values):
        raise ValueError("fixture_duplicate_id")


def _normalized_text(value: object) -> str:
    if (
        type(value) is not str
        or not 1 <= len(value) <= 8_000
        or "\r" in value
        or not all(character == "\n" or character.isprintable() for character in value)
    ):
        raise ValueError("fixture_normalized_text")
    return value


@dataclass(frozen=True, slots=True)
class Line:
    item: str
    price: str
    currency: str

    @classmethod
    def from_wire(cls, value: object) -> Self:
        fields = _object(value, "item price currency")
        return cls(
            _item(fields["item"]),
            _field(fields["price"], _DECIMAL),
            _field(fields["currency"], _CURRENCY),
        )


@dataclass(frozen=True, slots=True)
class LineFacts:
    agreement_id: str
    lines: tuple[Line, ...]

    @classmethod
    def from_wire(cls, value: object) -> Self:
        fields = _object(value, "agreement_id lines")
        return cls(
            _field(fields["agreement_id"], _IDENTIFIER),
            tuple(Line.from_wire(line) for line in _array(fields["lines"], 100)),
        )

    def to_wire(self) -> dict[str, object]:
        return {"agreement_id": self.agreement_id, "lines": [asdict(line) for line in self.lines]}


@dataclass(frozen=True, slots=True)
class RequestLine:
    line_id: str
    item: str
    currency: str
    requested_price: str
    reference_price: str | None
    category: str

    @classmethod
    def from_wire(cls, value: object) -> Self:
        fields = _object(value, "line_id item currency requested_price reference_price category")
        reference_price = fields["reference_price"]
        return cls(
            _field(fields["line_id"], _IDENTIFIER),
            _item(fields["item"]),
            _field(fields["currency"], _CURRENCY),
            _field(fields["requested_price"], _DECIMAL),
            None if reference_price is None else _field(reference_price, _DECIMAL),
            _field(fields["category"], _IDENTIFIER),
        )


@dataclass(frozen=True, slots=True)
class Attachment:
    artifact_ref: str
    kind: Literal["pdf", "image", "text"]
    source_version: str

    @classmethod
    def from_wire(cls, value: object) -> Self:
        fields = _object(value, "artifact_ref kind source_version")
        kind = fields["kind"]
        if type(kind) is not str or kind not in _KIND:
            raise ValueError("fixture_attachment_kind")
        return cls(
            _field(fields["artifact_ref"], _IDENTIFIER),
            cast(Literal["pdf", "image", "text"], kind),
            _field(fields["source_version"], _IDENTIFIER),
        )


@dataclass(frozen=True, slots=True)
class AttachmentMaterial:
    """Trusted synthetic source bytes, already normalized to text for this profile."""

    attachment: Attachment
    filename: str
    normalized_text: str

    @classmethod
    def from_wire(cls, value: object) -> Self:
        fields = _object(value, "attachment filename normalized_text")
        return cls(
            Attachment.from_wire(fields["attachment"]),
            _field(fields["filename"], _FILENAME),
            _normalized_text(fields["normalized_text"]),
        )


@dataclass(frozen=True, slots=True)
class Request:
    acr_id: str
    agreement_id: str
    edition: str
    division: str
    lines: tuple[RequestLine, ...]
    attachments: tuple[Attachment, ...]

    @classmethod
    def from_wire(cls, value: object) -> Self:
        fields = _object(value, "acr_id agreement_id edition division lines attachments")
        lines = tuple(RequestLine.from_wire(line) for line in _array(fields["lines"], 100))
        attachments = tuple(
            Attachment.from_wire(attachment) for attachment in _array(fields["attachments"], 20)
        )
        _unique([line.line_id for line in lines])
        _unique([attachment.artifact_ref for attachment in attachments])
        return cls(
            _field(fields["acr_id"], _CASE_ID),
            _field(fields["agreement_id"], _IDENTIFIER),
            _field(fields["edition"], _IDENTIFIER),
            _field(fields["division"], _IDENTIFIER),
            lines,
            attachments,
        )


def request_wire(request: Request) -> dict[str, object]:
    return {
        "acr_id": request.acr_id,
        "agreement_id": request.agreement_id,
        "edition": request.edition,
        "division": request.division,
        "lines": [asdict(line) for line in request.lines],
        "attachments": [asdict(attachment) for attachment in request.attachments],
    }


@dataclass(frozen=True, slots=True)
class ExtractionInput:
    agreement_id: str
    lines: tuple[Line, ...]
    attachments: tuple[str, ...]

    @classmethod
    def from_wire(cls, value: object) -> Self:
        fields = _object(value, "agreement_id lines attachments")
        facts = LineFacts.from_wire(
            {"agreement_id": fields["agreement_id"], "lines": fields["lines"]}
        )
        attachments = tuple(
            _normalized_text(attachment) for attachment in _array(fields["attachments"], 20)
        )
        return cls(facts.agreement_id, facts.lines, attachments)

    def to_wire(self) -> dict[str, object]:
        return {
            "agreement_id": self.agreement_id,
            "lines": [asdict(line) for line in self.lines],
            "attachments": list(self.attachments),
        }


def project_extraction(
    request: Request, material: tuple[AttachmentMaterial, ...]
) -> ExtractionInput:
    """Project only attached source bytes and proposal fields from an authorized request."""
    available = {entry.attachment.artifact_ref: entry for entry in material}
    if len(available) != len(material):
        raise ValueError("fixture_duplicate_material")
    attachments = []
    for attached in request.attachments:
        entry = available.get(attached.artifact_ref)
        if entry is None or entry.attachment != attached:
            raise ValueError("fixture_material_unbound")
        attachments.append(entry.normalized_text)
    return ExtractionInput.from_wire(
        {
            "agreement_id": request.agreement_id,
            "lines": [
                {"item": line.item, "price": line.requested_price, "currency": line.currency}
                for line in request.lines
            ],
            "attachments": attachments,
        }
    )
