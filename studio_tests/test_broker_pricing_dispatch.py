"""Pricing's attachment operations through the broker service's one route (``06-SPECS.md`` 4.1,
4.2, 4.4, 4.5, 4.7; lanes 7D and 9I).

``fetch-attachment`` and ``extract-from-attachments`` are named by lane 9I's canonical references
(``attachment_operations``) and answered in its wire forms; studio's side decodes them with the
same module. The service runs in-process behind lane 7C's validator with synthetic keys; the
configured source is lane 9A's synthetic mock behind an injected transport that counts what
reaches it; case runs read the recorded examples. Nothing outside the process is called.
"""

from dataclasses import replace
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient
from workflow_studio_server.broker import attachment_operations as ops
from workflow_studio_server.broker import service as broker_service
from workflow_studio_server.broker.attachment_wire import download_encoded_limit
from workflow_studio_server.broker.attachments import AttachmentBroker, Download, Extraction
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.gateway import Response
from workflow_studio_server.broker.pricing_source import SourceError
from workflow_studio_server.broker.remote import BrokerUnreachable, RemoteBroker, answer_bound
from workflow_studio_server.broker.table import shipped_table
from workflow_studio_server.contracts import digest
from workflow_studio_server.interfaces.broker import (
    Binding,
    BrokerCall,
    CallLimits,
    DownloadPin,
    ModelAnswered,
    SourceAnswered,
    download_binding,
)
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.pricing_v2 import pack
from workflow_studio_server.pricing_v2.broker import model_operation
from workflow_studio_server.pricing_v2.case_source import RecordedPricingSource, recorded_requests
from workflow_studio_server.pricing_v2.real import mock_source

from studio_tests.test_attachment_operations import ALTERNATES
from studio_tests.test_broker import SUMMARY as MODEL_SUMMARY
from studio_tests.test_broker_service import RULE, _remote, verify
from studio_tests.test_broker_service_sources import HTTP_CONTRACT, SETTINGS, Counted

FETCH_LIMITS = CallLimits(20, download_encoded_limit(), 0)
EXTRACT_LIMITS = CallLimits(150, 1024 * 1024, 60_000)
CORPUS_REQUEST = "SYN-ACR-b9c9e68d1945e1fa1530"


def _pin(source, request_id: str, edition: str) -> DownloadPin:
    """What admission records of a request's first file, read from ``source`` beforehand."""
    reader = AttachmentBroker(source, None)
    manifest, _ = reader.manifest(request_id, edition=edition)
    info = manifest[0]
    data = reader.fetch(request_id, info, edition=edition).data
    return DownloadPin(
        request_id,
        edition,
        info.attachment_id,
        info.bytes_digest or sha256(data).hexdigest(),
        info.size,
        info.media_type,
    )


def _recorded_pin() -> DownloadPin:
    for request_id, edition in recorded_requests().items():
        if AttachmentBroker(RecordedPricingSource(), None).manifest(request_id, edition=edition)[0]:
            return _pin(RecordedPricingSource(), request_id, edition)
    pytest.fail("expected a recorded pricing attachment")


def _fetch(pin: DownloadPin, *, run_kind="real", attempt=1, inputs=None, ref=ops.FETCH_REF):
    binding = download_binding("lab", "run-1", "download-call-1", attempt, pin, run_kind)
    inputs = pin.inputs() if inputs is None else inputs
    return BrokerCall(ref, inputs, binding, FETCH_LIMITS)


def _extract_inputs(pin: DownloadPin) -> dict:
    return {
        "request_id": pin.request_id,
        "edition": pin.edition,
        "notes": "",
        "pinned": {pin.attachment_id: pin.bytes_digest},
    }


def _extract(inputs, *, run_kind="real", ref=ops.EXTRACT_REF):
    binding = Binding("lab", "run-1", "extract", "extract-call-1", 1, digest(inputs), run_kind)
    return BrokerCall(ref, inputs, binding, EXTRACT_LIMITS)


def _decoded(answer, pin: DownloadPin) -> Download:
    seen = answer.observation.answered_by
    assert isinstance(seen, SourceAnswered)
    from workflow_studio_server.broker.pricing_source import Observation

    return Download.from_wire(
        answer.output,
        observation=Observation(seen.name, seen.version, seen.data == "synthetic", _now()),
        expected_digest=pin.bytes_digest,
        expected_size=pin.size,
        expected_media_type=pin.media_type,
    )


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


