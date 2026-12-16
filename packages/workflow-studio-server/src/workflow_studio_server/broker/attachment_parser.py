"""Parse current document formats from memory and preserve text locations.

The broker parses in its own thread of execution. Parsing keeps no files,
and checks the deadline during Python execution and around bounded native reads.
"""

import csv
import io
import logging
import posixpath
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from importlib import import_module
from time import monotonic
from types import FrameType
from typing import TYPE_CHECKING

from .pricing_source import FILE_LIMIT

if TYPE_CHECKING:
    from _typeshed import TraceFunction

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEXT = "text/plain"
CSV = "text/csv"
FORMATS = {PDF, DOCX, XLSX, TEXT, CSV}
TEXT_LIMIT = 128 * 1024
MAX_SEGMENTS = 4096
EXPANDED_LIMIT = 16 * 1024 * 1024
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
CELL = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}")
UNREAD = frozenset(
    {
        "active_content",
        "damaged",
        "embedded_content",
        "expanded_size_limit",
        "file_timeout",
        "no_text_layer",
        "page_limit",
        "parser_unavailable",
        "sheet_limit",
        "size_limit",
        "text_limit",
        "unsupported_format",
    }
)


class AttachmentUnread(ValueError):
    def __init__(self, reason: str, bytes_digest: str | None = None):
        super().__init__(reason)
        self.bytes_digest = bytes_digest


@dataclass(frozen=True)
class Segment:
    text: str = field(repr=False)
    line: int | None = None
    page: int | None = None
    sheet: str | None = None
    cell: str | None = None


class _Tree(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise AttachmentUnread("active_content")


def _xml(archive: zipfile.ZipFile, path: str) -> ET.Element:
    return ET.fromstring(archive.read(path), parser=ET.XMLParser(target=_Tree()))


def _office_checks(archive: zipfile.ZipFile) -> None:
    entries = archive.infolist()
    names = {entry.filename.lower() for entry in entries}
    if len(entries) > 1024 or sum(entry.file_size for entry in entries) > EXPANDED_LIMIT:
        raise AttachmentUnread("expanded_size_limit")
    if len(names) != len(entries) or any(entry.flag_bits & 1 for entry in entries):
        raise AttachmentUnread("damaged")
    for name in names:
        if any(part in {"", ".", ".."} for part in name.rstrip("/").split("/")) or "\\" in name:
            raise AttachmentUnread("damaged")
        if "vba" in name or any(part in {"activex", "macrosheets"} for part in name.split("/")):
            raise AttachmentUnread("active_content")
        if "embeddings" in name.split("/") or name.endswith(
            (".zip", ".docx", ".xlsx", ".pdf", ".ole")
        ):
            raise AttachmentUnread("embedded_content")
    types = _xml(archive, "[Content_Types].xml")
    for part in types:
        content_type = part.attrib.get("ContentType", "").lower()
        if any(marker in content_type for marker in ("macroenabled", "vbaproject", "activex")):
            raise AttachmentUnread("active_content")
        if content_type in {PDF, DOCX, XLSX, "application/zip"} or "oleobject" in content_type:
            raise AttachmentUnread("embedded_content")
    # Attachment detection includes arbitrary archive member names. Read only the
    # signatures here; no nested stream is ever handed to a parser.
    for entry in entries:
        if entry.is_dir():
            continue
        with archive.open(entry) as member:
            prefix = member.read(8)
        if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"%PDF-", b"\xd0\xcf\x11\xe0")):
            raise AttachmentUnread("embedded_content")


def _word(archive: zipfile.ZipFile) -> Iterator[Segment]:
    document = _xml(archive, "word/document.xml")
    if document.tag != WORD + "document":
        raise AttachmentUnread("damaged")
    for index, paragraph in enumerate(document.iter(WORD + "p"), 1):
        text = "".join(node.text or "" for node in paragraph.iter(WORD + "t"))
        yield Segment(text, line=index)


