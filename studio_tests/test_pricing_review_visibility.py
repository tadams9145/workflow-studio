"""Pricing-view access follows the viewer's current Finance division grant."""

from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities, pricing_demo
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.security_fixtures import enroll_test_principal


def test_demo_review_read_and_list_require_current_finance_grant(tmp_path):
    s = Studio(tmp_path / "visibility.sqlite")
    try:
        demo_identities.seed_demo(s, "lab")
        spec = pricing_demo.workflow()
        revision = s.save("lab", spec, 0, actor="analyst")["revision"]
        qualify_pricing_draft(s, revision)
        release = s.publish("lab", spec.id, revision, actor="analyst")
        s.activate("lab", release["id"], actor="release-owner")
        with TestClient(create_app(s)) as client:
            enroll_test_principal(client, "requester")
            headers = {"x-studio-csrf": client.get("/api/session").json()["csrf"]}
            inputs = pricing_demo.fresh_input(s.clock())
            dossier = inputs["dossier"]
            assert client.put(
                f"/api/finance/cases/{dossier['acr_id']}",
                headers=headers,
                json={
                    "expected_generation": 0,
                    "request_key": "synthetic-case-key",
                    "dossier": dossier,
                },
            ).is_success
            response = client.post(
                "/api/submissions",
                headers=headers,
                json={
                    "release_id": release["id"],
                    "inputs": inputs,
                    "idempotency_key": "synthetic-run-key",
                },
            )
            assert response.status_code == 202
            assert s.work_next()
            inbox = client.get("/api/reviews").json()
            review_id = inbox[0]["packet"]["id"]
            assert client.get(f"/api/reviews/{review_id}").is_success
            s.put("finance_grant", "requester", "lab", {"divisions": [], "approval_levels": []})
            assert client.get("/api/reviews").json() == []
            assert client.get(f"/api/reviews/{review_id}").status_code == 403
    finally:
        s.close()
