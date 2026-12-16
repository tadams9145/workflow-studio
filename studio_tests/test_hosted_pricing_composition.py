"""The hosted start with pricing through the broker service, composed end to end in process.

``hosted.load_config`` and ``hosted.serve``, the normal hosted entry, start a Studio with token
sign-in whose ``STUDIO_BROKER`` is an address. Pricing review version 2 (the legacy certified
release, extraction pinned in process) and version 3 (certified on its own, extraction at the
service's ``EXTRACT_REF``) both run through lane 9B's ``remote_admitter`` to lane 7D's real
broker service app, its dispatch, lane 9I's wire forms and lane 9A's contract adapter in front
of the synthetic mock. Studio holds no pricing source and no source setting. Tokens are signed
by the test; every source answer is synthetic; nothing leaves the process. The real socket
transport is lane 7D's loopback check, and a live source is refused at the broker's start.
"""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import hosted
from workflow_studio_server.broker.remote import RemoteBroker
from workflow_studio_server.entra_token import parse_key_set
from workflow_studio_server.pricing_v2 import admission
from workflow_studio_server.runtime import Studio

from studio_tests import entra_fixtures as fx
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.test_broker_service import _remote
from studio_tests.test_broker_service_sources import HTTP_CONTRACT, Counted, _build
from studio_tests.test_entra_token_mode import PUBLIC, SETTINGS
from studio_tests.test_pricing_v2_token_mode import (
    MERCURY,
    OTHER_DIVISION,
    PRICE_DIFFERS,
    _approve_shipped_parts,
    _grant,
    _ok,
    _send,
    _status,
)

ROOT = "/api/pricing-review/v2"
BROKER = {"STUDIO_BROKER": "https://broker.invalid", "STUDIO_BROKER_AUDIENCE": "api://broker"}
HOSTED = {**SETTINGS, **BROKER}
# Case 30: another record with one text document in the same division (lane 9B's v3 test).
OTHER_DOCUMENT = "SYN-ACR-d33da09a0a651f04b24b"


class Counting:
    """The broker client, counting the calls that reached the service."""

    def __init__(self, inner: RemoteBroker) -> None:
        self.inner, self.calls = inner, []

    def invoke(self, call):
        self.calls.append(call.operation.id)
        return self.inner.invoke(call)


def _hosted(tmp_path, stack, model="scripted"):
    source = Counted()
    _, broker_app = _build(HTTP_CONTRACT, source.transport, BROKER_MODEL_ADAPTER=model)
    broker = Counting(_remote(stack.enter_context(TestClient(broker_app))))
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    service = Studio(tmp_path / "hosted.sqlite", fixtures=False)
    stack.callback(service.close)
    config = hosted.load_config(HOSTED)
    app = hosted.serve(
        config,
        service,
        ui_directory=ui,
        worker=False,
        signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
        environ=HOSTED,
        pricing_service=broker,
    )

    def caller(token):
        client = stack.enter_context(PricingClient(app, service, base_url=PUBLIC))
        client.headers["authorization"] = f"Bearer {token}"
        return client

    return service, caller, broker, source


@pytest.fixture
def hosted_studio(tmp_path):
    with ExitStack() as stack:
        yield _hosted(tmp_path, stack)


