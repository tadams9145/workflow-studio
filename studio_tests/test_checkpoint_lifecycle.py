"""The private synchronous saver, terminal flush and crash recovery (F12 / AR-22)."""

from datetime import datetime, timedelta
from importlib.metadata import version

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.types import Interrupt
from workflow_studio_sdk import DecisionRequest
from workflow_studio_server import __version__, reviews
from workflow_studio_server.checkpoints import LocalCheckpoints
from workflow_studio_server.contracts import Denied
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.runtime import Studio

from scripts.write_checkpoint_fixtures import Stop, fixture_key
from studio_tests.security_fixtures import publish_active


@pytest.fixture
def studio(tmp_path):
    service = Studio(tmp_path / "checkpoints.sqlite", key_provider=fixture_key)
    try:
        yield service
    finally:
        service.close()


def submit(s, *, review=False):
    if review:
        s.save("lab", review_template(), 0)
    release = publish_active(s, "lab", "service-review" if review else "service-brief", 1)
    return s.submit("lab", release["id"], {"case_id": "CASE-1042"}, "checkpoint-run")["id"]


def config(run_id):
    return {"configurable": {"thread_id": run_id}}


@pytest.fixture
def saver(studio):
    run_id = submit(studio)

    def claim(stage, *_):
        if stage == "claimed":
            raise Stop(stage)

    studio._boundary = claim
    with pytest.raises(Stop, match="claimed"):
        studio.work_next()
    return LocalCheckpoints(studio, "lab", run_id, 1)


def test_admission_records_the_executor_build_layout_and_pinned_libraries(studio):
    run_id = submit(studio)
    execution = studio.get("run", run_id, "lab")["_execution"]
    assert execution["checkpoint"] == {
        "build": __version__,
        "layout": 2,
        "executor": execution["version"],
        "langgraph": version("langgraph"),
        "langgraph-checkpoint": version("langgraph-checkpoint"),
        "langchain-core": version("langchain-core"),
    }
    assert "checkpoint" not in studio.view("lab", run_id)["execution"]


def test_full_metadata_and_native_counters_round_trip_without_config_or_objects(saver):
    options = config(saver.run_id)
    options["metadata"] = {"caller": "private-caller-context"}
    metadata = {
        "source": "loop",
        "step": 3,
        "parents": {},
        "run_id": "native-run",
        "counters_since_delta_snapshot": {"outcome": (2, 3)},
        "extension": {"new": [1, 2]},
    }
    head = saver.put(options, empty_checkpoint(), metadata, {})
    assert saver.get_tuple(head).metadata == metadata
    metadata["extension"]["new"].append(3)
    assert saver.get_tuple(head).metadata["extension"]["new"] == [1, 2]
    assert "private-caller-context" not in repr(saver.service.items("checkpoint", "lab"))
    with pytest.raises(Denied, match="checkpoint_limit"):
        saver.put(head, empty_checkpoint(), {"extra": "x" * 65536}, {})
    with pytest.raises(Denied, match="checkpoint_integrity"):
        saver.put(head, empty_checkpoint(), {"extra": object()}, {})
    assert saver.get_tuple(options).config == head


def test_repeated_control_writes_replace_by_task_and_slot_without_replaying_output(saver):
    head = saver.put(config(saver.run_id), empty_checkpoint(), {}, {})
    for letter in ("a", "b"):
        pause = Interrupt(id=letter * 32, value={"review_id": "rev_" + letter * 24})
        saver.put_writes(head, [("outcome", letter), ("__interrupt__", (pause,))], "task")
        saver.put_writes(head, [("__resume__", ["dec_" + letter * 24])], "task")
        saver.put_writes(head, [("__error__", RuntimeError("private"))], "task")
    assert saver.get_tuple(head).pending_writes == [
        ("task", "__resume__", ["dec_" + "b" * 24]),
        ("task", "__interrupt__", (pause,)),
        ("task", "outcome", "a"),
    ]
    assert "private" not in repr(saver.service.items("checkpoint", "lab"))
    with pytest.raises(Denied, match="checkpoint_integrity"):
        saver.put_writes(head, [("__resume__", ["private"])], "task")
    assert saver.get_tuple(head).pending_writes[0][2] == ["dec_" + "b" * 24]


