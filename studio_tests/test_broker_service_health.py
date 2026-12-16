"""The broker service's one health check: liveness by default, readiness with ``?probe=ready``
(``06-SPECS.md`` 4.2 rule 7 and 6). Served in-process; nothing is called."""

from fastapi.testclient import TestClient
from workflow_studio_server.broker import service as broker_service

from studio_tests.test_broker_service import RULE, verify

SETTINGS = {
    "BROKER_ENTRA_TENANT_ID": RULE.tenant,
    "BROKER_AUDIENCE": RULE.audience,
    "BROKER_ALLOWED_CALLER": RULE.allowed_caller,
    "BROKER_MODEL_ADAPTER": "none",
}


def test_liveness_and_readiness_answer_apart_and_carry_no_data():
    _, app = broker_service.build(SETTINGS, verify)
    with TestClient(app) as client:
        live = client.get(broker_service.HEALTH_PATH)
        assert (live.status_code, live.json()) == (200, {"status": "ok"})
        ready = client.get(broker_service.HEALTH_PATH, params={"probe": "ready"})
        assert (ready.status_code, ready.content) == (200, b"")
        assert client.get(broker_service.HEALTH_PATH, params={"probe": "other"}).status_code == 404


def test_a_broker_that_is_not_ready_says_so_and_stays_live():
    broker, _ = broker_service.build(SETTINGS, verify)
    app = broker_service.create_broker_app(
        broker, broker_service.CallerGuard(RULE, verify), ready=lambda: False
    )
    with TestClient(app) as client:
        assert client.get(broker_service.HEALTH_PATH).status_code == 200
        not_ready = client.get(broker_service.HEALTH_PATH, params={"probe": "ready"})
        assert (not_ready.status_code, not_ready.content) == (503, b"")
