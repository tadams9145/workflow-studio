"""Exercise the production settings emitted by the platform templates without a tenant."""

import io
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from workflow_studio_server import hosted
from workflow_studio_server.broker import gateway
from workflow_studio_server.store import postgres

from studio_tests.test_hosted_production_startup import PRODUCTION, components


def test_named_database_role_reaches_the_production_store_without_a_password():
    url = "postgresql://demo-studio@database.example.test/studio"
    config = hosted.load_config({**PRODUCTION, "STUDIO_DATABASE_URL": url}, components())
    assert postgres.parse_url(config.database_url).user == "demo-studio"
    assert config.database_auth == "entra"


@pytest.mark.parametrize("role", ["bad:password", "a@b", "", "a%3Ab", "white space"])
def test_invalid_database_user_information_is_refused(role):
    url = f"postgresql://{role}@database.example.test/studio"
    with pytest.raises(hosted.HostedConfigError, match="STUDIO_DATABASE_URL"):
        hosted.load_config({**PRODUCTION, "STUDIO_DATABASE_URL": url}, components())


@pytest.mark.parametrize("client", [None, "selected-identity"])
def test_managed_identity_requests_the_configured_client_and_exact_audience(monkeypatch, client):
    seen = []

    def reply(request, deadline):
        seen.append(parse_qs(urlsplit(request.full_url).query))
        return io.BytesIO(json.dumps({"access_token": "issued"}).encode())

    monkeypatch.setattr(gateway, "_open", reply)
    token = gateway.ManagedIdentityToken(
        PRODUCTION | ({"AZURE_CLIENT_ID": client} if client else {})
    )
    assert token("api://broker/a&b") == "issued"
    expected = {"api-version": ["2019-08-01"], "resource": ["api://broker/a&b"]}
    if client:
        expected["client_id"] = [client]
    assert seen == [expected]


@pytest.mark.parametrize("bad", ["partial", "local", "missing-component", "sqlite"])
def test_incomplete_or_conflicting_hosted_anchor_settings_are_refused(bad):
    env = {
        **PRODUCTION,
        "STUDIO_PROFILE": "development",
        "STUDIO_AUDIT_WORKSPACE_ID": "workspace",
        "STUDIO_AUDIT_INGESTION_ENDPOINT": "https://monitor.invalid",
        "STUDIO_AUDIT_DCR_ID": "rule",
        "AZURE_CLIENT_ID": "identity",
    }
    if bad == "partial":
        env.pop("STUDIO_AUDIT_DCR_ID")
    elif bad == "local":
        env["STUDIO_AUDIT_ANCHOR_FILE"] = "local"
    elif bad == "sqlite":
        env.pop("STUDIO_DATABASE_URL")
        env.pop("STUDIO_DATABASE_AUTH")
    with pytest.raises(hosted.HostedConfigError, match="anchor"):
        hosted.load_config(
            env, hosted.ProductionComponents() if bad == "missing-component" else components()
        )


def _settings(section, params):
    """Resolve the small setting expressions in the actual template. Unknown expressions fail."""
    import re

    from pipelines.scripts.platform_plan import PLATFORM
    from studio_tests import entra_fixtures as fx

    template = (PLATFORM / "applications.bicep").read_text()
    block = template.split(f"var {section}Settings = ", 1)[1].split("\n]", 1)[0]
    keys = json.loads((PLATFORM / "setting-names.json").read_text())["names"]
    context = {
        **params,
        "tenant().tenantId": fx.TENANT,
        "studioHost": "studio.example.test",
        "brokerHost": "broker.internal.example.test",
        "keyRingFile": "/run/key-ring/key-ring",
        "keyRingSecretName": "studio-key-ring",
        "allowUncertified ? 'true' : 'false'": str(params["allowUncertified"]).lower(),
    }

    def value(expr):
        if expr in context:
            return context[expr]
        if expr.startswith("'") and expr.endswith("'"):
            return re.sub(r"\$\{([^}]+)\}", lambda m: value(m[1]), expr[1:-1])
        result = context
        for part in expr.split("."):
            result = result[part]
        return result

    pairs = re.findall(r"\{ name: settingNames\.(\w+), value: (.+?) \}", block)
    assert len(pairs) == block.count("name:")
    return {keys[k]: value(v) for k, v in pairs}


