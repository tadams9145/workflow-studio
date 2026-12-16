"""Historical writer takeover, backwards clocks and incompatible executor refusals."""

from types import SimpleNamespace

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.base import id as native_id
from workflow_studio_server import checkpoint_lifecycle, graph
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.row_auth import as_ring
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store import SQLiteStore

from scripts.write_checkpoint_fixtures import Stop, fixture_key
from studio_tests import test_checkpoint_fixtures as historical
from studio_tests import test_checkpoint_lifecycle as lifecycle

studio = lifecycle.studio
saver = lifecycle.saver


def _old_set(tmp_path, stage):
    kept = next(path for path in historical.SETS if "-layout2-executor1-" in path.name)
    row = next(r for r in historical._manifest(kept)["runs"] if r["waits"] == stage)
    database, _ = historical.restore_files(tmp_path, kept, row)
    return database, kept, row


def test_decided_checkpoint_survives_a_new_writer_two_seconds_behind(tmp_path, monkeypatch):
    database, kept, row = _old_set(tmp_path, "decided")
    s = Studio(database, key_provider=fixture_key)
    try:
        head = s.get("checkpoint_head", row["id"], "lab")["id"]
        time_ns = (native_id.UUID(head).time - 0x01B21DD213814000) * 100 - 2_000_000_000
        # A fresh process has no memory of the previous writer's UUID generation.
        monkeypatch.setattr(native_id, "_last_v6_timestamp", None)
        monkeypatch.setattr(native_id, "time", SimpleNamespace(time_ns=lambda: time_ns))
        assert str(native_id.uuid6()) < head
        historical.replay(s, kept, row)
    finally:
        s.close()


def _put(saver, config, key):
    return saver.put(config, {**empty_checkpoint(), "id": key}, {"step": len(key)}, {})


def test_history_and_exclusive_cursors_use_ancestry_across_a_clock_change(saver):
    initial = lifecycle.config(saver.run_id)
    first = _put(saver, initial, "c")
    second = _put(saver, first, "aa")
    third = _put(saver, second, "bbb")
    assert [item.config for item in saver.list(None)] == [third, second, first]
    assert [item.config for item in saver.list(None, before=second)] == [first]
    assert [item.config for item in saver.list(first, before=second)] == [first]
    assert list(saver.list(second, before=first)) == []
    assert list(saver.list(second, before=second)) == []
    assert [item.config for item in saver.list(None, before=third, filter={"step": 1})] == [first]
    with pytest.raises(Denied, match="checkpoint_integrity"):
        _put(saver, first, "dddd")
    with pytest.raises(Denied, match="checkpoint_integrity"):
        list(saver.list(None, before=saver._config("missing")))
    assert saver.get_tuple(initial).config == third


def test_append_verifies_the_signed_head_record_and_history_rejects_cycles(saver):
    s, run_id = saver.service, saver.run_id
    first = _put(saver, lifecycle.config(run_id), "a")
    second = _put(saver, first, "b")
    older = s.store.get_checkpoint("lab", run_id, "a")
    s.store.put_checkpoint("lab", run_id, "a", {**older, "parent": "b"})
    with pytest.raises(Denied, match="checkpoint_integrity"):
        list(saver.list(None))
    newer = s.store.get_checkpoint("lab", run_id, "b")
    s.store.put_checkpoint("lab", run_id, "b", {**newer, "release_digest": "wrong"})
    with pytest.raises(Denied, match="checkpoint_integrity"):
        _put(saver, second, "c")
    assert s.get("checkpoint_head", run_id, "lab") == {"id": "b"}


