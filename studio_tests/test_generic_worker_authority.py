"""A matching pin and identical inputs cannot identify a particular submission."""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from workflow_studio_sdk import Client, StudioRequestError

from studio_tests.test_dx_python_m2 import one_result, release
from studio_tests.test_pricing_generated_workers import generated_worker as generated_worker
from studio_tests.test_sdk05_python import Response, Transport, run_response

KEY = "stable-intent"
ACK = "run_" + "a" * 24
RECORDED = "run_" + "b" * 24


@pytest.fixture
def application(generated_worker, tmp_path):
    worker, inputs = generated_worker(release(one_result()), "generic")
    workflow = Mock()
    workflow.validate_inputs.return_value = inputs
    workflow.submit.return_value.id = ACK
    workflow.get_request_status.return_value = SimpleNamespace(state="accepted", run_id=RECORDED)

    def reopen(run_id):
        run = SimpleNamespace(id=run_id, inputs=inputs, approval=None)
        handle = Mock(id=run_id)
        handle.inspect.return_value = run
        handle.observe.return_value = SimpleNamespace(
            state="completed", approved=True, run=run, fields={"answer": run_id}
        )
        return handle

    workflow.reopen.side_effect = reopen
    return worker, workflow, inputs, tmp_path / "intents.sqlite"


@pytest.mark.parametrize("replay", [False, True])
def test_a_valid_ack_for_another_run_never_binds_the_intent(application, replay):
    worker, workflow, inputs, path = application
    with closing(worker.Store(path)) as store:
        if replay:
            store.claim(KEY, inputs)
            workflow.get_request_status.side_effect = [
                SimpleNamespace(state="unrecorded"),
                workflow.get_request_status.return_value,
            ]
        with pytest.raises(StudioRequestError) as refusal:
            worker.execute(workflow, store, "replay" if replay else "submit", KEY, inputs)
        assert (refusal.value.code, refusal.value.outcome) == (
            "request_binding_conflict",
            "unknown",
        )
        assert store.read(KEY)["run_id"] is None
        assert not store.db.execute("SELECT * FROM effects").fetchall()
    workflow.get_request_status.side_effect = None
    with closing(worker.Store(path)) as store:
        assert worker.execute(workflow, store, "recover", KEY)["run_id"] == RECORDED
        assert worker.execute(workflow, store, "consume", KEY)["effect_recorded"]
        assert not worker.execute(workflow, store, "consume", KEY)["effect_recorded"]
        assert [tuple(row) for row in store.db.execute("SELECT * FROM effects")] == [
            (RECORDED, json.dumps({"answer": RECORDED}, separators=(",", ":")))
        ]
    workflow.submit.assert_called_once_with(inputs, request_key=KEY, recovery=replay)
    assert all(call.args == (RECORDED,) for call in workflow.reopen.call_args_list)


@pytest.mark.parametrize("history", ["none", "effect", "event", "checkpoint"])
def test_upgrade_repairs_only_unused_legacy_bindings(application, history):
    worker, workflow, inputs, path = application
    with closing(sqlite3.connect(path, isolation_level=None)) as old:
        old.executescript(
            "CREATE TABLE intents(request_key TEXT PRIMARY KEY, release_id TEXT, "
            "release_digest TEXT, inputs TEXT, run_id TEXT UNIQUE);"
            "CREATE TABLE effects(run_id TEXT PRIMARY KEY REFERENCES intents(run_id), fields TEXT);"
        )
        old.execute(
            "INSERT INTO intents VALUES (?, ?, ?, ?, ?)",
            (
                KEY,
                worker.manifest["release_id"],
                worker.manifest["release_digest"],
                json.dumps(inputs),
                ACK,
            ),
        )
        if history == "effect":
            old.execute("INSERT INTO effects VALUES (?, ?)", (ACK, '{"answer":"old"}'))
    with closing(worker.Store(path)) as store:
        if history in ("event", "checkpoint"):
            events = [("event1", 1, "submitted", "queued")] if history == "event" else []
            store.record_event_page("audit", ACK, (None, None), events, "cursor1")
        if history == "none":
            assert worker.execute(workflow, store, "consume", KEY)["run_id"] == RECORDED
            assert store.read(KEY)["run_id"] == RECORDED
            assert store.db.execute("SELECT run_id FROM effects").fetchone()[0] == RECORDED
        else:
            before = list(store.db.iterdump())
            with pytest.raises(StudioRequestError) as refusal:
                worker.execute(workflow, store, "consume", KEY)
            assert refusal.value.code == "request_binding_conflict"
            assert list(store.db.iterdump()) == before
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    workflow.submit.assert_not_called()


