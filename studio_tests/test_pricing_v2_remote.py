"""Version 2 through the broker service, as studio's side sees it (lane 9B; 06-SPECS 4.3, 7).

A synthetic broker service answers over ``broker.remote.RemoteBroker``'s own JSON wire, in
process: lane 7D's broker for the contract reads, version 2's in-process form for the summary,
and lane 9I's attachment broker and wire forms for ``EXTRACT_REF`` and ``FETCH_REF``. Every
source is synthetic and nothing leaves the process.
"""

import base64
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from workflow_studio_server import demo_identities
from workflow_studio_server.broker.attachment_operations import EXTRACT_REF, FETCH_REF
from workflow_studio_server.broker.attachments import (
    Download,
)
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.gateway import Response
from workflow_studio_server.broker.remote import RemoteBroker
from workflow_studio_server.broker.table import shipped_table
from workflow_studio_server.broker.wire import answer_to_json, call_from_json
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.interfaces.broker import (
    Binding,
    BrokerAnswer,
    BrokerCall,
    CallLimits,
    OperationRef,
    SourceAnswered,
)
from workflow_studio_server.interfaces.limits import read_limits
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.pricing_v2 import admission, case_source, cases, pack, real, remote
from workflow_studio_server.pricing_v2.broker import (
    InProcessPricingBroker,
    model_operation,
    source_operation,
)
from workflow_studio_server.pricing_v2.fixture_source import CorpusPricingSource
from workflow_studio_server.pricing_v2.pipeline import Calls, run_review
from workflow_studio_server.pricing_v2.source import Observation as SourceObservation
from workflow_studio_server.pricing_v2.source import SourceAnswer
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic import answer_key_bytes
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of

ROOT = Path(__file__).resolve().parents[1]
KEY = json.loads(answer_key_bytes())
RECORDED = sorted(case_source.recorded_requests())
WITH_DOCUMENT = "SYN-ACR-dd397a1a6e2c69d50277"  # case 28: one attachment


class Named:
    """A synthetic source answering under the name the broker gives its configured pricing
    source, as lane 9A's contract adapter does."""

    def __init__(self, source):
        self.source = source

    def read(self, operation, *, time_limit=None, **params):
        answer = self.source.read(operation, time_limit=time_limit, **params)
        seen = answer.observation
        named = SourceObservation("pricing", seen.version, seen.synthetic, seen.as_of)
        return SourceAnswer(answer.data, named, answer.media_type)


class SyntheticService:
    """The broker service, in process: lane 7D's broker and its pricing dispatch over a
    synthetic source, for every call (contract reads, extraction, the summary and downloads)."""

    def __init__(self, source, *, mark="synthetic"):
        self.source = source
        self.mark = mark
        # A ceiling of reads per minute high enough for the 43 cases in one go.
        limits = {
            **read_limits({}, "broker"),
            "source_reads_per_minute": 100_000,
            "model_calls_per_minute": 100_000,
        }
        self.core = Broker(
            model=ScriptedAdapter(),
            table=shipped_table(workspace_operations=False),
            contract_source=source,
            limits=limits,
        )
        self.calls: list[BrokerCall] = []

    def invoke(self, call: BrokerCall) -> BrokerAnswer:
        self.calls.append(call)
        answer = self.core.invoke(call)
        by = answer.observation.answered_by
        if isinstance(by, SourceAnswered) and self.mark != by.data:
            observation = replace(answer.observation, answered_by=replace(by, data=self.mark))
            answer = replace(answer, observation=observation)
        return answer


def _remote(service, tamper=None):
    sent = []

    def transport(url, headers, body, seconds):
        sent.append(url)
        assert headers["Authorization"] == "Bearer synthetic-broker-token"
        answer = answer_to_json(service.invoke(call_from_json(json.loads(body))))
        if tamper is not None:
            answer = tamper(answer)
        return Response(200, json.dumps(answer).encode())

    client = RemoteBroker(
        "http://127.0.0.1:9",
        "api://synthetic-broker",
        lambda _: "synthetic-broker-token",
        transport=transport,
    )
    return client, sent


def _call(operation, inputs, run_kind="real"):
    return BrokerCall(
        operation,
        inputs,
        Binding("lab", "run-1", "step", "run-1:step:1", 1, digest(dict(inputs)), run_kind),
        CallLimits(20, 1024 * 1024, 0),
    )