def test_duplicate_checkpoint_preserves_writes_and_cannot_rewrite_or_rewind_history(saver):
    initial = config(saver.run_id)
    checkpoint = empty_checkpoint()
    first = saver.put(initial, checkpoint, {"step": 0}, {})
    saver.put_writes(first, [("outcome", "next")], "task")
    second = saver.put(first, empty_checkpoint(), {"step": 1}, {})
    assert saver.put(initial, checkpoint, {"step": 0}, {}) == first
    assert saver.get_tuple(initial).config == second
    assert saver.get_tuple(first).pending_writes == [("task", "outcome", "next")]
    with pytest.raises(Denied, match="checkpoint_integrity"):
        saver.put(initial, checkpoint, {"step": 77}, {})
    with pytest.raises(Denied, match="checkpoint_integrity"):
        saver.put(first, empty_checkpoint(), {}, {})


def test_history_pages_newest_first_and_filters_before_applying_limit(saver, monkeypatch):
    options = config(saver.run_id)
    head = options
    configs = []
    for step in range(55):
        head = saver.put(head, empty_checkpoint(), {"step": step, "group": step % 3}, {})
        configs.append(head)
    saver.put_writes(configs[51], [("outcome", "yes")], "task")

    def unbounded(*_):
        pytest.fail("a scoped page must not materialize every checkpoint ID")

    monkeypatch.setattr(saver.service.store, "checkpoint_ids", unbounded)
    page = list(saver.list(options, before=configs[54], filter={"group": 0}, limit=2))
    assert [item.metadata["step"] for item in page] == [51, 48]
    assert page[0].parent_config == configs[50]
    assert page[0].pending_writes == [("task", "outcome", "yes")]
    assert [item.config for item in saver.list(configs[9])] == [configs[9]]
    assert list(saver.list(options, limit=0)) == []
    assert [item.config for item in saver.list(None)] == configs[:4:-1]
    assert [item.config for item in saver.list(options, before=configs[5])] == configs[4::-1]
    with pytest.raises(Denied, match="checkpoint_limit"):
        list(saver.list(options, limit=51))


def test_history_scope_and_worker_epoch_apply_to_each_page_and_delete(saver):
    options = config(saver.run_id)
    first = saver.put(options, empty_checkpoint(), {}, {})
    saver.put(first, empty_checkpoint(), {}, {})
    for wrong in (
        config("another"),
        {"configurable": {"thread_id": saver.run_id, "checkpoint_ns": "sub"}},
    ):
        with pytest.raises(Denied, match="checkpoint_scope"):
            list(saver.list(wrong))
        with pytest.raises(Denied, match="checkpoint_scope"):
            list(saver.list(options, before=wrong))
    with pytest.raises(Denied, match="checkpoint_scope"):
        saver.delete_thread("another")
    with pytest.raises(Denied, match="worker_fenced"):
        saver.delete_thread(saver.run_id)
    history = saver.list(options)
    next(history)
    run = saver.service.get("run", saver.run_id, "lab")
    run["_execution"]["epoch"] += 1
    saver.service.put("run", saver.run_id, "lab", run)
    with pytest.raises(Denied, match="worker_fenced"):
        next(history)
    with pytest.raises(Denied, match="worker_fenced"):
        saver.delete_thread(saver.run_id)
    assert len(saver.service.store.checkpoint_ids("lab", saver.run_id)) == 2


def assert_removed(s, run_id):
    assert not s.store.checkpoint_ids("lab", run_id)
    assert s.get("checkpoint_head", run_id, "lab", required=False) is None
    assert not s.keys("checkpoint_cleanup", "_store")


