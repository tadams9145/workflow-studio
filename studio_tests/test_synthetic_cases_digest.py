"""The 43 cases, their answer key and their source records, byte for byte as at `pre-rename`.

06-SPECS section 12 step 2 (PC-06): the generator moved into the synthetic data package
unchanged but for its imports. These digests were recorded from the tree tagged `pre-rename`
(f67f58dd), with the same canonical encoding as below, and must never change: the case IDs,
the answer key that refers to them and every source record are derived from the one seed.
"""

import base64
import hashlib
import json
from dataclasses import asdict, is_dataclass
from datetime import datetime

from workflow_studio_server import mock_source
from workflow_studio_synthetic import answer_key_bytes, read_broker, read_broker_types
from workflow_studio_synthetic import cases as fixtures
from workflow_studio_synthetic.cases import corpus as corpus_module

# The SHA-256 of each part, recorded at `pre-rename` (f67f58dd089c3ae2521d2c7c37e9e6629392e7a6).
RECORDED = {
    "corpus_sha256": "a28b0fa9ca5ca50649355859eb9ff76ec07241622f3acad997e7831a71906fb0",
    "answer_key_sha256": "e000d3b6549c0f7d62d0dec2825049d2232affe2a23882cfb797fc775fe0630c",
    "fixture_source_records_sha256": "0b4d810c0b0aaff64652742fe0206a5b89f4d743bf3321e15bae2234bc04421d",
    "mock_source_records_sha256": "9aa247b9ce333005cb8be8a39514a9692e9181201739571da4d87daf1535c641",
    "scripted_extraction_answers_sha256": "032e239e14555cb9de4b2e4b91907c089e021f1f0598ba2b3809367b47a702c7",
}
# Not renamed (06-SPECS section 12): the case IDs are derived from it.
SEED = "eva-force-acr-corpus-20261129-v1"


def canonical(value: object) -> bytes:
    def plain(item: object) -> object:
        if isinstance(item, bytes):
            return {"base64": base64.b64encode(item).decode()}
        if is_dataclass(item) and not isinstance(item, type):
            return plain(asdict(item))
        if isinstance(item, dict):
            return {str(k): plain(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [plain(v) for v in item]
        if isinstance(item, datetime):
            return item.isoformat()
        return item

    return json.dumps(
        plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def generated() -> dict[str, bytes]:
    corpus = fixtures.build_corpus()
    parts = {"corpus": canonical(corpus.to_wire()), "answer_key": answer_key_bytes()}

    bindings = [
        read_broker_types.FixtureCaseBinding(
            c.request.acr_id, c.request.division, c.request.edition
        )
        for c in corpus.cases
    ]
    source = read_broker.CorpusFixtureSource(corpus, bindings)
    records = []
    for case in corpus.cases:
        r = case.request
        for product, params in (
            (read_broker_types.GET_ACR, {"acr_id": r.acr_id}),
            (read_broker_types.OPEN_PRICE_CHANGE, {"agreement_id": r.agreement_id}),
        ):
            query = read_broker_types.FixtureQuery(
                product, params, r.division, r.edition, intent_ref="digest"
            )
            records.append({"case": case.case_id, "product": product, "answer": source.read(query)})
    parts["fixture_source_records"] = canonical(records)

    synthetic = mock_source.SyntheticPricingSource(clock=lambda: "2026-11-29T12:00:00+00:00")
    served = []
    for request_id, edition in sorted(synthetic.requests):
        q = {"request_id": request_id, "edition": edition}
        for name in (
            "request",
            "lines",
            "attachments",
            "status-history",
            "approval-steps",
            "postings",
        ):
            served.append({"read": name, "query": q, "data": synthetic._data(name, dict(q))})
        for entry in synthetic._data("attachments", dict(q)):
            aq = {**q, "attachment_id": entry["attachment_id"]}
            served.append(
                {"read": "attachment", "query": aq, "data": synthetic._data("attachment", aq)}
            )
        request = synthetic.requests[request_id, edition]
        agreement = {"agreement_id": request.agreement_id, "edition": edition}
        for name in ("agreement", "agreement-prices", "open-changes"):
            served.append(
                {"read": name, "query": agreement, "data": synthetic._data(name, dict(agreement))}
            )
    for region in (mock_source.REGION, mock_source.OUTSIDE_REGION):
        served.append(
            {"read": "machine-rates", "data": synthetic._data("machine-rates", {"region": region})}
        )
    served.append({"read": "approval-levels", "data": synthetic._data("approval-levels", {})})
    for raiser in (mock_source.SYNTHETIC_RAISER, mock_source.REVIEWER_RAISER):
        served.append({"read": "raiser", "data": synthetic._data("raiser", {"raiser_id": raiser})})
    since = {"since": "2000-01-01T00:00:00Z"}
    served.append({"read": "requests-changed", "data": synthetic._data("requests-changed", since)})
    parts["mock_source_records"] = canonical(served)

    parts["scripted_extraction_answers"] = canonical(
        [
            {
                "case": c.case_id,
                "answer": fixtures.scripted_extract(
                    fixtures.project_extraction(c.request, corpus.attachments)
                ).to_wire(),
            }
            for c in corpus.cases
        ]
    )
    return parts


def test_the_cases_key_and_source_records_are_byte_for_byte_as_at_pre_rename():
    found = {
        f"{name}_sha256": hashlib.sha256(data).hexdigest() for name, data in generated().items()
    }
    assert found == RECORDED


def test_there_are_43_cases_from_the_unchanged_seed():
    corpus = fixtures.build_corpus()
    assert len(corpus.cases) == 43
    assert corpus_module._SEED == SEED
    assert corpus.content_digest == RECORDED["corpus_sha256"]
