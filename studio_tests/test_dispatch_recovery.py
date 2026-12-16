"""AR-24. Interrupt a real, signed SQLite run at the broker and graph boundaries."""

from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest
from langgraph.types import Command
from workflow_studio_server import reviews
from workflow_studio_server.broker.client import call_id
from workflow_studio_server.contracts import Denied
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active
from studio_tests.test_pricing_runtime import _decide, _model_receipt, _studio, _submit


class PowerLoss(BaseException):
    pass


def admit(service):
    spec = review_template()
    service.save("lab", spec, 0)
    release = publish_active(service, "lab", spec.id, 1)
    return service.submit("lab", release["id"], spec.example_input, "dispatch-recovery")["id"]


def watch(service, calls, *, target=None, fault=None):
    invoke = service.broker.invoke

    def counting(call):
        calls.append(call)
        if call.binding.step_id == target:
            fault(call)
        return invoke(call)

    service.broker.invoke = counting
    service.broker_client._sleep = lambda _: None


def lose_reply(_):
    raise PowerLoss()


def interrupt(service, node, stage, error=PowerLoss):
    def stop(point, run_id, node_id=""):
        if point == stage and node_id == node:
            raise error("private test content")

    service._boundary = stop


def finish(service, run_id):
    waiting = service.view("lab", run_id)
    assert waiting["status"] == "awaiting_review", waiting.get("reason")
    approved = _decide(service, waiting)
    assert _decide(service, waiting) == approved
    assert service.work_next() and not service.work_next()
    result = service.view("lab", run_id)
    assert result["status"] == "completed" and result["result"]["review"] == "approved"
    assert len(service.items("review", "lab")) == 1
    receipts = service.items("receipt", "lab")
    assert Counter(r["node_id"] for r in receipts) == Counter(dict.fromkeys(result["receipts"], 1))
    review = next(r for r in receipts if r["operation_id"] == "review")
    assert review["payload"]["decision_id"] == approved["decision"]["id"]
    return result


@pytest.mark.parametrize("node", ["case", "draft"])
@pytest.mark.parametrize(
    "stage", ["before_dispatch", "during_call", "after_dispatch", "before_commit", "after_commit"]
)
def test_restart_reconciles_calls_and_publishes_once(tmp_path, node, stage):
    path = tmp_path / "restart.sqlite"
    calls = []
    service = Studio(path)
    try:
        run_id = admit(service)
        watch(service, calls, target=node if stage == "during_call" else None, fault=lose_reply)
        interrupt(service, node, stage)
        with pytest.raises(PowerLoss):
            service.work_next()
        committed = service.view("lab", run_id)["receipts"]
        key = call_id("lab", run_id, node)
        intent = service.get("broker_intent", key, "lab")
        ledger = service.get("broker_attempts", key, "lab")
        assert ledger["attempts"] == 1 and ledger["generation"]
        if node == "draft":
            used = service.get("model_use", run_id, "lab")
            assert used["calls"] == 1 and used["tokens"] > 0
    finally:
        service.close()

    service = Studio(path)
    try:
        watch(service, calls)
        assert service.view("lab", run_id)["status"] == "recovering"
        assert service.work_next()
        result = finish(service, run_id)
        assert committed.items() <= result["receipts"].items()
        attempts = [c.binding for c in calls if c.binding.step_id == node]
        assert [b.attempt for b in attempts] == (
            [1] if stage == "after_commit" else [2] if stage == "before_dispatch" else [1, 2]
        )
        assert all(b.call_id == key and b.same_call(attempts[0]) for b in attempts)
        assert service.get("broker_intent", key, "lab") == intent
        saved = service.get("broker_receipt", result["receipts"][node], "lab")
        assert saved["binding"] == asdict(attempts[-1])
        assert len(service.items("broker_receipt", "lab")) == 3
        if node == "draft":
            final = service.get("model_use", run_id, "lab")
            assert final["calls"] == attempts[-1].attempt
            assert final["tokens"] >= used["tokens"]
    finally:
        service.close()