@pytest.mark.parametrize("action", ["recover", "replay", "consume", "events", "inspect"])
def test_unconfirmed_key_does_not_fall_back_to_cached_run(application, action):
    worker, workflow, inputs, path = application
    with closing(worker.Store(path)) as store:
        store.claim(KEY, inputs)
        store.accept(KEY, ACK)
        workflow.get_request_status.return_value = SimpleNamespace(state="unrecorded")
        assert worker.execute(workflow, store, action, KEY)["state"] == "unknown"
        workflow.get_request_status.side_effect = StudioRequestError("Read interrupted.")
        assert worker.execute(workflow, store, action, KEY)["state"] == "unknown"
        assert not store.db.execute("SELECT * FROM effects").fetchall()
    workflow.reopen.assert_not_called()
    workflow.submit.assert_not_called()


def test_confirmed_binding_cannot_be_retargeted_before_consumption(application):
    worker, workflow, inputs, path = application
    with closing(worker.Store(path)) as store:
        store.claim(KEY, inputs)
        assert worker.execute(workflow, store, "recover", KEY)["run_id"] == RECORDED
    workflow.get_request_status.return_value = SimpleNamespace(state="accepted", run_id=ACK)
    with closing(worker.Store(path)) as store:
        with pytest.raises(StudioRequestError) as refusal:
            worker.execute(workflow, store, "consume", KEY)
        assert refusal.value.code == "request_binding_conflict"
        assert store.read(KEY)["run_id"] == RECORDED
        assert not store.db.execute("SELECT * FROM effects").fetchall()
    workflow.submit.assert_not_called()


def test_repair_and_confirmation_commit_together(application):
    worker, workflow, inputs, path = application
    with closing(worker.Store(path)) as store:
        store.claim(KEY, inputs)
        store.accept(KEY, ACK)
        store.db.execute(
            "CREATE TEMP TRIGGER interrupt BEFORE INSERT ON confirmed_runs "
            "BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
            worker.execute(workflow, store, "consume", KEY)
        assert store.read(KEY)["run_id"] == ACK
        assert store.confirmed_run(KEY) is None
        assert not store.db.execute("SELECT * FROM effects").fetchall()
    with closing(worker.Store(path)) as store:
        assert worker.execute(workflow, store, "consume", KEY)["effect_recorded"]
        assert store.confirmed_run(KEY) == RECORDED
    workflow.submit.assert_not_called()


def test_confirming_a_matching_legacy_run_preserves_its_effect(application):
    worker, workflow, inputs, path = application
    with closing(worker.Store(path)) as store:
        store.claim(KEY, inputs)
        store.accept(KEY, RECORDED)
        saved = json.dumps({"answer": RECORDED})
        store.db.execute("INSERT INTO effects VALUES (?, ?)", (RECORDED, saved))
        assert not worker.execute(workflow, store, "consume", KEY)["effect_recorded"]
        assert store.confirmed_run(KEY) == RECORDED
        assert [tuple(row) for row in store.db.execute("SELECT * FROM effects")] == [
            (RECORDED, saved)
        ]


def test_transport_checks_the_key_before_using_any_acknowledgement(application):
    worker, _, inputs, path = application
    pin = {
        "inputs": inputs,
        "release_id": worker.manifest["release_id"],
        "release_digest": worker.manifest["release_digest"],
    }
    reply = run_response(id=ACK, **pin)
    accepted = Response(200, {"state": "accepted", "run_id": RECORDED, "status": "blocked"})
    blocked = run_response("blocked", id=RECORDED, **pin)
    transport = Transport(Response(202, reply.body), accepted, blocked, accepted, *[blocked] * 3)
    with Client(transport) as client, closing(worker.Store(path)) as store:
        workflow = worker.bind(client)
        with pytest.raises(StudioRequestError) as refusal:
            worker.execute(workflow, store, "submit", KEY, inputs)
        assert refusal.value.code == "request_binding_conflict"
        assert store.read(KEY)["run_id"] is None
        assert worker.execute(workflow, store, "recover", KEY)["run_id"] == RECORDED
        assert store.confirmed_run(KEY) == RECORDED
        assert not store.db.execute("SELECT * FROM effects").fetchall()
    paths = [path for _, path, _ in transport.calls if path != "/api/session"]
    assert paths[:2] == ["/api/submissions", f"/api/submissions/by-key/{KEY}"]
    assert paths.count("/api/submissions") == 1 and f"/api/runs/{ACK}" not in paths
