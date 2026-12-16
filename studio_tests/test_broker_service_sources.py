"""The broker service's pricing source and its health check (``06-SPECS.md`` 1, 4.2, 4.3, 6, 7).

The source is lane 9A's synthetic mock, served in-process through an injected transport; the
broker service runs in-process behind lane 7C's validator with synthetic keys. No source,
gateway, tenant or registry is called, and no credential is real.
"""

from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from workflow_studio_server.broker import service as broker_service
from workflow_studio_server.broker.source_http import HttpContractSource
from workflow_studio_server.contracts import digest
from workflow_studio_server.interfaces.broker import Binding, BrokerCall, CallLimits, SourceAnswered
from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.pricing_v2 import case_source, pipeline
from workflow_studio_server.pricing_v2.broker import source_operation
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.test_broker_service import RULE, _remote, verify

REQUEST_ID = build_corpus().cases[0].request.acr_id
# A case run reads the type's recorded examples (case_source), which hold the pack's own
# example requests only.
RECORDED = sorted(case_source.recorded_requests())[0]
SETTINGS = {
    "BROKER_ENTRA_TENANT_ID": RULE.tenant,
    "BROKER_AUDIENCE": RULE.audience,
    "BROKER_ALLOWED_CALLER": RULE.allowed_caller,
    "BROKER_MODEL_ADAPTER": "none",
}
HTTP_CONTRACT = {
    "BROKER_SOURCE_PRICING_ADAPTER": "http-contract",
    "BROKER_SOURCE_PRICING_URL": "https://pricing-source.invalid",
    "BROKER_SOURCE_PRICING_DATA": "synthetic",
}


