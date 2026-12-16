import io
import json
import zipfile
from dataclasses import asdict, replace
from datetime import UTC, datetime

import pytest
from workflow_studio_server.broker.attachment_parser import AttachmentUnread, parse_document
from workflow_studio_server.broker.attachments import (
    AttachmentBroker,
    AttachmentLimits,
    ScriptedAttachmentModel,
)
from workflow_studio_server.broker.pricing_source import Observation, SourceAnswer

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>'


def office(**entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", TYPES)
        for path, value in entries.items():
            archive.writestr(path, value)
    return output.getvalue()


def test_supported_office_text_and_source_locations():
    word = f'<w:document xmlns:w="{WORD_NS}"><w:body><w:p><w:r><w:t>Word text</w:t></w:r></w:p></w:body></w:document>'
    segments = parse_document(office(**{"word/document.xml": word}), DOCX)
    assert [(entry.line, entry.text) for entry in segments] == [(1, "Word text")]
    book = f'<workbook xmlns="{SHEET_NS}" xmlns:r="{DOC_REL}"><sheets><sheet name="Pricing" r:id="rId1"/></sheets></workbook>'
    rel = f'<Relationships xmlns="{PKG_REL}"><Relationship Id="rId1" Type="{DOC_REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
    sheet = f'<worksheet xmlns="{SHEET_NS}"><sheetData><row><c r="C3" t="inlineStr"><is><t>42.00</t></is></c></row></sheetData></worksheet>'
    segments = parse_document(
        office(
            **{
                "xl/workbook.xml": book,
                "xl/_rels/workbook.xml.rels": rel,
                "xl/worksheets/sheet1.xml": sheet,
            }
        ),
        XLSX,
    )
    assert [(entry.sheet, entry.cell, entry.text) for entry in segments] == [
        ("Pricing", "C3", "42.00")
    ]
    assert [
        (entry.line, entry.cell, entry.text)
        for entry in parse_document(b'old,"new, price"', "text/csv")
    ] == [
        (1, "A1", "old"),
        (1, "B1", "new, price"),
    ]


@pytest.mark.parametrize(
    "payload, reason",
    [
        (b"not a ZIP file", "damaged"),
        (office(**{"word/embeddings/file.zip": b"nested"}), "embedded_content"),
        (office(**{"word/vbaProject.bin": b"macros"}), "active_content"),
        (
            office(**{"word/document.xml": b'<!DOCTYPE x [<!ENTITY y SYSTEM "file:///no">]><x/>'}),
            "active_content",
        ),
        (office(**{"word/document.xml": b" " * (16 * 1024 * 1024 + 1)}), "expanded_size_limit"),
    ],
)
def test_damaged_nested_macros_entities_and_expansion_are_refused(payload, reason):
    with pytest.raises(AttachmentUnread, match=reason):
        parse_document(payload, DOCX)


class FixtureSource:
    def __init__(self, documents):
        self.documents = documents
        self.reads = []

    def read(self, operation, *, time_limit=None, **params):
        self.reads.append((operation, params))
        if operation == "attachments":
            data = [
                {
                    "attachment_id": doc,
                    "name": f"{doc}.txt",
                    "media_type": "text/plain",
                    "size": len(content),
                }
                for doc, content in self.documents.items()
            ]
        else:
            data = self.documents[params["attachment_id"]]
        return SourceAnswer(
            data,
            Observation("pricing", "mock", True, datetime.now(UTC)),
            "application/json" if operation == "attachments" else "text/plain",
        )


def test_extraction_records_digests_and_locations_without_returning_file_or_notes():
    source = FixtureSource({"a": b"Private paragraph\nProposed: SYN-ITEM-A|42.00|USD"})
    broker = AttachmentBroker(
        source, ScriptedAttachmentModel(), parser=lambda data, mime, _: parse_document(data, mime)
    )
    result = broker.extract("REQUEST-1", notes="Private request notes")
    wire = json.dumps(asdict(result), default=str)
    assert result.status == "ok"
    assert result.values[0].value == "SYN-ITEM-A"
    assert result.values[0].location.line == 2
    assert result.values[1].value == "42.00"
    assert result.files[0].bytes_digest and result.files[0].text_digest
    assert "Private" not in wire and "Proposed:" not in wire
    assert [op for op, _ in source.reads] == ["attachments", "attachment"]


def test_disabled_and_file_limits_skip_reads():
    source = FixtureSource({"b": b"oversize", "a": b"a", "c": b"c"})
    options = dict(
        limits=AttachmentLimits(files=2, bytes_per_file=2),
        parser=lambda data, mime, _: parse_document(data, mime),
    )
    assert AttachmentBroker(source, None, **options).extract("r").status == "skipped"
    broker = AttachmentBroker(source, ScriptedAttachmentModel(), **options)
    assert broker.extract("r", enabled=False).status == "skipped"
    assert source.reads == []
    result = broker.extract("r")
    assert [row.reason for row in result.files] == ["size_limit", None, "file_count_limit"]
    assert source.reads[-1] == ("attachment", {"request_id": "r", "attachment_id": "a"})


def test_per_file_and_request_deadlines():
    now = [0.0]
    time_limits = []

    def parse(data, mime, timeout):
        time_limits.append(timeout)
        now[0] += 4 if data == b"a" else 8
        return parse_document(data, mime)

    source = FixtureSource({"a": b"a", "b": b"b", "c": b"c"})
    broker = AttachmentBroker(
        source,
        ScriptedAttachmentModel(),
        parser=parse,
        clock=lambda: now[0],
        limits=replace(AttachmentLimits(), seconds_per_file=3, seconds_per_request=10),
    )
    result = broker.extract("r")
    assert time_limits == [3, 3]
    assert [entry.reason for entry in result.files] == [
        "file_timeout",
        "file_timeout",
        "request_timeout",
    ]


def test_packaged_pdf_parser_reads_synthetic_text_layer():
    from workflow_studio_server.broker.attachment_parser import PDF, parse_with_deadline

    text = b"BT /F1 12 Tf 30 100 Td (Synthetic pricing proposal) Tj ET\n"
    parts = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200]"
        b" /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(text) + text + b"endstream",
    ]
    document = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, part in enumerate(parts, 1):
        offsets.append(len(document))
        document.extend(b"%d 0 obj\n" % number + part + b"\nendobj\n")
    xref = len(document)
    document.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(parts) + 1))
    for offset in offsets:
        document.extend(b"%010d 00000 n \n" % offset)
    document.extend(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(parts) + 1, xref)
    )
    segments = parse_with_deadline(bytes(document), PDF, 20)
    assert [(segment.page, segment.text.strip()) for segment in segments] == [
        (1, "Synthetic pricing proposal")
    ]