# --- fetch-attachment ------------------------------------------------------------------


def test_a_case_download_is_answered_from_the_recorded_examples_and_decodes_with_9is_wire():
    pin = _recorded_pin()
    source = Counted(lambda request: pytest.fail("the configured source was read"))
    broker, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT, "BROKER_PROFILE": "production"},
        verify,
        source_transport=source.transport,
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_fetch(pin, run_kind="case"))
    assert answer.status == "ok", answer
    file = _decoded(answer, pin)
    assert sha256(file.data).hexdigest() == pin.bytes_digest and len(file.data) == pin.size
    assert answer.observation.answered_by.data == "synthetic"
    assert source.requests == []
    line = broker.log.lines[-1]
    assert line["status"] == "ok" and line["output_bytes"] > pin.size
    # The log holds sizes and IDs, never the file or its encoding.
    assert answer.output["data_b64"] not in str(line) and "data_b64" not in str(line)


def test_a_real_download_is_read_from_the_configured_source():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    source = Counted()
    _, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT}, verify, source_transport=source.transport
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_fetch(pin))
    assert answer.status == "ok", answer
    assert _decoded(answer, pin).data
    # Its file list, then the file: both reads count against the ceiling, nothing more.
    assert source.requests == ["/v1/attachments", "/v1/attachment"]


@pytest.mark.parametrize("alternate", ALTERNATES)
def test_an_alternate_reference_is_refused_before_any_source_read(alternate):
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    source = Counted(lambda request: pytest.fail("the configured source was read"))
    _, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT, "BROKER_MODEL_ADAPTER": "scripted"},
        verify,
        source_transport=source.transport,
    )
    with TestClient(app) as client:
        remote = _remote(client)
        for call in (_fetch(pin, ref=alternate), _extract(_extract_inputs(pin), ref=alternate)):
            answer = remote.invoke(call)
            assert (answer.status, answer.reason_code) == ("refused", "operation_unknown")
            answer = remote.invoke(replace(call, binding=replace(call.binding, run_kind="case")))
            assert (answer.status, answer.reason_code) == ("refused", "operation_unknown")
    assert source.requests == []


def test_todays_pinned_extraction_digest_is_never_answered_remotely():
    pin = _recorded_pin()
    _, app = broker_service.build({**SETTINGS, "BROKER_MODEL_ADAPTER": "scripted"}, verify)
    legacy = model_operation(pack.EXTRACT)
    inputs = {"request_id": pin.request_id, "attachment_ids": [pin.attachment_id], "items": []}
    with TestClient(app) as client:
        for kind in ("real", "case"):
            answer = _remote(client).invoke(_extract(inputs, ref=legacy, run_kind=kind))
            assert (answer.status, answer.reason_code) == ("refused", "operation_unknown")


def test_a_download_whose_inputs_are_not_the_pin_is_refused_before_any_read():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    source = Counted(lambda request: pytest.fail("the configured source was read"))
    broker, _ = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT}, verify, source_transport=source.transport
    )
    whole = pin.inputs()
    for inputs in (
        {k: v for k, v in whole.items() if k != "expected_digest"},
        {**whole, "unexpected": "field"},
        {**whole, "expected_digest": "not-a-digest"},
        {**whole, "size": -1},
        {**whole, "size": "65"},
        {**whole, "media_type": "Text/Plain "},
        {**whole, "attachment_id": "../other"},
    ):
        call = _fetch(pin, inputs=inputs)
        call = replace(call, binding=replace(call.binding, inputs_digest=digest(inputs)))
        answer = broker.invoke(call)
        assert (answer.status, answer.reason_code) == ("refused", "input_invalid"), inputs
    unbound = _fetch(pin, inputs={**whole, "size": whole["size"] + 1})
    assert broker.invoke(unbound).reason_code == "input_invalid"
    assert source.requests == []


@pytest.mark.parametrize(
    ("change", "status", "reason"),
    [
        ({"size": 1}, "malformed", "output_malformed"),
        ({"media_type": "application/pdf"}, "malformed", "output_malformed"),
        ({"bytes_digest": "0" * 64}, "malformed", "output_malformed"),
        ({"attachment_id": "doc-unknown"}, "refused", "source_refused"),
    ],
)
def test_a_file_that_is_not_the_one_pinned_is_not_returned(change, status, reason):
    pin = replace(_pin(mock_source(), CORPUS_REQUEST, "edition-a"), **change)
    _, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT}, verify, source_transport=Counted().transport
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_fetch(pin))
    assert (answer.status, answer.reason_code, answer.output) == (status, reason, None)


