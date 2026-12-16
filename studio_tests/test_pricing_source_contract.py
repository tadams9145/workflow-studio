import json
from datetime import UTC, datetime

import httpx
import pytest
from workflow_studio_server.broker.pricing_source import READS, SourceError
from workflow_studio_server.broker.source_http import HttpContractSource
from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_synthetic.cases.corpus import build_corpus


def test_all_fourteen_contract_reads_and_corpus():
    source = SyntheticPricingSource()
    client = HttpContractSource(
        "http://localhost", "synthetic", transport=httpx.MockTransport(source)
    )
    corpus = build_corpus()
    case = next(case.request for case in corpus.cases if case.request.attachments)
    rarity = {"request_id": case.acr_id, "edition": case.edition}
    document = case.attachments[0].artifact_ref
    inputs = [
        ("requests-changed", {"since": "2020-01-01T00:00:00Z"}),
        ("request", rarity),
        ("lines", rarity),
        ("attachments", rarity),
        ("attachment", {**rarity, "attachment_id": document}),
        ("status-history", rarity),
        ("approval-steps", rarity),
        ("postings", rarity),
        ("agreement", {"agreement_id": case.agreement_id}),
        ("agreement-prices", {"agreement_id": case.agreement_id, "edition": case.edition}),
        ("machine-rates", {"region": "SYN-REGION"}),
        ("open-changes", {"agreement_id": case.agreement_id, "edition": case.edition}),
        ("approval-levels", {}),
        ("raiser", {"raiser_id": "synthetic-raiser"}),
    ]
    assert set(READS) == {name for name, _ in inputs}
    for name, params in inputs:
        result = client.read(name, **params)
        assert result.observation.synthetic
        assert result.observation.as_of.tzinfo is not None

    changed = client.read(*inputs[0][:1], **inputs[0][1]).data
    assert {(row["request_id"], row["edition"]) for row in changed} >= {
        (fixture.request.acr_id, fixture.request.edition) for fixture in corpus.cases
    }
    assert client.read("attachment", **rarity, attachment_id=document).data.startswith(b"Amendment")
    with pytest.raises(SourceError, match="refused"):
        client.read("attachment", request_id=corpus.cases[0].request.acr_id, attachment_id=document)

    with pytest.raises(SourceError, match="unknown_read"):
        client.read("write-request")
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        response = source(httpx.Request(method, "http://local/v1/request", params=rarity))
        assert response.status_code == 405
        assert response.headers["x-source-data"] == "synthetic"


@pytest.mark.parametrize("expect,marker", [("live", "synthetic"), ("synthetic", None)])
def test_marker_mismatch_refused(expect, marker):
    def respond(request):
        assert request.method == "GET"
        headers = {"X-Source-Version": "test"}
        if marker:
            headers["X-Source-Data"] = marker
        return httpx.Response(200, headers=headers, json=[])

    client = HttpContractSource("http://localhost", expect, transport=httpx.MockTransport(respond))
    with pytest.raises(SourceError, match="refused"):
        client.read("approval-levels")


@pytest.mark.parametrize(
    "case,expected",
    [
        ("redirect", "refused"),
        ("status", "refused"),
        ("bad-shape", "malformed"),
        ("oversize", "limited"),
        ("timeout", "timeout"),
        ("offline", "unavailable"),
        ("duplicate", "malformed"),
    ],
)
def test_typed_source_failures(case, expected):
    attempts = []

    def respond(request):
        attempts.append(request)
        headers = {"X-Source-Version": "test", "Content-Type": "application/json"}
        if case == "offline":
            raise httpx.ConnectError("unavailable")
        if case == "timeout":
            raise httpx.ReadTimeout("timeout")
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "http://example.invalid"})
        if case == "status":
            return httpx.Response(403, headers=headers)
        raw = {
            "bad-shape": json.dumps([{"rank": "1", "level": "a"}]).encode(),
            "oversize": b"[" * (1024 * 1024 + 1),
            "duplicate": b'[{"rank": 1, "rank": 2, "level": "a"}]',
        }[case]
        return httpx.Response(200, headers=headers, content=raw)

    client = HttpContractSource("http://localhost", "live", transport=httpx.MockTransport(respond))
    with pytest.raises(SourceError, match=expected):
        client.read("approval-levels")
    assert len(attempts) == (2 if case == "offline" else 1)


def test_as_of_falls_back_to_read_time():
    now = datetime(2026, 12, 1, tzinfo=UTC)
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, headers={"X-Source-Version": "test"}, json=[])
    )
    client = HttpContractSource("http://localhost", "live", transport=transport, clock=lambda: now)
    assert client.read("approval-levels").observation.as_of == now


@pytest.mark.parametrize(
    ("case_number", "expected"),
    [
        (3, [("reference", False)]),
        (25, []),
        (26, [("note", False)]),
        (27, [("note", False)]),
        (29, [("price-proposal", False)]),
        (35, [("price-proposal", False)]),
        (36, [("restricted", True)]),
    ],
)
def test_attachment_document_types_and_restriction_are_source_metadata(case_number, expected):
    mock = SyntheticPricingSource()
    source = HttpContractSource(
        "http://localhost", "synthetic", transport=httpx.MockTransport(mock)
    )
    original = build_corpus()
    request = original.cases[case_number - 1].request
    listing = source.read("attachments", request_id=request.acr_id, edition=request.edition).data
    assert [(row["document_type"], row["restricted"]) for row in listing] == expected
    for row, attachment in zip(listing, request.attachments, strict=True):
        material = next(doc for doc in original.attachments if doc.attachment == attachment)
        assert row["attachment_id"] == attachment.artifact_ref
        assert row["size"] == len(material.normalized_text.encode())
        fetched = source.read(
            "attachment",
            request_id=request.acr_id,
            edition=request.edition,
            attachment_id=attachment.artifact_ref,
        )
        assert fetched.data == material.normalized_text.encode()


def test_mock_health_is_read_only_and_marks_the_source_synthetic():
    source = SyntheticPricingSource()
    health = source(httpx.Request("GET", "http://localhost/healthz"))
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert health.headers["x-source-data"] == "synthetic"
    refused = source(httpx.Request("POST", "http://localhost/healthz"))
    assert refused.status_code == 405
    assert refused.headers["x-source-data"] == "synthetic"
