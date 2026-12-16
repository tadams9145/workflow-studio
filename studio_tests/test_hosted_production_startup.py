"""The hosted production start-up (06-SPECS 11): what it needs, and what it refuses.

Every collaborator here is a synthetic contract double or a local SQLite store. Nothing reaches
a tenant, a database server, the broker, the monitoring service or an identity endpoint. These
tests prove the wiring; only an operator's run in a real environment proves the services.
"""

from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import hosted
from workflow_studio_server.contracts import Denied
from workflow_studio_server.entra_token import parse_key_set
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store import IDENTITY
from workflow_studio_server.store.audit import AnchorConflict
from workflow_studio_server.store.entra import DatabaseTokens

from studio_tests import entra_fixtures as fx

PUBLIC = "https://studio.example.test"
SECRET = "private-value-never-printed"
PRODUCTION = {
    "STUDIO_PROFILE": "production",
    "STUDIO_SIGN_IN_MODE": "entra-token",
    "STUDIO_LISTEN_HOST": "0.0.0.0",
    "STUDIO_PORT": "8000",
    "STUDIO_PUBLIC_BASE_URL": PUBLIC,
    "STUDIO_ENTRA_TENANT_ID": fx.TENANT,
    "STUDIO_ENTRA_API_AUDIENCE": fx.API,
    "STUDIO_ENTRA_API_SCOPE": fx.SCOPE,
    "STUDIO_ENTRA_SPA_CLIENT_ID": fx.API,
    "STUDIO_DATABASE_URL": "postgresql://database.example.test/studio",
    "STUDIO_DATABASE_AUTH": "entra",
    "STUDIO_BROKER": "https://broker.example.test",
    "STUDIO_BROKER_AUDIENCE": "api://broker.example.test",
    "STUDIO_TELEMETRY": "azure-monitor",
    "IDENTITY_ENDPOINT": "http://identity.example.test/token",
    "IDENTITY_HEADER": SECRET,
}


class Anchors:
    """A contract double of the monitoring service's anchor stream. It keeps nothing."""

    def __init__(self) -> None:
        self.closed = False
        self.store_id = ""

    def teams(self, store: str) -> list[str]:
        return []

    def after(self, store: str, team: str, sequence: int, limit: int = -1) -> list[Any]:
        return []

    def head(self, store: str, team: str) -> Any:
        return None

    def send(self, store: str, team: str, entry: Any, sent_at: str) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def components(opened: list[Anchors] | None = None) -> hosted.ProductionComponents:
    def anchors(_environ: Any, store_id: str) -> Anchors:
        stream = Anchors()
        stream.store_id = store_id
        if opened is not None:
            opened.append(stream)
        return stream

    return hosted.ProductionComponents(anchors=anchors)


# A build that registers no anchor stream, whatever the shipped build registers.
NO_ANCHORS = hosted.ProductionComponents()


def refused(environ: dict[str, str], parts: hosted.ProductionComponents = NO_ANCHORS) -> Any:
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config(environ, parts)
    assert SECRET not in str(error.value) and SECRET not in error.value.message
    return error.value


def test_without_an_anchor_stream_production_is_refused_and_names_it():
    error = refused(PRODUCTION, NO_ANCHORS)
    assert error.code == "production_dependencies_unavailable"
    assert "anchor stream in the monitoring service" in error.message
    assert "IDENTITY_ENDPOINT" not in error.message
    assert "STUDIO_BROKER_AUDIENCE" not in error.message


@pytest.mark.parametrize(
    ("unset", "named"),
    [
        (("IDENTITY_ENDPOINT",), "managed identity endpoint"),
        (("IDENTITY_HEADER",), "managed identity endpoint"),
        (("STUDIO_BROKER_AUDIENCE",), "STUDIO_BROKER_AUDIENCE"),
    ],
)
def test_each_missing_production_dependency_is_named(unset, named):
    environ = {k: v for k, v in PRODUCTION.items() if k not in unset}
    error = refused(environ, components())
    assert error.code == "production_dependencies_unavailable"
    assert named in error.message
    assert "anchor stream" not in error.message


def test_a_local_anchor_journal_is_refused_in_production(tmp_path):
    error = refused({**PRODUCTION, "STUDIO_AUDIT_ANCHOR_FILE": str(tmp_path / "a")}, components())
    assert error.code == "invalid_profile_setting"
    assert "STUDIO_AUDIT_ANCHOR_FILE" in error.message