def test_a_historical_terminal_run_is_cleaned_without_rewriting_evidence(tmp_path):
    database, _, row = _old_set(tmp_path, "post-flush")
    run_id = row["id"]
    store = SQLiteStore(database, key=as_ring(fixture_key()))
    try:
        with store.write() as tx:
            body, _, sequence = store.signed("run", run_id, "lab")
            del body["_execution"]["checkpoint"]
            tx.put("run", run_id, "lab", body, sequence=sequence)
            tx.delete("checkpoint_cleanup", digest(["lab", run_id]), "_store")
        original = store.signed("run", run_id, "lab")
        reviews = {key: store.signed("review", key, "lab") for key in store.keys("review", "lab")}
        assert reviews and store.checkpoint_ids("lab", run_id)
    finally:
        store.close()
    for _ in range(2):
        s = Studio(database, key_provider=fixture_key)
        try:
            lifecycle.assert_removed(s, run_id)
            assert s.store.signed("run", run_id, "lab") == original
            assert all(s.store.signed("review", k, "lab") == v for k, v in reviews.items())
            assert _audit(s, "lab") == ["start_upgrade", "end_upgrade"]
            assert s.audit_chain.verify("lab", cache=False)["status"] == "ok"
        finally:
            s.close()


def _audit(s, team):
    return [
        row["action"]
        for row in reversed(s.items("security_audit", team))
        if row["kind"] == "checkpoint_backfill"
    ]


def _old_blocked(s, n, team):
    key = f"run_{n:024x}"
    run = {
        "team": team,
        "id": key,
        "status": "blocked",
        "release_digest": "a" * 64,
        "_execution": {"version": 1, "epoch": 1},
    }
    with s.store.write() as tx:
        tx.put("run", key, team, run)
        tx.put("checkpoint_head", key, team, {"id": "old"})
        s.store.put_checkpoint(
            team,
            key,
            "old",
            {
                "run_id": key,
                "release_digest": run["release_digest"],
                "checkpoint": {"id": "old"},
                "metadata": {},
                "parent": None,
                "writes": [],
            },
        )
        tx.delete("checkpoint_cleanup", digest([team, key]), "_store")
    return key


def test_backfill_is_bounded_audited_and_retryable_across_workspace_and_lease_changes(
    studio, tmp_path, monkeypatch
):
    s = studio
    with s.store.write():
        rows = [
            (_old_blocked(s, n, "lab" if n % 2 else "other"), "lab" if n % 2 else "other")
            for n in range(56)
        ]
    s.close()
    database = tmp_path / "checkpoints.sqlite"
    s = Studio(database, key_provider=fixture_key)
    try:
        left = [(key, team) for key, team in rows if s.store.checkpoint_ids(team, key)]
        assert 0 < len(left) < len(rows)
        assert len(rows) - len(left) <= 50
        for team in {"lab", "other"}:
            assert _audit(s, team) == ["start_upgrade", "end_upgrade"]
        with monkeypatch.context() as patch:
            patch.setattr(type(s.store.lease), "held", property(lambda _: False))
            assert not checkpoint_lifecycle.drain(s)
            assert all(s.store.checkpoint_ids(team, key) for key, team in left)

        def interrupt(stage, *_):
            if stage == "checkpoint_backfill_queued":
                raise Stop(stage)

        s._boundary = interrupt
        with pytest.raises(Stop, match="checkpoint_backfill_queued"):
            checkpoint_lifecycle.drain(s)
        assert all(s.store.checkpoint_ids(team, key) for key, team in left)
        assert not s.keys("checkpoint_cleanup", "_store")
    finally:
        s.close()
    s = Studio(database, key_provider=fixture_key)
    try:
        for _ in range(5):
            if not checkpoint_lifecycle.drain(s):
                break
        assert not any(s.store.checkpoint_ids(team, key) for key, team in rows)
        for team in {"lab", "other"}:
            assert _audit(s, team) == ["start_upgrade", "end_upgrade"] * 2
            assert s.audit_chain.verify(team, cache=False)["status"] == "ok"
    finally:
        s.close()


@pytest.mark.parametrize(
    ("field", "value"),
    [("version", 999), ("layout", 999), ("executor", 999), ("layout", True), ("version", True)],
)
def test_incompatible_executor_or_layout_never_reaches_the_graph(studio, monkeypatch, field, value):
    key = lifecycle.submit(studio)
    run = studio.get("run", key, "lab")
    execution = run["_execution"]
    (execution if field == "version" else execution["checkpoint"])[field] = value
    studio.put("run", key, "lab", run)
    called = []
    monkeypatch.setattr(graph, "execute_durable", lambda *_: called.append(True))
    assert studio.work_next()
    assert not called
    final = studio.get("run", key, "lab")
    assert final["status"] == "blocked" and final["reason"]["code"] == "shape_unsupported"
    assert not final["receipts"]