@pytest.mark.parametrize(
    "stage", ["before_dispatch", "after_dispatch", "before_commit", "after_commit"]
)
def test_worker_failure_uses_the_same_reconciliation_without_restart(tmp_path, stage):
    service = Studio(tmp_path / "worker.sqlite")
    try:
        run_id = admit(service)
        calls = []
        watch(service, calls)
        boundary = service._boundary
        interrupt(service, "case", stage, RuntimeError)
        assert service.work_next()
        service._boundary = boundary
        assert service.view("lab", run_id)["status"] == "recovering"
        assert service.work_next()
        finish(service, run_id)
        assert len([c for c in calls if c.binding.step_id == "case"]) == (
            2 if stage in ("after_dispatch", "before_commit") else 1
        )
        assert "private test content" not in repr(service.items("checkpoint", "lab"))
    finally:
        service.close()


@pytest.mark.parametrize(
    "limit", ["model_calls_per_run", "model_tokens_per_run", "model_tokens_per_day"]
)
def test_unanswered_model_reservation_survives_restart_and_exhausts_limit(
    tmp_path, limit, monkeypatch
):
    service, release = _studio(tmp_path)
    calls = []
    try:
        service.broker_client.limits[limit] = 1
        watch(service, calls, target="summary", fault=lose_reply)
        with pytest.raises(PowerLoss):
            _submit(service, release)
        run_id = service.items("run", "lab")[0]["id"]
        used = service.get("model_use", run_id, "lab")
        assert used["calls"] == 1 and used["tokens"] > 0
        assert service.items("model_use_day", "_deployment")[0]["tokens"] == used["tokens"]
    finally:
        service.close()
    monkeypatch.setattr(Studio, "clock", staticmethod(service.clock))
    reopened = Studio(tmp_path / "runs.sqlite", key_provider=lambda: service._ring)
    try:
        reopened.broker_client.limits[limit] = 1
        watch(reopened, calls)
        assert reopened.work_next(), reopened.get("run", run_id, "lab")["reason"]
        result = finish(reopened, run_id)
        assert len([c for c in calls if c.operation.effect == "generate"]) == 1
        assert reopened.get("model_use", run_id, "lab") == used
        receipt = _model_receipt(reopened, result)
        assert receipt["model"]["status"] == "unavailable" and not receipt["payload"]
        assert reopened.get("broker_receipt", receipt["id"], "lab")["status"] == "limited"
    finally:
        reopened.close()


@pytest.mark.parametrize("node", ["case", "summary"])
def test_partial_attempt_window_survives_crash_and_exhaustion(tmp_path, node, monkeypatch):
    service, release = _studio(tmp_path)
    calls = []
    moment = datetime(2026, 12, 3, tzinfo=UTC)

    def cut_off(call):
        if call.binding.attempt == 2:
            raise PowerLoss()
        raise ConnectionError()

    target = "assess" if node == "case" else "summary"
    try:
        service.hold_clock = lambda: moment
        watch(service, calls, target=target, fault=cut_off)
        with pytest.raises(PowerLoss):
            _submit(service, release)
        run_id = service.items("run", "lab")[0]["id"]
    finally:
        service.close()
    monkeypatch.setattr(Studio, "clock", staticmethod(service.clock))
    reopened = Studio(tmp_path / "runs.sqlite", key_provider=lambda: service._ring)
    try:
        reopened.hold_clock = lambda: moment
        watch(reopened, calls, target=target, fault=cut_off)
        assert reopened.work_next()
        attempts = [c.binding for c in calls if c.binding.step_id == target]
        assert [b.attempt for b in attempts] == [1, 2, 3] and attempts[0].same_call(attempts[-1])
        if node == "case":
            held = reopened.get("run", run_id, "lab")
            assert held["_source_hold"]["retries"] == 1 and not reopened.work_next()
            moment += timedelta(hours=24)
            assert reopened.work_next()
            assert reopened.view("lab", run_id)["reason"]["code"] == "source_wait_expired"
        else:
            assert reopened.get("model_use", run_id, "lab")["calls"] == 3
            assert not _model_receipt(reopened, finish(reopened, run_id))["payload"]
    finally:
        reopened.close()


