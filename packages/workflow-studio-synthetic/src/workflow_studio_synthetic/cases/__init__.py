"""Disconnected ACR fixture input and gateway interfaces."""

from .adapter import ExtractResult, SourceSpan, scripted_extract
from .contracts import (
    Attachment,
    AttachmentMaterial,
    ExtractionInput,
    Line,
    LineFacts,
    Request,
    RequestLine,
    canonical_bytes,
    content_digest,
    project_extraction,
    request_wire,
)
from .corpus import Corpus, FixtureCase, SourceChange, build_corpus, permute_corpus

__all__ = [
    "Attachment",
    "AttachmentMaterial",
    "Corpus",
    "ExtractResult",
    "ExtractionInput",
    "FixtureCase",
    "Line",
    "LineFacts",
    "Request",
    "RequestLine",
    "SourceChange",
    "SourceSpan",
    "build_corpus",
    "canonical_bytes",
    "content_digest",
    "permute_corpus",
    "project_extraction",
    "request_wire",
    "scripted_extract",
]