@pytest.mark.parametrize(
    ("price", "price_status"), [("pending", "pending"), ("TBD", "non_numeric")]
)
def test_nonnumeric_price_status_has_a_verified_location_and_preserves_other_fields(
    price, price_status
):
    source = FixtureSource({"a": f"Proposed: SYN-ITEM-A|{price}|CAD".encode()})
    result = AttachmentBroker(source, ScriptedAttachmentModel()).extract("REQUEST-1")
    assert result.status == "ok"
    values = {value.field: value for value in result.values}
    amount = values["requested_price"]
    assert (amount.status, amount.value) == (price_status, None)
    assert (values["currency"].status, values["currency"].value) == ("value", "CAD")
    assert values["item"].value == "SYN-ITEM-A"
    assert values["currency"].location == amount.location == values["item"].location


@pytest.mark.parametrize("false_price", ["pending", "CAD", "42.00"])
def test_model_cannot_invent_a_pending_price_from_another_field_or_line(false_price):
    from workflow_studio_server.model_adapter import Reply

    class Model:
        def invoke(self, _operation, _inputs):
            return Reply(
                "candidate",
                {
                    "values": [
                        {
                            "field": "requested_price",
                            "value": false_price,
                            "attachment_id": "a",
                            "segment": 0,
                            "status": "pending",
                        }
                    ]
                },
                "scripted",
                "scripted",
            )

    source = FixtureSource({"a": b"Proposed: pending|42.00|CAD\nNotes mention pending prices."})
    result = AttachmentBroker(source, Model()).extract("REQUEST-1")
    assert result.status == "malformed"
    assert result.values == ()


def test_original_currency_pending_and_restriction_cases_through_source_and_broker():
    import httpx
    from workflow_studio_server.broker.source_http import HttpContractSource
    from workflow_studio_server.mock_source import SyntheticPricingSource
    from workflow_studio_synthetic.cases.corpus import build_corpus

    mock = SyntheticPricingSource()
    reads = []

    def observed(request):
        reads.append(request.url.path)
        return mock(request)

    source = HttpContractSource(
        "http://localhost", "synthetic", transport=httpx.MockTransport(observed)
    )
    broker = AttachmentBroker(source, ScriptedAttachmentModel())
    corpus = build_corpus()

    cad_case = corpus.cases[28].request
    cad = broker.extract(cad_case.acr_id, edition=cad_case.edition)
    values = {entry.field: entry for entry in cad.values}
    assert cad.status == "ok"
    assert cad_case.lines[0].currency == "USD"
    assert values["currency"].value == "CAD"
    assert values["requested_price"].value == cad_case.lines[0].requested_price
    assert values["requested_price"].location == values["currency"].location

    pending_case = corpus.cases[34].request
    pending = broker.extract(pending_case.acr_id, edition=pending_case.edition)
    assert pending.status == "ok"
    assert [
        (entry.value, entry.status, entry.location.line)
        for entry in pending.values
        if entry.field == "requested_price"
    ] == [
        (None, "pending", 3),
    ]

    restricted_case = corpus.cases[35].request
    reads.clear()
    restricted = broker.extract(restricted_case.acr_id, edition=restricted_case.edition)
    assert restricted.status == "ok" and not restricted.values
    assert [
        (entry.document_type, entry.restricted, entry.reason) for entry in restricted.files
    ] == [
        ("restricted", True, "restricted"),
    ]
    assert reads == ["/v1/attachments"]
