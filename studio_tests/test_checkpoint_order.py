"""The initial checkpoint must commit before LangGraph records START's writes."""

from threading import Event

import pytest
from langgraph.pregel._executor import BackgroundExecutor
from workflow_studio_server.checkpoints import LocalCheckpoints
from workflow_studio_server.runtime import Studio

from scripts.write_checkpoint_fixtures import Stop, _stop_at, fixture_key
from studio_tests.test_checkpoint_lifecycle import assert_removed, decide, submit


@pytest.mark.parametrize("reclaimed", [False, True], ids=["fresh", "reclaimed"])
def test_start_writes_follow_delayed_input_checkpoint(tmp_path, monkeypatch, reclaimed):
    path = tmp_path / "checkpoint-order.sqlite"
    studio = Studio(path, key_provider=fixture_key)
    try:
        run_id = submit(studio, review=True)
        if reclaimed:
            studio._boundary = _stop_at("claimed")
            with pytest.raises(Stop, match="claimed"):
                studio.work_next()
            assert studio.get("run", run_id, "lab")["status"] == "running"
            studio.close()
            studio = Studio(path, key_provider=fixture_key)
            assert studio.view("lab", run_id)["status"] == "recovering"

        release_input = Event()
        order = []
        put = LocalCheckpoints.put
        enqueue = BackgroundExecutor.submit

        def hold_input(saver, config, checkpoint, metadata, new_versions):
            if metadata["source"] == "input":
                # Pause before acquiring the store lock. The graph can still submit START.
                assert release_input.wait(5)
            result = put(saver, config, checkpoint, metadata, new_versions)
            if metadata["source"] == "input":
                order.append(("stored", checkpoint["id"]))
            return result

        def observe_start(pool, fn, *args, **kwargs):
            future = enqueue(pool, fn, *args, **kwargs)
            if (
                getattr(fn, "__func__", None) is LocalCheckpoints.put_writes
                and not release_input.is_set()
            ):
                checkpoint_id = args[0]["configurable"]["checkpoint_id"]
                future.add_done_callback(lambda _: order.append(("writes", checkpoint_id)))
                # If a second worker exists, force the overtaking schedule. A single
                # worker can consume this queued write only after the input returns.
                if pool.executor._max_workers > 1:
                    future.exception(timeout=5)
                release_input.set()
            return future

        monkeypatch.setattr(LocalCheckpoints, "put", hold_input)
        monkeypatch.setattr(BackgroundExecutor, "submit", observe_start)
        assert studio.work_next()
        waiting = studio.view("lab", run_id)
        assert waiting["status"] == "awaiting_review", waiting.get("reason")
        assert [phase for phase, _ in order] == ["stored", "writes"]
        assert order[0][1] == order[1][1]
        assert len(waiting["receipts"]) == 3
        decide(studio)
        assert studio.work_next() and not studio.work_next()
        completed = studio.view("lab", run_id)
        assert completed["status"] == "completed"
        assert len(completed["receipts"]) == len(studio.items("receipt", "lab")) == 5
        assert len(studio.items("broker_receipt", "lab")) == 3
        assert_removed(studio, run_id)
    finally:
        studio.close()