def test_incompatible_saved_approval_is_preserved_for_inspection(tmp_path, monkeypatch):
    database, _, row = _old_set(tmp_path, "decided")
    key = row["id"]
    store = SQLiteStore(database, key=as_ring(fixture_key()))
    try:
        run = store.get("run", key, "lab")
        run["_execution"]["checkpoint"]["executor"] = 999
        with store.write() as tx:
            tx.put("run", key, "lab", run)
        original = store.checkpoint_ids("lab", key)
        assert original
    finally:
        store.close()
    s = Studio(database, key_provider=fixture_key)
    try:
        monkeypatch.setattr(graph, "execute_durable", lambda *_: pytest.fail("unsafe replay"))
        s.work_next()
        assert s.get("run", key, "lab")["reason"]["code"] == "shape_unsupported"
        assert s.store.checkpoint_ids("lab", key) == original
        assert s.get("checkpoint_head", key, "lab")
        assert not s.keys("checkpoint_cleanup", "_store")
    finally:
        s.close()


def test_upgrade_preserves_bad_heads_and_prior_markers_for_an_unknown_executor(studio):
    s = studio
    broken = _old_blocked(s, 1, "lab")
    wrong_release = _old_blocked(s, 2, "lab")
    future = _old_blocked(s, 3, "lab")
    valid = _old_blocked(s, 4, "other")
    with s.store.write() as tx:
        s.db.execute(
            "UPDATE documents SET digest='broken' WHERE kind='checkpoint_head' AND id=?",
            (broken,),
        )
        record = s.store.get_checkpoint("lab", wrong_release, "old")
        s.store.put_checkpoint("lab", wrong_release, "old", {**record, "release_digest": "b" * 64})
        run = tx.get("run", future, "lab")
        run["_execution"]["version"] = 999
        tx.put("run", future, "lab", run)
        marker = checkpoint_lifecycle._marker("lab", future, run)
        tx.put("checkpoint_cleanup", digest(["lab", future]), "_store", marker)
    for _ in range(2):
        s.recover_worker()
        for key in (broken, wrong_release, future):
            assert s.store.checkpoint_ids("lab", key) == ["old"]
        assert s.get("checkpoint_cleanup", digest(["lab", future]), "_store") == marker
        assert not s.store.checkpoint_ids("other", valid)
        assert not _audit(s, "lab")
        assert _audit(s, "other") == ["start_upgrade", "end_upgrade"]


def test_filtered_history_checks_at_most_one_hundred_signed_records(saver, monkeypatch):
    head = lifecycle.config(saver.run_id)
    with saver.service.store.write():
        for step in range(101):
            head = _put(saver, head, str(step))
    reads = []
    get_record = saver._record

    def count(key, release):
        reads.append(key)
        return get_record(key, release)

    monkeypatch.setattr(saver, "_record", count)
    with pytest.raises(Denied, match="checkpoint_limit"):
        list(saver.list(None, filter={"step": 404}))
    assert reads == [str(i) for i in range(100, 0, -1)]


def test_admission_stamp_may_precede_current_executor_but_cannot_come_from_its_future(monkeypatch):
    monkeypatch.setattr(checkpoint_lifecycle, "EXECUTOR", 2)
    v1 = checkpoint_lifecycle.admission(1)
    v2 = checkpoint_lifecycle.admission(2)
    for stamp in (v1, v2):
        checkpoint_lifecycle.require_compatible({"version": 2, "checkpoint": stamp})
    checkpoint_lifecycle.require_compatible({"version": 2})
    with pytest.raises(Denied, match="shape_unsupported"):
        checkpoint_lifecycle.require_compatible({"version": 1, "checkpoint": v2})
    monkeypatch.setattr(checkpoint_lifecycle, "EXECUTOR", 1)
    with pytest.raises(Denied, match="shape_unsupported"):
        checkpoint_lifecycle.require_compatible({"version": 2, "checkpoint": v2})
