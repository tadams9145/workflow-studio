"""7H startup and route checks. The tester continues to use the development profile."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import hosted, server
from workflow_studio_server.api import create_app
from workflow_studio_server.fixtures import template
from workflow_studio_server.runtime import Studio

PRODUCTION = {
    "STUDIO_PROFILE": "production",
    "STUDIO_SIGN_IN_MODE": "entra-token",
    "STUDIO_DATABASE_URL": "postgresql://database.example.test/studio",
    "STUDIO_DATABASE_AUTH": "entra",
    "STUDIO_BROKER": "https://broker.example.test",
    "STUDIO_TELEMETRY": "azure-monitor",
}


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("STUDIO_PROFILE", "unknown-profile"),
        ("STUDIO_SIGN_IN_MODE", "local"),
        ("STUDIO_SIGN_IN_MODE", "entra"),
        ("STUDIO_SIGN_IN_MODE", "entra-header"),
        ("STUDIO_DATABASE_URL", "sqlite:///studio.sqlite"),
        ("STUDIO_DATABASE_URL", "postgresql://user:private-value@database.example.test/studio"),
        ("STUDIO_DATABASE_URL", "postgresql://database.example.test/studio?password=private-value"),
        ("STUDIO_DATABASE_URL", "postgresql://bad:private-value/studio"),
        ("STUDIO_DATABASE_AUTH", "none"),
        ("STUDIO_BROKER", "inprocess"),
        ("STUDIO_BROKER", "https://user:private-value@broker.example.test"),
        ("STUDIO_TELEMETRY", "off"),
        ("STUDIO_ALLOW_UNCERTIFIED", "true"),
        ("STUDIO_ALLOW_ROLE_APPLICATIONS", "true"),
        ("STUDIO_ALLOW_ROLE_APPLICATIONS", "private-value"),
    ],
)
def test_production_hosted_start_rejects_unsafe_settings(setting, value):
    with pytest.raises(hosted.HostedConfigError, match=setting) as error:
        hosted.load_config({**PRODUCTION, setting: value})
    assert "private-value" not in str(error.value)


def test_production_cannot_fall_back_to_the_current_hosted_tester(monkeypatch):
    from workflow_studio_server.profiles import load_studio_profile

    assert load_studio_profile(PRODUCTION) == "production"

    def database_must_not_open(*_args, **_kwargs):
        pytest.fail("Startup attempted to open the tester workspace.")

    monkeypatch.setattr(hosted, "Studio", database_must_not_open)
    for key, value in PRODUCTION.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match="production_dependencies_unavailable"):
        hosted.main()


def test_local_server_refuses_production_before_opening_a_database(monkeypatch):
    # The loopback server never qualifies as the production service.
    monkeypatch.setenv("STUDIO_PROFILE", "production")
    with pytest.raises(server.DevServerError, match="STUDIO_PROFILE"):
        server.run_server(8821, Path("unused"), None)


@pytest.mark.parametrize(
    ("settings", "rejected"),
    [
        (
            {"BROKER_PROFILE": "production", "BROKER_MODEL_ADAPTER": "scripted"},
            "BROKER_MODEL_ADAPTER",
        ),
        ({"BROKER_MODEL_ADAPTER": "azure"}, "BROKER_MODEL_ADAPTER"),
        ({"BROKER_PROFILE": "production", "BROKER_MODEL_ADAPTER": "azure"}, "BROKER_MODEL_ADAPTER"),
        (
            {
                "BROKER_PROFILE": "production",
                "BROKER_MODEL_ADAPTER": "none",
                "BROKER_SOURCE_PRICING_ADAPTER": "fixture",
            },
            "BROKER_SOURCE_PRICING_ADAPTER",
        ),
        (
            {"BROKER_MODEL_ADAPTER": "none", "BROKER_SOURCE_PRICING_ADAPTER": "private-value"},
            "BROKER_SOURCE_PRICING_ADAPTER",
        ),
    ],
)
def test_broker_profile_rejects_unsafe_or_unknown_adapters(settings, rejected):
    from workflow_studio_server.profiles import ProfileError, load_broker_profile

    with pytest.raises(ProfileError, match=rejected) as error:
        load_broker_profile(settings)
    assert "private-value" not in str(error.value)


def test_broker_profile_accepts_production_safe_settings_also_used_in_test():
    from workflow_studio_server.profiles import load_broker_profile

    assert (
        load_broker_profile(
            {
                "BROKER_PROFILE": "production",
                "BROKER_MODEL_ADAPTER": "none",
                "BROKER_SOURCE_PRICING_ADAPTER": "http-contract",
                "BROKER_SOURCE_PRICING_DATA": "synthetic",
            }
        )
        == "production"
    )
    assert load_broker_profile({"BROKER_MODEL_ADAPTER": "scripted"}) == "development"


def test_production_api_excludes_local_routes_and_refuses_untyped_activation(tmp_path):
    service = Studio(tmp_path / "studio.sqlite")
    try:
        workflow_id = template().id
        draft = service.get("draft", workflow_id, "lab")
        release = service.publish("lab", workflow_id, draft["revision"])
        with pytest.raises(ValueError, match="STUDIO_PROFILE"):
            create_app(service, profile="production", boundary=hosted.load_config({}).boundary())
        app = create_app(service, profile="production")
        paths = {
            (route.path, method) for route in app.routes for method in getattr(route, "methods", ())
        }
        assert ("/api/session/identity", "POST") not in paths
        assert ("/api/runs", "POST") not in paths
        assert ("/api/runs", "GET") in paths
        assert ("/api/submissions", "POST") in paths
        assert not any(path.startswith("/api/pricing-review/v2/") for path, _ in paths)

        session_token, session = app.state.sessions.mint("lab", "publisher")
        with TestClient(app) as client:
            assert client.get("/api/session").status_code == 401
            client.cookies.set("studio_session", session_token)
            response = client.post(
                f"/api/releases/{release['id']}/activate",
                headers={"x-studio-csrf": session["csrf"]},
            )
        assert response.status_code == 409
        assert response.json()["code"] == "production_requires_type"
        assert service.get("release_governance", release["id"], "lab")["status"] == "published"
    finally:
        service.close()


def test_no_agent_to_agent_or_mcp_routes(tmp_path):
    (tmp_path / "index.html").write_text("<title>Synthetic Studio</title>")
    service = Studio(tmp_path / "studio.sqlite")
    try:
        apps = (
            create_app(service),
            hosted.create_hosted_app(
                hosted.load_config({}), service, ui_directory=tmp_path, worker=False
            ),
            create_app(service, profile="production"),
        )
        forbidden = re.compile(r"(?:a2a|agent[-_ ]?to[-_ ]?agent|agent[-_ ]?card|mcp)", re.I)
        for app in apps:
            assert not [
                (route.path, route.name)
                for route in app.routes
                if forbidden.search(route.path) or forbidden.search(route.name or "")
            ]
    finally:
        service.close()