def _redigest(answer):
    return answer | {
        "observation": answer["observation"] | {"output_digest": digest(answer["output"])}
    }


def _packet(result):
    packet = deepcopy(result.packet)
    for key in ("evidence", "freshness", "digest"):
        packet.pop(key, None)
    return packet


# Only canonical references go out.


@pytest.mark.parametrize(
    "operation",
    [
        OperationRef("source:request", "0" * 64, "read"),
        OperationRef("source:attachment", source_operation("attachment").digest, "read"),
        OperationRef("source:postings", source_operation("postings").digest, "read"),
        model_operation(pack.EXTRACT),  # version 2's in-process extraction
        OperationRef(EXTRACT_REF.id, "0" * 64, "generate"),
        OperationRef(pack.SUMMARY, model_operation(pack.SUMMARY).digest, "read"),
        FETCH_REF,  # a download is never one of a run's calls
        OperationRef("write-something", "0" * 64, "write"),
    ],
)
def test_any_other_reference_is_refused_before_anything_is_sent(operation):
    client, sent = _remote(SyntheticService(real.mock_source()))
    broker = remote.RemotePricingBroker(client, profile="development")
    answer = broker.invoke(_call(operation, {"request_id": RECORDED[0]}))
    assert (answer.status, answer.reason_code) == ("refused", "operation_unknown")
    assert sent == []


def test_inputs_not_named_by_the_binding_are_refused_before_anything_is_sent():
    client, sent = _remote(SyntheticService(real.mock_source()))
    call = _call(source_operation("request"), {"request_id": RECORDED[0]})
    call = replace(call, inputs={"request_id": RECORDED[1]})
    answer = remote.RemotePricingBroker(client, profile="development").invoke(call)
    assert (answer.status, answer.reason_code) == ("refused", "input_invalid")
    assert sent == []


# Each answer is checked.


def _by(answer, **changes):
    observation = answer["observation"]
    return answer | {
        "observation": observation | {"answered_by": observation["answered_by"] | changes}
    }


TAMPERS = {
    "output digest": lambda a: a | {"observation": a["observation"] | {"output_digest": "0" * 64}},
    "source name": lambda a: _by(a, name="other"),
    "extra output key": lambda a: _redigest(a | {"output": a["output"] | {"extra": 1}}),
    "data shape": lambda a: _redigest(a | {"output": a["output"] | {"data": {"request_id": 7}}}),
    "naive as_of": lambda a: _redigest(
        a | {"output": a["output"] | {"as_of": "2026-12-01T12:00:00"}}
    ),
}


@pytest.mark.parametrize("name", sorted(TAMPERS))
def test_a_source_answer_that_fails_a_check_is_held_as_malformed(name):
    seen = []
    client, _ = _remote(SyntheticService(real.mock_source()), TAMPERS[name])
    broker = remote.RemotePricingBroker(
        client, profile="development", on_unchecked=lambda op, why: seen.append(why)
    )
    answer = broker.invoke(_call(source_operation("request"), {"request_id": RECORDED[0]}))
    assert (answer.status, answer.reason_code, answer.output) == (
        "malformed",
        "output_malformed",
        None,
    )
    assert seen, name


def test_a_reason_the_shared_list_does_not_name_never_reaches_the_run():
    def unknown(answer):
        return (
            answer
            | {"status": "refused", "output": None, "reason_code": "free text"}
            | {"observation": answer["observation"] | {"output_digest": None}}
        )

    client, _ = _remote(SyntheticService(real.mock_source()), unknown)
    answer = remote.RemotePricingBroker(client, profile="development").invoke(
        _call(source_operation("request"), {"request_id": RECORDED[0]})
    )
    # The broker client's wire form refuses it first: a lost answer, retried, then held.
    assert (answer.status, answer.reason_code) == ("unavailable", "broker_unavailable")


def test_an_untampered_answer_is_used_as_it_came():
    service = SyntheticService(real.mock_source())
    client, sent = _remote(service)
    broker = remote.RemotePricingBroker(client, profile="development")
    call = _call(source_operation("request"), {"request_id": RECORDED[0]})
    answer = broker.invoke(call)
    assert answer.status == "ok" and answer.output["data"]["raiser_id"]
    assert len(sent) == 1 and service.calls[0].binding == call.binding
    assert broker.mark.pinned == "synthetic"


# The data mark, from what studio knows itself (attachment_operations.source_mark_allowed).


