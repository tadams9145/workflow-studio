"""Pricing version 2's attachments through the broker service, composed in process.

Studio's download path (``admission.download_through_broker``, lane 9H's one access record and
the shared download contract) calls the real ``RemoteBroker``, which calls the real broker
service app, lane 7D's dispatch, lane 9I's encoder and decoder, and lane 9A's contract adapter
in front of the synthetic mock. Everything is in this process: the transport is a test client,
the tokens are synthetic, and no socket, tenant or live source is reached. The real socket
transport is lane 7D's loopback check.
"""

import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from workflow_studio_server.broker import attachment_operations as ops
from workflow_studio_server.broker.attachments import Extraction
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.interfaces.broker import Binding, BrokerCall, CallLimits, ModelAnswered
from workflow_studio_server.pricing_v2 import admission

from studio_tests.test_broker_service import _remote
from studio_tests.test_broker_service_sources import HTTP_CONTRACT, Counted, _build
from studio_tests.test_pricing_download_integration import kept, reads, run  # noqa: F401


def download(studio, run_id, pinned, broker):
    return admission.download_through_broker(
        studio, "lab", "reviewer", run_id, pinned["attachment_id"], broker, profile="development"
    )


def test_a_download_through_the_service_is_the_pinned_file_with_one_record(run):  # noqa: F811
    studio, run_id, pinned = run
    source = Counted()
    _, app = _build(HTTP_CONTRACT, source.transport)
    with TestClient(app) as client:
        file = download(studio, run_id, pinned, _remote(client))
    assert hashlib.sha256(file.data).hexdigest() == pinned["bytes_digest"]
    assert source.requests  # the contract adapter, not studio, read the source
    [record] = reads(studio, run_id)
    assert record["bytes_digest"] == pinned["bytes_digest"]
    [receipt] = kept(studio, admission.DOWNLOAD_RECEIPTS)
    assert receipt["status"] == "ok" and receipt["binding"]["step_id"] == "@download"
    assert receipt["observation"]["answered_by"]["data"] == "synthetic"


def test_a_source_file_that_is_not_the_pinned_one_is_refused_by_the_broker(run):  # noqa: F811
    studio, run_id, pinned = run
    mock = Counted()

    def changed(request: httpx.Request) -> httpx.Response:
        answer = mock._mock(request)
        if request.url.path == "/v1/attachment":  # read 5: the file itself
            return httpx.Response(200, headers=answer.headers, content=answer.content[:-1] + b"#")
        return answer

    _, app = _build(HTTP_CONTRACT, Counted(changed).transport)
    with TestClient(app) as client, pytest.raises(Denied) as refused:
        download(studio, run_id, pinned, _remote(client))
    assert refused.value.status == 502
    [receipt] = kept(studio, admission.DOWNLOAD_RECEIPTS)
    assert receipt["status"] != "ok" and receipt["observation"]["output_digest"] is None
    assert reads(studio, run_id) == []


def test_a_broker_that_cannot_be_reached_records_no_broker_observation(run):  # noqa: F811
    studio, run_id, pinned = run
    from workflow_studio_server.broker.remote import RemoteBroker

    def down(*_args, **_kwargs):
        raise OSError("synthetic connection refused")

    broker = RemoteBroker("https://broker.invalid", "api://broker", lambda _a: "t", transport=down)
    with pytest.raises(Denied):
        download(studio, run_id, pinned, broker)
    [receipt] = kept(studio, admission.DOWNLOAD_RECEIPTS)
    assert receipt["status"] == "unavailable" and receipt["observation"]["answered_by"] is None
    assert receipt["binding"]["attempt"] == 3 and reads(studio, run_id) == []


def extract_call(run_id, pinned, *, run_kind="real"):
    inputs = {
        "request_id": _request(run_id, pinned),
        "edition": pinned["edition"],
        "notes": "",
        "pinned": {pinned["attachment_id"]: pinned["bytes_digest"]},
    }
    binding = Binding("lab", run_id, "extract", "call-x", 1, digest(inputs), run_kind)
    return BrokerCall(ops.EXTRACT_REF, inputs, binding, CallLimits(150, 1 << 20, 0))


def _request(run_id, pinned):
    return pinned["request_id"]


@pytest.fixture
def pin(run):  # noqa: F811
    studio, run_id, pinned = run
    stored = studio.get(admission.PINS, run_id, "lab")
    return run_id, {**pinned, "request_id": stored["request_id"], "edition": stored["edition"]}


def test_a_completed_extraction_carries_its_findings_and_observation(pin):
    run_id, pinned = pin
    _, app = _build(HTTP_CONTRACT, Counted().transport, BROKER_MODEL_ADAPTER="scripted")
    with TestClient(app) as client:
        answer = _remote(client).invoke(extract_call(run_id, pinned))
    assert answer.status == "ok", answer
    extraction = Extraction.from_wire(answer.output)
    assert ops.served_as_approved(extraction.prompt_digest)
    assert isinstance(answer.observation.answered_by, ModelAnswered)
    assert answer.observation.answered_by.prompt_digest == extraction.prompt_digest
    assert [f.attachment_id for f in extraction.files] == [pinned["attachment_id"]]
    assert answer.observation.output_digest == digest(answer.output)
    # No document text crosses: only findings, digests and locations.
    assert "Proposed:" not in json.dumps(answer.output)


def test_a_file_the_extraction_could_not_read_stays_as_a_finding_of_a_completed_run(pin):
    run_id, pinned = pin
    _, app = _build(
        HTTP_CONTRACT,
        Counted().transport,
        BROKER_MODEL_ADAPTER="scripted",
        BROKER_LIMIT_ATTACHMENT_BYTES="1",
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(extract_call(run_id, pinned))
    assert answer.status == "ok", answer
    [finding] = Extraction.from_wire(answer.output).files
    assert finding.attachment_id == pinned["attachment_id"] and finding.reason == "size_limit"


@pytest.mark.parametrize("model", ["none", "gateway"])
def test_without_the_extraction_model_the_answer_is_unavailable_and_carries_nothing(pin, model):
    run_id, pinned = pin
    extra = {}
    if model == "gateway":
        extra = {
            "BROKER_MODEL_ENDPOINT": "https://gateway.invalid",
            "BROKER_MODEL_DEPLOYMENT": "synthetic",
            "BROKER_MODEL_AUDIENCE": "api://gateway",
        }
    source = Counted()
    _, app = _build({**HTTP_CONTRACT, **extra}, source.transport, BROKER_MODEL_ADAPTER=model)
    with TestClient(app) as client:
        answer = _remote(client).invoke(extract_call(run_id, pinned))
    assert (answer.status, answer.reason_code, answer.output) == (
        "unavailable",
        "model_unavailable",
        None,
    )
    assert answer.observation.answered_by is None and source.requests == []


def test_an_alternate_extraction_reference_is_refused_before_the_source(pin):
    from workflow_studio_server.interfaces.broker import OperationRef
    from workflow_studio_server.pricing_v2 import pack

    run_id, pinned = pin
    source = Counted()
    _, app = _build(HTTP_CONTRACT, source.transport, BROKER_MODEL_ADAPTER="scripted")
    call = extract_call(run_id, pinned)
    legacy = OperationRef(pack.EXTRACT, pack.OPERATION_DIGESTS[pack.EXTRACT], "generate")
    with TestClient(app) as client:
        answer = _remote(client).invoke(BrokerCall(legacy, call.inputs, call.binding, call.limits))
    assert answer.status == "refused" and answer.output is None
    assert source.requests == []
