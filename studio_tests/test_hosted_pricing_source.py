"""The hosted start-up builds pricing version 2's configured broker from its settings.

`BROKER_SOURCE_PRICING_ADAPTER`, `_URL` and `_DATA` name lane 9A's contract adapter at an
explicit address and the data it must hold; lane 9I's attachment broker reads and extracts with
the configured model. Unset, token sign-in serves no version 2 route. There is no fixture
fallback. The journey runs through the launcher's own path (`load_config`, `open_service`,
`serve`) with tokens signed by synthetic keys and lane 9A's mock served in-process: no tenant,
source or model is reached.
"""

from contextlib import ExitStack

import httpx
import pytest
from workflow_studio_server import hosted
from workflow_studio_server.entra_token import parse_key_set
from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.pricing_v2 import admission

from studio_tests import entra_fixtures as fx
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.test_entra_token_mode import PUBLIC, SETTINGS
from studio_tests.test_pricing_v2_token_mode import (
    MERCURY,
    PRICE_DIFFERS,
    ROOT,
    _approve_shipped_parts,
    _grant,
    _ok,
    _release,
    _send,
    _status,
)

SOURCE = {
    "BROKER_SOURCE_PRICING_ADAPTER": "http-contract",
    "BROKER_SOURCE_PRICING_URL": "http://127.0.0.1:8804",
    "BROKER_SOURCE_PRICING_DATA": "synthetic",
}


def _launched(tmp_path, stack, settings):
    """The hosted start-up's path, as `main` takes it, short of listening."""
    ui = tmp_path / "ui"
    ui.mkdir(exist_ok=True)
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    config = hosted.load_config(settings)
    service = hosted.open_service(config, tmp_path, settings)
    stack.callback(service.close)
    app = hosted.serve(
        config,
        service,
        ui_directory=ui,
        worker=False,
        signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
        source_transport=httpx.MockTransport(SyntheticPricingSource()),
    )

    def caller(token):
        client = stack.enter_context(PricingClient(app, service, base_url=PUBLIC))
        client.headers["authorization"] = f"Bearer {token}"
        return client

    return config, service, caller


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"BROKER_SOURCE_PRICING_ADAPTER": "fixture"}, "ADAPTER"),
        ({"BROKER_SOURCE_PRICING_ADAPTER": "azure"}, "ADAPTER"),
        ({"BROKER_SOURCE_PRICING_URL": ""}, "URL"),
        ({"BROKER_SOURCE_PRICING_URL": "http://source.invalid"}, "URL"),
        ({"BROKER_SOURCE_PRICING_URL": "ftp://127.0.0.1/source"}, "URL"),
        ({"BROKER_SOURCE_PRICING_DATA": "real"}, "DATA"),
        ({"BROKER_SOURCE_PRICING_DATA": ""}, "DATA"),
        ({"STUDIO_BROKER": "https://broker.invalid", "STUDIO_BROKER_AUDIENCE": "a"}, "STUDIO_"),
        ({"BROKER_MODEL_ADAPTER": "gateway"}, "gateway"),
    ],
)
def test_a_pricing_source_setting_that_cannot_be_used_stops_the_start(change, named):
    settings = {**SETTINGS, **SOURCE, **change}
    if change.get("BROKER_MODEL_ADAPTER") == "gateway":
        settings |= {
            "BROKER_MODEL_ENDPOINT": "https://gateway.invalid/v1",
            "BROKER_MODEL_DEPLOYMENT": "synthetic",
            "BROKER_MODEL_AUDIENCE": "api://synthetic",
        }
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config(settings)
    assert error.value.code in ("pricing_source_invalid", "model_adapter_unavailable")
    assert named in error.value.message
    assert "8804" not in error.value.message  # A setting is named; its value never is.


def test_an_address_or_expectation_without_the_adapter_is_refused_not_ignored():
    for stray in ("BROKER_SOURCE_PRICING_URL", "BROKER_SOURCE_PRICING_DATA"):
        with pytest.raises(hosted.HostedConfigError) as error:
            hosted.load_config({**SETTINGS, stray: SOURCE[stray]})
        assert error.value.code == "pricing_source_invalid"