@pytest.mark.parametrize("damage", ["generation", "intent", "inputs", "revoked"])
def test_mismatched_or_revoked_dispatch_is_never_reissued(tmp_path, damage):
    service = Studio(tmp_path / "tamper.sqlite")
    try:
        run_id = admit(service)
        interrupt(service, "case", "after_dispatch")
        with pytest.raises(PowerLoss):
            service.work_next()
        key = call_id("lab", run_id, "case")
        if damage == "generation":
            ledger = service.get("broker_attempts", key, "lab")
            ledger["generation"] = "0" * 64
            service.put("broker_attempts", key, "lab", ledger)
        elif damage == "intent":
            intent = service.get("broker_intent", key, "lab")
            intent["operation"]["effect"] = "write"
            service.put("broker_intent", key, "lab", intent)
        elif damage == "inputs":
            run = service.get("run", run_id, "lab")
            run["inputs"]["case_id"] = "CASE-1043"
            service.put("run", run_id, "lab", run)
        else:
            service.revoke("lab", "author", "submit", actor="grant_admin")
        calls = []
        watch(service, calls)
        service.recover_worker()
        service.work_next()
        blocked = service.view("lab", run_id)
        assert blocked["status"] == "blocked" and not blocked["receipts"] and not calls
        assert (
            blocked["reason"]["code"]
            == {
                "intent": "outcome_unknown",
                "generation": "checkpoint_integrity",
                "inputs": "checkpoint_integrity",
                "revoked": "access_revoked",
            }[damage]
        )
    finally:
        service.close()


def test_receipt_must_match_attempt_and_broker_observation(tmp_path):
    service = Studio(tmp_path / "bound.sqlite")
    try:
        run_id = admit(service)
        assert service.work_next()
        receipt_id = service.view("lab", run_id)["receipts"]["case"]
        saved = service.get("broker_receipt", receipt_id, "lab")
        for damaged in (
            {**saved, "binding": {**saved["binding"], "attempt": 2}},
            {**saved, "observation": {**saved["observation"], "output_digest": "0" * 64}},
        ):
            service.put("broker_receipt", receipt_id, "lab", damaged)
            with pytest.raises(Denied, match="evidence_integrity"):
                service.receipt("lab", run_id, receipt_id)
        service.put("broker_receipt", receipt_id, "lab", saved)
        with service.db:
            service.db.execute(
                "DELETE FROM documents WHERE kind='broker_receipt' AND id=?", (receipt_id,)
            )
        with pytest.raises(Denied, match="evidence_integrity"):
            service.receipt("lab", run_id, receipt_id)
    finally:
        service.close()


def test_resume_is_tied_to_latest_interrupt_and_durable_decision(tmp_path, monkeypatch):
    from langgraph.graph.state import CompiledStateGraph

    service = Studio(tmp_path / "decision.sqlite")
    try:
        run_id = admit(service)
        invocations = []
        invoke = CompiledStateGraph.invoke

        def record(graph, value, *, config, **kwargs):
            assert config["configurable"] == {"thread_id": run_id}
            assert kwargs["durability"] == "sync"
            invocations.append(value)
            return invoke(graph, value, config=config, **kwargs)

        monkeypatch.setattr(CompiledStateGraph, "invoke", record)
        interrupt(service, "case", "after_dispatch")
        with pytest.raises(PowerLoss):
            service.work_next()
        service.recover_worker()
        service._boundary = lambda *_: None
        assert service.work_next()
        head = service.get("checkpoint_head", run_id, "lab")
        checkpoint = service.store.get_checkpoint("lab", run_id, head["id"])
        (pause,) = [w["value"][0] for w in checkpoint["writes"] if w["channel"] == "__interrupt__"]
        result = finish(service, run_id)
        saved = reviews.record(service, "lab", result["approval"]["review_id"])
        initial, recovered, resumed = invocations
        assert initial == {"run_id": run_id, "outcome": "next"} and recovered is None
        assert isinstance(resumed, Command)
        assert resumed.resume == {pause["id"]: saved["decision"]["id"]}
    finally:
        service.close()


