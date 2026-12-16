"""A durable model reservation bounds the gateway call, including a lost acknowledgement."""

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import replace

import pytest
from workflow_studio_server.broker import gateway, wire
from workflow_studio_server.broker.client import StepCall
from workflow_studio_server.broker.gateway import GatewayAdapter
from workflow_studio_server.contracts import encoded
from workflow_studio_server.runtime import Studio

from studio_tests.test_broker import SUMMARY, _broker, _call, _completion, _gateway, _quiet


def _bounded(tokens, *, run_kind="real"):
    call = _call(run_kind=run_kind)
    limited = replace(call, limits=replace(call.limits, max_model_tokens=tokens))
    return wire.call_from_json(wire.call_to_json(limited))


def _adapter():
    return GatewayAdapter(
        endpoint="https://gateway.invalid/v1/chat",
        deployment="synthetic-deployment",
        audience="synthetic",
        token=lambda _audience: "synthetic",
        operations={SUMMARY.id: SUMMARY}.get,
    )


def _generate(tmp_path, adapter, calls=1):
    service = Studio(tmp_path / "gateway.sqlite", model_adapter=adapter)
    try:
        _quiet(service)
        client = service.broker_client
        client.limits.update(model_calls_per_run=calls, model_tokens_per_run=calls * 4096)
        with client.bound(StepCall("lab", "run_1", "draft", "real")):
            draft, _ = client.generate(SUMMARY, dict(SUMMARY.example_input))
        used = service.get("model_use", "run_1", "lab")
        assert service.items("model_use_day", "_deployment") == [{"tokens": used["tokens"]}]
        return draft, used
    finally:
        service.close()


def test_gateway_reserves_prompt_space_before_capping_chat_completion():
    adapter, sent = _gateway(_completion(json.dumps({"summary": "Synthetic."})))
    broker = _broker(adapter)
    for limit in (2048, 4096):
        assert broker.invoke(_bounded(limit)).status == "ok"
        body = sent[-1]["body"]
        assert 0 < body["max_tokens"] <= limit - len(encoded(body["messages"]).encode())
    assert sent[1]["body"]["max_tokens"] - sent[0]["body"]["max_tokens"] == 2048


@pytest.mark.parametrize("limit", [0, 1])
def test_an_unfunded_prompt_never_reaches_the_gateway(limit, monkeypatch):
    adapter = _adapter()
    calls = []
    monkeypatch.setattr(gateway, "_open", lambda *_: calls.append("network"))
    monkeypatch.setattr(adapter, "_token", lambda _: calls.append("identity") or "synthetic")
    broker = _broker(adapter)
    assert broker.invoke(_bounded(limit)).status == "limited"
    assert broker.invoke(_bounded(limit, run_kind="case")).status == "ok"
    assert not calls


@pytest.mark.parametrize(
    "error",
    [
        http.client.RemoteDisconnected(),
        urllib.error.URLError(ConnectionResetError()),
        BrokenPipeError(),
    ],
)
def test_a_post_lost_before_headers_consumes_its_own_reservation(tmp_path, monkeypatch, error):
    posts = []

    def lost(request, deadline):
        posts.append(json.loads(request.data))
        raise error

    monkeypatch.setattr(gateway, "_open", lost)
    draft, usage = _generate(tmp_path, _adapter(), calls=2)
    assert draft is None
    assert usage == {"calls": 2, "tokens": 8192}
    assert len(posts) == usage["calls"]
    assert all(0 < body["max_tokens"] < 4096 for body in posts)


def test_a_proven_failure_before_connecting_still_retries_once(monkeypatch):
    attempted = []

    def refused(*_):
        attempted.append(1)
        raise ConnectionRefusedError()

    opener = gateway.credentialed_opener
    monkeypatch.setattr(gateway, "_connect", refused)
    monkeypatch.setattr(
        gateway,
        "credentialed_opener",
        lambda *handlers: opener(urllib.request.ProxyHandler({}), *handlers),
    )
    assert _broker(_adapter()).invoke(_bounded(4096)).status == "unavailable"
    assert len(attempted) == 2


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 8},
        {"prompt_tokens": 8, "completion_tokens": 0},
        {"prompt_tokens": True, "completion_tokens": 4},
        {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 25},
    ],
)
def test_partial_or_inconsistent_metering_cannot_refund_the_reservation(tmp_path, usage):
    adapter, _ = _gateway(_completion(json.dumps({"summary": "Synthetic."}), usage=usage))
    _, used = _generate(tmp_path, adapter)
    assert used == {"calls": 1, "tokens": 4096}


def test_a_malformed_completion_still_accounts_for_the_metered_work():
    usage = {"prompt_tokens": 10, "completion_tokens": 3}
    adapter, _ = _gateway(_completion("not JSON", usage=usage))
    answer = _broker(adapter).invoke(_bounded(4096))
    assert answer.status == "malformed" and answer.output is None
    assert (answer.observation.input_tokens, answer.observation.output_tokens) == (10, 3)


def test_a_bad_model_name_cannot_erase_known_overlimit_usage(tmp_path):
    usage = {"prompt_tokens": 10, "completion_tokens": 4100}
    adapter, _ = _gateway(
        _completion(json.dumps({"summary": "Synthetic."}), served="", usage=usage)
    )
    draft, used = _generate(tmp_path, adapter)
    assert draft is None
    assert used == {"calls": 1, "tokens": 4110}


def test_a_valid_but_overlimit_gateway_reply_is_charged_and_produces_no_draft(tmp_path):
    usage = {"prompt_tokens": 10, "completion_tokens": 4100}
    adapter, sent = _gateway(_completion(json.dumps({"summary": "Synthetic."}), usage=usage))
    draft, used = _generate(tmp_path, adapter, calls=2)
    assert draft is None and len(sent) == 1
    assert used == {"calls": 1, "tokens": 4110}


@pytest.mark.parametrize("status", [200, 400, 403, 451, 503])
@pytest.mark.parametrize("completion", [0, 6])
def test_over_budget_prompt_is_charged_even_without_a_completion(tmp_path, status, completion):
    usage = {"prompt_tokens": 5000, "completion_tokens": completion}
    response = _completion(json.dumps({"summary": "Synthetic."}), usage=usage)
    if status != 200:
        body = {"usage": usage, "error": {"code": "content_filter"}}
        response = gateway.Response(status, json.dumps(body).encode())
    adapter, sent = _gateway(response)
    draft, used = _generate(tmp_path, adapter)
    assert draft is None and len(sent) == 1
    assert used == {"calls": 1, "tokens": 5000 + completion}