def _sheet_text(node: ET.Element) -> str:
    return "".join(part.text or "" for part in node.iter(SHEET + "t"))


def _excel(archive: zipfile.ZipFile, max_sheets: int) -> Iterator[Segment]:
    book = _xml(archive, "xl/workbook.xml")
    sheets = book.find(SHEET + "sheets")
    if book.tag != SHEET + "workbook" or sheets is None:
        raise AttachmentUnread("damaged")
    if len(sheets) > max_sheets:
        raise AttachmentUnread("sheet_limit")
    relationships = {
        link.attrib["Id"]: link.attrib
        for link in _xml(archive, "xl/_rels/workbook.xml.rels").iter(REL + "Relationship")
    }
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = [
            _sheet_text(item) for item in _xml(archive, "xl/sharedStrings.xml").iter(SHEET + "si")
        ]
    for definition in sheets:
        name = definition.attrib["name"]
        if not 1 <= len(name) <= 31 or not name.isprintable():
            raise AttachmentUnread("damaged")
        rel = relationships[definition.attrib[REL_ID]]
        if rel.get("TargetMode", "Internal") != "Internal":
            raise AttachmentUnread("unsupported_format")
        if not rel.get("Type", "").endswith("/worksheet"):
            continue
        target = rel["Target"]
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else f"xl/{target}")
        if not path.startswith("xl/worksheets/"):
            raise AttachmentUnread("damaged")
        worksheet = _xml(archive, path)
        if worksheet.tag != SHEET + "worksheet":
            raise AttachmentUnread("damaged")
        for cell in worksheet.iter(SHEET + "c"):
            location = cell.attrib["r"]
            if not CELL.fullmatch(location):
                raise AttachmentUnread("damaged")
            kind = cell.attrib.get("t")
            raw = cell.findtext(SHEET + "v")
            if kind == "inlineStr":
                value = _sheet_text(cell)
            elif kind == "s" and raw is not None:
                if not raw.isascii() or not raw.isdecimal():
                    raise AttachmentUnread("damaged")
                value = strings[int(raw)]
            elif kind == "e":
                continue
            else:
                # Cached values only. The formula and external links are never evaluated.
                value = raw or ""
            yield Segment(value, sheet=name, cell=location)


def _pdf(data: bytes, max_pages: int) -> Iterator[Segment]:
    try:
        pdf = import_module("pypdf")
        pdf_errors = import_module("pypdf.errors")
        generic = import_module("pypdf.generic")
    except ImportError:
        raise AttachmentUnread("parser_unavailable") from None
    # Document diagnostics can include untrusted text. Keep pypdf logs out of the broker.
    logger = logging.getLogger("pypdf")
    logger.propagate = False
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    try:
        with pdf.apply_configuration(
            jbig2dec_binary=None,
            maximum_declared_stream_length=FILE_LIMIT,
            zlib_maximum_output_length=EXPANDED_LIMIT,
            lzw_maximum_output_length=EXPANDED_LIMIT,
            array_based_stream_maximum_output_length=EXPANDED_LIMIT,
            stream_decoding_work_maximum_length=2 * EXPANDED_LIMIT,
            page_tree_maximum_page_entries=max_pages * 50,
        ):
            reader = pdf.PdfReader(
                io.BytesIO(data), strict=True, xref_stream_maximum_entries=30_000
            )
            if reader.is_encrypted:
                raise AttachmentUnread("unsupported_format")
            if len(reader.pages) > max_pages:
                raise AttachmentUnread("page_limit")

            pending = [reader.trailer]
            seen = set()
            while pending:
                item = pending.pop()
                if isinstance(item, generic.IndirectObject):
                    key = (item.idnum, item.generation)
                    if key in seen:
                        continue
                    seen.add(key)
                    if len(seen) > 30_000:
                        raise AttachmentUnread("expanded_size_limit")
                    item = item.get_object()
                if isinstance(item, generic.DictionaryObject):
                    if (
                        {"/EmbeddedFiles", "/EF", "/AF"}.intersection(item.keys())
                        or item.get("/Type") == "/EmbeddedFile"
                        or item.get("/Subtype") in ("/FileAttachment", "/RichMedia")
                    ):
                        raise AttachmentUnread("embedded_content")
                    if item.get("/S") in ("/JavaScript", "/Launch") or "/JS" in item:
                        raise AttachmentUnread("active_content")
                    pending.extend(item.values())
                elif isinstance(item, generic.ArrayObject):
                    pending.extend(item)
            for index, page in enumerate(reader.pages, 1):
                yield Segment(page.extract_text(), page=index)
    except pdf_errors.PdfReadError:
        raise AttachmentUnread("damaged") from None