def test_unsafe_production_settings_are_still_refused_before_the_components():
    for setting, value in [
        ("STUDIO_SIGN_IN_MODE", "entra"),
        ("STUDIO_DATABASE_AUTH", "none"),
        ("STUDIO_BROKER", "inprocess"),
        ("STUDIO_TELEMETRY", "off"),
        ("STUDIO_ALLOW_UNCERTIFIED", "true"),
    ]:
        error = refused({**PRODUCTION, setting: value}, components())
        assert error.code == "invalid_profile_setting" and setting in error.message


def test_with_every_component_present_production_settings_load_as_production():
    parts = components()
    config = hosted.load_config(PRODUCTION, parts)
    assert config.profile == "production"
    assert config.production_anchors is parts.anchors
    assert config.sign_in_mode == "entra-token" and config.token is not None
    assert (config.database_url, config.database_auth) == (
        PRODUCTION["STUDIO_DATABASE_URL"],
        "entra",
    )
    assert config.telemetry == "azure-monitor" and config.audit_anchor_file is None


def test_development_keeps_its_own_start_and_never_takes_production_parts():
    config = hosted.load_config({}, components())
    assert config.profile == "development" and config.production_anchors is None
    assert hosted.load_config({}).profile == "development"


class Store:
    """A contract double of the PostgreSQL store's constructor. It opens nothing."""

    made: list[dict[str, Any]] = []
    instances: list["Store"] = []

    def __init__(self, url: str, **options: Any) -> None:
        Store.made.append({"url": url, **options})
        Store.instances.append(self)
        self.closed = False

    def get(self, kind: str, key: str, team: str, required: bool = True) -> dict[str, Any]:
        assert (kind, key, team) == IDENTITY
        return {"id": "synthetic-store-1"}

    def close(self) -> None:
        self.closed = True


def test_open_service_hands_production_its_anchor_stream_and_no_local_parts(monkeypatch):
    from workflow_studio_server.store import postgres

    opened: list[Anchors] = []
    config = hosted.load_config(PRODUCTION, components(opened))
    made: list[dict[str, Any]] = []
    monkeypatch.setattr(postgres, "PostgresStore", Store)
    monkeypatch.setattr(hosted, "Studio", lambda store, **options: made.append(options) or store)
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", "ab" * 32)
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)
    Store.made.clear()

    store = hosted.open_service(config, Path("unused"), PRODUCTION)

    assert isinstance(store, Store)
    (built,) = Store.made
    assert built["anchor_file"] is None
    assert isinstance(built["password"], DatabaseTokens)
    (options,) = made
    assert options["anchors"] is opened[0]
    assert opened[0].store_id == "synthetic-store-1"  # bound to the database it guards
    assert options["fixtures"] is False
    assert options["model_adapter"] is None  # with the broker a service, studio holds no model
    assert options["broker_factory"] is not None


def test_a_failed_anchor_stream_closes_the_store_and_starts_nothing(monkeypatch):
    from workflow_studio_server.store import postgres

    def broken(_environ: Any, _store_id: str) -> Anchors:
        raise RuntimeError("monitoring unreachable")

    config = hosted.load_config(PRODUCTION, hosted.ProductionComponents(anchors=broken))
    monkeypatch.setattr(postgres, "PostgresStore", Store)
    monkeypatch.setattr(hosted, "Studio", lambda *_a, **_k: pytest.fail("Studio was started"))
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", "ab" * 32)
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)
    Store.made.clear()
    Store.instances.clear()
    with pytest.raises(RuntimeError):
        hosted.open_service(config, Path("unused"), PRODUCTION)
    (store,) = Store.instances
    assert store.closed


def test_open_service_never_starts_production_from_an_incomplete_config(monkeypatch):
    config = hosted.load_config(PRODUCTION, components())
    monkeypatch.setattr(hosted, "Studio", lambda *_a, **_k: pytest.fail("Studio was started"))
    from dataclasses import replace

    from workflow_studio_server.store.postgres import StoreUnavailable

    for broken in (
        replace(config, production_anchors=None),
        replace(config, database_auth="none"),
        replace(config, database_url=None),
        replace(config, sign_in_mode="entra"),
    ):
        with pytest.raises(StoreUnavailable):
            hosted.open_service(broken, Path("unused"), PRODUCTION)