def test_development_never_accepts_live_data():
    client, _ = _remote(SyntheticService(real.mock_source(), mark="live"))
    broker = remote.RemotePricingBroker(client, profile="development")
    answer = broker.invoke(_call(source_operation("request"), {"request_id": RECORDED[0]}))
    assert answer.status == "malformed"


def test_a_case_run_accepts_only_synthetic_data_whatever_the_profile():
    client, _ = _remote(SyntheticService(real.mock_source(), mark="live"))
    broker = remote.RemotePricingBroker(client, profile="production")
    case = _call(source_operation("request"), {"request_id": RECORDED[0]}, "case")
    assert broker.invoke(case).status == "malformed"


def test_every_answer_for_a_request_carries_the_mark_it_was_admitted_with():
    live, _ = _remote(SyntheticService(real.mock_source(), mark="live"))
    admitted = remote.RemotePricingBroker(live, profile="production", pinned_mark="synthetic")
    answer = admitted.invoke(_call(source_operation("request"), {"request_id": RECORDED[0]}))
    assert answer.status == "malformed"
    fresh = remote.RemotePricingBroker(live, profile="production")
    first = fresh.invoke(_call(source_operation("request"), {"request_id": RECORDED[0]}))
    assert first.status == "ok" and fresh.mark.pinned == "live"
    synthetic, _ = _remote(SyntheticService(real.mock_source()))
    fresh._broker = synthetic
    later = fresh.invoke(_call(source_operation("request"), {"request_id": RECORDED[0]}))
    assert later.status == "malformed"


# Extraction at EXTRACT_REF.


def _extract_call(source, request_id=WITH_DOCUMENT):
    listed = source.read("attachments", request_id=request_id, edition="edition-a").data
    inputs = {
        "request_id": request_id,
        "notes": "",
        "pinned": {entry["attachment_id"]: entry.get("bytes_digest") for entry in listed},
        "edition": "edition-a",
    }
    return BrokerCall(
        EXTRACT_REF,
        inputs,
        Binding("lab", "run-1", "extract", "run-1:extract:1", 1, digest(inputs), "real"),
        Calls.limits_for(EXTRACT_REF),
    )


def test_an_extraction_needs_the_approved_prompt_and_only_pinned_files():
    def other_prompt(answer):
        return _by(answer, prompt_digest="0" * 64)

    def unpinned(answer):
        output = deepcopy(answer["output"])
        extra = deepcopy(output["files"][0])
        extra["attachment_id"] = "not-pinned"
        output["files"].append(extra)
        return _redigest(answer | {"output": output})

    def at_unread_file(answer):
        output = deepcopy(answer["output"])
        output["files"][0]["reason"] = "unsupported_file"
        return _redigest(answer | {"output": output})

    source = real.mock_source()
    for tamper in (other_prompt, unpinned, at_unread_file):
        client, _ = _remote(SyntheticService(source), tamper)
        answer = remote.RemotePricingBroker(client, profile="development").invoke(
            _extract_call(source)
        )
        assert answer.status == "malformed", tamper.__name__
    client, _ = _remote(SyntheticService(source))
    answer = remote.RemotePricingBroker(client, profile="development").invoke(_extract_call(source))
    assert answer.status == "ok"


def test_a_lost_connection_is_unavailable_and_calls_retry_it():
    def broken(url, headers, body, seconds):
        return Response(502, b"")

    client = RemoteBroker(
        "http://127.0.0.1:9", "api://synthetic-broker", lambda _: "t", transport=broken
    )
    calls = Calls(remote.RemotePricingBroker(client, profile="development"), "lab", "r", "real")
    answer = calls.call("admission", source_operation("request"), {"request_id": RECORDED[0]})
    assert (answer.status, answer.reason_code) == ("unavailable", "broker_unavailable")
    assert [r["attempt"] for r in calls.receipts] == [3]


# The six recorded production examples and the 43-case development oracle.


@pytest.fixture(scope="module")
def approved_table(tmp_path_factory):
    """A workspace with the pack's guideline table installed and approved by two people, and
    the pin a version 2 release takes of it."""
    service = Studio(
        tmp_path_factory.mktemp("table") / "table.sqlite", key_provider=disposable_store_key()
    )
    demo_identities.seed_demo(service, "lab")
    yield service, installed_table()
    service.close()


def _table_checker(approved_table):
    service, pin = approved_table
    return real.checker(service, "lab", "release-owner", pin)


