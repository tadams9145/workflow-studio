"""New pricing review version 2 requests need an active release of an offered version 2 type.

The owner's decision of 11 December 2026: enforce now and fail closed. While version 2 is not
an offered type, the real lookup refuses every new request before anything is written.
"""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied
from workflow_studio_server.interfaces.admission import REQUEST_NOT_AVAILABLE
from workflow_studio_server.pricing_v2 import admission, releases
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
IN_SCOPE = CORPUS.cases[0].request.acr_id
ROOT = "/api/pricing-review/v2"


@pytest.fixture
def studio(tmp_path):
    service = Studio(tmp_path / "gate.sqlite")
    demo_identities.seed_demo(service, "lab")
    admission.seed_local_scopes(service, "lab")
    yield service
    service.close()


def test_the_real_lookup_refuses_a_workflow_with_no_active_version_2_release(studio):
    assert releases.v2_type_pin() is not None
    with pytest.raises(Denied) as refused:
        releases.resolve(studio, "lab", "pricing-review-v2-local")
    assert refused.value.code == "release_inactive"
    assert releases.active_workflows(studio, "lab") == []
    with pytest.raises(Denied):
        admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", "pricing-review-v2-local")
    assert studio.items(admission.PENDING, "lab") == []
    assert studio.items(admission.SENT, "lab") == []


def test_through_http_nothing_is_written_and_no_workflow_is_offered(tmp_path):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "gate-http.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        client = stack.enter_context(TestClient(create_app(studio)))
        enroll_test_principal(client, "requester")
        client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
        refused = client.post(
            f"{ROOT}/requests",
            json={"workflow_id": "pricing-review-v2-local", "request_id": IN_SCOPE, "key": "k"},
        )
        assert refused.status_code == 409 and refused.json()["code"] == "release_inactive"
        assert client.get(f"{ROOT}/workflows").json() == []
        assert client.get(f"{ROOT}/requests").json() == []
        missing = client.post(f"{ROOT}/requests", json={"request_id": IN_SCOPE, "key": "k2"})
        assert missing.status_code == 422


def test_a_replay_keeps_its_reference_after_suspension_and_new_work_is_refused(studio, monkeypatch):
    stand_in = active_release(monkeypatch)
    first = admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", WORKFLOW)
    stand_in.suspend()
    again = admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", WORKFLOW)
    assert again == first
    with pytest.raises(Denied) as refused:
        admission.submit(studio, "lab", "requester", IN_SCOPE, "k2", WORKFLOW)
    assert refused.value.code == "release_inactive" and "suspended" in refused.value.message
    # The request sent before the suspension is not admitted once its release is not active.
    admission.process_pending(studio, "lab", admission.local_admitter(studio))
    status = admission.status(studio, "lab", "requester", first["reference"])
    assert (status["state"], status["code"]) == ("refused", REQUEST_NOT_AVAILABLE)
    assert admission.runs(studio, "lab") == []


def test_a_workflow_with_no_release_is_refused_by_name(studio, monkeypatch):
    active_release(monkeypatch)
    with pytest.raises(Denied) as refused:
        admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", "another-workflow")
    assert refused.value.code == "release_inactive"
    assert "another-workflow" in refused.value.message


def test_an_admitted_run_records_its_release_and_pins(studio, monkeypatch):
    stand_in = active_release(monkeypatch)
    answer = admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", WORKFLOW)
    admission.process_pending(studio, "lab", admission.local_admitter(studio))
    run_id = admission.status(studio, "lab", "requester", answer["reference"])["run_id"]
    run = studio.get(admission.RUNS, run_id, "lab")
    assert run["release"] == stand_in.release
    assert set(run["release"]) == {
        "release_id",
        "release_digest",
        "workflow_id",
        "type_pin",
        "guideline",
        "nodes",
    }
