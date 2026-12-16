"""Offline fault windows, authority and SDK coverage for durable submissions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError, StudioWaitTimeout
from workflow_studio_server.api import create_app
from workflow_studio_server.checkpoints import LocalCheckpoints
from workflow_studio_server.contracts import Denied
from workflow_studio_server.runtime import RetryableFixtureError, Studio

from studio_tests.security_fixtures import enroll_test_principal, publish_active


class Crash(BaseException):
    pass


@pytest.fixture
def lab(tmp_path):
    service = Studio(tmp_path / "durable.sqlite")
    app = create_app(service)
    with TestClient(app) as transport:
        enroll_test_principal(transport)
        client = Client(transport)
        yield service, app, transport, client
    service.close()


def submit(lab, key="durable-key-001", case="CASE-1042"):
    client = lab[3]
    release = publish_active(client, "service-brief", 1)
    return client.submit_run(release["id"], {"case_id": case}, key)


def test_admission_is_atomic_and_never_executes(lab, monkeypatch):
    service, _, _, client = lab
    monkeypatch.setattr(service, "invoke", lambda *_: pytest.fail("admission dispatched"))
    run = submit(lab)
    assert run.status == "queued" and not run.receipts and run.result is None
    assert submit(lab).id == run.id
    assert len(client.history()) == 1
    with pytest.raises(StudioWaitTimeout) as error:
        client.wait_for_run(run.id, timeout=0)
    assert error.value.run_id == run.id
    assert len(client.history()) == 1


def test_concurrent_duplicate_submission_and_workers(lab):
    service, _, _, client = lab
    release = publish_active(client, "service-brief", 1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(
            pool.map(
                lambda _: service.submit(
                    "lab", release["id"], {"case_id": "CASE-1042"}, "duplicate-key"
                ),
                range(8),
            )
        )
    assert len({r["id"] for r in runs}) == 1
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(lambda _: service.work_next(), range(4))) == 1
    run = client.wait_for_run(runs[0]["id"], timeout=0)
    assert run.status == "completed" and len(run.receipts) == 5
    assert len(service.items("receipt", "lab")) == 5
    with pytest.raises(StudioRequestError) as caught:
        client.submit_run(release["id"], {"case_id": "CASE-1043"}, "duplicate-key")
    assert caught.value.status_code == 409


@pytest.mark.parametrize("node", ["case", "customer", "priority", "draft", "publish"])
def test_receipt_commit_before_checkpoint_reuses_evidence_after_restart(tmp_path, node):
    path = tmp_path / "crash.sqlite"
    service = Studio(path)
    rel = publish_active(service, "lab", "service-brief", 1)
    run = service.submit("lab", rel["id"], {"case_id": "CASE-1042"}, "receipt-gap-key")

    def boundary(stage, run_id, node_id=""):
        if stage == "after_commit" and node_id == node:
            raise Crash("SENSITIVE-CRASH")

    service._boundary = boundary
    with pytest.raises(Crash):
        service.work_next()
    before = service.view("lab", run["id"])
    committed = dict(before["receipts"])
    service.close()
    service = Studio(path)
    invoked = []
    original = service.invoke
    service.invoke = lambda op, values: (invoked.append(op.id), original(op, values))[1]
    if node == "publish":
        assert service.work_next() is False
    else:
        assert service.view("lab", run["id"])["status"] == "recovering"
        assert service.work_next()
    after = service.view("lab", run["id"])
    assert after["status"] == "completed"
    assert all(after["receipts"][k] == v for k, v in committed.items())
    assert len(service.items("receipt", "lab")) == 5
    assert "case.lookup.v1" not in invoked
    assert "SENSITIVE-CRASH" not in repr(service.items("checkpoint", "lab"))
    service.close()


@pytest.mark.parametrize("stage", ["claimed", "checkpoint_saved"])
def test_restart_before_dispatch_recovers(tmp_path, stage):
    path = tmp_path / "safe.sqlite"
    s = Studio(path)
    r = s.submit(
        "lab",
        publish_active(s, "lab", "service-brief", 1)["id"],
        {"case_id": "CASE-1043"},
        "before-step-key",
    )

    def crash(current, *_):
        if current == stage:
            raise Crash()

    s._boundary = crash
    with pytest.raises(Crash):
        s.work_next()
    s.close()
    s = Studio(path)
    assert s.work_next()
    assert s.view("lab", r["id"])["status"] == "completed"
    s.close()


@pytest.mark.parametrize("stage", ["before_dispatch", "after_dispatch", "before_commit"])
def test_uncertain_nonrepeatable_operation_is_never_replayed(tmp_path, stage):
    path = tmp_path / "uncertain.sqlite"
    s = Studio(path)
    r = s.submit(
        "lab",
        publish_active(s, "lab", "service-brief", 1)["id"],
        {"case_id": "CASE-1042"},
        "uncertain-key",
    )

    def crash(current, *_):
        if current == stage:
            raise Crash()

    s._boundary = crash
    with pytest.raises(Crash):
        s.work_next()
    # AR-24 permits interrupted reads and drafts. Exercise the retained uncertainty
    # rule with a nonrepeatable intent; Release 1 refuses to register such an operation.
    raw = s.get("run", r["id"], "lab")
    intent = raw["_execution"]["dispatch"]["intent"]
    intent["operation"]["effect"] = "write"
    s.put("broker_intent", intent["binding"]["call_id"], "lab", intent)
    s.put("run", r["id"], "lab", raw)
    s.close()
    s = Studio(path)
    assert not s.work_next()
    blocked = s.view("lab", r["id"])
    assert blocked["reason"]["code"] == "outcome_unknown"
    assert blocked["result"] is None and not blocked["receipts"]
    s.close()


@pytest.mark.parametrize("failures", [2, 3])
def test_only_explicit_known_no_effect_failures_retry(lab, monkeypatch, failures):
    service, _, _, client = lab
    run = submit(lab)
    invoke = service.invoke
    attempts = []

    def transient(op, values):
        if op.id == "case.lookup.v1":
            attempts.append(op.id)
            if len(attempts) <= failures:
                raise RetryableFixtureError()
        return invoke(op, values)

    monkeypatch.setattr(service, "invoke", transient)
    service.work_next()
    result = client.get_run(run.id)
    assert len(attempts) == 3
    assert result.execution.step_attempts["case"] == 3
    assert result.status == ("completed" if failures == 2 else "blocked")
    if failures == 3:
        assert result.reason.code == "retry_limit" and not result.receipts


def test_unknown_failure_has_no_retry_or_sensitive_diagnostics(lab, monkeypatch, capsys):
    service, _, _, client = lab
    run = submit(lab)
    attempts = []

    def fail(*_):
        attempts.append(1)
        raise RuntimeError("SENSITIVE-CREDENTIAL")

    monkeypatch.setattr(service, "invoke", fail)
    service.work_next()
    result = client.get_run(run.id)
    assert attempts == [1] and result.reason.code == "outcome_unknown"
    assert "SENSITIVE-CREDENTIAL" not in repr(result)
    assert "SENSITIVE-CREDENTIAL" not in repr(service.items("checkpoint", "lab"))
    assert "SENSITIVE-CREDENTIAL" not in repr(capsys.readouterr())


def test_pending_release_is_pinned_and_revocation_blocks(lab):
    service, _, _, client = lab
    run = submit(lab)
    op = service.get("operation", "case.lookup.v1", "lab")
    op["status"] = "draft"
    service.put("operation", "case.lookup.v1", "lab", op)
    service.work_next()
    result = client.get_run(run.id)
    assert result.status == "blocked" and not result.receipts
    assert result.reason.code in ("operation_revoked", "release_unavailable")


def test_no_public_dispatch_scope_or_checkpoint_controls(lab):
    service, app, transport, client = lab
    run = submit(lab)
    rel = publish_active(client, "service-brief", 1)["id"]
    for extra in (
        {"team": "other"},
        {"epoch": 42},
        {"checkpoint_id": "forged"},
        {"retry": True},
        {"fault": "after_commit"},
    ):
        response = transport.post(
            "/api/submissions",
            json={
                "release_id": rel,
                "inputs": {"case_id": "CASE-1042"},
                "idempotency_key": "invalid-key-01",
                **extra,
            },
            headers={"x-studio-csrf": client.csrf},
        )
        assert response.status_code == 422
    assert (
        transport.post(
            "/api/submissions",
            json={"release_id": rel, "inputs": {}, "idempotency_key": "bad-csrf-key"},
        ).status_code
        == 403
    )
    for endpoint in (
        f"/api/runs/{run.id}/resume",
        "/api/worker/claim",
        f"/api/runs/{run.id}/checkpoints",
    ):
        assert (
            transport.post(endpoint, json={}, headers={"x-studio-csrf": client.csrf}).status_code
            == 404
        )
    with pytest.raises(Denied, match="worker_fenced"):
        service.step("lab", run.id, "case")
    token, _ = app.state.sessions.mint("other", "author")
    with TestClient(app) as other:
        other.cookies.set("studio_session", token)
        assert other.get(f"/api/runs/{run.id}").status_code == 404
        assert other.get("/api/runs").json() == []


def test_obsolete_worker_cannot_commit_or_write_checkpoints(lab, monkeypatch):
    service, _, _, client = lab
    run = submit(lab)
    invoke = service.invoke

    def take_over(op, values):
        state = service.get("run", run.id, "lab")
        epoch = state["_execution"]["epoch"]
        state["_execution"]["epoch"] += 1
        service.put("run", run.id, "lab", state)
        with pytest.raises(Denied, match="worker_fenced"):
            LocalCheckpoints(service, "lab", run.id, epoch).get_tuple(
                {"configurable": {"thread_id": run.id}}
            )
        return invoke(op, values)

    monkeypatch.setattr(service, "invoke", take_over)
    service.work_next()
    assert client.get_run(run.id).result is None
    assert service.items("receipt", "lab") == []


def test_checkpoint_scope_and_tamper_block_without_reexecution(tmp_path):
    path = tmp_path / "tamper.sqlite"
    s = Studio(path)
    r = s.submit(
        "lab",
        publish_active(s, "lab", "service-brief", 1)["id"],
        {"case_id": "CASE-1042"},
        "tamper-key",
    )

    def crash(stage, *_):
        if stage == "checkpoint_saved":
            raise Crash()

    s._boundary = crash
    with pytest.raises(Crash):
        s.work_next()
    epoch = s.get("run", r["id"], "lab")["_execution"]["epoch"]
    with pytest.raises(Denied, match="checkpoint_scope"):
        LocalCheckpoints(s, "lab", r["id"], epoch).get_tuple(
            {"configurable": {"thread_id": "other"}}
        )
    s.db.execute("UPDATE documents SET digest='broken' WHERE kind='checkpoint'")
    s.db.commit()
    s.close()
    s = Studio(path)
    s.work_next()
    assert s.view("lab", r["id"])["reason"]["code"] == "integrity_failed"
    assert not s.items("receipt", "lab")
    s.close()


def test_recovery_claim_budget_survives_restarts(tmp_path):
    path = tmp_path / "budget.sqlite"
    s = Studio(path)
    r = s.submit(
        "lab",
        publish_active(s, "lab", "service-brief", 1)["id"],
        {"case_id": "CASE-1042"},
        "budget-key",
    )

    def crash(stage, *_):
        if stage == "claimed":
            raise Crash()

    for _ in range(3):
        s._boundary = crash
        with pytest.raises(Crash):
            s.work_next()
        s.close()
        s = Studio(path)
    assert not s.work_next()
    assert s.view("lab", r["id"])["reason"]["code"] == "recovery_limit"
    s.close()


def test_status_and_new_admission_remain_available_during_dispatch(lab, monkeypatch):
    import threading

    service, _, _, client = lab
    first = submit(lab)
    entered, release = threading.Event(), threading.Event()
    original = service.invoke

    def slow(op, values):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(op, values)

    monkeypatch.setattr(service, "invoke", slow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(service.work_next)
        try:
            assert entered.wait(5)
            read = pool.submit(client.get_run, first.id)
            assert read.result(timeout=2).status == "running"
            admitted = pool.submit(submit, lab, "durable-key-002")
            assert admitted.result(timeout=2).status == "queued"
        finally:
            release.set()
        assert worker.result(timeout=5)


def test_lost_acceptance_response_replays_same_queued_run(lab, monkeypatch):
    _, _, transport, client = lab
    release = publish_active(client, "service-brief", 1)
    original = transport.request
    calls = []

    def lost(method, url, **kwargs):
        result = original(method, url, **kwargs)
        if url == "/api/submissions" and not calls:
            calls.append(1)
            raise TimeoutError("SENSITIVE-ACCEPTANCE")
        return result

    monkeypatch.setattr(transport, "request", lost)
    with pytest.raises(StudioRequestError) as error:
        client.submit_run(release["id"], {"case_id": "CASE-1042"}, "lost-acceptance-key")
    assert error.value.request_key == "lost-acceptance-key"
    assert "SENSITIVE-ACCEPTANCE" not in str(error.value)
    recovered = client.submit_run(release["id"], {"case_id": "CASE-1042"}, error.value.request_key)
    assert len(client.history()) == 1 and recovered.status == "queued"


def test_queue_limit_rejects_atomically(monkeypatch, request):
    # Leave room for both overflow attempts so only the worker queue can refuse them.
    monkeypatch.setenv("STUDIO_LIMIT_PERSON_REQUESTS_PER_HOUR", "102")
    service, _, _, client = request.getfixturevalue("lab")
    rel = publish_active(client, "service-brief", 1)["id"]
    for i in range(100):
        client.submit_run(rel, {"case_id": "CASE-1042"}, f"queued-key-{i:04d}")
    with pytest.raises(StudioRequestError) as error:
        client.submit_run(rel, {"case_id": "CASE-1042"}, "overflow-key-001")
    assert (error.value.status_code, error.value.code) == (409, "queue_full")
    assert len(service.items("run", "lab", -1)) == len(service.items("request", "lab", -1)) == 100
    runs = service.items("run", "lab")
    with service.db:
        service.db.execute(
            "UPDATE documents SET digest='broken' WHERE kind='run' AND id=?", (runs[0]["id"],)
        )
        service.db.execute(
            "UPDATE documents SET body='{' WHERE kind='run' AND id=?", (runs[1]["id"],)
        )
    with pytest.raises(StudioRequestError) as error:
        client.submit_run(rel, {"case_id": "CASE-1042"}, "overflow-key-002")
    assert (error.value.status_code, error.value.code) == (409, "queue_full")
    assert len(service.items("request", "lab")) == 100


def test_durable_admission_and_receipt_commit_roll_back_atomically(lab):
    service, _, _, client = lab
    service.db.execute(
        "CREATE TRIGGER reject_key BEFORE INSERT ON documents WHEN NEW.kind='request' BEGIN SELECT RAISE(ABORT, 'SENSITIVE-CANARY'); END"
    )
    with pytest.raises(StudioRequestError) as error:
        submit(lab)
    assert "SENSITIVE-CANARY" not in str(error.value)
    assert service.items("run", "lab") == service.items("request", "lab") == []
    service.db.execute("DROP TRIGGER reject_key")
    run = submit(lab)
    # Fail the second half of receipt+run commit, after the receipt INSERT succeeded.
    service.db.execute(
        "CREATE TRIGGER reject_transition BEFORE UPDATE ON documents WHEN NEW.kind='run' AND json_extract(NEW.body,'$.receipts.case') IS NOT NULL BEGIN SELECT RAISE(ABORT, 'SENSITIVE-CANARY'); END"
    )
    service.work_next()
    result = client.get_run(run.id)
    assert result.status == "blocked" and not result.receipts and result.result is None
    assert result.reason.code == "outcome_unknown"
    assert not service.items("receipt", "lab")
    assert "SENSITIVE-CANARY" not in str(result)


def test_step_retry_budget_is_not_reset_by_process_recovery(tmp_path):
    path = tmp_path / "retry-budget.sqlite"
    service = Studio(path)
    release = publish_active(service, "lab", "service-brief", 1)
    run = service.submit("lab", release["id"], {"case_id": "CASE-1042"}, "retry-budget-key")
    attempts = []

    def transient(*_):
        attempts.append(1)
        raise RetryableFixtureError()

    service.invoke = transient
    persist = service.put

    def crash_after_known_failure(kind, key, team, body):
        persist(kind, key, team, body)
        execution = body.get("_execution", {})
        if (
            execution.get("phase") == "ready"
            and execution.get("node_attempts", {}).get("case") == 2
        ):
            raise Crash()

    service.put = crash_after_known_failure
    with pytest.raises(Crash):
        service.work_next()
    service.close()
    service = Studio(path)
    service.invoke = transient
    service.work_next()
    result = service.view("lab", run["id"])
    assert len(attempts) == 3
    assert result["reason"]["code"] == "retry_limit" and result["result"] is None
    assert result["execution"]["step_attempts"]["case"] == 3
    service.close()


def test_active_invocation_refuses_duplicate_callback_in_same_epoch(lab, monkeypatch):
    service, _, _, client = lab
    run = submit(lab)
    started, finish = Event(), Event()
    invoke = service.invoke
    case_calls = []

    def slow(op, values):
        if op.id == "case.lookup.v1":
            case_calls.append(op.id)
            if len(case_calls) == 1:
                started.set()
                assert finish.wait(5)
        return invoke(op, values)

    monkeypatch.setattr(service, "invoke", slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(service.work_next)
        try:
            assert started.wait(5)
            epoch = service.get("run", run.id, "lab")["_execution"]["epoch"]
            with pytest.raises(Denied, match="step_in_flight"):
                service.step("lab", run.id, "case", epoch=epoch)
        finally:
            finish.set()
        assert worker.result(timeout=5)
    assert len(case_calls) == 1
    result = client.get_run(run.id)
    assert result.status == "completed" and result.execution.step_attempts["case"] == 1
    assert len(service.items("receipt", "lab")) == len(result.receipts) == 5


@pytest.mark.parametrize("point", ["during_dispatch", "before_publication"])
def test_revocation_fences_receipt_or_publication(lab, monkeypatch, point):
    service, _, _, client = lab
    run = submit(lab)
    invoke = service.invoke

    def revoke():
        current = service.get("operation", "case.lookup.v1", "lab")
        current["status"] = "draft"
        service.put("operation", "case.lookup.v1", "lab", current)

    def revoke_during_invoke(op, values):
        result = invoke(op, values)
        if op.id == "case.lookup.v1":
            revoke()
        return result

    def revoke_before_publication(stage, _run_id, node_id=""):
        if stage == "after_commit" and node_id == "draft":
            revoke()

    if point == "during_dispatch":
        monkeypatch.setattr(service, "invoke", revoke_during_invoke)
    else:
        monkeypatch.setattr(service, "_boundary", revoke_before_publication)
    assert service.work_next()
    result = client.get_run(run.id)
    assert result.status == "blocked" and result.reason.code == "operation_revoked"
    assert result.result is None and "publish" not in result.receipts
    if point == "during_dispatch":
        assert not result.receipts
    else:
        assert set(result.receipts) == {"case", "customer", "priority", "draft"}
        assert client.get_evidence(run.id, result.receipts["case"]).integrity == "verified"


@pytest.mark.parametrize("mode", ["synchronous", "durable"])
def test_arbitrary_adapter_denial_is_not_public_evidence(lab, monkeypatch, capsys, mode):
    service, _, transport, client = lab
    calls = []

    def fail(*_):
        calls.append(1)
        raise Denied("SENSITIVE-CODE", "SENSITIVE-CREDENTIAL")

    monkeypatch.setattr(service, "invoke", fail)
    release = publish_active(client, "service-brief", 1)["id"]
    if mode == "synchronous":
        run = client.start_run(release, {"case_id": "CASE-1042"})
        reason = "execution_unavailable"
    else:
        run = client.submit_run(release, {"case_id": "CASE-1042"}, "denial-test-key")
        service.work_next()
        run = client.get_run(run.id)
        reason = "outcome_unknown"
    assert calls == [1] and run.status == "blocked" and run.reason.code == reason
    assert not run.receipts and run.result is None
    history = transport.get("/api/runs")
    assert history.status_code == 200
    for value in (run, history.text, service.items("checkpoint", "lab"), capsys.readouterr()):
        assert "SENSITIVE" not in repr(value)


def test_unreadable_terminal_run_does_not_stop_startup_or_queue(tmp_path):
    path = tmp_path / "unreadable-run.sqlite"
    service = Studio(path)
    release = publish_active(service, "lab", "service-brief", 1)["id"]
    old = service.run("lab", release, {"case_id": "CASE-1042"}, "old-record-key")
    queued = service.submit("lab", release, {"case_id": "CASE-1042"}, "queued-record-key")
    with service.db:
        service.db.execute(
            "UPDATE documents SET digest='broken' WHERE kind='run' AND id=?", (old["id"],)
        )
    service.close()
    service = Studio(path)
    try:
        with pytest.raises(Denied, match="integrity_failed"):
            service.view("lab", old["id"])
        new = service.submit("lab", release, {"case_id": "CASE-1043"}, "new-record-key")
        assert service.work_next() and service.work_next() and not service.work_next()
        assert service.view("lab", queued["id"])["status"] == "completed"
        assert service.view("lab", new["id"])["status"] == "completed"
        with pytest.raises(Denied, match="integrity_failed"):
            service.view("lab", old["id"])
        with TestClient(create_app(service)) as transport:
            enroll_test_principal(transport)
            Client(transport)
            history = transport.get("/api/runs")
            assert history.status_code == 409 and history.json()["code"] == "integrity_failed"
    finally:
        service.close()


def test_native_pending_branch_write_recovers_without_calling_branch_again(tmp_path, monkeypatch):
    path = tmp_path / "pending-branch.sqlite"
    service = Studio(path)
    release = publish_active(service, "lab", "service-brief", 1)["id"]
    run = service.submit("lab", release, {"case_id": "CASE-1042"}, "pending-branch-key")
    saved_branch = Event()
    save_checkpoint, save_writes = LocalCheckpoints.put, LocalCheckpoints.put_writes

    def put_writes(saver, config, writes, task_id, task_path=""):
        save_writes(saver, config, writes, task_id, task_path)
        if ("outcome", "yes") in writes:
            saved_branch.set()

    def stop_next_checkpoint(saver, config, checkpoint, metadata, versions):
        if checkpoint["channel_values"].get("outcome") == "yes":
            assert saved_branch.wait(5)
            raise Crash()
        return save_checkpoint(saver, config, checkpoint, metadata, versions)

    with monkeypatch.context() as patch:
        patch.setattr(LocalCheckpoints, "put_writes", put_writes)
        patch.setattr(LocalCheckpoints, "put", stop_next_checkpoint)
        with pytest.raises(Crash):
            service.work_next()
    committed = service.view("lab", run["id"])["receipts"]
    assert set(committed) == {"case", "customer", "priority"}
    service.close()
    service = Studio(path)
    try:
        calls = []
        step = service.step

        def record_call(team, run_id, node_id, *, epoch=None):
            calls.append(node_id)
            return step(team, run_id, node_id, epoch=epoch)

        monkeypatch.setattr(service, "step", record_call)
        assert service.work_next()
        result = service.view("lab", run["id"])
        assert result["status"] == "completed" and calls == ["draft", "publish"]
        assert {node: result["receipts"][node] for node in committed} == committed
    finally:
        service.close()


def test_missing_checkpoint_head_is_not_treated_as_fresh_dispatch(tmp_path):
    path = tmp_path / "missing-head.sqlite"
    service = Studio(path)
    release = publish_active(service, "lab", "service-brief", 1)["id"]
    run = service.submit("lab", release, {"case_id": "CASE-1042"}, "missing-head-key")

    def crash(stage, *_):
        if stage == "checkpoint_saved":
            raise Crash()

    service._boundary = crash
    with pytest.raises(Crash):
        service.work_next()
    with service.db:
        service.db.execute("DELETE FROM documents WHERE kind='checkpoint_head'")
    service.close()
    service = Studio(path)
    try:
        assert service.work_next()
        final = service.view("lab", run["id"])
        assert final["status"] == "blocked" and final["reason"]["code"] == "checkpoint_integrity"
        assert not final["receipts"] and not final["execution"]["step_attempts"]
    finally:
        service.close()
