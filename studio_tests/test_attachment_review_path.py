"""A real synthetic approval packet opened through the Studio HTTP routes."""

import hashlib

import httpx
from fastapi.testclient import TestClient
from workflow_studio_server import attachment_reviews, demo_identities, finance, pricing_demo
from workflow_studio_server.api import create_app
from workflow_studio_server.broker.attachments import AttachmentBroker
from workflow_studio_server.broker.source_http import HttpContractSource
from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.security_fixtures import enroll_test_principal


def test_entitled_download_is_bound_to_the_run_and_writes_only_an_access_record(tmp_path):
    source = SyntheticPricingSource()
    read_operations = []

    def capture(request):
        read_operations.append(request.url.path)
        return source(request)

    adapter = HttpContractSource(
        "http://localhost", "synthetic", transport=httpx.MockTransport(capture)
    )
    broker = AttachmentBroker(adapter, None)
    source_request = next(case.request for case in source.corpus.cases if case.request.attachments)
    manifest, _ = broker.manifest(source_request.acr_id, edition=source_request.edition)
    item = manifest[0]
    text = source.attachments[item.attachment_id].normalized_text.encode()
    service = Studio(tmp_path / "review.sqlite")
    try:
        demo_identities.seed_demo(service, "lab")
        spec = pricing_demo.workflow()
        revision = service.save("lab", spec, 0, actor="analyst")["revision"]
        qualify_pricing_draft(service, revision)
        release = service.publish("lab", spec.id, revision, actor="analyst")
        service.activate("lab", release["id"], actor="release-owner")
        with TestClient(create_app(service, attachment_broker=broker)) as client:
            enroll_test_principal(client, "requester")
            headers = {"x-studio-csrf": client.get("/api/session").json()["csrf"]}
            inputs = pricing_demo.fresh_input(service.clock())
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
            assert (
                client.post(
                    "/api/submissions",
                    headers=headers,
                    json={
                        "release_id": release["id"],
                        "inputs": inputs,
                        "idempotency_key": "synthetic-run-key",
                    },
                ).status_code
                == 202
            )
            assert service.work_next()
            packet = client.get("/api/reviews").json()[0]["packet"]
            attachment_reviews.bind_manifest(
                service,
                "lab",
                packet["run_id"],
                request_id=source_request.acr_id,
                edition=source_request.edition,
                division=finance.DIVISION,
                files=manifest,
            )
            path = f"/api/reviews/{packet['id']}/attachments"
            document_path = f"{path}/{item.attachment_id}"
            reads_before = len(read_operations)
            client.cookies.clear()
            enroll_test_principal(client, "analyst")
            assert client.get(document_path).status_code == 403
            client.cookies.clear()
            enroll_test_principal(client, "reviewer")
            assert client.get(f"{path}/belongs-to-another-request").status_code == 404
            assert len(read_operations) == reads_before
            assert client.get(path).json() == [info.model_dump() for info in manifest]
            response = client.get(document_path)
            assert response.status_code == 200
            assert response.content == text
            assert response.headers["content-disposition"].startswith("attachment;")
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            records = service.items(attachment_reviews.ACCESS, "lab")
            assert len(records) == 1
            assert records[0] == {
                "who": "reviewer",
                "kind": "attachment",
                "request_id": source_request.acr_id,
                "run_id": packet["run_id"],
                "at": records[0]["at"],
                # Which file was handed over, and the verified digest of its bytes (lane 9H).
                "attachment_id": item.attachment_id,
                "bytes_digest": hashlib.sha256(response.content).hexdigest(),
            }
            assert text not in (tmp_path / "review.sqlite").read_bytes()
            service.put(
                "finance_grant", "reviewer", "lab", {"divisions": [], "approval_levels": []}
            )
            assert client.get(document_path).status_code == 403
            assert len(service.items(attachment_reviews.ACCESS, "lab")) == 1
    finally:
        service.close()
