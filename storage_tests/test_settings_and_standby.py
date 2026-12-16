"""Opening the store from settings, and the standby's refusal of writes."""

from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from workflow_studio_server.standby import refuse_writes_on_standby
from workflow_studio_server.store import SQLiteStore
from workflow_studio_server.store.settings import StoreSettingError, open_store

from storage_tests.contract import KEY


def test_a_sqlite_url_opens_the_sqlite_store(tmp_path):
    store = open_store({"STUDIO_DATABASE_URL": f"sqlite:///{tmp_path / 's.sqlite'}"}, key=KEY)
    try:
        assert isinstance(store, SQLiteStore) and store.lease.held
    finally:
        store.close()


@pytest.mark.parametrize(
    ("environ", "setting"),
    [
        ({}, "STUDIO_DATABASE_URL"),
        ({"STUDIO_DATABASE_URL": "mysql://x@h/db"}, "STUDIO_DATABASE_URL"),
        ({"STUDIO_DATABASE_URL": "postgresql://u:secret@h/db"}, "STUDIO_DATABASE_URL"),
        (
            {"STUDIO_DATABASE_URL": "postgresql://u@h/db", "STUDIO_DATABASE_AUTH": "entra"},
            "STUDIO_DATABASE_AUTH",
        ),
        (
            {"STUDIO_DATABASE_URL": "sqlite:///x.sqlite", "STUDIO_DATABASE_AUTH": "entra"},
            "STUDIO_DATABASE_AUTH",
        ),
        (
            {"STUDIO_DATABASE_URL": "sqlite:///x.sqlite", "STUDIO_DATABASE_AUTH": "password"},
            "STUDIO_DATABASE_AUTH",
        ),
    ],
)
def test_a_wrong_setting_is_named_and_its_value_never_shown(environ, setting):
    with pytest.raises(StoreSettingError) as error:
        open_store(environ, key=KEY)
    assert error.value.setting == setting
    assert "secret" not in str(error.value)


@dataclass
class Lease:
    held: bool

    def retry_after_seconds(self) -> int:
        return 1


def _app(lease):
    app = FastAPI()
    app.middleware("http")(refuse_writes_on_standby(lease))

    @app.get("/api/items")
    def read():
        return {"ok": True}

    @app.post("/api/items")
    def write():
        return {"written": True}

    return app


def test_a_standby_serves_reads_and_refuses_every_write_with_a_retry_time():
    lease = Lease(held=False)
    with TestClient(_app(lease)) as client:
        assert client.get("/api/items").json() == {"ok": True}
        for method in ("post", "put", "patch", "delete"):
            refused = client.request(method.upper(), "/api/items")
            assert refused.status_code == 503
            assert refused.headers["Retry-After"] == "1"
            assert refused.json()["code"] == "not_writer"
        lease.held = True
        assert client.post("/api/items").json() == {"written": True}


def test_a_read_that_needs_a_change_on_a_standby_waits_for_the_writer():
    from workflow_studio_server.contracts import Denied

    lease = Lease(held=False)
    app = _app(lease)

    @app.get("/api/session")
    def session():
        raise Denied("not_writer", "This Studio is a standby. Try again shortly.", 503)

    with TestClient(app) as client:
        refused = client.get("/api/session")
        assert refused.status_code == 503 and refused.headers["Retry-After"] == "1"


# Normal hosted start-up picks the store from settings; SQLite stays the default.


def test_hosted_start_up_selects_the_store_from_its_settings(tmp_path):
    from workflow_studio_server import hosted

    default = hosted.load_config({})
    assert default.database is None and default.database_url is None
    sqlite = hosted.load_config({"STUDIO_DATABASE_URL": f"sqlite:///{tmp_path / 'a.sqlite'}"})
    assert sqlite.database == tmp_path / "a.sqlite" and sqlite.database_url is None
    legacy = hosted.load_config({"STUDIO_DATABASE": str(tmp_path / "b.sqlite")})
    assert legacy.database == tmp_path / "b.sqlite"
    postgres = hosted.load_config({"STUDIO_DATABASE_URL": "postgresql://db.example.test/studio"})
    assert postgres.database is None
    assert postgres.database_url == "postgresql://db.example.test/studio"
    service = hosted.open_service(sqlite, tmp_path)
    try:
        assert isinstance(service.store, SQLiteStore) and service.store.lease.held
    finally:
        service.close()


@pytest.mark.parametrize(
    ("environ", "code"),
    [
        (
            {"STUDIO_DATABASE_URL": "sqlite:///a", "STUDIO_DATABASE": "b"},
            "database_setting_conflict",
        ),
        ({"STUDIO_DATABASE_URL": "postgresql://u:secret@h/db"}, "invalid_database_url"),
        ({"STUDIO_DATABASE_URL": "mysql://h/db"}, "invalid_database_url"),
        (
            {"STUDIO_DATABASE_URL": "sqlite:///a", "STUDIO_DATABASE_AUTH": "entra"},
            "invalid_database_auth",
        ),
        ({"STUDIO_DATABASE_AUTH": "password"}, "invalid_database_auth"),
        (
            {"STUDIO_DATABASE_URL": "postgresql://h/db", "STUDIO_DATABASE_AUTH": "entra"},
            "database_auth_unavailable",
        ),
    ],
)
def test_hosted_start_up_names_a_wrong_database_setting(environ, code):
    from workflow_studio_server import hosted

    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config(environ)
    assert error.value.code == code and "secret" not in error.value.message
