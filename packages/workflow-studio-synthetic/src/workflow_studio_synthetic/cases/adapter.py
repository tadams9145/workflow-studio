"""Deterministic extraction from a closed projection of generated fixture content."""

from dataclasses import asdict, dataclass
from typing import Literal

from .contracts import ExtractionInput, LineFacts, content_digest

EXTRACTION_PROMPT = "acr-extract@3"
EXTRACTION_SCHEMA = "acr-line-facts@1"
SCRIPTED_MODEL = "scripted-model@1"
_PROPOSED = "Proposed:"
_RESTRICTED = "Handling: restricted"


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """Path into the model projection and optional normalized-text code-point range."""

    value_path: str
    source_path: str
    source_digest: str
    start: int | None = None
    end: int | None = None


@dataclass(frozen=True, slots=True)
class ExtractResult:
    value: LineFacts | None
    issue: Literal["extract_schema_invalid", "model_refused"] | None
    spans: tuple[SourceSpan, ...]
    input_digest: str
    output_digest: str

    def to_wire(self) -> dict[str, object]:
        return {
            "schema": EXTRACTION_SCHEMA,
            "value": None if self.value is None else self.value.to_wire(),
            "issue": self.issue,
            "spans": [asdict(span) for span in self.spans],
            "input_digest": self.input_digest,
            "output_digest": self.output_digest,
        }


def _document_rows(
    attachments: tuple[str, ...],
) -> tuple[list[object], list[SourceSpan]] | None:
    rows: list[object] = []
    spans: list[SourceSpan] = []
    for attachment_index, source in enumerate(attachments):
        position = 0
        digest = content_digest(source)
        for record in source.splitlines(keepends=True):
            line = record.removesuffix("\n")
            if line == _RESTRICTED:
                return None
            if line.startswith(_PROPOSED):
                value = line.removeprefix(_PROPOSED).removeprefix(" ")
                values = value.rsplit("|", 2)
                spans.append(
                    SourceSpan(
                        f"/lines/{len(rows)}",
                        f"/attachments/{attachment_index}",
                        digest,
                        position + len(line) - len(value),
                        position + len(line),
                    )
                )
                if len(values) == 3:
                    item, price, currency = values
                    rows.append({"item": item, "price": price, "currency": currency})
                else:
                    rows.append(values)
            position += len(record)
    return rows, spans


def scripted_extract(projection: ExtractionInput) -> ExtractResult:
    """Extract proposal rows from eligible normalized documents or admitted source lines.

    If any document contains proposed rows, preserve all of them as candidates. Source
    disagreement and document conflicts remain available for independent corroboration.
    """
    wire = projection.to_wire()
    projection = ExtractionInput.from_wire(wire)
    input_digest = content_digest(wire)
    document_rows = _document_rows(projection.attachments)
    if document_rows is None:
        return ExtractResult(
            None, "model_refused", (), input_digest, content_digest({"refused": True})
        )

    rows, spans = document_rows
    if not rows:
        rows = [asdict(line) for line in projection.lines]
        spans = [
            SourceSpan(f"/lines/{index}", f"/lines/{index}", content_digest(row))
            for index, row in enumerate(rows)
        ]
    raw = {"agreement_id": projection.agreement_id, "lines": rows}
    output_digest = content_digest(raw)
    try:
        value = LineFacts.from_wire(raw)
    except ValueError:
        return ExtractResult(None, "extract_schema_invalid", (), input_digest, output_digest)

    agreement_span = SourceSpan(
        "/agreement_id", "/agreement_id", content_digest(projection.agreement_id)
    )
    return ExtractResult(value, None, (agreement_span, *spans), input_digest, output_digest)