def _provenance(result, pin):
    """Each finding names the rule it came from: the pack's own fixed checks, or a row of the
    approved table at its exact ID and version."""
    for finding in result.packet["findings"]:
        assert finding["rule_version"].startswith(
            (f"{pin.id}@{pin.version}/", "pricing-guideline/")
        ), finding


def test_the_six_recorded_examples_give_the_case_runners_packet_through_the_service(
    approved_table,
):
    # Remote extraction at EXTRACT_REF and the summary through the service, checked against
    # the release-approved table, against the in-process 9I extraction case runs use.
    recorded = case_source.RecordedPricingSource()
    client, sent = _remote(SyntheticService(recorded))
    check = _table_checker(approved_table)
    for request_id in RECORDED:
        local = run_review(
            Calls(InProcessPricingBroker(recorded), "lab", f"run-{request_id}", "case"),
            request_id,
            extractor=real.extractor(real.attachment_broker(recorded)),
            checker=check,
        )
        served = run_review(
            Calls(
                remote.RemotePricingBroker(client, profile="production"),
                "lab",
                f"run-{request_id}",
                "case",
            ),
            request_id,
            extractor=remote.RemoteExtractor(),
            checker=check,
        )
        assert served.status == local.status == "in_review", request_id
        assert _packet(served) == _packet(local), request_id
        assert served.packet["draft"] is not None, request_id
        _provenance(served, approved_table[1])
    assert sent


def _oracle(broker, **review):
    outcomes = []
    for ordinal, fixture in enumerate(build_corpus().cases, start=1):
        request = fixture.request
        result = run_review(
            Calls(broker, "cases", f"case-{fixture.case_id}", "real"),
            request.acr_id,
            edition=request.edition,
            **review,
        )
        assert result.evaluation is not None, ordinal
        evaluation = result.evaluation
        outcomes.append(
            cases.CaseOutcome(
                fixture.case_id,
                ordinal,
                evaluation.outcome,
                evaluation.route,
                tuple(f.rule_id for f in evaluation.source_findings()),
                tuple(c for c in evaluation.checks if c["class"] == "ai-assisted"),
            )
        )
    return outcomes


def test_the_43_case_development_oracle_gives_the_same_outcomes_through_the_service():
    # The development oracle's corpus source behind the synthetic service, which names it as the
    # broker names its configured source; outside the production image, as the corpus always
    # is. Through the service extraction is lane 9I's, at EXTRACT_REF: the same outcomes as in
    # process, and the 43 the key gives.
    source = Named(CorpusPricingSource())
    client, _ = _remote(SyntheticService(source))
    served = _oracle(
        remote.RemotePricingBroker(client, profile="development"),
        extractor=remote.RemoteExtractor(),
    )
    local = _oracle(
        InProcessPricingBroker(source), extractor=real.extractor(real.attachment_broker(source))
    )
    assert served == local
    judged = cases.judge(served, KEY)
    assert sum(r.passed for r in judged) == len(judged) == 43


def test_the_43_development_cases_against_the_approved_table_through_the_service(
    approved_table,
):
    # Lane 9A's adapter over the corpus mock, as the broker service builds its development
    # source; lane 9I's extraction through the service; the release-approved table. What
    # scripts/pricing_v2_cases.py's release run does in process, here through the service.
    source = real.mock_source()
    client, _ = _remote(SyntheticService(source))
    check = _table_checker(approved_table)
    served = _oracle(
        remote.RemotePricingBroker(client, profile="development"),
        extractor=remote.RemoteExtractor(),
        checker=check,
    )
    local = _oracle(
        InProcessPricingBroker(source),
        extractor=real.extractor(real.attachment_broker(source)),
        checker=check,
    )
    assert served == local
    judged = cases.judge(served, KEY)
    assert sum(r.passed for r in judged) == len(judged) == 43


# Studio's admitter with the service behind it.


@pytest.fixture
def studio(tmp_path, monkeypatch):
    stand_in = active_release(monkeypatch, pin_of(installed_table()))
    service = Studio(tmp_path / "remote.sqlite")
    demo_identities.seed_demo(service, "lab")
    admission.seed_local_scopes(service, "lab")
    service.stand_in = stand_in
    yield service
    service.close()


