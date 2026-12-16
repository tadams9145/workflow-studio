"""AR-26 checks the signed SQLite envelope through the normal writer startup."""

import json

import pytest
from workflow_studio_server.contracts import Denied, encoded
from workflow_studio_server.interfaces.storage import KindShape
from workflow_studio_server.row_auth import as_ring
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store import SQLiteStore
from workflow_studio_server.store.testing import connection

KEY = bytes(range(32))
DATA_KIND = "synthetic_upgrade_example"
TEAM = "lab"


class ExampleShapes:
    def __init__(self, current: int = 2):
        self.current = current
        self.failing_value: int | None = None
        self.change_authority = False

    def of(self, kind: str) -> KindShape:
        if kind in {DATA_KIND, "release"}:
            return KindShape(self.current, 2)
        return KindShape()

    def upgrade(self, kind: str, shape: int, body: dict) -> dict:
        if kind == "release":
            # The stored envelope changes while the published authority digest stays valid.
            return {**body, "changed_example": True} if self.change_authority else body
        value = body["old_value"]
        if value == self.failing_value:
            raise RuntimeError("synthetic row upgrade failure")
        return {"value": value}


def studio_at(path, shapes=None):
    if shapes is None:
        return Studio(path, key_provider=lambda: KEY)
    store = SQLiteStore(path, key=as_ring(KEY), shapes=shapes)
    return Studio(store, key_provider=lambda: KEY)


def seed(path, count=1):
    s = studio_at(path)
    try:
        release = s.publish(TEAM, "service-brief", 1)["id"]
        for index in range(count):
            s.put(DATA_KIND, str(index), TEAM, {"old_value": index})
        return release, s.store.signed("release", release, TEAM)
    finally:
        s.close()


def upgrade_events(s):
    return [row for row in s.audit_chain.entries(TEAM) if row["kind"] == "row_upgrade"]


def test_writer_startup_rewrites_older_shapes_and_keeps_the_audit_binding(tmp_path):
    path = tmp_path / "studio.sqlite"
    release, signature = seed(path)
    assert signature is not None and signature[2] > 0
    s = studio_at(path, ExampleShapes())
    try:
        assert s.store.shape(DATA_KIND, "0", TEAM) == 2
        assert s.get(DATA_KIND, "0", TEAM) == {"value": 0}
        assert s.store.shape("release", release, TEAM) == 2
        assert s.store.signed("release", release, TEAM) == signature
        raw = (
            connection(s)
            .execute(
                "select body from documents where kind=? and id=? and team=?",
                (DATA_KIND, "0", TEAM),
            )
            .fetchone()[0]
        )
        assert json.loads(raw) == {"value": 0, "$shape": 2}
        started, ended = upgrade_events(s)
        assert [started["action"], ended["action"]] == ["start_upgrade", "end_upgrade"]
        assert started["target"] == ended["target"]
        assert s.audit_chain.verify(TEAM)["status"] == "ok"
    finally:
        s.close()

    restarted = studio_at(path, ExampleShapes())
    try:
        assert upgrade_events(restarted) == [started, ended]
    finally:
        restarted.close()


def test_failed_batch_rolls_back_and_startup_resumes_the_same_task(tmp_path):
    from workflow_studio_server.row_upgrade import rewrite

    path = tmp_path / "studio.sqlite"
    seed(path, count=5)
    shapes = ExampleShapes(current=1)
    s = studio_at(path, shapes)
    try:
        assert upgrade_events(s) == []
        shapes.current = 2
        shapes.failing_value = 2
        with pytest.raises(RuntimeError, match="synthetic row upgrade failure"):
            rewrite(s, shapes, batch_size=2)
        # The release and first sample committed together. Neither sample in the next
        # batch advanced, even though the first of those samples had a valid transform.
        shapes.failing_value = None
        assert [s.store.shape(DATA_KIND, str(index), TEAM) for index in range(5)] == [2, 1, 1, 1, 1]
        [started] = upgrade_events(s)
        assert started["action"] == "start_upgrade"
        progress = s.store.get("row_upgrade", "progress", "_store")
        assert progress["running"] and progress["rewritten"] == 2
        assert progress["task"] == started["target"]
    finally:
        s.close()

    resumed = studio_at(path, ExampleShapes())
    try:
        assert [resumed.store.shape(DATA_KIND, str(index), TEAM) for index in range(5)] == [2] * 5
        assert [resumed.get(DATA_KIND, str(index), TEAM) for index in range(5)] == [
            {"value": index} for index in range(5)
        ]
        first, ended = upgrade_events(resumed)
        assert first == started
        assert ended["action"] == "end_upgrade" and ended["target"] == started["target"]
        progress = resumed.store.get("row_upgrade", "progress", "_store")
        assert not progress["running"] and progress["rewritten"] == 6
    finally:
        resumed.close()