@pytest.mark.parametrize("mismatch", ["task", "answer", "unanswered"])
def test_review_controls_are_for_the_current_task_and_decision(tmp_path, mismatch, monkeypatch):
    from langgraph.graph.state import CompiledStateGraph

    service = Studio(tmp_path / "control.sqlite")
    try:
        run_id = admit(service)
        if mismatch == "unanswered":
            interrupt(service, "", "review_interrupt_saved")
            with pytest.raises(PowerLoss):
                service.work_next()
            service.recover_worker()
        else:
            assert service.work_next()
            _decide(service, service.view("lab", run_id))
            head = service.get("checkpoint_head", run_id, "lab")["id"]
            saved = service.store.get_checkpoint("lab", run_id, head)
            (pause,) = [w for w in saved["writes"] if w["channel"] == "__interrupt__"]
            if mismatch == "task":
                pause["task"] = "00000000-0000-0000-0000-000000000000"
            else:
                saved["writes"].append(
                    {
                        **pause,
                        "index": -4,
                        "channel": "__resume__",
                        "value": ["dec_" + "0" * 24],
                    }
                )
            service.store.put_checkpoint("lab", run_id, head, saved)
        monkeypatch.setattr(
            CompiledStateGraph, "invoke", lambda *_a, **_k: pytest.fail("unsafe invoke")
        )
        assert service.work_next()
        final = service.view("lab", run_id)
        if mismatch == "unanswered":
            assert final["status"] == "awaiting_review"
        else:
            assert final["reason"]["code"] == "checkpoint_integrity"
        assert final["result"] is None and "review" not in final["receipts"]
    finally:
        service.close()


def test_third_lost_model_reply_is_exhausted_on_restart(tmp_path, monkeypatch):
    service, release = _studio(tmp_path)
    calls = []
    try:

        def lose_third(call):
            if call.binding.attempt == 3:
                raise PowerLoss()
            raise ConnectionError()

        watch(service, calls, target="summary", fault=lose_third)
        with pytest.raises(PowerLoss):
            _submit(service, release)
        run_id = service.items("run", "lab")[0]["id"]
    finally:
        service.close()
    monkeypatch.setattr(Studio, "clock", staticmethod(service.clock))
    reopened = Studio(tmp_path / "runs.sqlite", key_provider=lambda: service._ring)
    try:
        watch(reopened, calls)
        assert reopened.work_next()
        result = finish(reopened, run_id)
        assert [c.binding.attempt for c in calls if c.operation.effect == "generate"] == [1, 2, 3]
        assert not _model_receipt(reopened, result)["payload"]
        assert reopened.get("model_use", run_id, "lab")["calls"] == 3
    finally:
        reopened.close()


@pytest.mark.parametrize("fault", ["revoke", "takeover"])
def test_stale_attempt_may_neither_retry_nor_settle(tmp_path, fault):
    service = Studio(tmp_path / "fenced.sqlite")
    calls = []
    try:
        run_id = admit(service)

        def fence(_):
            if fault == "revoke":
                service.revoke("lab", "author", "submit", actor="grant_admin")
            else:
                service.recover_worker()
            raise ConnectionError()

        watch(service, calls, target="draft", fault=fence)
        assert service.work_next()
        state = service.view("lab", run_id)
        assert "draft" not in state["receipts"] and not state["result"]
        assert len([c for c in calls if c.operation.effect == "generate"]) == 1
        attempt = service.get("broker_attempts", call_id("lab", run_id, "draft"), "lab")
        assert attempt["charges"][-1]["status"] == "reserved"
        assert state["status"] == ("blocked" if fault == "revoke" else "recovering")
    finally:
        service.close()


def test_a_late_reply_cannot_clear_the_original_source_deadline(tmp_path):
    service = Studio(tmp_path / "late.sqlite")
    moment = datetime(2026, 12, 3, tzinfo=UTC)
    service.hold_clock = lambda: moment
    try:
        run_id = admit(service)

        def late(call):
            nonlocal moment
            if call.binding.attempt < 4:
                raise ConnectionError()
            moment += timedelta(hours=24)

        calls = []
        watch(service, calls, target="case", fault=late)
        assert service.work_next() and not service.work_next()
        moment += timedelta(minutes=1)
        assert service.work_next()
        final = service.view("lab", run_id)
        assert final["status"] == "blocked" and final["reason"]["code"] == "source_wait_expired"
        assert not final["receipts"] and len(calls) == 4
    finally:
        service.close()