def test_unconfigured_token_sign_in_stays_closed(tmp_path):
    with ExitStack() as stack:
        config, service, caller = _launched(tmp_path, stack, SETTINGS)
        assert config.pricing_source is None
        assert hosted.attachment_broker_for(config) is None
        requester = caller(fx.person(fx.REQUESTER, "Requester"))
        for response in (requester.get(f"{ROOT}/workflows"), _send(requester, "SYN-1", "k-1")):
            assert response.status_code == 503
            assert response.json()["code"] == "pricing_source_unavailable"
        assert service.keys(admission.PENDING, "lab", 10) == []


def test_the_launcher_serves_version_2_on_the_configured_synthetic_source(tmp_path):
    with ExitStack() as stack:
        config, service, caller = _launched(tmp_path, stack, {**SETTINGS, **SOURCE})
        assert config.pricing_source == hosted.PricingSource("http://127.0.0.1:8804", "synthetic")
        analyst = caller(fx.person(fx.ANALYST, "Analyst"))
        owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
        requester = caller(fx.person(fx.REQUESTER, "Requester"))
        reviewer = caller(fx.person(fx.REVIEWER, "Reviewer"))
        _approve_shipped_parts(owner)
        _release(analyst, owner)
        for person in (fx.REQUESTER, fx.REVIEWER):
            _grant(owner, person, MERCURY)
        admitted = _status(requester, _send(requester, PRICE_DIFFERS.acr_id, "launch-1"))
        assert admitted["state"] == "admitted", admitted
        run_id = admitted["run_id"]
        files = _ok(reviewer.get(f"{ROOT}/runs/{run_id}/attachments"))
        assert files
        decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
        assert decided.status_code == 200 and decided.json()["status"] == "approved"


def test_a_source_that_answers_synthetic_where_live_is_expected_admits_nothing(tmp_path):
    with ExitStack() as stack:
        live = {**SETTINGS, **SOURCE, "BROKER_SOURCE_PRICING_DATA": "live"}
        _, service, caller = _launched(tmp_path, stack, live)
        analyst = caller(fx.person(fx.ANALYST, "Analyst"))
        owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
        requester = caller(fx.person(fx.REQUESTER, "Requester"))
        _approve_shipped_parts(owner)
        _release(analyst, owner)
        _grant(owner, fx.REQUESTER, MERCURY)
        refused = _status(requester, _send(requester, PRICE_DIFFERS.acr_id, "live-1"))
        assert refused["state"] == "refused"


@pytest.mark.parametrize(
    "change",
    [
        {"BROKER_LIMIT_SOURCE_READS_PER_MINUTE": "many"},
        {"STUDIO_LIMIT_MODEL_TOKENS_PER_RUN": "0"},
        {"BROKER_LIMIT_ATTACHMENTS_PER_REQUEST": "11"},  # 4.7's ceiling is 10
    ],
)
def test_a_broker_ceiling_that_cannot_be_kept_stops_the_start(change):
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config({**SETTINGS, **SOURCE, **change})
    assert error.value.code == "invalid_limit"
    assert next(iter(change)) in error.value.message or "ATTACHMENTS" in error.value.message


def test_the_hosted_attachment_broker_keeps_the_configured_ceilings():
    from workflow_studio_server.broker.pricing_source import SourceError

    settings = {
        **SETTINGS,
        **SOURCE,
        "BROKER_LIMIT_ATTACHMENTS_PER_REQUEST": "3",
        "BROKER_LIMIT_SOURCE_READS_PER_MINUTE": "1",
    }
    config = hosted.load_config(settings)
    broker = hosted.attachment_broker_for(
        config,
        transport=httpx.MockTransport(SyntheticPricingSource()),
        environ=settings,
    )
    assert broker is not None and broker.limits.files == 3
    broker.source.read("approval-levels")
    with pytest.raises(SourceError) as limited:
        broker.source.read("approval-levels")
    assert limited.value.status == "limited"
