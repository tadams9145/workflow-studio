"""Container Apps job entry points, exercised with synthetic identity and storage."""

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from workflow_studio_server import platform_jobs as jobs
from workflow_studio_server.row_auth import KeyRing
from workflow_studio_server.store import entra, postgres

ROOT = Path(__file__).resolve().parents[2]
PROFILES = {
    "AZURE_CLIENT_ID": "test-identity",
    "STUDIO_DATABASE_AUTH": "entra",
    "STUDIO_DATABASE_URL": "postgresql://migrator@db.invalid/studio",
    "STUDIO_KEY_RING_VAULT_URI": "https://test-only.vault.azure.net/",
    "STUDIO_KEY_RING_SECRET_NAME": "studio-key-ring",
}


def test_migration_uses_dedicated_identity_and_checked_schema(monkeypatch):
    calls = []

    def provider(env, *, client_id):
        assert client_id == env["AZURE_CLIENT_ID"]
        return lambda audience: calls.append(audience) or entra.Token("synthetic", 1e20)

    def migrate(url, *, password):
        assert url == PROFILES["STUDIO_DATABASE_URL"] and password() == "synthetic"
        return postgres.SCHEMA_NUMBER

    monkeypatch.setattr(entra, "platform_fetch", provider)
    monkeypatch.setattr(jobs.migrations, "migrate", migrate)
    jobs.execute("migrate", PROFILES)
    assert calls == [entra.DATABASE_AUDIENCE]
    monkeypatch.setattr(jobs.migrations, "migrate", lambda *a, **kw: 0)
    with pytest.raises(ValueError):
        jobs.execute("migrate", PROFILES)


@pytest.mark.parametrize(
    "change",
    [
        {"STUDIO_DATABASE_AUTH": "none"},
        {"AZURE_CLIENT_ID": ""},
        {"STUDIO_DATABASE_URL": "sqlite:///test"},
        {"STUDIO_DATABASE_URL": "postgresql://db.invalid/test"},
    ],
)
def test_migration_requires_entra_and_named_role(change, monkeypatch):
    monkeypatch.setattr(
        jobs.migrations, "migrate", lambda *a, **kw: pytest.fail("migration started")
    )
    with pytest.raises((ValueError, postgres.StoreUnavailable)):
        jobs.execute("migrate", PROFILES | change)


def test_vault_bootstrap_replay_rotation_and_recheck():
    state = SimpleNamespace(version="a" * 32, value="uninitialized", writes=0, reads=0)

    def handle(req):
        assert (
            str(req.url)
            == "https://test-only.vault.azure.net/secrets/studio-key-ring?api-version=2025-07-01"
        )
        if req.method == "PUT":
            state.writes += 1
            state.version = ("b" if state.writes == 1 else "c") * 32
            state.value = json.loads(req.content)["value"]
        else:
            assert req.method == "GET"
            state.reads += 1
        return httpx.Response(
            200, json={"id": str(req.url).split("?")[0] + "/" + state.version, "value": state.value}
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        vault = jobs.Vault(PROFILES, client, lambda: "synthetic")
        jobs.update(vault, None)
        original = KeyRing.load(state.value)
        jobs.update(vault, None)
        assert state.writes == 1
        with pytest.raises(ValueError):
            jobs.update(vault, "a" * 32)
        jobs.update(vault, "b" * 32)
        second = KeyRing.load(state.value)
        assert (
            second.current != original.current
            and second.keys[original.current] == original.keys[original.current]
        )
        with pytest.raises(ValueError):
            vault.write(second.document(), replacing="b" * 32)
        assert state.writes == 2


@pytest.mark.parametrize(
    "change",
    [
        {"STUDIO_KEY_RING_VAULT_URI": "https://unrelated.invalid/"},
        {"STUDIO_KEY_RING_VAULT_URI": "http://test-only.vault.azure.net/"},
        {"STUDIO_KEY_RING_SECRET_NAME": "a/b"},
    ],
)
def test_invalid_job_configuration_refused_before_io(change):
    with httpx.Client() as client, pytest.raises(ValueError):
        jobs.Vault(PROFILES | change, client, lambda: pytest.fail("unexpected call"))


@pytest.mark.parametrize("status", [301, 403, 429, 500])
def test_unavailable_vault_never_initializes(status):
    def handle(req):
        assert req.method == "GET"
        return httpx.Response(status, headers={"Location": "https://unrelated.invalid/"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client, pytest.raises(ValueError):
        jobs.update(jobs.Vault(PROFILES, client, lambda: "synthetic"), None)


def test_failed_job_does_not_log_inputs(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise ValueError("synthetic-private-detail")

    monkeypatch.setattr(jobs, "execute", fail)
    assert jobs.main(["migrate"]) != 0
    output = capsys.readouterr()
    assert "synthetic-private-detail" not in output.err + output.out


def test_platform_job_wiring():
    app = (ROOT / "deploy/platform/applications.bicep").read_text()
    assert "workflow_studio_server.platform_jobs" in app
    assert "settingNames.keyRingSecretName" in app
    assert "'initialize'" in app and "'migrate'" in app
    settings = json.loads((ROOT / "deploy/platform/setting-names.json").read_text())
    assert settings["names"]["keyRingVaultUri"] == "STUDIO_KEY_RING_VAULT_URI"
    assert settings["names"]["keyRingSecretName"] == "STUDIO_KEY_RING_SECRET_NAME"


def test_runtime_requests_assigned_database_identity(monkeypatch):
    seen = []

    def identity(env, *, client_id):
        seen.append(client_id)
        return lambda audience: entra.Token("synthetic", 1e20)

    monkeypatch.setattr(entra, "platform_fetch", identity)
    assert entra.database_tokens(PROFILES)() == "synthetic"
    assert seen == [PROFILES["AZURE_CLIENT_ID"]]


def test_remote_database_uses_authenticated_tls(monkeypatch):
    import ssl
    import sys

    options = {}

    def connection(user, **kwargs):
        options.update(kwargs)
        return SimpleNamespace(run=lambda sql: None)

    native = SimpleNamespace(Connection=connection)
    monkeypatch.setitem(sys.modules, "pg8000", SimpleNamespace(native=native))
    monkeypatch.setitem(sys.modules, "pg8000.native", native)
    postgres.connect(postgres.parse_url(PROFILES["STUDIO_DATABASE_URL"]), lambda: "synthetic")
    context = options["ssl_context"]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
