"""The broker as a service, and studio's connection to it (lane 7D; checks PC-10 and ID-06)."""

import json
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import entra_token, hosted
from workflow_studio_server.broker import remote as broker_remote
from workflow_studio_server.broker import service as broker_service
from workflow_studio_server.broker.adapters import Unreachable
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.gateway import Response
from workflow_studio_server.broker.remote import BrokerUnreachable, RemoteBroker
from workflow_studio_server.broker.table import shipped_table
from workflow_studio_server.contracts import Operation
from workflow_studio_server.interfaces.access import TOKEN_INVALID
from workflow_studio_server.model_adapter import Reply, ScriptedAdapter

from studio_tests import entra_fixtures as fx
from studio_tests.test_broker import CASE, SUMMARY, Counting, _call
from studio_tests.test_pricing_hosted_config import entra
from studio_tests.test_pricing_runtime import _model_receipt, _studio, _submit

# A synthetic broker registration in the synthetic tenant of lane 7C's fixtures. Tokens are
# signed with synthetic keys and checked by lane 7C's validator against a key set served
# in-process; no tenant or key set is fetched.
BROKER_AUDIENCE = "22222222-3333-4444-8555-666666666666"
RULE = broker_service.CallerRule(fx.TENANT, BROKER_AUDIENCE, fx.BROKER_APP)
PAIR = fx.key_pair()
SERVED: list[int] = []


def _keys():
    SERVED.append(1)
    return entra_token.parse_key_set(fx.key_set(PAIR))


verify = broker_service.verifier_from(RULE, _keys)
GOOD = fx.application(fx.BROKER_APP, "BrokerCaller", aud=BROKER_AUDIENCE)


def token(raw):
    return raw


def _app(model=None, profile="development"):
    broker = Broker(
        model=model or ScriptedAdapter(),
        table=shipped_table(workspace_operations=profile != "production"),
        profile=profile,
    )
    return broker, broker_service.create_broker_app(
        broker, broker_service.CallerGuard(RULE, verify)
    )


def _transport(client):
    def send(url, headers, body, seconds):
        answer = client.post(urlsplit(url).path, content=body, headers=dict(headers))
        return Response(answer.status_code, answer.content)

    return send


def _remote(client, raw=None, **options):
    return RemoteBroker(
        "https://broker.invalid",
        RULE.audience,
        lambda audience: raw or GOOD,
        transport=_transport(client),
        **options,
    )


REFUSED = {
    "the studio API's audience": fx.application(fx.BROKER_APP, "BrokerCaller", aud=fx.API),
    "another tenant": fx.application(
        fx.BROKER_APP,
        "BrokerCaller",
        aud=BROKER_AUDIENCE,
        tid="00000000-0000-4000-8000-0000000000ff",
        iss="https://login.microsoftonline.com/00000000-0000-4000-8000-0000000000ff/v2.0",
    ),
    "another application": fx.application(fx.CALLER_APP, "BrokerCaller", aud=BROKER_AUDIENCE),
    "a person": fx.person(fx.ANALYST, "BrokerCaller", aud=BROKER_AUDIENCE),
    "a person with a broker scope": fx.person(
        fx.ANALYST,
        "BrokerCaller",
        aud=BROKER_AUDIENCE,
        scp=broker_service.NO_DELEGATED_SCOPE,
    ),
    "a WorkflowCaller": fx.application(fx.BROKER_APP, "WorkflowCaller", aud=BROKER_AUDIENCE),
    "no role": fx.application(fx.BROKER_APP, aud=BROKER_AUDIENCE),
    "expired": fx.application(
        fx.BROKER_APP, "BrokerCaller", aud=BROKER_AUDIENCE, exp=fx.NOW - 3600
    ),
    "another key": fx.application(
        fx.BROKER_APP,
        "BrokerCaller",
        aud=BROKER_AUDIENCE,
        pair=fx.key_pair("synthetic-key-1", seed=99),
    ),
    "an ID token": fx.id_token(fx.BROKER_APP, "BrokerCaller"),
}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_the_service_accepts_only_studios_application_token_with_broker_caller(name):
    _, app = _app()
    with TestClient(app) as client:
        assert _remote(client).invoke(_call()).status == "ok"
        with pytest.raises(BrokerUnreachable):
            _remote(client, REFUSED[name]).invoke(_call())
        answer = client.post(
            "/invoke", content=b"{}", headers={"Authorization": "Bearer " + REFUSED[name]}
        )
        assert answer.status_code == 401 and answer.json() == {"code": TOKEN_INVALID}


def test_a_missing_or_malformed_token_gets_the_same_refusal():
    _, app = _app()
    head, body, _ = GOOD.split(".")
    with TestClient(app) as client:
        for headers in (
            {},
            {"Authorization": "Bearer forged"},
            {"Authorization": "Basic x"},
            {"Authorization": f"Bearer {head}.{body}."},
        ):
            answer = client.post("/invoke", content=b"{}", headers=headers)
            assert answer.status_code == 401 and answer.json() == {"code": TOKEN_INVALID}