def test_deletion_is_scoped_idempotent_and_fences_a_late_flush(saver):
    s = saver.service
    head = saver.put(config(saver.run_id), empty_checkpoint(), {}, {})
    saver.put_writes(head, [("outcome", "yes")], "task")
    for team, other in (("other", saver.run_id), ("lab", saver.run_id + "0")):
        s.store.put_checkpoint(team, other, "x", {"note": "retain"})
        s.put("checkpoint_head", other, team, {"id": "x"})
    s.block("lab", saver.run_id, "execution_incomplete", "Synthetic stop.")
    saver.delete_thread(saver.run_id)
    saver.delete_thread(saver.run_id)
    assert_removed(s, saver.run_id)
    with pytest.raises(Denied, match="worker_fenced"):
        saver.put(head, empty_checkpoint(), {}, {})
    for team, other in (("other", saver.run_id), ("lab", saver.run_id + "0")):
        assert s.store.get_checkpoint(team, other, "x") == {"note": "retain"}
        assert s.get("checkpoint_head", other, team) == {"id": "x"}


def decide(s, decision="approve"):
    (saved,) = s.items("review", "lab")
    return reviews.decide(
        s,
        "lab",
        "reviewer",
        saved["packet"]["id"],
        DecisionRequest(
            packet_digest=saved["packet_digest"],
            decision=decision,
            reason="Checked the synthetic source and proposal.",
            idempotency_key="checkpoint-decision",
        ),
    )


@pytest.mark.parametrize(("decision", "status"), [("approve", "completed"), ("reject", "rejected")])
def test_terminal_cleanup_waits_for_final_flush_and_preserves_authority(studio, decision, status):
    s = studio
    run_id = submit(s, review=True)
    assert s.work_next()
    assert s.store.checkpoint_ids("lab", run_id)
    saved = decide(s, decision)
    review_id = saved["packet"]["id"]
    signed = s.store.signed("review", review_id, "lab")
    stages = []
    observations = []

    def observe(stage, *_):
        run = s.get("run", run_id, "lab")
        if run["status"] != status:
            return
        stages.append(stage)
        if stage in ("review_completed", "after_commit"):
            # Another worker must not drain the terminal record during this graph's flush.
            pending = bool(s.keys("checkpoint_cleanup", "_store"))
            claimed = s.work_next()
            observations.append((pending, claimed, bool(s.store.checkpoint_ids("lab", run_id))))

    s._boundary = observe
    assert s.work_next()
    assert observations == [(True, False, True)]
    assert "checkpoint_saved" in stages
    assert stages.index("checkpoint_saved") < stages.index("checkpoint_flush_complete")
    assert_removed(s, run_id)
    assert s.view("lab", run_id)["status"] == status
    assert s.store.signed("review", review_id, "lab") == signed
    assert signed[2] > 0
    assert s.audit_chain.status("lab") == "ok"
    assert len([r for r in s.items("receipt", "lab") if r["node_id"] == "review"]) == 1
    epoch = s.get("run", run_id, "lab")["_execution"]["epoch"]
    with pytest.raises(Denied, match="worker_fenced"):
        LocalCheckpoints(s, "lab", run_id, epoch).put(config(run_id), empty_checkpoint(), {}, {})


@pytest.mark.parametrize(
    "stop_at", ["after_commit", "checkpoint_flush_complete", "checkpoint_cleanup_deleted"]
)
def test_takeover_retries_an_atomic_cleanup_without_replaying_the_graph(studio, tmp_path, stop_at):
    s = studio
    run_id = submit(s, review=True)
    assert s.work_next()
    saved = decide(s)

    def stop(stage, _, node=""):
        if stage == stop_at and (stage != "after_commit" or node == "publish"):
            raise Stop(stage)

    s._boundary = stop
    with pytest.raises(Stop, match=stop_at):
        s.work_next()
    run = s.store.signed("run", run_id, "lab")
    assert run[0]["status"] == "completed"
    assert run[2] > 0
    assert s.keys("checkpoint_cleanup", "_store")
    assert s.get("checkpoint_head", run_id, "lab")
    assert s.store.checkpoint_ids("lab", run_id)
    audit = s.items("security_audit", "lab")
    s.close()
    again = Studio(tmp_path / "checkpoints.sqlite", key_provider=fixture_key)
    try:
        assert_removed(again, run_id)
        assert not again.work_next()
        assert again.store.signed("run", run_id, "lab") == run
        assert again.items("security_audit", "lab") == audit
        assert again.get("review", saved["packet"]["id"], "lab") == saved
        assert again.view("lab", run_id)["status"] == "completed"
    finally:
        again.close()