def test_each_read_of_a_download_counts_against_the_source_ceiling():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    source = Counted()
    broker, _ = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT, "BROKER_LIMIT_SOURCE_READS_PER_MINUTE": "3"},
        verify,
        source_transport=source.transport,
    )
    assert broker.invoke(_fetch(pin)).status == "ok"  # two reads
    limited = broker.invoke(_fetch(pin))  # the third read, then the fourth is refused
    assert (limited.status, limited.reason_code) == ("limited", "rate_limited")
    assert source.requests == ["/v1/attachments", "/v1/attachment", "/v1/attachments"]
    # A case download reads only the recorded examples and spends nothing.
    assert broker.invoke(_fetch(_recorded_pin(), run_kind="case")).status == "ok"


def test_a_source_failure_during_a_download_keeps_its_own_status():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")

    def unavailable(request):
        return httpx.Response(503, headers={"X-Source-Data": "synthetic"})

    _, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT}, verify, source_transport=Counted(unavailable).transport
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_fetch(pin))
    assert (answer.status, answer.reason_code) == ("unavailable", "source_unavailable")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Timed:
    """The synthetic mock, where each read takes the time it is told and says what it was
    allowed."""

    def __init__(self, clock: _Clock, takes: dict[str, float]) -> None:
        self._clock, self._takes = clock, takes
        self._source = mock_source()
        self.allowed: list[tuple[str, float | None]] = []

    def read(self, operation, *, time_limit=None, **params):
        self.allowed.append((operation, time_limit))
        self._clock.now += self._takes.get(operation, 0.0)
        return self._source.read(operation, time_limit=time_limit, **params)


def _timed_broker(takes: dict[str, float]) -> tuple[Broker, _Timed]:
    clock = _Clock()
    source = _Timed(clock, takes)
    broker = Broker(
        model=ScriptedAdapter(),
        table=shipped_table(workspace_operations=False),
        contract_source=source,
        timer=clock,
    )
    return broker, source


def test_the_file_list_and_the_file_share_the_adapters_ten_seconds():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    broker, source = _timed_broker({"attachments": 4.0})
    assert broker.invoke(_fetch(pin)).status == "ok"
    (first, given_first), (second, given_second) = source.allowed
    assert (first, second) == ("attachments", "attachment")
    assert given_first == pytest.approx(10.0)
    assert given_second == pytest.approx(6.0)  # what the file list left of the ten seconds


def test_no_time_left_of_the_adapters_ten_seconds_reads_no_file():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    broker, source = _timed_broker({"attachments": 10.0})
    answer = broker.invoke(_fetch(pin))
    assert (answer.status, answer.reason_code, answer.output) == (
        "timeout",
        "adapter_timeout",
        None,
    )
    assert [operation for operation, _ in source.allowed] == ["attachments"]


def test_a_download_past_the_brokers_fifteen_seconds_is_a_timeout():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    # A source that overruns the time it was given: the broker's own fifteen seconds still hold.
    broker, _ = _timed_broker({"attachments": 1.0, "attachment": 15.0})
    answer = broker.invoke(_fetch(pin))
    assert (answer.status, answer.reason_code, answer.output) == ("timeout", "broker_timeout", None)


def test_without_a_pricing_source_a_real_download_is_unavailable():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    broker, _ = broker_service.build(SETTINGS, verify)
    answer = broker.invoke(_fetch(pin))
    assert (answer.status, answer.reason_code) == ("unavailable", "source_unavailable")


# --- extract-from-attachments ----------------------------------------------------------


def test_a_case_extraction_is_answered_from_the_recorded_examples_in_9is_wire_form():
    pin = _recorded_pin()
    source = Counted(lambda request: pytest.fail("the configured source was read"))
    _, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT, "BROKER_PROFILE": "production"},
        verify,
        source_transport=source.transport,
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_extract(_extract_inputs(pin), run_kind="case"))
    assert answer.status == "ok", answer
    extraction = Extraction.from_wire(answer.output)
    assert extraction.status == "ok" and extraction.files
    assert ops.served_as_approved(extraction.prompt_digest)
    assert isinstance(answer.observation.answered_by, ModelAnswered)
    assert answer.observation.answered_by.prompt_digest == extraction.prompt_digest
    assert source.requests == []