def test_the_service_has_the_invoke_route_and_a_health_check_and_nothing_else():
    _, app = _app()
    paths = {route.path for route in app.routes}
    assert paths == {"/invoke", "/healthz"}
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_the_service_refuses_a_malformed_or_oversized_call():
    _, app = _app()
    bearer = {"Authorization": "Bearer " + token(GOOD), "Content-Type": "application/json"}
    with TestClient(app) as client:
        assert client.post("/invoke", content=b"[1]", headers=bearer).status_code == 422
        assert client.post("/invoke", content=b"not json", headers=bearer).status_code == 422
        huge = b"x" * (1024 * 1024)
        assert client.post("/invoke", content=huge, headers=bearer).status_code == 413


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (Reply("candidate", {"summary": "Synthetic."}, "m", "m"), "ok"),
        (Reply("refused", None, "m", "m"), "refused"),
        (Reply("candidate", {"summary": 7}, "m", "m"), "malformed"),
        (Reply("unavailable", None, "m", "m"), "unavailable"),
    ],
)
def test_both_forms_answer_the_same(reply, status):
    local = Broker(model=Counting(reply), table=shipped_table(workspace_operations=True))
    _, app = _app(Counting(reply))
    with TestClient(app) as client:
        remote = _remote(client).invoke(_call())
    direct = local.invoke(_call())
    assert remote.status == direct.status == status
    assert remote.output == direct.output and remote.reason_code == direct.reason_code
    assert remote.observation.answered_by == direct.observation.answered_by
    read = _remote_answer_for_read()
    assert read.status == "ok" and read.observation.answered_by.data == "synthetic"


def _remote_answer_for_read():
    _, app = _app()
    with TestClient(app) as client:
        return _remote(client).invoke(_call(CASE, {"case_id": "CASE-1042"}))


def test_the_service_answers_shipped_operations_only_and_takes_no_definition():
    from workflow_studio_server.broker.table import reference
    from workflow_studio_server.broker.wire import WireError, call_from_json, call_to_json
    from workflow_studio_server.interfaces.broker import BrokerCall

    workspace = Operation.model_validate({**CASE.model_dump(), "id": "workspace.read.v1"})
    settings = {
        "BROKER_ENTRA_TENANT_ID": RULE.tenant,
        "BROKER_AUDIENCE": RULE.audience,
        "BROKER_ALLOWED_CALLER": RULE.allowed_caller,
        "BROKER_MODEL_ADAPTER": "none",
    }
    for profile in ("development", "production"):
        broker, app = broker_service.build({**settings, "BROKER_PROFILE": profile}, verify)
        assert not broker.table.workspace_operations
        with TestClient(app) as client:
            call = _call(workspace, {"case_id": "CASE-1042"})
            call = BrokerCall(reference(workspace), call.inputs, call.binding, call.limits)
            answer = _remote(client).invoke(call)
            assert answer.status == "refused" and answer.reason_code == "operation_unknown"
            body = call_to_json(call)
            assert "definition" not in body
            with pytest.raises(WireError):
                call_from_json({**body, "definition": workspace.model_dump(mode="json")})


def test_a_studio_using_the_service_holds_no_model_and_binds_every_receipt(tmp_path, monkeypatch):
    broker, app = _app()
    with TestClient(app) as client:

        def remote_factory(state):
            return _remote(client)

        from workflow_studio_server import runtime

        built = {}
        real_init = runtime.Studio.__init__

        def remote_studio(self, path, **options):
            options.pop("model_adapter", None)
            real_init(self, path, broker_factory=remote_factory, **options)
            built["broker"] = self.broker

        monkeypatch.setattr(runtime.Studio, "__init__", remote_studio)
        service, release = _studio(tmp_path)
        try:
            assert isinstance(built["broker"], RemoteBroker)
            assert not hasattr(built["broker"], "model")
            # The Studio holds no model adapter. Case runs keep their own case broker, which
            # answers from recorded examples only (06-SPECS.md 4.2, rule 2).
            with pytest.raises(AttributeError):
                service._model_adapter  # noqa: B018
            run = _submit(service, release)
            assert run["status"] == "awaiting_review"
            receipt = _model_receipt(service, run)
            assert receipt["model"]["status"] == "candidate"
            saved = service.broker_client.receipt_for("lab", receipt["id"])
            assert saved["status"] == "ok" and saved["binding"]["run_id"] == run["id"]
            # The service's own log has a line for each call studio made, and no content.
            assert {line["binding"]["run_id"] for line in broker.log.lines} >= {run["id"]}
        finally:
            service.close()


def test_a_lost_connection_to_the_service_is_retried(tmp_path):
    _, app = _app()
    with TestClient(app) as client:
        send = _transport(client)
        lost = {"left": 2}

        def flaky(url, headers, body, seconds):
            if lost["left"]:
                lost["left"] -= 1
                raise Unreachable(False)
            return send(url, headers, body, seconds)

        remote = RemoteBroker(
            "https://broker.invalid", RULE.audience, lambda a: token(GOOD), transport=flaky
        )
        service, _ = _studio(tmp_path)
        try:
            service.broker = remote
            service.broker_client.broker = remote
            service.broker_client._sleep = lambda seconds: None
            draft, evidence = service.broker_client.generate(SUMMARY, dict(SUMMARY.example_input))
            assert draft is not None and evidence["status"] == "candidate"
        finally:
            service.close()