def test_expired_review_cleans_up_without_claiming_the_waiting_run(studio):
    run_id = submit(studio, review=True)
    assert studio.work_next()
    (saved,) = studio.items("review", "lab")
    deadline = datetime.fromisoformat(saved["packet"]["expires_at"])
    studio.clock = lambda: (deadline + timedelta(seconds=1)).isoformat()
    assert studio.work_next()
    assert studio.view("lab", run_id)["reason"]["code"] == "review_expired"
    assert_removed(studio, run_id)


def test_invalid_counter_is_rejected_before_storage(saver):
    options = config(saver.run_id)
    with pytest.raises(Denied, match="checkpoint_integrity"):
        saver.put(
            options,
            empty_checkpoint(),
            {"counters_since_delta_snapshot": {"outcome": "invalid"}},
            {},
        )
    assert saver.get_tuple(options) is None


def test_non_opaque_interrupt_is_rejected_before_storage(saver):
    head = saver.put(config(saver.run_id), empty_checkpoint(), {}, {})
    private = Interrupt(id="private-review-content", value={"review_id": "rev_" + "a" * 24})
    with pytest.raises(Denied, match="checkpoint_integrity"):
        saver.put_writes(head, [("__interrupt__", (private,))], "task")
    assert not saver.get_tuple(head).pending_writes


def test_marker_rolls_back_with_the_terminal_write(saver):
    s = saver.service
    saver.put(config(saver.run_id), empty_checkpoint(), {}, {})
    with pytest.raises(Stop), s.store.write():
        s.block("lab", saver.run_id, "execution_incomplete", "Synthetic stop.")
        assert s.keys("checkpoint_cleanup", "_store")
        raise Stop()
    assert not s.keys("checkpoint_cleanup", "_store")
    assert s.get("run", saver.run_id, "lab")["status"] == "running"
    assert saver.get_tuple(config(saver.run_id)) is not None


def test_bounded_cleanup_skips_unverifiable_work_and_makes_progress_in_other_teams(studio):
    with studio.store.write() as tx:
        for n in range(101):
            team = "lab" if n % 2 else "other"
            run_id = f"run_{n:024x}"
            tx.put(
                "run",
                run_id,
                team,
                {
                    "id": run_id,
                    "team": team,
                    "status": "blocked",
                    "release_digest": "a" * 64,
                    "_execution": {"epoch": 1},
                },
            )
            tx.put("checkpoint_head", run_id, team, {"id": "test"})
            studio.store.put_checkpoint(team, run_id, "test", {"run_id": run_id})
    newest, *_ = studio.keys("checkpoint_cleanup", "_store")
    studio.db.execute(
        "UPDATE documents SET digest='broken' WHERE kind='checkpoint_cleanup' AND id=?", (newest,)
    )
    studio.recover_worker()
    assert len(studio.keys("checkpoint_cleanup", "_store", 102)) == 52
    assert studio.work_next()
    assert studio.work_next()
    assert not studio.work_next()
    assert studio.keys("checkpoint_cleanup", "_store") == [newest]
    assert studio.keys("checkpoint_head", "lab") == []
    assert studio.keys("checkpoint_head", "other") == [f"run_{100:024x}"]
    assert len(studio.keys("checkpoint", "other")) == 1


def test_put_cannot_replace_the_root_of_a_thread_whose_head_disappeared(saver):
    options = config(saver.run_id)
    saver.put(options, empty_checkpoint(), {}, {})
    with saver.service.store.write() as tx:
        tx.delete("checkpoint_head", saver.run_id, "lab")
    with pytest.raises(Denied, match="checkpoint_integrity"):
        saver.put(options, empty_checkpoint(), {}, {})
    assert len(saver.service.store.checkpoint_ids("lab", saver.run_id)) == 1