def _column(index: int) -> str:
    letters = ""
    while index:
        index, letter = divmod(index - 1, 26)
        letters = chr(65 + letter) + letters
    return letters


def _plain(data: bytes, media_type: str) -> Iterator[Segment]:
    text = data.decode("utf-8-sig")
    if any(character in text for character in ("\x00", "\x1b")):
        raise AttachmentUnread("damaged")
    if media_type == TEXT:
        for index, line in enumerate(io.StringIO(text, newline=None), 1):
            yield Segment(line.rstrip("\n"), line=index)
    else:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        number = 1
        for row in reader:
            for index, text in enumerate(row, 1):
                yield Segment(text, line=number, cell=f"{_column(index)}{number}")
            number = reader.line_num + 1


def _bounded(segments: Iterable[Segment], max_text: int) -> list[Segment]:
    parsed: list[Segment] = []
    total = 0
    for segment in segments:
        if segment.text.strip():
            total += len(segment.text.encode("utf-8"))
            if total > max_text or len(parsed) >= MAX_SEGMENTS:
                raise AttachmentUnread("text_limit")
            parsed.append(segment)
    if not parsed:
        raise AttachmentUnread("no_text_layer")
    return parsed


def parse_document(
    data: bytes,
    media_type: str,
    *,
    max_pages: int = 50,
    max_sheets: int = 20,
    max_text: int = TEXT_LIMIT,
) -> list[Segment]:
    if len(data) > FILE_LIMIT:
        raise AttachmentUnread("size_limit")
    if media_type not in FORMATS:
        raise AttachmentUnread("unsupported_format")
    try:
        if media_type == PDF:
            return _bounded(_pdf(data, max_pages), max_text)
        if media_type in {DOCX, XLSX}:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                _office_checks(archive)
                parts = _word(archive) if media_type == DOCX else _excel(archive, max_sheets)
                return _bounded(parts, max_text)
        return _bounded(_plain(data, media_type), max_text)
    except AttachmentUnread:
        raise
    except (
        KeyError,
        IndexError,
        ValueError,
        RuntimeError,
        TypeError,
        csv.Error,
        ET.ParseError,
        zipfile.BadZipFile,
    ):
        raise AttachmentUnread("damaged") from None


def parse_with_deadline(
    data: bytes,
    media_type: str,
    timeout: float,
    *,
    max_pages: int = 50,
    max_sheets: int = 20,
    max_text: int = TEXT_LIMIT,
) -> list[Segment]:
    if timeout <= 0:
        raise AttachmentUnread("file_timeout")
    deadline = monotonic() + timeout

    def enforce(_frame: FrameType, _event: str, _arg: object) -> "TraceFunction":
        if monotonic() >= deadline:
            raise AttachmentUnread("file_timeout")
        return enforce

    original = sys.gettrace()
    try:
        sys.settrace(enforce)
        result = parse_document(
            data,
            media_type,
            max_pages=max_pages,
            max_sheets=max_sheets,
            max_text=max_text,
        )
        if monotonic() >= deadline:
            raise AttachmentUnread("file_timeout")
        return result
    finally:
        sys.settrace(original)
