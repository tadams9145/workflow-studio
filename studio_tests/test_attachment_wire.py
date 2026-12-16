"""Strict wire checks over synthetic attachment data only."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

import httpx
import pytest
from workflow_studio_server.broker.attachments import (
    Download,
    Extraction,
    FileFinding,
    Location,
    ProposedValue,
    download_encoded_limit,
    recorded_attachment_broker,
)
from workflow_studio_server.broker.pricing_source import FILE_LIMIT, Observation, SourceError
from workflow_studio_server.broker.source_http import HttpContractSource
from workflow_studio_server.pricing_v2.case_source import (
    RecordedPricingSource,
    key,
    recorded_requests,
)

OBS = Observation("pricing", "synthetic-v1", True, datetime(2026, 12, 12, tzinfo=UTC))
MIME = "text/plain"
DIGEST = sha256(b"A").hexdigest()


def _decode(wire, *, size=1, digest=DIGEST, max_bytes=FILE_LIMIT):
    return Download.from_wire(
        wire,
        observation=OBS,
        expected_digest=digest,
        expected_size=size,
        expected_media_type=MIME,
        max_bytes=max_bytes,
    )


def test_download_at_raw_max_round_trips_inside_the_broker_envelope():
    from workflow_studio_server.broker.remote import _MOST

    data = b"A" * FILE_LIMIT
    wire = Download("quote.txt", data, MIME, OBS).to_wire()
    assert set(wire) == {"name", "media_type", "size", "bytes_digest", "data_b64"}
    assert len(wire["data_b64"]) == 6_990_508
    assert download_encoded_limit() == 7_056_044 < _MOST
    assert _decode(wire, size=FILE_LIMIT, digest=sha256(data).hexdigest()).data == data


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"data_b64": "Qh=="}, "malformed"),  # noncanonical pad bits
        ({"data_b64": "QQ="}, "malformed"),
        ({"data_b64": "QQ==\n"}, "malformed"),
        ({"data_b64": "_Q=="}, "malformed"),
        ({"data_b64": "Qg=="}, "malformed"),  # valid encoding, different bytes
        ({"size": "1"}, "malformed"),
        ({"size": True}, "malformed"),
        ({"size": FILE_LIMIT + 1}, "limited"),
        ({"media_type": "application/pdf"}, "malformed"),
        ({"media_type": "text/plain; charset=UTF-8"}, "malformed"),
        ({"name": "folder/quote.txt"}, "malformed"),
        ({"bytes_digest": "0" * 64}, "malformed"),
        ({"extra": None}, "malformed"),
    ],
)
def test_download_refuses_invalid_wire_and_disagreement_with_the_pin(changes, status):
    wire = Download("quote.txt", b"A", MIME, OBS).to_wire()
    with pytest.raises(SourceError, match=f"^{status}$"):
        _decode({**wire, **changes})


def test_raw_limit_is_checked_before_encoding_or_decoding(monkeypatch):
    from workflow_studio_server.broker import attachment_wire

    wire = Download("quote.txt", b"AA", MIME, OBS).to_wire()

    def unexpected(*_args, **_kwargs):
        pytest.fail("base64 conversion was called after its size check should have refused")

    monkeypatch.setattr(attachment_wire.base64, "b64decode", unexpected)
    monkeypatch.setattr(attachment_wire.base64, "b64encode", unexpected)
    with pytest.raises(SourceError, match="limited"):
        _decode(wire, size=2, max_bytes=1)
    with pytest.raises(SourceError, match="limited"):
        Download("quote.txt", b"AA", MIME, OBS).to_wire(max_bytes=1)
    with pytest.raises(SourceError, match="limited"):
        Download("quote.txt", b"A" * (FILE_LIMIT + 1), MIME, OBS).to_wire(max_bytes=2 * FILE_LIMIT)
    # 5 MiB and 5 MiB + 1 have the same base64 length; size and padding must agree.
    oversized = {**wire, "size": FILE_LIMIT, "data_b64": "QUFB" * (6_990_508 // 4)}
    with pytest.raises(SourceError, match="limited"):
        _decode(oversized, size=FILE_LIMIT, digest=wire["bytes_digest"])


def test_recorded_base64_and_source_stream_respect_their_raw_limit_before_buffering(monkeypatch):
    from workflow_studio_server.broker import attachment_wire

    def unexpected(*_args, **_kwargs):
        pytest.fail("oversized recorded data reached the decoder")

    monkeypatch.setattr(attachment_wire.base64, "b64decode", unexpected)
    params = {"request_id": "req", "edition": "one", "attachment_id": "doc"}
    recorded = RecordedPricingSource(
        {
            key("attachment", params): {
                "data": {"base64": "QUFB"},
                "version": "one",
                "media_type": MIME,
            }
        },
        max_attachment_bytes=2,
    )
    with pytest.raises(SourceError, match="limited"):
        recorded.read("attachment", **params)

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("oversized source response was read")
            yield b""

    def source(_request):
        return httpx.Response(
            200,
            headers={
                "Content-Length": "3",
                "Content-Type": MIME,
                "X-Source-Version": "one",
                "X-Source-Data": "synthetic",
            },
            stream=Body(),
        )

    client = HttpContractSource(
        "http://fixture.invalid",
        "synthetic",
        transport=httpx.MockTransport(source),
        max_attachment_bytes=2,
    )
    with pytest.raises(SourceError, match="limited"):
        client.read("attachment", **params)


def _extraction():
    return Extraction(
        "ok",
        files=(FileFinding("doc-1", "quote.txt", MIME, 1, DIGEST, DIGEST),),
        values=(ProposedValue("requested_price", "42.00", Location("doc-1", line=3)),),
        source=OBS,
    )


@pytest.mark.parametrize("limit", [0, 64])
def test_extraction_enforces_the_configured_cap_both_directions(limit):
    answer = _extraction()
    with pytest.raises(SourceError, match="limited"):
        answer.to_wire(max_output_bytes=limit)
    with pytest.raises(SourceError, match="limited"):
        Extraction.from_wire(answer.to_wire(), max_output_bytes=limit)


def test_extraction_wire_stays_closed_and_checks_location_and_types():
    answer = _extraction()
    wire = answer.to_wire()
    assert Extraction.from_wire(wire) == answer
    assert set(wire) == {
        "status",
        "files",
        "values",
        "source",
        "requested_model",
        "served_model",
        "prompt_digest",
    }
    for change in ("document_text", "bad_location", "unknown_file", "non_price", "with_refusal"):
        modified = deepcopy(wire)
        if change == "document_text":
            modified["files"][0]["text"] = "synthetic marker"
        elif change == "bad_location":
            modified["values"][0]["location"]["line"] = True
        elif change == "unknown_file":
            modified["values"][0]["location"]["attachment_id"] = "other"
        elif change == "non_price":
            modified["values"][0]["value"] = "synthetic note"
        else:
            modified["status"] = "refused"
        with pytest.raises(SourceError, match="malformed"):
            Extraction.from_wire(modified)


def test_extraction_has_a_hard_utf8_ceiling_even_if_configured_higher():
    file = FileFinding("doc", "é" * 250 + ".txt", MIME, 1, reason="file_count_limit")
    files = tuple(replace(file, attachment_id=f"doc-{number}") for number in range(2000))
    answer = Extraction("ok", files=files, source=OBS)
    wire = Extraction("ok", files=(file,), source=OBS).to_wire()
    wire["files"] = [
        {**wire["files"][0], "attachment_id": finding.attachment_id} for finding in files
    ]
    with pytest.raises(SourceError, match="limited"):
        answer.to_wire(max_output_bytes=2 * 1024 * 1024)
    with pytest.raises(SourceError, match="limited"):
        Extraction.from_wire(wire, max_output_bytes=2 * 1024 * 1024)


def test_recorded_case_extraction_and_download_use_the_recorded_source():
    broker = recorded_attachment_broker()
    assert isinstance(broker.source, RecordedPricingSource)
    for request_id, edition in recorded_requests().items():
        manifest, _ = broker.manifest(request_id, edition=edition)
        if manifest:
            break
    else:
        pytest.fail("expected a recorded pricing attachment")
    file = manifest[0]
    raw = broker.fetch(request_id, file, edition=edition)
    pinned = {entry.attachment_id: entry.bytes_digest for entry in manifest}
    pinned[file.attachment_id] = sha256(raw.data).hexdigest()
    result = broker.extract(request_id, edition=edition, pinned=pinned)
    assert result.status == "ok" and result.source.synthetic
    assert Extraction.from_wire(result.to_wire()) == result
    assert (
        _decode(
            raw.to_wire(),
            size=file.size,
            digest=pinned[file.attachment_id],
        ).data
        == raw.data
    )
    changed = broker.extract(request_id, edition=edition, pinned={file.attachment_id: "0" * 64})
    assert not changed.values
    assert changed.files[0].reason == "source_changed"