def _bootstrap(params, monkeypatch, tmp_path):
    """Initialize a versioned synthetic vault and check migration identity before runtime."""
    import httpx
    from workflow_studio_server import platform_jobs as jobs
    from workflow_studio_server.store import entra

    def issue(request, timeout):
        query = parse_qs(urlsplit(request.full_url).query)
        result = io.BytesIO(
            json.dumps(
                {
                    "access_token": query["client_id"][0] + "|" + query["resource"][0],
                    "expires_on": 1e20,
                }
            ).encode()
        )
        result.status = 200
        return result

    monkeypatch.setattr(entra._OPENER, "open", issue)
    platform = {k: PRODUCTION[k] for k in ("IDENTITY_ENDPOINT", "IDENTITY_HEADER")}
    state = {"version": "a" * 32, "value": "uninitialized"}

    def vault(req):
        uri = params["keyVaultUri"] + "secrets/studio-key-ring"
        assert str(req.url).split("?")[0] == uri
        assert (
            req.headers["Authorization"]
            == "Bearer " + params["identities"]["rotateKey"]["clientId"] + "|" + jobs.VAULT_AUDIENCE
        )
        if req.method == "PUT":
            assert state["value"] == "uninitialized"
            state.update(version="b" * 32, value=json.loads(req.content)["value"])
        return httpx.Response(
            200, json={"id": uri + "/" + state["version"], "value": state["value"]}
        )

    def migrate(url, *, password):
        assert postgres.parse_url(url).user == params["databaseRoleNames"]["migrate"]
        assert (
            password()
            == params["identities"]["migrate"]["clientId"] + "|" + entra.DATABASE_AUDIENCE
        )
        return postgres.SCHEMA_NUMBER

    with monkeypatch.context() as patch:
        original = httpx.Client
        patch.setattr(
            httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(vault), **kw)
        )
        patch.setattr(jobs.migrations, "migrate", migrate)
        for _ in range(2):
            jobs.execute("initialize", platform | _settings("rotateKey", params))
            jobs.execute("migrate", platform | _settings("migrate", params))
    key = tmp_path / "mounted"
    key.write_text(state["value"])
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY", raising=False)
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY_FILE", str(key))
    return platform


