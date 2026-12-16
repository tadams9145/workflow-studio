"""Recovery between the UAT-3 step write, the broker's reply and the receipt commit."""

import sqlite3
from contextlib import closing

import pytest
from workflow_studio_server import finance
from workflow_studio_server.broker.client import call_id
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.runtime import Studio

from studio_tests.test_dispatch_recovery import PowerLoss, admit, finish, interrupt, watch


@pytest.mark.parametrize("node", ["case", "draft"])
def test_transient_receipt_failure_reconciles_the_settled_attempt(tmp_path, monkeypatch, node):
    with closing(Studio(tmp_path / "retry.sqlite")) as service:
        run_id = admit(service)
        calls = []
        watch(service, calls)
        write = finance.write
        failed = False

        def once(studio, team, kind, key, body):
            nonlocal failed
            write(studio, team, kind, key, body)
            if not failed and kind == "receipt" and body["node_id"] == node:
                failed = True
                raise sqlite3.OperationalError("synthetic write interruption")

        monkeypatch.setattr(finance, "write", once)
        assert service.work_next() and failed
        current = service.view("lab", run_id)
        assert current["status"] == "recovering" and node not in current["receipts"]
        assert all(r["node_id"] != node for r in service.items("receipt", "lab"))
        key = call_id("lab", run_id, node)
        ledger = service.get("broker_attempts", key, "lab")
        assert ledger["attempts"] == 1 and ledger["charges"][0]["status"] == "ok"
        assert "receipt_id" not in ledger
        assert service.work_next()
        result = finish(service, run_id)
        ledger = service.get("broker_attempts", key, "lab")
        assert ledger["attempts"] == 2 and ledger["receipt_id"] == result["receipts"][node]
        assert [c.binding.attempt for c in calls if c.binding.call_id == key] == [1, 2]
        if node == "draft":
            assert service.get("model_use", run_id, "lab")["calls"] == 2


def _old_start(service, monkeypatch, node):
    """UAT-3 persisted a started invocation before its first intent or broker attempt."""
    run_id = admit(service)
    original = service.broker_client.prepare

    def prepare(step, operation, values):
        if step.step_id != node:
            original(step, operation, values)

    monkeypatch.setattr(service.broker_client, "prepare", prepare)
    interrupt(service, node, "before_dispatch")
    with pytest.raises(PowerLoss):
        service.work_next()
    run = service.get("run", run_id, "lab")
    execution = run["_execution"]
    slot = execution.pop("dispatch")
    execution.pop("checkpoint")
    execution["version"] = 1
    service.put("run", run_id, "lab", run)
    key = call_id("lab", run_id, node)
    for kind in ("broker_intent", "broker_attempts"):
        assert service.get(kind, key, "lab", required=False) is None
    return run, slot


def test_legacy_pre_intent_read_starts_at_attempt_one_on_its_original_invocation(
    tmp_path, monkeypatch
):
    path = tmp_path / "legacy-start.sqlite"
    with closing(Studio(path)) as service:
        run, slot = _old_start(service, monkeypatch, "case")
        key = call_id("lab", run["id"], "case")
    with closing(Studio(path)) as service:
        assert service.view("lab", run["id"])["status"] == "recovering"
    with closing(Studio(path)) as service:
        calls = []
        watch(service, calls)
        assert service.work_next()
        final = finish(service, run["id"])
        case = service.receipt("lab", run["id"], final["receipts"]["case"])
        assert case["invocation_id"] == slot["invocation_id"]
        assert service.get("broker_intent", key, "lab") == slot["intent"]
        assert service.get("broker_attempts", key, "lab")["attempts"] == 1
        assert [c.binding.attempt for c in calls if c.binding.call_id == key] == [1]


@pytest.mark.parametrize("fault", ["model", "attempts", "intent", "modern", "prior_window"])
def test_the_pre_intent_exception_is_limited_to_a_first_legacy_read(tmp_path, monkeypatch, fault):
    path = tmp_path / "ambiguous.sqlite"
    with closing(Studio(path)) as service:
        node = "draft" if fault == "model" else "case"
        run, slot = _old_start(service, monkeypatch, node)
        key = call_id("lab", run["id"], node)
        if fault == "attempts":
            service.put("broker_attempts", key, "lab", {"attempts": 1})
        if fault == "intent":
            service.put("broker_intent", key, "lab", slot["intent"])
        if fault == "modern":
            run["_execution"]["version"] = 2
        if fault == "prior_window":
            run["_source_hold"] = {"retries": 1}
        service.put("run", run["id"], "lab", run)
    with closing(Studio(path)) as service:
        calls = []
        watch(service, calls)
        service.work_next()
        final = service.view("lab", run["id"])
        assert final["status"] == "blocked" and not calls
        assert node not in final["receipts"] and not final["result"]


@pytest.mark.parametrize("node", ["case", "draft"])
def test_answer_changed_after_broker_validation_cannot_commit(tmp_path, monkeypatch, node):
    with closing(Studio(tmp_path / "altered.sqlite")) as service:
        run_id = admit(service)
        invoke, model = service.invoke, service._model_reply

        def changed_read(operation, inputs):
            payload = invoke(operation, inputs)
            if operation.id == "case.lookup.v1":
                payload["description"] = "Different synthetic description"
            return payload

        def changed_model(operation, inputs):
            payload, details = model(operation, inputs)
            return {**payload, "summary": "Different synthetic summary"}, details

        if node == "case":
            monkeypatch.setattr(service, "invoke", changed_read)
        else:
            monkeypatch.setattr(service, "_model_reply", changed_model)
        assert service.work_next()
        final = service.view("lab", run_id)
        assert final["status"] == "blocked" and final["reason"]["code"] == "receipt_unbound"
        assert node not in final["receipts"] and final["result"] is None
        assert all(r["binding"]["step_id"] != node for r in service.items("broker_receipt", "lab"))


@pytest.mark.parametrize("legacy", [True, False])
def test_readback_binds_the_step_payload_to_the_successful_broker_observation(tmp_path, legacy):
    with closing(Studio(tmp_path / "receipt.sqlite")) as service:
        run_id = admit(service)
        assert service.work_next()
        key = call_id("lab", run_id, "case")
        rid = service.view("lab", run_id)["receipts"]["case"]
        receipt = service.receipt("lab", run_id, rid)
        ledger = service.get("broker_attempts", key, "lab")
        if legacy:
            ledger = {"attempts": ledger["attempts"]}
            service.put("broker_attempts", key, "lab", ledger)
            assert service.receipt("lab", run_id, rid) == receipt
        receipt["payload"]["description"] = "Changed in a second signed record"
        receipt["content_digest"] = digest(receipt["payload"])
        service.put("receipt", rid, "lab", receipt)
        if not legacy:
            ledger["content_digest"] = receipt["content_digest"]
            service.put("broker_attempts", key, "lab", ledger)
        with pytest.raises(Denied, match="evidence_integrity"):
            service.receipt("lab", run_id, rid)
