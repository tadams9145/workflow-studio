"""A synchronous run never resumes or settles after its writer or invocation is replaced."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Event

import pytest
from workflow_studio_server import finance
from workflow_studio_server.contracts import Denied
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection
from workflow_studio_server.worker import Writer

from studio_tests.security_fixtures import publish_active
from studio_tests.test_remote_freshness import remote_studio


@contextmanager
def pending(studio, monkeypatch, *, node="case", lost=False):
    """Pause a real in-process service reply outside both the lock and the transaction."""
    entered, resume = Event(), Event()
    calls = []
    invoke = studio.broker.invoke
    release = publish_active(studio, "lab", "service-brief", 1)["id"]

    def delayed(call):
        reply = invoke(call)
        if call.binding.step_id == node:
            calls.append((call.binding, studio.lock._is_owned(), connection(studio).in_transaction))
            entered.set()
            assert resume.wait(5)
            if lost:
                raise ConnectionError("Synthetic reply lost")
        return reply

    monkeypatch.setattr(studio.broker, "invoke", delayed)
    with ThreadPoolExecutor(max_workers=1) as executor:
        work = executor.submit(studio.run, "lab", release, {"case_id": "CASE-1042"}, "sync-race")
        try:
            assert entered.wait(3)
            binding, held, writing = calls[0]
            assert not held and not writing
            yield binding, work
        finally:
            resume.set()
    assert len(calls) == 1


def state(studio, binding):
    """Include the original pre-dispatch charge, the other receipts and the publication."""
    return (
        studio.get("run", binding.run_id, "lab"),
        studio.get("broker_attempts", binding.call_id, "lab"),
        studio.get("model_use", binding.run_id, "lab", required=False),
        studio.items("receipt", "lab"),
        studio.items("broker_receipt", "lab"),
    )


@pytest.mark.parametrize("node", ["case", "draft"])
@pytest.mark.parametrize("lost", [False, True])
def test_late_sync_answer_or_error_cannot_undo_recovery(tmp_path, monkeypatch, node, lost):
    with remote_studio(tmp_path) as (s, *_):
        with pending(s, monkeypatch, node=node, lost=lost) as (binding, work):
            s.recover_worker()
            recovered = state(s, binding)
            run = recovered[0]
            assert run["status"] == "blocked" and run["reason"]["code"] == "process_interrupted"
            assert node not in run["receipts"] and run["result"] is None
        assert work.result() == s.view("lab", binding.run_id)
        assert state(s, binding) == recovered


@pytest.mark.parametrize("change", ["invocation", "inputs", "stop", "writer"])
@pytest.mark.parametrize("lost", [False, True])
def test_late_sync_success_and_failure_both_require_original_owner(
    tmp_path, monkeypatch, change, lost
):
    with remote_studio(tmp_path) as (s, *_):
        writer = Writer(s)
        try:
            with pending(s, monkeypatch, lost=lost) as (binding, work):
                if change in {"stop", "writer"}:
                    writer.stop()
                    if change == "writer":
                        writer.release()
                        writer = Writer(s)
                else:
                    run = s.get("run", binding.run_id, "lab")
                    if change == "invocation":
                        run["steps"][-1]["invocation_id"] = "inv_" + "b" * 24
                    else:
                        run["inputs"]["case_id"] = "CASE-1043"
                    s.put("run", binding.run_id, "lab", run)
                current = state(s, binding)
            with pytest.raises(Denied, match="worker_fenced"):
                work.result()
            assert state(s, binding) == current
        finally:
            writer.release()


def test_late_sync_reply_never_accesses_closed_store_after_file_takeover(tmp_path, monkeypatch):
    with remote_studio(tmp_path) as (s, *_):
        path, ring = s.store.path, s._ring
        with pending(s, monkeypatch, node="draft") as (binding, work):
            s.close()
            with closing(Studio(path, key_provider=lambda: ring)) as successor:
                assert successor.store.lease.held and not s.store.lease.held
                recovered = state(successor, binding)
                assert recovered[0]["reason"]["code"] == "process_interrupted"
        with pytest.raises(Denied, match="worker_fenced"):
            work.result()
        with closing(Studio(path, key_provider=lambda: ring)) as check:
            assert state(check, binding) == recovered


def test_switch_during_receipt_insert_rolls_back_the_whole_step(tmp_path, monkeypatch):
    with remote_studio(tmp_path) as (s, *_):
        release = publish_active(s, "lab", "service-brief", 1)["id"]
        writer = Writer(s)
        write = finance.write
        replaced = False

        def switch_after_insert(studio, team, kind, key, body):
            nonlocal writer, replaced
            write(studio, team, kind, key, body)
            if kind == "receipt" and not replaced:
                writer.release()
                writer = Writer(s)
                replaced = True

        monkeypatch.setattr(finance, "write", switch_after_insert)
        try:
            with pytest.raises(Denied, match="worker_fenced"):
                s.run("lab", release, {"case_id": "CASE-1042"}, "sync-commit")
            assert replaced
            (run,) = s.items("run", "lab")
            assert run["status"] == "running" and run["steps"][-1]["status"] == "started"
            assert not run["receipts"] and not s.items("receipt", "lab")
            assert not s.items("broker_receipt", "lab") and not s.items("receipt_source", "lab")
            s.recover_worker()
            assert s.view("lab", run["id"])["reason"]["code"] == "process_interrupted"
        finally:
            writer.release()