@pytest.mark.parametrize("target", ["sandbox", "vm"])
def test_development_from_template_through_approval_and_return(target, tmp_path, monkeypatch):
    from contextlib import ExitStack
    from datetime import datetime

    from fastapi.testclient import TestClient
    from workflow_studio_server.broker import remote
    from workflow_studio_server.entra_token import parse_key_set
    from workflow_studio_server.store import entra, monitor_anchors
    from workflow_studio_server.store.sqlite import SQLiteStore

    from pipelines.scripts.platform_plan import build, example
    from studio_tests import entra_fixtures as fx
    from studio_tests import test_monitor_anchors as logs
    from studio_tests.pricing_worker_client import PricingClient
    from studio_tests.test_broker_service import GOOD, RULE, _transport
    from studio_tests.test_broker_service_sources import Counted, _build
    from studio_tests.test_hosted_pricing_composition import OTHER_DOCUMENT, ROOT, _released
    from studio_tests.test_pricing_v2_token_mode import (
        MERCURY,
        PRICE_DIFFERS,
        _approve_shipped_parts,
        _grant,
        _ok,
        _send,
        _status,
    )

    data = example(target)
    data["application"].update(
        entraApiAudience=fx.API, entraSpaClientId=fx.API, entraBrokerAudience=RULE.audience
    )
    data["outputs"]["studioPrincipalId"]["value"] = RULE.allowed_caller
    params = {k: v["value"] for k, v in build(target, "services", data)["parameters"].items()}
    env = _bootstrap(params, monkeypatch, tmp_path) | _settings("studio", params)
    monitor = logs.Monitor()
    monkeypatch.setattr(logs, "TEST_ENV", env)

    def anchors(settings, store):
        return monitor_anchors.open_anchors(
            settings,
            store,
            fetch=monitor.fetch,
            transport=monitor.send,
            now=lambda: datetime.fromisoformat(logs.AT),
        )

    def database(url, *, key, password, anchor_file, **kw):
        assert anchor_file is None
        assert postgres.parse_url(url).user == params["databaseRoleNames"]["studio"]
        assert (
            password() == params["identities"]["studio"]["clientId"] + "|" + entra.DATABASE_AUDIENCE
        )
        return SQLiteStore(tmp_path / "surrogate.sqlite", key=key)

    config = hosted.load_config(env, hosted.ProductionComponents(anchors))
    assert config.production_anchors is anchors
    source = Counted()
    broker_env = _settings("broker", params)
    [contract] = params["sources"]
    broker_env.update(
        BROKER_SOURCE_PRICING_ADAPTER=contract["adapter"],
        BROKER_SOURCE_PRICING_DATA=contract["data"],
        BROKER_SOURCE_PRICING_URL="https://mock.internal.example.test",
    )
    _, broker_app = _build(broker_env, source.transport)

    def token(request, deadline):
        query = parse_qs(urlsplit(request.full_url).query)
        assert query["resource"] == [RULE.audience] and query["client_id"] == [
            params["identities"]["studio"]["clientId"]
        ]
        return io.BytesIO(json.dumps({"access_token": GOOD}).encode())

    monkeypatch.setattr(gateway, "_open", token)
    with ExitStack() as stack:
        client = stack.enter_context(TestClient(broker_app))

        class InProcess(remote.RemoteBroker):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, transport=_transport(client), **kwargs)

        monkeypatch.setattr(remote, "RemoteBroker", InProcess)
        with monkeypatch.context() as patch:
            patch.setattr(postgres, "PostgresStore", database)
            service = hosted.open_service(config, tmp_path, env)
        stack.callback(service.close)
        (tmp_path / "index.html").write_text("<title>Studio</title>")
        app = hosted.serve(
            config,
            service,
            ui_directory=tmp_path,
            worker=False,
            signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
            environ=env,
        )

        def person(oid, role):
            caller = stack.enter_context(PricingClient(app, service, base_url=config.public_origin))
            caller.headers["authorization"] = "Bearer " + fx.person(oid, role)
            return caller

        owner = person(fx.OWNER, "ReleaseOwner")
        requester = person(fx.REQUESTER, "Requester")
        reviewer = person(fx.REVIEWER, "Reviewer")
        _approve_shipped_parts(owner)
        release = _released(person(fx.ANALYST, "Analyst"), owner, "offline-pricing", 3)
        for subject in (fx.REQUESTER, fx.REVIEWER):
            _grant(owner, subject, MERCURY)
        for action, request_id in (("approve", OTHER_DOCUMENT), ("return", PRICE_DIFFERS.acr_id)):
            run = _status(requester, _send(requester, request_id, action, "offline-pricing"))
            url = f"{ROOT}/runs/{run['run_id']}"
            packet = _ok(reviewer.get(url + "/packet"))
            decision = {"action": action, "packet_digest": packet["digest"]}
            if action == "return":
                decision["reason"] = "Check the synthetic price."
            assert requester.post(url + "/decision", json=decision).status_code == 403
            result = _ok(reviewer.post(url + "/decision", json=decision))
            read = requester.get(url + "/result", params={"release_id": release["id"]})
            if action == "return":
                assert (
                    result["status"] == "returned"
                    and result["result"] is None
                    and read.status_code == 409
                )
            else:
                assert (
                    result["status"] == "approved"
                    and _ok(read) == result["result"]
                    and result["result"]["packet_digest"] == packet["digest"]
                )
        assert source.requests and monitor.queries and monitor.written
