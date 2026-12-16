"""The broker's pricing contract reads on a production image, and the checks that come before
any source is asked (``06-SPECS.md`` 4.2 rules 1, 2 and 8, 4.5, 7, and 16 item 3).

The production image removes the synthetic data package (``scripts/prepare_hosted_dependencies.
py``). These tests make those modules unavailable while they run, as
``test_pricing_v2_case_source`` does, and check that case reads are answered from the type's
recorded examples and that the configured source is never read for one. The configured source
is an injected in-process transport that counts what reaches it; nothing is called.
"""

import importlib.abc
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from workflow_studio_server.broker import service as broker_service
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.table import OperationTable
from workflow_studio_server.contracts import Operation, digest
from workflow_studio_server.interfaces.broker import Binding, BrokerCall, CallLimits
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.pricing_v2 import case_source, pipeline, real
from workflow_studio_server.pricing_v2.broker import source_operation

from studio_tests.test_broker import CASE, _call
from studio_tests.test_broker_service import _remote, verify
from studio_tests.test_broker_service_sources import HTTP_CONTRACT, REQUEST_ID, SETTINGS, Counted

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import production_pricing_case_smoke as smoke  # noqa: E402

EXCLUDED = smoke.EXCLUDED
RECORDED = sorted(case_source.recorded_requests())
UNRECORDED = smoke.UNRECORDED_REQUEST


class _Refused(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if any(name == module or name.startswith(module + ".") for module in EXCLUDED):
            raise ModuleNotFoundError(name, name=name)
        return None


@pytest.fixture
def production_image(monkeypatch):
    """While a test runs, the synthetic data package is as if never installed."""
    monkeypatch.setattr(sys, "meta_path", [_Refused(), *sys.meta_path])
    for name in list(sys.modules):
        if any(name == module or name.startswith(module + ".") for module in EXCLUDED):
            monkeypatch.delitem(sys.modules, name)


def _never(request: httpx.Request) -> httpx.Response:
    raise AssertionError("the configured source was read")


def _read(read="request", inputs=None, *, run_kind="real", inputs_digest=None, ref=None):
    inputs = {"request_id": RECORDED[0]} if inputs is None else inputs
    binding = Binding("lab", "run", "step", "call", 1, inputs_digest or digest(inputs), run_kind)
    return BrokerCall(ref or source_operation(read), inputs, binding, CallLimits(20, 1 << 20, 0))


# --- case reads, with the synthetic package unavailable --------------------------------


def test_case_reads_are_answered_from_recorded_examples_on_a_production_image(production_image):
    source = Counted(_never)
    _, app = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT, "BROKER_PROFILE": "production"},
        verify,
        source_transport=source.transport,
    )
    with TestClient(app) as client:
        remote = _remote(client)
        for request_id in RECORDED:
            answer = remote.invoke(_read(inputs={"request_id": request_id}, run_kind="case"))
            assert answer.status == "ok", (request_id, answer)
            assert answer.observation.answered_by.data == "synthetic"
            assert answer.output["data"]["agreement_id"]
        unknown = remote.invoke(_read(inputs={"request_id": UNRECORDED}, run_kind="case"))
        assert (unknown.status, unknown.reason_code, unknown.output) == (
            "refused",
            "source_refused",
            None,
        )
        # Version 2's admission reads, as a case run, through the service.
        calls = pipeline.Calls(remote, "lab", "case-run", "case")
        admitted = pipeline.admission_reads(calls, RECORDED[0])
        assert admitted.agreement["division"]
    assert source.requests == []
    assert not any(name.startswith("workflow_studio_server.mock_source") for name in sys.modules)


def test_case_reads_need_no_configured_source(production_image):
    broker, app = broker_service.build({**SETTINGS, "BROKER_PROFILE": "production"}, verify)
    assert broker.contract_source is None
    with TestClient(app) as client:
        remote = _remote(client)
        assert remote.invoke(_read(run_kind="case")).status == "ok"
        real = remote.invoke(_read())
        assert (real.status, real.reason_code) == ("unavailable", "source_unavailable")


