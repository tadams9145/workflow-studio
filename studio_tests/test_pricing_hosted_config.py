"""Hosted entry point configuration (item 11). No sockets: uvicorn is replaced in-process."""

import sys
import types

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import hosted
from workflow_studio_server.runtime import Studio

PUBLIC = "https://studio.example.test"


def entra(**overrides):
    return {
        "STUDIO_SIGN_IN_MODE": "entra",
        "STUDIO_LISTEN_HOST": "0.0.0.0",
        "STUDIO_PORT": "8000",
        "STUDIO_PUBLIC_BASE_URL": PUBLIC,
        **overrides,
    }


def test_defaults_match_the_local_studio():
    config = hosted.load_config({})
    assert config.sign_in_mode == "local"
    assert (config.listen_host, config.port) == ("127.0.0.1", 8787)
    assert config.allowed_hosts == ("127.0.0.1", "localhost")
    assert config.public_origin == "http://127.0.0.1:8787"
    assert config.database is None and config.model_adapter == "scripted"
    assert not config.secure_cookies


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.0.0.4", "studio.example.test"])
def test_local_sign_in_refuses_any_address_but_this_machine(host):
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config({"STUDIO_LISTEN_HOST": host})
    assert error.value.code == "local_requires_loopback"


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_local_sign_in_accepts_loopback(host):
    assert hosted.load_config({"STUDIO_LISTEN_HOST": host}).listen_host == host


def test_entra_configuration_uses_the_public_origin_and_secure_cookies(tmp_path):
    config = hosted.load_config(
        entra(
            STUDIO_DATABASE=str(tmp_path / "s.sqlite"), STUDIO_ALLOWED_HOSTS="studio.example.test"
        )
    )
    assert config.sign_in_mode == "entra" and config.secure_cookies
    assert config.public_origin == PUBLIC and config.allowed_hosts == ("studio.example.test",)
    assert config.database == tmp_path / "s.sqlite" and config.port == 8000
    # Allowed hosts default to the public base URL's host.
    assert hosted.load_config(entra()).allowed_hosts == ("studio.example.test",)


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"STUDIO_SIGN_IN_MODE": "fixture"}, "invalid_sign_in_mode"),
        ({"STUDIO_PORT": "80"}, "invalid_port"),
        ({"STUDIO_PORT": "eighty"}, "invalid_port"),
        ({"STUDIO_PUBLIC_BASE_URL": "http://studio.example.test"}, "public_base_url_required"),
        ({"STUDIO_PUBLIC_BASE_URL": "https://studio.example.test/app"}, "public_base_url_required"),
        ({"STUDIO_PUBLIC_BASE_URL": ""}, "public_base_url_required"),
        ({"STUDIO_ALLOWED_HOSTS": "other.example.test"}, "public_host_not_allowed"),
        ({"STUDIO_ALLOWED_HOSTS": "*"}, "invalid_allowed_hosts"),
        ({"BROKER_MODEL_ADAPTER": "azure-live"}, "model_adapter_unavailable"),
        # The subscription-hosted value is reserved (AR-08), and the old name is not kept.
        ({"BROKER_MODEL_ADAPTER": "azure"}, "model_adapter_unavailable"),
        ({"STUDIO_MODEL_ADAPTER": "scripted"}, "model_adapter_unavailable"),
        ({"BROKER_MODEL_ADAPTER": "gateway"}, "model_adapter_unavailable"),
    ],
)
def test_invalid_hosted_configuration_is_refused(overrides, code):
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config(entra(**overrides))
    assert error.value.code == code


def _ui(tmp_path):
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    (ui / "assets" / "app.js").write_text("console.log('synthetic')")
    return ui


def test_main_serves_one_process_and_prints_no_access_code(tmp_path, monkeypatch, capsys):
    calls = []
    fake = types.ModuleType("uvicorn")

    def run(app, **options):
        calls.append(options)
        with TestClient(app, base_url=PUBLIC) as client:
            assert client.get("/healthz").status_code == 200

    fake.run = run
    monkeypatch.setitem(sys.modules, "uvicorn", fake)
    for key, value in entra(STUDIO_DATABASE=str(tmp_path / "hosted.sqlite")).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("STUDIO_UI_DIRECTORY", str(_ui(tmp_path)))
    hosted.main()
    assert calls == [
        {
            "host": "0.0.0.0",
            "port": 8000,
            "workers": 1,
            "proxy_headers": False,
            "server_header": False,
            "access_log": False,
        }
    ]
    out = capsys.readouterr()
    assert "access code" not in (out.out + out.err).lower()
    # The database is released after the server returns.
    Studio(tmp_path / "hosted.sqlite").close()


def test_hosted_start_seeds_approved_parts_without_publishing(tmp_path):
    config = hosted.load_config(entra())
    service = Studio(tmp_path / "seed.sqlite")
    try:
        app = hosted.create_hosted_app(config, service, ui_directory=_ui(tmp_path), worker=False)
        from workflow_studio_server import pricing_demo

        for part in pricing_demo.operations():
            assert service.get("operation", part.id, "lab")["status"] == "approved"
        assert not service.items("release", "lab")
        assert service.get("draft", pricing_demo.WORKFLOW_ID, "lab", required=False) is None
        with TestClient(app, base_url=PUBLIC) as client:
            health = client.get("/healthz")
            assert health.status_code == 200 and health.content == b""
            assert "set-cookie" not in health.headers
    finally:
        service.close()


def test_local_hosted_mode_has_no_fixture_sign_in(tmp_path):
    config = hosted.load_config({})
    service = Studio(tmp_path / "local.sqlite")
    try:
        app = hosted.create_hosted_app(config, service, ui_directory=_ui(tmp_path), worker=False)
        with TestClient(app, base_url="http://127.0.0.1:8787") as client:
            session = client.get("/api/session").json()
            assert session["sign_in_mode"] == "local" and not session["fixture_sign_in"]
            assert session["permissions"] == [] and session["roles"] == []
            client.headers["x-studio-csrf"] = session["csrf"]
            code = client.post("/api/session/identity", json={"access_code": "x" * 32})
            assert code.status_code == 403
            assert client.get("/").text.startswith("<!doctype html>")
            assert client.get("/assets/app.js").status_code == 200
            assert client.get("/api/not-a-route").status_code == 404
            assert client.get("/..%2f..%2fsecret").status_code == 403
            probe = client.get("/healthz", headers={"host": "evil.example.test"})
            assert probe.status_code == 200
            assert client.get("/", headers={"host": "evil.example.test"}).status_code == 403
    finally:
        service.close()