def test_a_development_extraction_reads_the_configured_synthetic_source():
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    source = Counted()
    _, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT, "BROKER_MODEL_ADAPTER": "scripted"},
        verify,
        source_transport=source.transport,
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_extract(_extract_inputs(pin)))
    assert answer.status == "ok", answer
    assert Extraction.from_wire(answer.output).source.synthetic
    assert source.requests[0] == "/v1/attachments"


@pytest.mark.parametrize("adapter", ["none"])
def test_without_an_extraction_model_a_real_extraction_is_unavailable_and_reads_nothing(adapter):
    pin = _pin(mock_source(), CORPUS_REQUEST, "edition-a")
    source = Counted(lambda request: pytest.fail("the configured source was read"))
    _, app = broker_service.build(
        {
            **SETTINGS,
            **HTTP_CONTRACT,
            "BROKER_MODEL_ADAPTER": adapter,
            "BROKER_PROFILE": "production",
        },
        verify,
        source_transport=source.transport,
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_extract(_extract_inputs(pin)))
    assert (answer.status, answer.reason_code) == ("unavailable", "model_unavailable")
    assert source.requests == []


def test_an_extraction_whose_inputs_are_not_its_shape_is_refused():
    pin = _recorded_pin()
    _, app = broker_service.build({**SETTINGS, "BROKER_MODEL_ADAPTER": "scripted"}, verify)
    good = _extract_inputs(pin)
    with TestClient(app) as client:
        for inputs in (
            {k: v for k, v in good.items() if k != "pinned"},
            {**good, "notes": "n" * (8 * 1024 + 1)},
            {**good, "pinned": {pin.attachment_id: "short"}},
            {**good, "extra": True},
        ):
            answer = _remote(client).invoke(_extract(inputs, run_kind="case"))
            assert (answer.status, answer.reason_code) == ("refused", "input_invalid"), inputs


# --- the broker client reads no more of an answer than the call allows -------------------


def test_a_downloads_bound_counts_its_envelope_once_and_others_keep_theirs():
    fetch = _fetch(_recorded_pin())
    # A download's limit already counts the whole answer, envelope included: counted once.
    assert download_encoded_limit() == 7_056_044
    assert answer_bound(fetch) == 7_056_044
    lowered = replace(fetch, limits=CallLimits(20, download_encoded_limit(1 << 20), 0))
    assert answer_bound(lowered) == download_encoded_limit(1 << 20)
    raised = replace(fetch, limits=CallLimits(20, 1 << 30, 0))
    assert answer_bound(raised) == 7_056_044
    # Every other call keeps its output limit and the envelope, never more than 8 MiB.
    read = replace(fetch, operation=replace(ops.FETCH_REF, id="source:request"))
    one_mib = replace(read, limits=CallLimits(20, 1 << 20, 0))
    assert answer_bound(one_mib) == (1 << 20) + 64 * 1024
    assert answer_bound(replace(read, limits=CallLimits(20, 1 << 30, 0))) == 8 * 1024 * 1024
    extraction = replace(one_mib, operation=ops.EXTRACT_REF)
    assert answer_bound(extraction) == (1 << 20) + 64 * 1024


def test_an_answer_past_the_bound_is_limited_and_never_parsed():
    call = _fetch(_recorded_pin())
    asked: list[int | None] = []

    def bounded(url, headers, body, seconds, *, max_body):
        asked.append(max_body)
        return Response(200, b"{" + b" " * (max_body + 1))

    remote = RemoteBroker("https://broker.invalid", RULE.audience, lambda a: "t", transport=bounded)
    answer = remote.invoke(call)
    assert (answer.status, answer.reason_code, answer.output) == (
        "limited",
        "output_too_large",
        None,
    )
    assert asked == [answer_bound(call)]

    def plain(url, headers, body, seconds):  # a transport that takes no bound: measured after
        return Response(200, b" " * (answer_bound(call) + 1))

    remote = RemoteBroker("https://broker.invalid", RULE.audience, lambda a: "t", transport=plain)
    assert remote.invoke(call).reason_code == "output_too_large"