def _no_local_source(monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("studio read a source or model locally")

    monkeypatch.setattr(real, "mock_source", refused)
    monkeypatch.setattr(real, "attachment_broker", refused)
    monkeypatch.setattr(admission, "InProcessPricingBroker", refused)


def _admit(studio, admitter, request_id=WITH_DOCUMENT, key="k1"):
    answer = admission.submit(studio, "lab", "requester", request_id, key, WORKFLOW)
    admission.process_pending(studio, "lab", admitter)
    status = admission.status(studio, "lab", "requester", answer["reference"])
    assert status["state"] == "admitted", status
    return studio.get(admission.RUNS, status["run_id"], "lab")


def test_a_version_2_release_runs_through_the_service_without_extraction(studio, monkeypatch):
    client, sent = _remote(SyntheticService(real.mock_source()))
    _no_local_source(monkeypatch)
    admitter = remote.remote_admitter(studio, client, profile="development")
    assert admitter.source is None and admitter.attachments is None
    run = _admit(studio, admitter)
    assert run["status"] == "in_review" and run["source_mark"] == "synthetic"
    operations = {r["operation"] for r in run["receipts"]}
    assert EXTRACT_REF.id not in operations and pack.EXTRACT not in operations
    assert sent


def test_a_release_pinning_the_service_extraction_extracts_through_it(studio, monkeypatch):
    studio.stand_in.release["operations"] = {
        pack.EXTRACT: EXTRACT_REF.digest,
        pack.SUMMARY: pack.OPERATION_DIGESTS[pack.SUMMARY],
    }
    client, _ = _remote(SyntheticService(real.mock_source()))
    _no_local_source(monkeypatch)
    run = _admit(studio, remote.remote_admitter(studio, client, profile="development"))
    receipts = [r for r in run["receipts"] if r["operation"] == EXTRACT_REF.id]
    assert len(receipts) == 1 and receipts[0]["status"] == "ok"


def _download(studio, client, run, **options):
    attachment_id = admission.attachment_list(studio, "lab", "reviewer", run["id"])[0][
        "attachment_id"
    ]
    # The running Studio's profile, passed as the hosted start passes it from its configuration.
    options.setdefault("profile", "development")
    return attachment_id, admission.download_through_broker(
        studio, "lab", "reviewer", run["id"], attachment_id, client, **options
    )


def test_a_reviewer_downloads_the_pinned_bytes_with_an_intent_a_receipt_and_one_access_record(
    studio, monkeypatch
):
    source = real.mock_source()
    client, _ = _remote(SyntheticService(source))
    run = _admit(studio, remote.remote_admitter(studio, client, profile="development"))
    expected = {
        entry["attachment_id"]: source.read(
            "attachment",
            attachment_id=entry["attachment_id"],
            request_id=WITH_DOCUMENT,
            edition=run["edition"],
        ).data
        for entry in admission.attachment_list(studio, "lab", "reviewer", run["id"])
    }
    _no_local_source(monkeypatch)
    reads = len(admission.content_reads(studio, "lab", run["id"]))
    attachment_id, file = _download(studio, client, run)
    pinned = admission.attachment_list(studio, "lab", "reviewer", run["id"])[0]
    assert file.data == expected[attachment_id] and file.name == pinned["name"]
    (intent,) = studio.items(admission.DOWNLOAD_INTENTS, "lab")
    (receipt,) = studio.items(admission.DOWNLOAD_RECEIPTS, "lab")
    assert intent["operation"]["id"] == FETCH_REF.id
    assert intent["operation"]["digest"] == FETCH_REF.digest
    assert receipt["binding"]["call_id"] == intent["binding"]["call_id"]
    assert receipt["status"] == "ok" and "data_b64" not in json.dumps(receipt)
    assert len(admission.content_reads(studio, "lab", run["id"])) == reads + 1


@pytest.mark.parametrize(
    "tamper", ["bytes", "size", "media_type", "path_name", "renamed", "output_digest", "name"]
)
def test_a_downloaded_file_that_differs_from_its_pin_never_reaches_the_reviewer(studio, tamper):
    source = real.mock_source()
    client, _ = _remote(SyntheticService(source))
    run = _admit(studio, remote.remote_admitter(studio, client, profile="development"))

    def changed(answer):
        if answer.get("output") is None or "data_b64" not in answer["output"]:
            return answer
        output = dict(answer["output"])
        data = base64.b64decode(output["data_b64"])
        if tamper == "bytes":
            output["data_b64"] = base64.b64encode(b"X" + data[1:]).decode()
        elif tamper == "size":
            output["size"] = output["size"] + 1
        elif tamper == "media_type":
            output["media_type"] = "application/octet-stream"
        elif tamper == "path_name":
            output["name"] = "../../changed.txt"
        elif tamper == "renamed":
            output["name"] = "renamed.txt"
        elif tamper == "output_digest":
            return answer | {"observation": answer["observation"] | {"output_digest": "0" * 64}}
        else:
            return _by(answer, name="other-source")
        return _redigest(answer | {"output": output})

    tampered, _ = _remote(SyntheticService(source), changed)
    reads = len(admission.content_reads(studio, "lab", run["id"]))
    if tamper == "renamed":
        # A name is display metadata: the reviewer sees the one pinned at admission.
        _, file = _download(studio, tampered, run)
        assert file.name != "renamed.txt"
        return
    with pytest.raises(Denied) as refused:
        _download(studio, tampered, run)
    assert refused.value.code == "attachment_not_available"
    (receipt,) = studio.items(admission.DOWNLOAD_RECEIPTS, "lab")
    assert receipt["status"] == "ok"  # the broker answered; studio rejected what it said
    assert len(admission.content_reads(studio, "lab", run["id"])) == reads


def test_a_download_carries_the_mark_the_request_was_admitted_with(studio):
    source = real.mock_source()
    client, _ = _remote(SyntheticService(source))
    run = _admit(studio, remote.remote_admitter(studio, client, profile="development"))
    live, _ = _remote(SyntheticService(source, mark="live"))
    with pytest.raises(Denied):
        _download(studio, live, run)
    assert not admission.content_reads(studio, "lab", run["id"])[-1:] or all(
        r["content"] != "attachment" for r in admission.content_reads(studio, "lab", run["id"])
    )


def test_a_legacy_admission_downloads_with_the_mark_its_receipts_recorded(studio):
    # Admitted in process, before the mark was kept on the run: its receipts name it.
    run = _admit(studio, admission.real_admitter(studio))
    assert "source_mark" not in run
    assert remote.recorded_mark(run) == "synthetic"
    client, _ = _remote(SyntheticService(real.mock_source()))
    _, file = _download(studio, client, run)
    assert file.data


def test_a_run_whose_mark_was_never_recorded_is_refused_not_guessed(studio):
    run = _admit(studio, admission.real_admitter(studio))
    for receipt in run["receipts"]:
        receipt["answered_by"] = None
    studio.put(admission.RUNS, run["id"], "lab", run)
    assert remote.recorded_mark(run) is None
    client, sent = _remote(SyntheticService(real.mock_source()))
    with pytest.raises(Denied) as refused:
        _download(studio, client, run)
    assert refused.value.code == "attachment_not_available"
    assert not any(
        r["content"] == "attachment" for r in admission.content_reads(studio, "lab", run["id"])
    )


@pytest.mark.parametrize("change", ["bytes", "media_type", "shorter"])
def test_a_changed_file_from_the_decoder_is_never_handed_over(studio, monkeypatch, change):
    # Even if the decoder let a changed file through, the hand-over's own digest check stops it.
    source = real.mock_source()
    client, _ = _remote(SyntheticService(source))
    run = _admit(studio, remote.remote_admitter(studio, client, profile="development"))
    decode = Download.from_wire.__func__

    def lenient(cls, output, **expected):
        file = decode(cls, output, **expected)
        if change == "bytes":
            return replace(file, data=b"X" + file.data[1:])
        if change == "media_type":
            return replace(file, media_type="application/octet-stream")
        return replace(file, data=file.data[:-1])

    monkeypatch.setattr(Download, "from_wire", classmethod(lenient))
    reads = len(admission.content_reads(studio, "lab", run["id"]))
    with pytest.raises(Denied):
        _download(studio, client, run)
    assert len(admission.content_reads(studio, "lab", run["id"])) == reads


def test_a_reader_refused_after_the_fetch_gets_no_bytes_and_no_access_record(studio):
    source = real.mock_source()
    client, _ = _remote(SyntheticService(source))
    run = _admit(studio, remote.remote_admitter(studio, client, profile="development"))
    reads = len(admission.content_reads(studio, "lab", run["id"]))

    def revoked():
        raise Denied("access_revoked", "The reader no longer has access.", 403)

    with pytest.raises(Denied) as refused:
        _download(studio, client, run, revalidate_caller=revoked)
    assert refused.value.code == "access_revoked"
    assert len(admission.content_reads(studio, "lab", run["id"])) == reads
