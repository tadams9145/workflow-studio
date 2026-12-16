"""A draft remains downloadable while release exports require current activation."""

from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities, pricing_demo
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.security_fixtures import enroll_test_principal


def test_dossier_project_support_is_checked_only_after_release_status(tmp_path):
    studio = Studio(tmp_path / "exports.sqlite")
    try:
        demo_identities.seed_demo(studio, "lab")
        spec = pricing_demo.workflow()
        revision = studio.save("lab", spec, 0, actor="analyst")["revision"]
        qualify_pricing_draft(studio, revision)
        release = studio.publish("lab", spec.id, revision, actor="analyst")
        base = f"/api/releases/{release['id']}"
        with TestClient(create_app(studio)) as client:
            enroll_test_principal(client, "developer")
            supported = [
                base + suffix
                for suffix in ("/contract", "/integration", "/integration?language=python")
            ]
            unsupported = [
                base + "/integration?language=typescript",
                base + "/integration?language=python&profile=application",
                base + "/integration?language=typescript&profile=application",
            ]
            paths = supported + unsupported
            for path in paths:
                refused = client.get(path)
                assert refused.status_code == 409 and refused.json()["code"] == "release_inactive"
            studio.activate("lab", release["id"], actor="release-owner")
            for path in supported:
                assert client.get(path).is_success
            for path in unsupported:
                refused = client.get(path)
                assert refused.status_code == 409 and refused.json()["code"] == "unsupported_export"
                assert "pricing v2 or v3" in refused.json()["message"]
                assert "files" not in refused.json()
            studio.quarantine("lab", release["id"], actor="publisher")
            for path in paths:
                refused = client.get(path)
                assert refused.status_code == 409 and refused.json()["code"] == "release_inactive"
        with TestClient(create_app(studio)) as client:
            enroll_test_principal(client, "analyst")
            assert client.get(f"/api/workflows/{spec.id}/bundle").is_success
    finally:
        studio.close()