def test_the_production_app_serves_the_production_profile(tmp_path):
    """The served API is the production one: token sign-in, no local or synchronous routes,
    and calling applications and blocks present."""
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    config = hosted.load_config(PRODUCTION, components())
    with ExitStack() as stack:
        # A local store stands in for PostgreSQL; the store contract is the same.
        service = Studio(tmp_path / "production.sqlite", fixtures=False)
        stack.callback(service.close)
        app = hosted.create_hosted_app(
            config,
            service,
            ui_directory=ui,
            worker=False,
            signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
        )
        paths = {(r.path, m) for r in app.routes for m in getattr(r, "methods", ()) or ()}
        assert ("/api/session/identity", "POST") not in paths
        assert ("/api/runs", "POST") not in paths
        assert ("/api/submissions", "POST") in paths
        assert ("/api/access/applications", "GET") in paths
        assert ("/api/access/blocks", "GET") in paths
        client = stack.enter_context(TestClient(app, base_url=PUBLIC))
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/session").status_code == 401


def test_main_refuses_production_without_an_anchor_stream_before_opening_anything(monkeypatch):
    monkeypatch.setattr(hosted, "BUILT", NO_ANCHORS)
    monkeypatch.setattr(hosted, "open_service", lambda *_a, **_k: pytest.fail("store opened"))
    for key, value in PRODUCTION.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit) as stopped:
        hosted.main()
    assert str(stopped.value).startswith("production_dependencies_unavailable:")
    assert SECRET not in str(stopped.value)


def test_the_profile_reaches_the_api_so_activation_is_decided_under_it(tmp_path, monkeypatch):
    seen: list[str] = []
    real = hosted.create_app

    def create_app(*args: Any, **options: Any) -> Any:
        seen.append(options["profile"])
        return real(*args, **options)

    monkeypatch.setattr(hosted, "create_app", create_app)
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    keys = lambda: parse_key_set(fx.key_set(fx.key_pair()))  # noqa: E731
    with ExitStack() as stack:
        for name, environ, parts in (
            ("production", PRODUCTION, components()),
            ("development", {}, hosted.BUILT),
        ):
            service = Studio(tmp_path / f"{name}.sqlite", fixtures=name == "development")
            stack.callback(service.close)
            config = hosted.load_config(environ, parts)
            hosted.create_hosted_app(
                config, service, ui_directory=ui, worker=False, signing_keys=keys
            )
    assert seen == ["production", "development"]


def conflicting(_environ: Any, _store_id: str) -> Anchors:
    raise AnchorConflict("The stream holds another database's anchors.")


def production_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", "ab" * 32)
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)


def test_a_stream_bound_to_another_database_is_an_integrity_refusal(monkeypatch):
    from workflow_studio_server.store import postgres

    config = hosted.load_config(PRODUCTION, hosted.ProductionComponents(anchors=conflicting))
    monkeypatch.setattr(postgres, "PostgresStore", Store)
    monkeypatch.setattr(hosted, "Studio", lambda *_a, **_k: pytest.fail("Studio was started"))
    production_key(monkeypatch)
    Store.instances.clear()
    with pytest.raises(Denied) as refused:
        hosted.open_service(config, Path("unused"), PRODUCTION)
    assert refused.value.code == "integrity_failed"
    (store,) = Store.instances
    assert store.closed


def test_main_names_an_anchor_conflict_and_starts_nothing(monkeypatch):
    from workflow_studio_server.store import postgres

    config = hosted.load_config(PRODUCTION, hosted.ProductionComponents(anchors=conflicting))
    monkeypatch.setattr(hosted, "load_config", lambda _environ: config)
    monkeypatch.setattr(postgres, "PostgresStore", Store)
    monkeypatch.setattr(hosted, "serve", lambda *_a, **_k: pytest.fail("served"))
    # The optional server package is imported before the store opens; it is never run here.
    import sys
    import types

    monkeypatch.setitem(sys.modules, "uvicorn", types.ModuleType("uvicorn"))
    for key, value in PRODUCTION.items():
        monkeypatch.setenv(key, value)
    production_key(monkeypatch)
    with pytest.raises(SystemExit) as stopped:
        hosted.main()
    assert str(stopped.value) == "integrity_failed: The database does not match its audit anchors."


def test_the_components_a_build_registers_are_read_at_each_start(monkeypatch):
    parts = components()
    monkeypatch.setattr(hosted, "BUILT", parts)
    assert hosted.load_config(PRODUCTION).production_anchors is parts.anchors
    monkeypatch.setattr(hosted, "BUILT", NO_ANCHORS)
    assert refused(PRODUCTION).code == "production_dependencies_unavailable"