def test_the_development_fixture_is_refused_by_an_image_without_it(production_image, monkeypatch):
    # Hiding the fixture modules leaves any class cached by a preceding test in memory.
    monkeypatch.setattr(real, "SyntheticPricingSource", None)
    with pytest.raises(broker_service.SettingError, match="ADAPTER") as error:
        broker_service.build({**SETTINGS, "BROKER_SOURCE_PRICING_ADAPTER": "fixture"}, verify)
    assert "http-contract" in str(error.value)


def test_the_production_profile_refuses_the_fixture_before_anything_is_built(production_image):
    with pytest.raises(broker_service.SettingError, match="BROKER_SOURCE_PRICING_ADAPTER"):
        broker_service.build(
            {
                **SETTINGS,
                "BROKER_PROFILE": "production",
                "BROKER_SOURCE_PRICING_ADAPTER": "fixture",
            },
            verify,
        )


def test_the_development_fixture_still_answers_where_the_package_is_present():
    broker, _ = broker_service.build(
        {**SETTINGS, "BROKER_SOURCE_PRICING_ADAPTER": "fixture"}, verify
    )
    answer = broker.invoke(_read(inputs={"request_id": REQUEST_ID}))
    assert answer.status == "ok" and answer.observation.answered_by.data == "synthetic"


# --- the checks before any source is asked ---------------------------------------------


def test_a_refused_call_reaches_no_source_and_spends_no_ceiling():
    source = Counted()
    broker, _ = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT, "BROKER_LIMIT_SOURCE_READS_PER_MINUTE": "1"},
        verify,
        source_transport=source.transport,
    )
    good = {"request_id": REQUEST_ID}
    refused = {
        "operation_unknown": [
            _read(ref=replace(source_operation("request"), digest="0" * 64), inputs=good),
            _read(ref=replace(source_operation("request"), effect="generate"), inputs=good),
            _read("attachment", {**good, "attachment_id": "ATT-1"}),
        ],
        "input_invalid": [
            _read(inputs=good, inputs_digest=digest({"request_id": "OTHER"})),
            _read(inputs={"request_id": "not an identifier"}),
            _read(inputs={**good, "unexpected": "field"}),
            _read(inputs={}),
        ],
        "input_too_large": [_read(inputs={"request_id": "R" * (300 * 1024)})],
    }
    for code, calls in refused.items():
        for call in calls:
            answer = broker.invoke(call)
            assert answer.reason_code == code, (code, answer)
            assert answer.output is None
    assert source.requests == []
    # The ceiling of one read a minute is untouched: the first valid read is answered.
    assert broker.invoke(_read(inputs=good)).status == "ok"
    limited = broker.invoke(_read(inputs=good))
    assert (limited.status, limited.reason_code) == ("limited", "rate_limited")
    assert source.requests == ["/v1/request"]


def test_a_calls_own_output_limit_holds_on_a_contract_read():
    source = Counted()
    broker, _ = broker_service.build(
        {**SETTINGS, **HTTP_CONTRACT}, verify, source_transport=source.transport
    )
    call = _read(inputs={"request_id": REQUEST_ID})
    small = replace(call, limits=CallLimits(20, 16, 0))
    answer = broker.invoke(small)
    assert (answer.status, answer.reason_code, answer.output) == (
        "limited",
        "output_too_large",
        None,
    )


def test_workspace_operations_keep_their_own_authorization_beside_contract_reads():
    """A contract read cannot stand in for a workspace's operation, nor the other way round:
    no operation ID holds ``:``, and a workspace's approved operation still resolves only for
    that workspace and only as approved."""
    with pytest.raises(ValueError):
        Operation.model_validate({**CASE.model_dump(), "id": "source:request"})
    authored = Operation.model_validate(
        {**CASE.model_dump(), "id": "lab.case.lookup.v1", "label": "Lab case lookup"}
    )
    table = OperationTable(workspace_operations=True)
    assert table.approve("lab", authored)
    source = Counted(_never)
    broker = Broker(
        model=ScriptedAdapter(),
        table=table,
        contract_source=broker_service.contract_source(HTTP_CONTRACT, source.transport),
    )
    call = _call(authored)
    assert broker.invoke(call).status == "ok"
    elsewhere = replace(call, binding=replace(call.binding, workspace="other"))
    assert broker.invoke(elsewhere).reason_code == "operation_unknown"
    table.revoke("lab", authored.id)
    assert broker.invoke(call).reason_code == "operation_unknown"
    assert source.requests == []
