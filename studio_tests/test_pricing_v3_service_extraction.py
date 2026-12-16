"""Pricing review version 3: the broker service's extraction, certified on its own (lane 9B).

Through the Studio's own routes, with activation needing a certification record
(``STUDIO_CERTIFICATION=required``, the setting tests use for the production rule): a
version 3 workflow is built, its cases run and confirmed, and it is refused activation until a
release owner certifies version 3 itself; version 2's record does not count. Once active, its
requests are extracted through the broker service at ``EXTRACT_REF``, as one of the run's own
calls. A version 2 release in the same Studio keeps its in-process extraction digest and runs
through the service without extraction. The service is lane 7D's broker over synthetic data.
"""

from contextlib import ExitStack
from datetime import date

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities
from workflow_studio_server.api import create_app
from workflow_studio_server.broker.attachment_operations import EXTRACT_REF
from workflow_studio_server.pricing_v2 import admission, pack, real, remote
from workflow_studio_server.runtime import Studio

from studio_tests.test_pricing_v2_remote import WITH_DOCUMENT, SyntheticService, _remote


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CERTIFICATION", "required")
    with ExitStack() as stack:
        service = Studio(tmp_path / "v3.sqlite")
        stack.callback(service.close)
        demo_identities.seed_demo(service, "lab")
        admission.seed_local_scopes(service, "lab")
        app = create_app(service)

        def person(subject):
            client = stack.enter_context(TestClient(app))
            token, _ = app.state.sessions.mint("lab", subject)
            client.cookies.set("studio_session", token)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        yield service, person("analyst"), person("release-owner")


def _ok(response, what):
    assert response.status_code < 300, f"{what}: {response.status_code} {response.text}"
    return response.json()


def _released(analyst, workflow_id, version):
    _ok(
        analyst.post(
            "/api/workflow-types/pricing-review/workflows",
            params={"version": version},
            json={"id": workflow_id, "name": workflow_id, "optional": ["extract", "summarise"]},
        ),
        "create",
    )
    path = f"/api/workflows/{workflow_id}/cases"
    panel = _ok(analyst.get(path, params={"revision": 1}), "cases")
    tested = _ok(analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"]}), "run")
    assert all(row["passed"] for row in tested["run"]["results"]), tested["run"]["results"]
    _ok(
        analyst.post(
            f"{path}/confirm",
            json={
                "revision": 1,
                "results_digest": tested["run"]["results_digest"],
                "summary_digest": tested["summary"]["digest"],
            },
        ),
        "confirm",
    )
    return _ok(
        analyst.post(f"/api/workflows/{workflow_id}/publish", json={"revision": 1}), "publish"
    )


def _certify(owner, version):
    return owner.post(
        "/api/certifications",
        json={
            "type_id": "pricing-review",
            "version": version,
            "process_owner": "Synthetic process owner",
            "security_reviewer": "Synthetic security reviewer",
            "signed_on": date.today().isoformat(),
            "filed_at": "Synthetic local record, not a real certification",
        },
    )


def _document_check(run):
    """Case 28's AI-assisted check that the document's price differs from the request."""
    (check,) = [c for c in run["packet"]["checks"] if c["rule"] == "document.price-differs"]
    return check["status"]


# Case 30: another request in the requester's division with one text document. One source
# record has one open run, so version 2's request names a different record than version 3's.
OTHER_DOCUMENT = "SYN-ACR-d33da09a0a651f04b24b"


def _ai_checks(run):
    return {c["status"] for c in run["packet"]["checks"] if c["class"] == "ai-assisted"}


def _sent(service, admitter, workflow_id, key, request_id=WITH_DOCUMENT):
    answer = admission.submit(service, "lab", "requester", request_id, key, workflow_id)
    admission.process_pending(service, "lab", admitter)
    status = admission.status(service, "lab", "requester", answer["reference"])
    assert status["state"] == "admitted", status
    return service.get(admission.RUNS, status["run_id"], "lab")


def test_version_3_is_certified_on_its_own_and_extracts_through_the_service(studio):
    service, analyst, owner = studio
    v3 = _released(analyst, "pricing-v3-desk", 3)
    refused = owner.post(f"/api/releases/{v3['id']}/activate")
    assert refused.status_code == 409 and refused.json()["code"] == "certification_required"
    # Version 2's record is not version 3's.
    _ok(_certify(owner, 2), "certify version 2")
    refused = owner.post(f"/api/releases/{v3['id']}/activate")
    assert refused.status_code == 409 and refused.json()["code"] == "certification_required"
    _ok(_certify(owner, 3), "certify version 3")
    assert _ok(owner.post(f"/api/releases/{v3['id']}/activate"), "activate")["status"] == "active"

    v2 = _released(analyst, "pricing-v2-desk", 2)
    assert _ok(owner.post(f"/api/releases/{v2['id']}/activate"), "activate")["status"] == "active"

    client, _ = _remote(SyntheticService(real.mock_source()))
    admitter = remote.remote_admitter(service, client, profile="development")

    three = _sent(service, admitter, "pricing-v3-desk", "v3-1")
    assert three["version"] == 3 and three["packet"]["type"]["version"] == 3
    assert three["release"]["operations"][pack.EXTRACT] == EXTRACT_REF.digest
    extracted = [r for r in three["receipts"] if r["operation"] == EXTRACT_REF.id]
    assert len(extracted) == 1 and extracted[0]["status"] == "ok"
    assert _document_check(three) == "fired"

    two = _sent(service, admitter, "pricing-v2-desk", "v2-1", OTHER_DOCUMENT)
    assert two["version"] == 2 and two["packet"]["type"]["version"] == 2
    assert two["release"]["operations"][pack.EXTRACT] == pack.OPERATION_DIGESTS[pack.EXTRACT]
    assert not [r for r in two["receipts"] if r["operation"] == EXTRACT_REF.id]
    # Without an extraction its AI-assisted checks are not verified, which changes no route.
    assert _ai_checks(two) == {"not-verified"}


def test_version_2_keeps_its_in_process_extraction(studio):
    service, analyst, owner = studio
    _ok(_certify(owner, 2), "certify version 2")
    v2 = _released(analyst, "pricing-v2-local", 2)
    _ok(owner.post(f"/api/releases/{v2['id']}/activate"), "activate")
    run = _sent(service, admission.real_admitter(service), "pricing-v2-local", "local-1")
    assert run["version"] == 2 and _document_check(run) == "fired"
    assert not [r for r in run["receipts"] if r["operation"] == EXTRACT_REF.id]