def _released(analyst, owner, workflow_id, version):
    _ok(
        analyst.post(
            "/api/workflow-types/pricing-review/workflows",
            params={"version": version},
            json={"id": workflow_id, "name": workflow_id, "optional": ["extract", "summarise"]},
        )
    )
    path = f"/api/workflows/{workflow_id}/cases"
    panel = _ok(analyst.get(path, params={"revision": 1}))
    state = _ok(analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"]}))
    assert all(row["passed"] for row in state["run"]["results"]), state["run"]["results"]
    _ok(
        analyst.post(
            f"{path}/confirm",
            json={
                "revision": 1,
                "results_digest": state["run"]["results_digest"],
                "summary_digest": state["summary"]["digest"],
            },
        )
    )
    release = _ok(analyst.post(f"/api/workflows/{workflow_id}/publish", json={"revision": 1}))
    assert _ok(owner.post(f"/api/releases/{release['id']}/activate"))["status"] == "active"
    return release


def _checks(service, run_id):
    run = service.get(admission.RUNS, run_id, "lab")
    return {c["rule"]: c["status"] for c in run["packet"]["checks"] if c["class"] == "ai-assisted"}


def test_the_hosted_start_runs_v2_and_v3_through_the_broker_service(hosted_studio):
    service, caller, broker, source = hosted_studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    requester = caller(fx.person(fx.REQUESTER, "Requester"))
    reviewer = caller(fx.person(fx.REVIEWER, "Reviewer"))
    _approve_shipped_parts(owner)
    _released(analyst, owner, "pricing-v2-hosted", 2)
    _released(analyst, owner, "pricing-v3-hosted", 3)
    for person in (fx.REQUESTER, fx.REVIEWER):
        _grant(owner, person, MERCURY)
    assert source.requests == []  # releasing ran its cases on recorded examples, not the source

    # Version 2: the legacy release pins the in-process extraction, so through the service it
    # runs without extraction (its AI-assisted check is not verified) and with its summary.
    v2 = _status(requester, _send(requester, PRICE_DIFFERS.acr_id, "h-2", "pricing-v2-hosted"))
    assert v2["state"] == "admitted", v2
    assert "extract-from-attachments" not in broker.calls
    assert "pricing-summary-v2" in broker.calls
    assert set(_checks(service, v2["run_id"]).values()) == {"not-verified"}

    # Version 3: certified on its own; its extraction is the service's.
    v3 = _status(requester, _send(requester, OTHER_DOCUMENT, "h-3", "pricing-v3-hosted"))
    assert v3["state"] == "admitted", v3
    assert broker.calls.count("extract-from-attachments") == 1
    # The service's extraction fed version 3's AI-assisted check; version 2's stays unverified.
    assert _checks(service, v3["run_id"])["document.unrequested-item"] == "fired"
    assert source.requests  # the broker, not studio, read the synthetic source

    # A refused request reaches nothing: outside the grant, nothing is sent for admission.
    before = len(broker.calls)
    outside = _status(
        requester, _send(requester, OTHER_DIVISION.acr_id, "h-x", "pricing-v2-hosted")
    )
    assert outside["state"] == "refused"
    assert all(op.startswith("source:") for op in broker.calls[before:])

    # The reviewer's download goes through the one broker path, with one access record.
    run_id = v3["run_id"]
    files = _ok(reviewer.get(f"{ROOT}/runs/{run_id}/attachments"))
    url = f"{ROOT}/runs/{run_id}/attachments/{files[0]['attachment_id']}"
    reads = lambda: [  # noqa: E731
        r for r in admission.content_reads(service, "lab", run_id) if r["content"] == "attachment"
    ]
    got = reviewer.get(url)
    assert got.status_code == 200 and got.content
    assert broker.calls[-1] == "fetch-attachment"
    [record] = reads()
    assert record["bytes_digest"] == files[0]["bytes_digest"]
    assert len(service.items(admission.DOWNLOAD_INTENTS, "lab")) == 1
    assert len(service.items(admission.DOWNLOAD_RECEIPTS, "lab")) == 1

    # A reviewer whose grant is removed is refused before anything is asked or written.
    _ok(owner.delete(f"/api/access/scope-grants/pricing-review/{fx.REVIEWER}"))
    calls = len(broker.calls)
    assert reviewer.get(url).status_code in (403, 404)
    assert len(broker.calls) == calls and len(reads()) == 1
    assert len(service.items(admission.DOWNLOAD_INTENTS, "lab")) == 1


def test_the_running_profile_is_the_configured_one_not_the_process_one(tmp_path, monkeypatch):
    from workflow_studio_server import versions

    monkeypatch.delenv("STUDIO_PROFILE", raising=False)
    monkeypatch.delenv("STUDIO_CERTIFICATION", raising=False)
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    production = {
        **HOSTED,
        "STUDIO_PROFILE": "production",
        "STUDIO_DATABASE_URL": "postgresql://database.example.test/studio",
        "STUDIO_DATABASE_AUTH": "entra",
        "STUDIO_TELEMETRY": "azure-monitor",
        "IDENTITY_ENDPOINT": "http://identity.example.test/token",
        "IDENTITY_HEADER": "synthetic-header",
    }
    config = hosted.load_config(production, hosted.ProductionComponents(anchors=lambda *_: None))
    with ExitStack() as stack:
        service = Studio(tmp_path / "p.sqlite", fixtures=False)
        stack.callback(service.close)
        _, broker_app = _build(HTTP_CONTRACT, Counted().transport)
        broker = _remote(stack.enter_context(TestClient(broker_app)))
        hosted.serve(
            config,
            service,
            ui_directory=ui,
            worker=False,
            signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
            environ=production,
            pricing_service=broker,
        )
        # The process says nothing of production; the configuration does, and it governs.
        assert service.profile == "production"
        assert versions.certification_mode(service.profile) == "required"
        assert versions.certification_mode() == "off"


def test_the_pricing_client_is_built_from_the_configuration_it_was_loaded_with():
    config = hosted.load_config(HOSTED)
    built = hosted.pricing_service_for(config, HOSTED)
    assert isinstance(built, RemoteBroker) and built.profile == config.profile == "development"
    # A process that names another broker than the one loaded is refused, not followed.
    moved = {**HOSTED, "STUDIO_BROKER": "https://elsewhere.invalid"}
    with pytest.raises(hosted.HostedConfigError) as changed:
        hosted.pricing_service_for(config, moved)
    assert changed.value.code == "broker_setting_changed"
    # No broker service, or no token sign-in: no pricing client, so studio's own source rules.
    assert hosted.pricing_service_for(hosted.load_config(SETTINGS), SETTINGS) is None


def test_studio_never_holds_the_pricing_source_with_a_broker_service():
    for setting in ("ADAPTER", "URL", "DATA"):
        environ = {**HOSTED, **{f"BROKER_SOURCE_PRICING_{k}": v for k, v in {
            "ADAPTER": "http-contract", "URL": "https://pricing.invalid", "DATA": "synthetic",
        }.items() if k == setting or setting == "ADAPTER"}}  # fmt: skip
        with pytest.raises(hosted.HostedConfigError) as refused:
            hosted.load_config(environ)
        assert refused.value.code == "pricing_source_invalid"
        assert "pricing.invalid" not in refused.value.message


def test_with_no_model_at_the_broker_both_versions_run_without_extraction_or_draft(tmp_path):
    with ExitStack() as stack:
        service, caller, broker, _ = _hosted(tmp_path, stack, model="none")
        analyst = caller(fx.person(fx.ANALYST, "Analyst"))
        owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
        requester = caller(fx.person(fx.REQUESTER, "Requester"))
        _approve_shipped_parts(owner)
        _released(analyst, owner, "pricing-v2-none", 2)
        _released(analyst, owner, "pricing-v3-none", 3)
        _grant(owner, fx.REQUESTER, MERCURY)
        for workflow_id, request_id in (
            ("pricing-v2-none", PRICE_DIFFERS.acr_id),
            ("pricing-v3-none", OTHER_DOCUMENT),
        ):
            sent = _status(requester, _send(requester, request_id, workflow_id, workflow_id))
            assert sent["state"] == "admitted", sent
            assert set(_checks(service, sent["run_id"]).values()) == {"not-verified"}
            run = service.get(admission.RUNS, sent["run_id"], "lab")
            assert not run["packet"].get("draft")
        assert "extract-from-attachments" in broker.calls  # v3 asked; the broker had no model