def test_a_five_mebibyte_download_crosses_an_in_process_service():
    """The file at the configured ceiling crosses; the real HTTP reader is proved over loopback
    by ``scripts/broker_attachment_loopback_check.py``, which a test cannot run here."""
    five = 5 * 1024 * 1024
    data = b"x" * five
    pin = DownloadPin("REQ-5", "e1", "doc-5", sha256(data).hexdigest(), five, "text/plain")

    class Source:
        def read(self, operation, *, time_limit=None, **params):
            from workflow_studio_server.broker.pricing_source import Observation, SourceAnswer

            seen = Observation("pricing", "v1", True, _now())
            if operation == "attachments":
                info = {
                    "attachment_id": "doc-5",
                    "name": "five.txt",
                    "media_type": "text/plain",
                    "size": five,
                    "bytes_digest": pin.bytes_digest,
                }
                return SourceAnswer([info], seen, "application/json")
            if operation == "attachment":
                return SourceAnswer(data, seen, "text/plain")
            raise SourceError("refused")

    broker, app = broker_service.build(SETTINGS, verify)
    broker.contract_source = Source()
    with TestClient(app) as client:
        answer = _remote(client).invoke(_fetch(pin))
    assert answer.status == "ok", answer
    assert _decoded(answer, pin).data == data


# --- the summary releases pin today ----------------------------------------------------

SUMMARY_REF = model_operation(pack.SUMMARY)
FINDINGS = {
    "findings": [
        {"id": "scope.division", "label": "The agreement is outside the reviewer's division"},
        {"id": "line.no-current-price", "label": "A line has no current price."},
    ]
}


def _summary(inputs=None, *, run_kind="real", ref=SUMMARY_REF):
    inputs = FINDINGS if inputs is None else inputs
    binding = Binding("lab", "run-1", "summarise", "summary-call-1", 1, digest(inputs), run_kind)
    return BrokerCall(ref, inputs, binding, EXTRACT_LIMITS)


def _in_process(call):
    from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker

    return InProcessPricingBroker(RecordedPricingSource()).invoke(call)


@pytest.mark.parametrize(
    ("settings", "run_kind"),
    [
        ({"BROKER_PROFILE": "production", "BROKER_MODEL_ADAPTER": "none"}, "case"),
        ({"BROKER_MODEL_ADAPTER": "scripted"}, "real"),
        ({"BROKER_MODEL_ADAPTER": "scripted"}, "case"),
    ],
)
def test_the_pinned_summary_is_answered_as_in_process_with_its_provenance(settings, run_kind):
    _, app = broker_service.build({**SETTINGS, **settings}, verify)
    call = _summary(run_kind=run_kind)
    with TestClient(app) as client:
        answer = _remote(client).invoke(call)
    expected = _in_process(call)
    assert answer.status == "ok", answer
    assert answer.output == expected.output
    assert [s["finding"] for s in answer.output["sentences"]] == [
        "scope.division",
        "line.no-current-price",
    ]
    assert all(s["text"].endswith(".") for s in answer.output["sentences"])
    assert answer.observation.answered_by == ModelAnswered(
        pack.SCRIPTED_MODEL, pack.SCRIPTED_MODEL, digest(pack.SUMMARY_PROMPT)
    )
    assert answer.observation.answered_by == expected.observation.answered_by
    assert answer.observation.output_digest == digest(answer.output)


def test_with_no_model_a_real_summary_is_unavailable():
    _, app = broker_service.build(
        {**SETTINGS, "BROKER_PROFILE": "production", "BROKER_MODEL_ADAPTER": "none"}, verify
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_summary())
    assert (answer.status, answer.reason_code, answer.output) == (
        "unavailable",
        "model_unavailable",
        None,
    )


def test_a_summary_named_any_other_way_is_not_this_one():
    from workflow_studio_server.broker import pricing_dispatch
    from workflow_studio_server.broker.table import reference
    from workflow_studio_server.packs import pricing_review_v2

    _, app = broker_service.build({**SETTINGS, "BROKER_MODEL_ADAPTER": "scripted"}, verify)
    with TestClient(app) as client:
        remote = _remote(client)
        for ref in (
            replace(SUMMARY_REF, digest="0" * 64),
            replace(SUMMARY_REF, effect="read"),
            replace(SUMMARY_REF, id="pricing-summary-v3"),
        ):
            for kind in ("real", "case"):
                answer = remote.invoke(_summary(ref=ref, run_kind=kind))
                assert (answer.status, answer.reason_code) == ("refused", "operation_unknown")
    # The pack's own summary step, at its shipped digest, is still the operation table's.
    assert pricing_dispatch.kind_of(reference(pricing_review_v2.SUMMARY)) is None