def test_a_standby_cannot_start_a_row_rewrite(tmp_path, monkeypatch):
    from workflow_studio_server.row_upgrade import rewrite

    s = studio_at(tmp_path / "studio.sqlite")
    try:
        monkeypatch.setattr(type(s.store.lease), "held", property(lambda _lease: False))
        assert rewrite(s, ExampleShapes()) == 0
        assert s.store.get("row_upgrade", "progress", "_store", required=False) is None
        assert upgrade_events(s) == []
    finally:
        s.close()


def test_a_rewrite_refuses_to_change_the_historical_authority_digest(tmp_path):
    from workflow_studio_server.row_upgrade import rewrite

    path = tmp_path / "studio.sqlite"
    release, _ = seed(path)
    shapes = ExampleShapes(current=1)
    s = studio_at(path, shapes)
    try:
        shapes.current = 2
        shapes.change_authority = True
        with pytest.raises(Denied, match="integrity_failed"):
            rewrite(s, shapes, batch_size=1)
        assert s.store.shape("release", release, TEAM) == 1
        assert upgrade_events(s) == []
    finally:
        s.close()


def test_sqlite_verifies_the_envelope_before_accepting_its_shape(tmp_path):
    path = tmp_path / "shapes.sqlite"
    ring = as_ring(KEY)
    future = SQLiteStore(path, key=ring, shapes=ExampleShapes())
    try:
        with future.write() as tx:
            tx.put(DATA_KIND, "one", TEAM, {"value": 1})
            with pytest.raises(Denied, match="body_refused"):
                tx.put(DATA_KIND, "forged", TEAM, {"$shape": 2, "value": 1})
        assert future.shape(DATA_KIND, "one", TEAM) == 2
    finally:
        future.close()

    old = SQLiteStore(path, key=ring)
    try:
        with pytest.raises(Denied, match="shape_unsupported"):
            old.get(DATA_KIND, "one", TEAM)
        connection(old).execute(
            "update documents set body=? where kind=? and id=?",
            (encoded({"value": 1, "$shape": 9}), DATA_KIND, "one"),
        )
        with pytest.raises(Denied, match="integrity_failed"):
            old.shape(DATA_KIND, "one", TEAM)
    finally:
        old.close()


def test_store_identity_stays_at_shape_one_outside_the_registry(tmp_path):
    from workflow_studio_server.store import IDENTITY

    class IdentityShape(ExampleShapes):
        def of(self, kind: str) -> KindShape:
            return KindShape(2, 2) if kind == IDENTITY[0] else KindShape()

    path = tmp_path / "identity-shape.sqlite"
    s = studio_at(path, IdentityShape())
    try:
        assert s.store.shape(*IDENTITY) == 1
        assert upgrade_events(s) == []
        identity = s.store.get(*IDENTITY)
    finally:
        s.close()

    old = SQLiteStore(path, key=as_ring(KEY))
    try:
        assert old.get(*IDENTITY) == identity
        assert old.shape(*IDENTITY) == 1
    finally:
        old.close()


def test_readable_next_shape_does_not_change_the_shape_a_reader_writes(tmp_path):
    path = tmp_path / "read-compatible.sqlite"
    ring = as_ring(KEY)
    newer = SQLiteStore(path, key=ring, shapes=ExampleShapes())
    try:
        with newer.write() as tx:
            tx.put(DATA_KIND, "newer", TEAM, {"value": 1})
    finally:
        newer.close()

    compatible = SQLiteStore(path, key=ring, shapes=ExampleShapes(current=1))
    try:
        assert compatible.get(DATA_KIND, "newer", TEAM) == {"value": 1}
        with compatible.write() as tx:
            tx.put(DATA_KIND, "older", TEAM, {"old_value": 2})
        assert compatible.shape(DATA_KIND, "newer", TEAM) == 2
        assert compatible.shape(DATA_KIND, "older", TEAM) == 1
    finally:
        compatible.close()