class Counted:
    """The synthetic mock behind an injected transport, counting what reached it."""

    def __init__(self, answer=None):
        self.requests: list[str] = []
        self._mock = SyntheticPricingSource()
        self._answer = answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        if self._answer is not None:
            return self._answer(request)
        return self._mock(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _build(extra=None, transport=None, **settings):
    return broker_service.build(
        {**SETTINGS, **(extra or {}), **settings}, verify, source_transport=transport
    )


def _read(read="request", inputs=None, *, run_kind="real", ref=None, inputs_digest=None):
    inputs = {"request_id": REQUEST_ID} if inputs is None else inputs
    binding = Binding(
        "lab", "run", "admission", "call", 1, inputs_digest or digest(inputs), run_kind
    )
    return BrokerCall(ref or source_operation(read), inputs, binding, CallLimits(20, 1 << 20, 0))


# --- the source the settings name is the source that answers -------------------------------


@pytest.mark.parametrize("profile", ["development", "production"])
def test_a_configured_contract_source_answers_real_reads_through_the_service(profile):
    source = Counted()
    broker, app = _build(HTTP_CONTRACT, source.transport, BROKER_PROFILE=profile)
    assert isinstance(broker.contract_source, HttpContractSource)
    assert source.requests == []  # Building the service calls nothing.
    with TestClient(app) as client:
        answer = _remote(client).invoke(_read())
    assert answer.status == "ok", answer
    assert answer.observation.answered_by == SourceAnswered(
        "pricing", answer.observation.answered_by.version, "synthetic"
    )
    assert set(answer.output) == {"data", "as_of"}
    assert answer.output["data"]["agreement_id"]
    assert source.requests == ["/v1/request"]
    assert broker.log.lines[-1]["status"] == "ok"
    assert "agreement_id" not in str(broker.log.lines[-1])  # The log holds no content.


def test_without_a_pricing_source_a_real_read_is_unavailable_and_a_case_read_still_answers():
    broker, app = _build()
    assert broker.contract_source is None
    with TestClient(app) as client:
        remote = _remote(client)
        real = remote.invoke(_read())
        assert (real.status, real.reason_code, real.output) == (
            "unavailable",
            "source_unavailable",
            None,
        )
        # A case run is answered from the recorded examples, never a configured adapter.
        case = remote.invoke(_read(inputs={"request_id": RECORDED}, run_kind="case"))
        assert case.status == "ok" and case.observation.answered_by.data == "synthetic"


def test_a_case_read_never_reaches_the_configured_source():
    source = Counted()
    _, app = _build(HTTP_CONTRACT, source.transport, BROKER_PROFILE="production")
    with TestClient(app) as client:
        assert (
            _remote(client).invoke(_read(inputs={"request_id": RECORDED}, run_kind="case")).status
            == "ok"
        )
    assert source.requests == []


def test_the_development_fixture_is_the_synthetic_mock():
    broker, app = _build({"BROKER_SOURCE_PRICING_ADAPTER": "fixture"})
    # Lane 9A's adapter joined in process to its synthetic mock: no address is reached.
    assert broker.contract_source.endpoint == "http://synthetic-source.invalid"
    assert broker.contract_source.synthetic
    with TestClient(app) as client:
        answer = _remote(client).invoke(_read())
    assert answer.status == "ok" and answer.observation.answered_by.data == "synthetic"


# --- what the source says is kept as its status -------------------------------------------


@pytest.mark.parametrize(
    ("respond", "status", "reason"),
    [
        (lambda request: httpx.Response(503, headers={"X-Source-Data": "synthetic"}),
         "unavailable", "source_unavailable"),
        (lambda request: httpx.Response(429, headers={"X-Source-Data": "synthetic"}),
         "limited", "rate_limited"),
        (lambda request: httpx.Response(404, headers={"X-Source-Data": "synthetic"}),
         "refused", "source_refused"),
        (lambda request: httpx.Response(200, headers={"X-Source-Data": "synthetic"}),
         "malformed", "output_malformed"),
    ],
)  # fmt: skip
def test_a_source_failure_crosses_the_service_as_its_own_status(respond, status, reason):
    _, app = _build(HTTP_CONTRACT, Counted(respond).transport)
    with TestClient(app) as client:
        answer = _remote(client).invoke(_read())
    assert (answer.status, answer.reason_code, answer.output) == (status, reason, None)


def test_a_source_that_cannot_be_reached_is_unavailable():
    def refuse(request):
        raise httpx.ConnectError("synthetic: no route", request=request)

    _, app = _build(HTTP_CONTRACT, Counted(refuse).transport)
    with TestClient(app) as client:
        answer = _remote(client).invoke(_read())
    assert (answer.status, answer.reason_code) == ("unavailable", "source_unavailable")


def test_a_source_whose_data_mark_differs_from_the_setting_is_refused():
    # A source that expects live data; the synthetic mock's marked answer is refused. This build
    # refuses to start a live source (no credential provider), so the adapter is put in place.
    source = Counted()
    broker, app = _build(HTTP_CONTRACT, source.transport, BROKER_PROFILE="production")
    broker.contract_source = HttpContractSource(
        HTTP_CONTRACT["BROKER_SOURCE_PRICING_URL"],
        "live",
        source="pricing",
        transport=source.transport,
    )
    with TestClient(app) as client:
        answer = _remote(client).invoke(_read())
    assert (answer.status, answer.reason_code, answer.output) == (
        "refused",
        "source_refused",
        None,
    )


def test_real_reads_keep_the_broker_ceiling_and_case_reads_are_not_counted():
    source = Counted()
    _, app = _build(
        {**HTTP_CONTRACT, "BROKER_LIMIT_SOURCE_READS_PER_MINUTE": "1"}, source.transport
    )
    with TestClient(app) as client:
        remote = _remote(client)
        assert remote.invoke(_read()).status == "ok"
        limited = remote.invoke(_read())
        assert (limited.status, limited.reason_code) == ("limited", "rate_limited")
        assert remote.invoke(_read(inputs={"request_id": RECORDED}, run_kind="case")).status == "ok"
    assert source.requests == ["/v1/request"]


# --- what the service does not serve, it refuses before any source is asked ----------------


def test_reads_the_service_cannot_serve_are_refused_and_reach_no_source():
    source = Counted()
    _, app = _build(HTTP_CONTRACT, source.transport)
    attachment = {"request_id": REQUEST_ID, "attachment_id": "ATT-1"}
    with TestClient(app) as client:
        remote = _remote(client)
        for call in (
            # The attachment's bytes cannot cross the shared answer, which is JSON only.
            _read("attachment", attachment),
            # Read 1 is in the contract, and nothing the product ships calls it.
            _read("requests-changed", {"since": "2026-12-01T00:00:00+00:00"}),
            _read("no-such-read"),
            _read(ref=replace(source_operation("request"), digest="0" * 64)),
            _read(ref=replace(source_operation("request"), effect="generate")),
        ):
            answer = remote.invoke(call)
            assert (answer.status, answer.reason_code) == ("refused", "operation_unknown")
        unbound = remote.invoke(_read(inputs_digest=digest({"request_id": "OTHER"})))
        assert (unbound.status, unbound.reason_code) == ("refused", "input_invalid")
    assert source.requests == []


# --- the settings ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"BROKER_SOURCE_LEDGER_ADAPTER": "http-contract"}, "BROKER_SOURCE_LEDGER_"),
        ({"BROKER_SOURCE_PRICING_URL": "https://pricing-source.invalid"}, "ADAPTER"),
        ({"BROKER_SOURCE_PRICING_DATA": "synthetic"}, "ADAPTER"),
        ({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_URL": "http://pricing-source.invalid"}, "URL"),
        ({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_URL": "https://u:p@pricing.invalid"}, "URL"),
        ({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_URL": ""}, "URL"),
        ({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_DATA": ""}, "DATA"),
        ({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_DATA": "real"}, "DATA"),
        # Development never reads a live source (AR-10).
        ({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_DATA": "live"}, "DATA"),
        ({"BROKER_SOURCE_PRICING_ADAPTER": "fixture", "BROKER_SOURCE_PRICING_DATA": "live"},
         "DATA"),
        ({"BROKER_SOURCE_PRICING_ADAPTER": "fixture",
          "BROKER_SOURCE_PRICING_URL": "https://pricing-source.invalid"}, "URL"),
    ],
)  # fmt: skip
def test_a_source_setting_that_cannot_be_used_stops_the_start(change, named):
    with pytest.raises(broker_service.SettingError, match=named) as error:
        _build(change)
    assert "u:p" not in str(error.value) and ".invalid" not in str(error.value)


def test_a_live_source_stops_the_start_while_no_credential_provider_exists():
    with pytest.raises(broker_service.SettingError, match="DATA") as error:
        _build({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_DATA": "live"}, BROKER_PROFILE="production")
    assert "credential" in str(error.value) and ".invalid" not in str(error.value)
    # It names the missing dependency; it never tells an operator to mark a live source
    # synthetic, because the setting must stay true to what the source holds.
    assert "synthetic" not in str(error.value)


def test_a_local_contract_source_is_allowed_only_on_this_machine():
    broker, _ = _build({**HTTP_CONTRACT, "BROKER_SOURCE_PRICING_URL": "http://127.0.0.1:8804"})
    assert isinstance(broker.contract_source, HttpContractSource)


# --- liveness and readiness are two answers of the one health check ------------------------


def test_readiness_never_calls_the_source():
    source = Counted()
    _, app = _build(HTTP_CONTRACT, source.transport)
    with TestClient(app) as client:
        for _ in range(3):
            assert client.get(broker_service.HEALTH_PATH, params={"probe": "ready"}).is_success
    assert source.requests == []


# --- version 2's pipeline speaks the same call to the service ------------------------------


def test_version_2_admission_reads_run_against_the_service_unchanged():
    """The client side needs no new module: version 2's ``Calls`` sends the shared call, and
    the service answers it from the configured source, bound to a saved intent."""
    source = Counted()
    _, app = _build(HTTP_CONTRACT, source.transport)
    with TestClient(app) as client:
        calls = pipeline.Calls(_remote(client), "lab", "admission-ref", "real")
        admitted = pipeline.admission_reads(calls, REQUEST_ID)
    assert admitted.request["agreement_id"] and admitted.agreement["division"]
    assert admitted.raiser["authorized"] in (True, False)
    assert source.requests == ["/v1/request", "/v1/raiser", "/v1/agreement"]
    assert all(receipt["status"] == "ok" for receipt in calls.receipts)
    assert {receipt["answered_by"]["data"] for receipt in calls.receipts} == {"synthetic"}