def test_the_service_needs_its_settings_and_builds_lane_7cs_validator_without_fetching(
    monkeypatch,
):
    settings = {
        "BROKER_ENTRA_TENANT_ID": RULE.tenant,
        "BROKER_AUDIENCE": RULE.audience,
        "BROKER_ALLOWED_CALLER": RULE.allowed_caller,
        "BROKER_MODEL_ADAPTER": "scripted",
    }
    for missing in settings:
        with pytest.raises(broker_service.SettingError, match=missing):
            broker_service.build({k: v for k, v in settings.items() if k != missing}, verify)
    assert broker_service.main([]) == 2  # This process has none of the settings.
    with pytest.raises(Exception, match="reserved"):
        broker_service.build({**settings, "BROKER_MODEL_ADAPTER": "azure"}, verify)
    # Lane 7H's production profile refuses the scripted model and a fixture source at start.
    for refused in (
        {"BROKER_PROFILE": "production"},
        {
            "BROKER_PROFILE": "production",
            "BROKER_MODEL_ADAPTER": "none",
            "BROKER_SOURCE_PRICING_ADAPTER": "fixture",
        },
        {"BROKER_PROFILE": "staging"},
    ):
        with pytest.raises(broker_service.SettingError):
            broker_service.build({**settings, **refused}, verify)
    broker, _ = broker_service.build(
        {**settings, "BROKER_PROFILE": "production", "BROKER_MODEL_ADAPTER": "none"}, verify
    )
    assert broker.profile == "production" and not broker.table.workspace_operations
    # Without an injected verifier the service builds lane 7C's validator for the tenant's
    # published keys, and fetches nothing until a token arrives.
    fetched: list[str] = []

    def published(settings_):
        def source():
            fetched.append(settings_.keys_url)
            return entra_token.parse_key_set(fx.key_set(PAIR))

        return source

    monkeypatch.setattr(entra_token, "published_keys", published)
    _, app = broker_service.build(settings)
    assert fetched == []
    with TestClient(app) as client:
        assert _remote(client).invoke(_call()).status == "ok"
        assert len(fetched) == 1 and fx.TENANT in fetched[0]


def test_studio_refuses_a_broker_address_it_cannot_use():
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config(entra(STUDIO_BROKER="https://broker.invalid"))
    assert error.value.code == "broker_unavailable"
    with pytest.raises(hosted.HostedConfigError):
        hosted.load_config(
            entra(STUDIO_BROKER="http://broker.invalid", STUDIO_BROKER_AUDIENCE="api://b")
        )
    hosted.load_config(
        entra(STUDIO_BROKER="https://broker.invalid", STUDIO_BROKER_AUDIENCE="api://b")
    )
    assert broker_remote.from_environment({}) is None


def test_only_a_listed_reason_code_crosses_the_service_wire():
    from workflow_studio_server.broker.wire import WireError, answer_from_json, answer_to_json
    from workflow_studio_server.interfaces.broker import REASON_CODES

    _, app = _app()
    with TestClient(app) as client:
        stale = _remote(client).invoke(_call(CASE, {"case_id": "CASE-STALE"}))
    assert stale.status == "refused" and stale.reason_code == "stale_source"
    body = answer_to_json(stale)
    assert set(body) == {"status", "output", "observation", "reason_code"}
    assert "26 hours" not in json.dumps(body)  # No words cross; studio chooses them.
    for code in ("an-upstream-secret-value", 7, "stale_source extra"):
        assert code not in REASON_CODES
        with pytest.raises(WireError):
            answer_from_json({**body, "reason_code": code})
    with pytest.raises(WireError):
        answer_from_json({**body, "reason": {"code": "stale_source", "message": "free text"}})
    ok = answer_to_json(_app()[0].invoke(_call()))
    with pytest.raises(WireError):
        answer_from_json({**ok, "reason_code": "stale_source"})


@pytest.mark.parametrize(
    ("operation", "inputs", "code", "words"),
    [
        (CASE, {"case_id": "CASE-STALE"}, "stale_source", "26 hours old"),
        (CASE, {"case_id": "CASE-9999"}, "case_unavailable", "Use CASE-1042"),
    ],
)
def test_a_named_source_failure_reaches_studio_with_studios_own_words_over_the_service(
    tmp_path, operation, inputs, code, words
):
    from workflow_studio_server.contracts import Denied

    _, app = _app()
    with TestClient(app) as client:
        service, _ = _studio(tmp_path)
        try:
            service.broker = service.broker_client.broker = _remote(client)
            with pytest.raises(Denied) as refused:
                service.invoke(operation, inputs)
            assert refused.value.code == code and words in refused.value.message
        finally:
            service.close()