@pytest.mark.parametrize("fault", ["charge", "run_tokens", "day_tokens"])
def test_missing_model_charge_never_reopens_the_budget(tmp_path, fault):
    service = Studio(tmp_path / "lost-charge.sqlite")
    try:
        run_id = admit(service)
        calls = []
        watch(service, calls, target="draft", fault=lose_reply)
        with pytest.raises(PowerLoss):
            service.work_next()
        key = call_id("lab", run_id, "draft")
        ledger = service.get("broker_attempts", key, "lab")
        if fault == "charge":
            ledger["charges"].clear()
            service.put("broker_attempts", key, "lab", ledger)
        elif fault == "run_tokens":
            service.put("model_use", run_id, "lab", {"calls": 0, "tokens": 0})
        else:
            service.put("model_use_day", ledger["charges"][0]["day"], "_deployment", {"tokens": 0})
        service.recover_worker()
        assert service.view("lab", run_id)["reason"]["code"] == "checkpoint_integrity"
        assert not service.work_next()
    finally:
        service.close()


@pytest.mark.parametrize("node", ["case", "draft"])
def test_legacy_bound_dispatch_keeps_its_call_id_and_unknown_spend(tmp_path, node):
    service = Studio(tmp_path / "prior.sqlite")
    calls = []
    try:
        run_id = admit(service)
        watch(service, calls, target=node, fault=lose_reply)
        with pytest.raises(PowerLoss):
            service.work_next()
        raw = service.get("run", run_id, "lab")
        raw["_execution"].pop("dispatch")
        raw["_execution"]["version"] = 1
        raw["_execution"].pop("checkpoint")  # Pre-stamp UAT-3 admission.
        key = call_id("lab", run_id, node)
        service.put("broker_attempts", key, "lab", {"attempts": 1})
        service.put("run", run_id, "lab", raw)
        if node == "draft":
            with service.db:
                service.db.execute(
                    "DELETE FROM documents WHERE kind IN ('model_use', 'model_use_day')"
                )
        service.recover_worker()
        assert service.view("lab", run_id)["status"] == "recovering"
        assert (
            service.get("run", run_id, "lab")["_execution"]["dispatch"]["intent"]["binding"][
                "call_id"
            ]
            == key
        )
        if node == "draft":
            # A pre-reservation writer could have sent the full run allowance.
            assert (
                service.get("model_use", run_id, "lab")["tokens"]
                >= service.broker_client.limits["model_tokens_per_run"]
            )
        else:
            assert service.get("broker_attempts", key, "lab")["attempts"] == 1
    finally:
        service.close()


def test_committed_decision_receipt_survives_worker_failure_before_checkpoint(tmp_path):
    service = Studio(tmp_path / "decision-receipt.sqlite")
    try:
        run_id = admit(service)
        assert service.work_next()
        _decide(service, service.view("lab", run_id))
        interrupt(service, "review", "review_completed", RuntimeError)
        assert service.work_next()
        committed = service.view("lab", run_id)
        assert committed["status"] == "recovering"
        service._boundary = lambda *_: None
        assert service.work_next() and not service.work_next()
        after = service.view("lab", run_id)
        assert after["status"] == "completed" and len(service.items("review", "lab")) == 1
        assert after["receipts"]["review"] == committed["receipts"]["review"]
        assert len(service.items("receipt", "lab")) == len(after["receipts"])
    finally:
        service.close()


def test_unbound_output_is_refused_before_a_step_receipt_can_be_saved(tmp_path):
    from dataclasses import replace

    service = Studio(tmp_path / "output.sqlite")
    try:
        run_id = admit(service)
        invoke = service.broker.invoke

        def mixed_up(call):
            answer = invoke(call)
            return replace(answer, observation=replace(answer.observation, output_digest="0" * 64))

        service.broker.invoke = mixed_up
        assert service.work_next()
        final = service.view("lab", run_id)
        assert final["status"] == "blocked" and final["reason"]["code"] == "receipt_unbound"
        assert not final["receipts"]
    finally:
        service.close()