def test_a_summary_whose_inputs_are_not_its_shape_is_refused():
    broker, _ = broker_service.build({**SETTINGS, "BROKER_MODEL_ADAPTER": "scripted"}, verify)
    for inputs in (
        {},
        {"findings": [{"id": "scope.division"}]},
        {"findings": [{"id": "scope division", "label": "x"}]},
        {"findings": [{"id": "scope.division", "label": ""}]},
        {**FINDINGS, "extra": True},
    ):
        answer = broker.invoke(_summary(inputs))
        assert (answer.status, answer.reason_code) == ("refused", "input_invalid"), inputs
    unbound = replace(
        _summary(), binding=replace(_summary().binding, inputs_digest=digest({"findings": []}))
    )
    assert broker.invoke(unbound).reason_code == "input_invalid"


def test_real_summaries_keep_the_model_ceiling_and_case_summaries_are_not_counted():
    broker, _ = broker_service.build(
        {
            **SETTINGS,
            "BROKER_MODEL_ADAPTER": "scripted",
            "BROKER_LIMIT_MODEL_CALLS_PER_MINUTE": "1",
        },
        verify,
    )
    assert broker.invoke(_summary()).status == "ok"
    limited = broker.invoke(_summary())
    assert (limited.status, limited.reason_code) == ("limited", "rate_limited")
    assert broker.invoke(_summary(run_kind="case")).status == "ok"


# --- the token is asked for within the call's own time ---------------------------------


def test_the_broker_client_asks_for_its_token_within_the_calls_time_and_sends_only_the_rest():
    import time

    call = _fetch(_recorded_pin())
    given: dict[str, float] = {}

    def token(audience, *, seconds):
        given["token"] = seconds
        time.sleep(0.2)
        return "synthetic"

    def transport(url, headers, body, seconds, *, max_body):
        given["transport"] = seconds
        return Response(503, b"")

    remote = RemoteBroker("https://broker.invalid", RULE.audience, token, transport=transport)
    with pytest.raises(BrokerUnreachable):  # a 503 is a lost connection to the client
        remote.invoke(call)
    assert given["token"] == call.limits.seconds
    assert call.limits.seconds - 0.5 < given["transport"] <= call.limits.seconds - 0.2


def test_a_token_that_takes_the_whole_time_leaves_no_call():
    import time

    call = replace(_fetch(_recorded_pin()), limits=CallLimits(0.2, download_encoded_limit(), 0))
    sent: list[float] = []

    def slow_token(audience):  # a provider that takes no limit is called as before
        time.sleep(0.3)
        return "synthetic"

    remote = RemoteBroker(
        "https://broker.invalid",
        RULE.audience,
        slow_token,
        transport=lambda url, headers, body, seconds: sent.append(seconds) or Response(200, b""),
    )
    answer = remote.invoke(call)
    assert (answer.status, answer.reason_code, answer.output) == ("timeout", "client_timeout", None)
    assert sent == []


def test_the_model_gateway_keeps_its_time_across_the_token_and_the_call():
    import time

    from workflow_studio_server.broker.adapters import TimedOut
    from workflow_studio_server.broker.gateway import GatewayAdapter

    sent: list[float] = []

    def adapter(token_seconds: float) -> GatewayAdapter:
        def token(audience, *, seconds):
            time.sleep(token_seconds)
            return "synthetic"

        return GatewayAdapter(
            endpoint="https://gateway.invalid/v1/chat",
            deployment="synthetic-deployment",
            audience="synthetic-audience",
            token=token,
            operations={MODEL_SUMMARY.id: MODEL_SUMMARY}.get,
            transport=lambda url, headers, body, seconds: (
                sent.append(seconds) or Response(503, b"")
            ),
            seconds=0.5,
        )

    assert (
        adapter(0.1).invoke(MODEL_SUMMARY.id, dict(MODEL_SUMMARY.example_input)).status
        == "unavailable"
    )
    assert 0.0 < sent[-1] <= 0.4
    with pytest.raises(TimedOut):
        adapter(0.6).invoke(MODEL_SUMMARY.id, dict(MODEL_SUMMARY.example_input))
    assert len(sent) == 1