def test_a_replaced_reservation_stops_the_call_before_io(tmp_path):
    service = Studio(tmp_path / "replaced.sqlite")
    try:
        run_id = admit(service)
        calls = []
        watch(service, calls)

        def replace(point, run_id, node_id=""):
            if point == "before_dispatch" and node_id == "case":
                key = call_id("lab", run_id, node_id)
                intent = service.get("broker_intent", key, "lab")
                intent["binding"]["run_id"] = "run_" + "0" * 24
                service.put("broker_intent", key, "lab", intent)

        service._boundary = replace
        assert service.work_next()
        final = service.view("lab", run_id)
        assert final["status"] == "blocked" and not final["receipts"] and not calls
    finally:
        service.close()


def test_a_legacy_held_read_resumes_with_the_next_numbered_attempt(tmp_path):
    service = Studio(tmp_path / "old-hold.sqlite")
    calls = []
    moment = datetime(2026, 12, 3, tzinfo=UTC)
    service.hold_clock = lambda: moment
    try:
        run_id = admit(service)

        def fail_first_window(call):
            if call.binding.attempt <= 3:
                raise ConnectionError()

        watch(service, calls, target="case", fault=fail_first_window)
        assert service.work_next()
        held = service.get("run", run_id, "lab")
        held["_execution"]["version"] = 1
        held["_execution"].pop("checkpoint")  # Pre-stamp UAT-3 admission.
        service.put("run", run_id, "lab", held)
        key = call_id("lab", run_id, "case")
        service.put("broker_attempts", key, "lab", {"attempts": 3})
        moment += timedelta(minutes=1)
        assert service.work_next()
        done = finish(service, run_id)
        assert (
            service.get("broker_receipt", done["receipts"]["case"], "lab")["binding"]["attempt"]
            == 4
        )
        assert [c.binding.attempt for c in calls if c.binding.call_id == key] == [1, 2, 3, 4]
    finally:
        service.close()


def test_model_charge_and_final_settlement_stay_on_the_reservation_day(tmp_path, monkeypatch):
    from workflow_studio_server.broker import client

    day = "2026-12-03"
    monkeypatch.setattr(client, "_today", lambda: day)
    service = Studio(tmp_path / "midnight.sqlite")
    try:
        run_id = admit(service)

        def midnight(call):
            nonlocal day
            used = service.get("model_use_day", day, "_deployment")
            assert used["tokens"] == call.limits.max_model_tokens > 0
            day = "2026-12-04"

        calls = []
        watch(service, calls, target="draft", fault=midnight)
        assert service.work_next()
        done = finish(service, run_id)
        observation = service.get("broker_receipt", done["receipts"]["draft"], "lab")["observation"]
        reported = observation["input_tokens"] + observation["output_tokens"]
        assert service.get("model_use_day", "2026-12-03", "_deployment") == {"tokens": reported}
        assert service.get("model_use_day", "2026-12-04", "_deployment", required=False) is None
    finally:
        service.close()


def test_resealed_step_output_disagrees_with_its_committed_broker_record(tmp_path):
    from workflow_studio_server.contracts import digest

    service = Studio(tmp_path / "step-output.sqlite")
    try:
        run_id = admit(service)
        assert service.work_next()
        receipt_id = service.view("lab", run_id)["receipts"]["case"]
        saved = service.get("receipt", receipt_id, "lab")
        saved["payload"]["description"] = "A different synthetic observation"
        saved["content_digest"] = digest(saved["payload"])
        service.put("receipt", receipt_id, "lab", saved)
        with pytest.raises(Denied, match="evidence_integrity"):
            service.receipt("lab", run_id, receipt_id)
    finally:
        service.close()


def test_an_over_budget_reply_is_charged_but_cannot_supply_a_draft(tmp_path):
    service, release = _studio(tmp_path)
    try:
        service.broker_client.limits["model_tokens_per_run"] = 1
        result = _submit(service, release)
        assert result["status"] == "awaiting_review"
        receipt = _model_receipt(service, result)
        assert not receipt["payload"] and receipt["model"]["status"] == "unavailable"
        usage = service.get("model_use", result["id"], "lab")
        assert usage["calls"] == 1 and usage["tokens"] > 1
        assert service.get("broker_receipt", receipt["id"], "lab")["status"] == "limited"
    finally:
        service.close()
