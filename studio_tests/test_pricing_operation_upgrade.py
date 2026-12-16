"""File-backed pricing upgrades and expired partial snapshots, with synthetic answers."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta

import pytest
from workflow_studio_server import freshness
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.pricing_v2 import admission, operations, pack, scheduling
from workflow_studio_server.pricing_v2.pipeline import Calls, admission_reads, run_review

from studio_tests.test_pricing_v2_operations import READS, Interrupted
from studio_tests.test_pricing_v2_operations import lab as lab

TEAM = "lab"


def _job(lab):
    key = f"admission:{lab.request.reference}"
    return key, lab.studio.get(scheduling.JOBS, key, TEAM)


def _f13_reservation(lab):
    """F13 persisted the four admission fields and pre-journal Calls receipts."""
    s, pending = lab.studio, lab.request
    key, job = _job(lab)
    record = s.get(admission.PENDING, pending.reference, TEAM)
    calls = Calls(lab.worker.broker(), TEAM, job["run_id"], "real", clock=s.clock)
    read = admission_reads(calls, pending.source_request_id)
    observations = asdict(read)
    for field in ("proof", "request_id"):
        observations.pop(field)
    run = {
        "id": job["run_id"],
        "type_id": pack.TYPE_ID,
        "version": 3,
        "workflow_id": pending.workflow_id,
        "release": record["release"],
        "request_id": pending.source_request_id,
        "edition": read.request["edition"],
        "resubmission": read.request["resubmission"],
        "division": read.agreement["division"],
        "submitter": pending.submitter,
        "raiser_directory_id": read.raiser["directory_id"],
        "status": "queued",
        "created_at": record["at"],
        "source_mark": "synthetic",
    }
    reserved = f"{run['request_id']}#{run['resubmission']}"
    reservation = {"job": key, "run": run, "observations": observations, "receipts": calls.receipts}
    with s.lock, s.store.write():
        s.put(scheduling.RESERVATIONS, reserved, TEAM, reservation)
        s.put(scheduling.JOBS, key, TEAM, {**job, "reservation": reserved})
    lab.service.calls.clear()
    return run


def _f13_refreshed(lab, *, packet_version=3):
    run = _f13_reservation(lab)
    s = lab.studio
    calls = Calls(lab.worker.broker(), TEAM, f"{run['id']}:refresh-2", "real", clock=s.clock)
    result = run_review(
        calls,
        run["request_id"],
        edition=run["edition"],
        type_version=packet_version,
        model_budget_unverified=True,
    )
    # F13 incremented the counter even when the next reread kept the same packet.
    run.update(
        status=result.status,
        packet=result.packet,
        receipts=result.receipts,
        source_evidence=result.source_evidence,
        evidence_generation=3,
        executed_at=s.clock(),
    )
    key, job = _job(lab)
    record = s.get(admission.PENDING, lab.request.reference, TEAM)
    with s.lock, s.store.write():
        s.put(admission.RUNS, run["id"], TEAM, run)
        s.put(admission.RECORDS, job["reservation"], TEAM, {"run_id": run["id"]})
        s.put(
            admission.PENDING,
            lab.request.reference,
            TEAM,
            {**record, "state": "admitted", "run_id": run["id"], "existing": False},
        )
        scheduling.finish(s, TEAM, key, published=True)
        scheduling.finish(s, TEAM, f"expire:{key}")
        admission._schedule_run(s, TEAM, run)
    lab.service.calls.clear()
    return run


def _advance(lab, monkeypatch, *, price=None):
    s = lab.studio
    s.review_policy = freshness.Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
    later = (datetime.fromisoformat(s.clock()) + timedelta(seconds=90)).isoformat()
    s.clock = lambda: later
    invoke = lab.service.invoke

    def moved(call):
        answer = invoke(call)
        if call.operation.effect != "read":
            return answer
        output = {**answer.output, "as_of": later}
        if call.operation.id == "source:lines" and price is not None:
            output["data"][0]["requested_price"] = price
        return replace(
            answer,
            output=output,
            observation=replace(answer.observation, output_digest=digest(output)),
        )

    monkeypatch.setattr(lab.service, "invoke", moved)
    return later


def _lose_reply(lab, monkeypatch, operation):
    invoke = lab.service.invoke

    def lost(call):
        answer = invoke(call)
        if call.operation.id == operation:
            raise Interrupted()
        return answer

    with monkeypatch.context() as patch:
        patch.setattr(lab.service, "invoke", lost)
        with pytest.raises(Interrupted):
            lab.run()
    lab.restart()


def test_f13_generation_preserves_older_receipts_and_never_mints_ai_budget(lab, monkeypatch):
    before = _f13_refreshed(lab)
    assert admission._verified(before)
    lab.restart()
    stamp = _advance(lab, monkeypatch)
    key = before["id"]
    lab.worker.refresh(TEAM, key)
    same = lab.studio.get(admission.RUNS, key, TEAM)
    assert same["source_evidence"]["as_of"] == stamp
    assert same["receipts"] == before["receipts"] and same["packet"] == before["packet"]
    assert "receipt_proof" not in same and admission._verified(same)
    for price in ("0.00", "0.01"):
        _advance(lab, monkeypatch, price=price)
        lab.worker.refresh(TEAM, key)
        changed = lab.studio.get(admission.RUNS, key, TEAM)
        assert changed["packet"]["comparison"][0]["source"]["requested_price"] == price
        assert changed["evidence_generation"] > before["evidence_generation"]
        assert changed["receipt_proof"] and admission._verified(changed)
        assert changed["packet"]["draft"] is None
    assert [c.operation.id for c in lab.service.calls] == READS * 3
    assert not lab.studio.items("model_use", TEAM)
    docs = operations.retention_documents(lab.studio, TEAM, key)
    assert (operations.JOURNAL, key) in docs
    assert sum(kind == operations.HISTORY for kind, _ in docs) == 2


def test_f13_private_reservation_restarts_on_the_same_record_without_model_work(lab, monkeypatch):
    original = _f13_reservation(lab)
    lab.restart()
    _lose_reply(lab, monkeypatch, "source:lines")
    run = lab.run()
    assert all(run[name] == value for name, value in original.items() if name != "status")
    assert run["status"] == "in_review" and admission._verified(run)
    assert run["packet"]["draft"] is None
    assert not lab.studio.get(operations.JOURNAL, run["id"], TEAM)["known_budget"]
    assert [c.operation.id for c in lab.service.calls] == [*READS[:4], *READS[3:]]
    assert lab.service.calls[0].inputs["edition"] == original["edition"]
    assert not lab.studio.items(scheduling.RESERVATIONS, TEAM)
    assert not lab.studio.items(operations.OUTPUTS, TEAM)


@pytest.mark.parametrize("fault", ["observation", "binding", "run", "digest", "proof"])
def test_mixed_or_damaged_reservations_never_use_the_upgrade_path(lab, fault):
    _f13_reservation(lab)
    _, job = _job(lab)
    key = job["reservation"]
    saved = lab.studio.get(scheduling.RESERVATIONS, key, TEAM)
    if fault == "observation":
        saved["observations"]["request"]["notes"] = "other"
    elif fault == "binding":
        saved["receipts"][0]["binding"] = {}
    elif fault == "run":
        saved["run"]["resubmission"] += 1
    elif fault == "digest":
        saved["receipts"][1]["source"]["digest"] = "0" * 64
    else:
        saved["observations"]["proof"] = "0" * 64
    lab.studio.put(scheduling.RESERVATIONS, key, TEAM, saved)
    with pytest.raises(Denied) as failure:
        lab.run()
    assert failure.value.code == "receipt_unbound"
    assert not lab.service.calls and not lab.studio.items(admission.RUNS, TEAM)


def test_losing_a_current_proof_or_journal_does_not_create_legacy_work(lab, monkeypatch):
    run = lab.run()
    run.pop("receipt_proof")
    assert not admission._verified(run)
    key = run["id"]
    with lab.studio.store.write() as tx:
        tx.delete(operations.JOURNAL, key, TEAM)
    lab.service.calls.clear()
    _advance(lab, monkeypatch)
    with pytest.raises(Denied) as failure:
        lab.worker.refresh(TEAM, key)
    assert failure.value.code == "receipt_unbound"
    assert not lab.service.calls


@pytest.mark.parametrize("lost", ["source:raiser", "source:approval-levels", pack.EXTRACT])
def test_expired_partial_snapshot_restarts_with_fresh_pinned_reads(lab, monkeypatch, lost):
    _lose_reply(lab, monkeypatch, lost)
    key = lab.service.calls[0].binding.run_id
    before = lab.studio.get(operations.JOURNAL, key, TEAM)
    lab.service.calls.clear()
    stamp = _advance(lab, monkeypatch, price="0.00")
    run = lab.run()
    assert run["id"] == key and run["evidence_generation"] == before["generation"] + 1
    assert [c.operation.id for c in lab.service.calls] == [*READS, pack.EXTRACT, pack.SUMMARY]
    assert lab.service.calls[0].inputs["edition"] == before["edition"]
    assert run["packet"]["comparison"][0]["source"]["requested_price"] == "0.00"
    assert run["source_evidence"]["as_of"] == stamp and admission._verified(run)
    assert lab.studio.get("model_use", key, TEAM)["calls"] == 2 + int(lost == pack.EXTRACT)
    assert lab.studio.get(operations.HISTORY, f"{key}:1", TEAM) == {**before, "closed": True}
    assert not lab.studio.items(operations.OUTPUTS, TEAM)


@pytest.mark.parametrize("expire_after", [READS[-1], pack.EXTRACT, pack.SUMMARY])
def test_expiry_during_work_defers_without_further_model_calls_or_publication(
    lab, monkeypatch, expire_after
):
    s = lab.studio
    s.review_policy = freshness.Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
    invoke = lab.service.invoke

    def slow(call):
        answer = invoke(call)
        if call.operation.id == expire_after:
            later = (datetime.fromisoformat(s.clock()) + timedelta(seconds=90)).isoformat()
            s.clock = lambda: later
        return answer

    monkeypatch.setattr(lab.service, "invoke", slow)
    with pytest.raises(Denied) as waiting:
        lab.run()
    assert waiting.value.code == admission.IN_PROGRESS
    assert lab.service.calls[-1].operation.id == expire_after
    assert not s.items(admission.RUNS, TEAM)
    assert not s.items(admission.PINS, TEAM)
    _, job = _job(lab)
    assert job["waiting"] == "source" and job["not_before"] > s.clock()
    monkeypatch.setattr(lab.service, "invoke", invoke)
    _advance(lab, monkeypatch, price="0.00")
    run = lab.run()
    assert run["packet"]["comparison"][0]["source"]["requested_price"] == "0.00"


def test_duplicate_settlement_leaves_no_provisional_journal_or_private_outputs(lab):
    run = lab.run()
    before = lab.studio.get(operations.JOURNAL, run["id"], TEAM)
    duplicate = lab.send("duplicate")
    key = f"admission:{duplicate.reference}"
    provisional = lab.studio.get(scheduling.JOBS, key, TEAM)["run_id"]
    result = lab.worker.admit(duplicate)
    assert result.existing and result.run_id == run["id"]
    assert lab.studio.items(operations.JOURNAL, TEAM) == [before]
    assert not operations.retention_documents(lab.studio, TEAM, provisional)
    assert not lab.studio.items(operations.OUTPUTS, TEAM)
    assert lab.studio.get("model_use", run["id"], TEAM)["calls"] == 2


@pytest.mark.parametrize("damage", ["counter", "attempt", "version", "modern"])
def test_only_genuine_old_receipts_qualify_as_legacy(lab, damage):
    run = _f13_refreshed(lab)
    record = run["receipts"][0]
    if damage == "counter":
        record["call_id"] = f"{run['id']}:refresh-4:admission:1"
    elif damage == "attempt":
        record["attempt"] = 0
    elif damage == "version":
        run["evidence_generation"] = 0
    else:
        record["generation"] = run["evidence_generation"]
    assert not admission._verified(run)


@pytest.mark.parametrize("damage", ["proof", "request_id", "record"])
def test_expiry_cannot_hide_damage_to_a_current_reservation(lab, monkeypatch, damage):
    _lose_reply(lab, monkeypatch, "source:lines")
    s = lab.studio
    key, job = _job(lab)
    original = job["reservation"]
    saved = s.get(scheduling.RESERVATIONS, original, TEAM)
    if damage == "record":
        job["reservation"] = original + "1"
        with s.store.write() as tx:
            tx.delete(scheduling.RESERVATIONS, original, TEAM)
            s.put(scheduling.JOBS, key, TEAM, job)
    else:
        saved["observations"][damage] = "other"
    s.put(scheduling.RESERVATIONS, job["reservation"], TEAM, saved)
    _advance(lab, monkeypatch)
    lab.service.calls.clear()
    with pytest.raises(Denied) as failure:
        lab.run()
    assert failure.value.code == "receipt_unbound"
    assert not lab.service.calls and not s.items(admission.RUNS, TEAM)


def test_losing_the_first_unanswered_slot_cannot_reset_its_attempt_count(lab, monkeypatch):
    _lose_reply(lab, monkeypatch, "source:request")
    _, job = _job(lab)
    with lab.studio.store.write() as tx:
        tx.delete(operations.JOURNAL, job["run_id"], TEAM)
    with pytest.raises(Denied) as failure:
        lab.run()
    assert failure.value.code == "receipt_unbound"
    assert len(lab.service.calls) == 1


def test_a_second_restart_during_replacement_reuses_only_new_observations(lab, monkeypatch):
    _lose_reply(lab, monkeypatch, READS[-1])
    lab.service.calls.clear()
    stamp = _advance(lab, monkeypatch, price="0.00")
    _lose_reply(lab, monkeypatch, "source:attachments")
    lab.studio.clock = lambda: stamp
    run = lab.run()
    assert run["evidence_generation"] == 2 and admission._verified(run)
    assert [c.operation.id for c in lab.service.calls] == [
        *READS[:5],
        *READS[4:],
        pack.EXTRACT,
        pack.SUMMARY,
    ]
    assert run["packet"]["comparison"][0]["source"]["requested_price"] == "0.00"


def test_duplicate_waiter_folds_both_private_generations_into_counts(lab, monkeypatch):
    _lose_reply(lab, monkeypatch, "source:lines")
    duplicate = lab.send("follower")
    key = f"admission:{duplicate.reference}"
    s = lab.studio
    with pytest.raises(Denied) as waiting:
        lab.worker.admit(duplicate)
    assert waiting.value.code == admission.IN_PROGRESS
    run = lab.run()
    after = (datetime.fromisoformat(s.clock()) + timedelta(seconds=6)).isoformat()
    s.clock = lambda: after
    result = lab.worker.admit(duplicate)
    assert result.existing and result.run_id == run["id"]
    assert s.get(scheduling.JOBS, key, TEAM)["usage"]["attempts"] == 6
    assert len(s.items(operations.JOURNAL, TEAM)) == 1
    assert not s.items(operations.HISTORY, TEAM)
    assert not s.items(operations.OUTPUTS, TEAM)


def test_abandoned_work_keeps_daily_charge_and_only_content_free_counts(lab, monkeypatch):
    from workflow_studio_server import callers
    from workflow_studio_server.interfaces.admission import Refused

    _lose_reply(lab, monkeypatch, pack.SUMMARY)
    s = lab.studio
    key, job = _job(lab)
    day = s.items("model_use_day", "_deployment")
    charge = s.get("model_use", job["run_id"], TEAM)
    callers.change_block(s, TEAM, "release-owner", "requester", True)
    assert lab.worker.admit(lab.request) == Refused()
    counts = s.get(scheduling.JOBS, key, TEAM)["usage"]
    assert counts == {
        "attempts": 11,
        "unanswered": 1,
        "model_calls": charge["calls"],
        "model_tokens": charge["tokens"],
    }
    assert s.items("model_use_day", "_deployment") == day
    assert not operations.retention_documents(s, TEAM, job["run_id"])
    assert not s.items(operations.OUTPUTS, TEAM)


def test_legacy_refresh_rebuilds_packet_for_frozen_version_even_with_same_source(lab):
    before = _f13_refreshed(lab, packet_version=2)
    lab.restart()
    key = before["id"]
    assert before["release"]["type_pin"]["version"] == 3
    assert operations.receipts_verified(before)
    assert not admission._verified(before)

    def decide(packet):
        return admission.decide(
            lab.studio,
            TEAM,
            "reviewer",
            key,
            "approve",
            not_raiser_confirmed=True,
            packet_digest=packet["digest"],
        )

    with pytest.raises(Denied) as stale:
        decide(before["packet"])
    assert stale.value.code == "review_evidence_stale"
    lab.worker.refresh(TEAM, key)
    current = lab.studio.get(admission.RUNS, key, TEAM)
    assert current["packet"]["type"] == {"id": pack.TYPE_ID, "version": 3}
    assert current["source_evidence"]["digest"] == before["source_evidence"]["digest"]
    assert admission._verified(current)
    assert [c.operation.id for c in lab.service.calls] == READS
    with pytest.raises(Denied) as superseded:
        decide(before["packet"])
    assert superseded.value.code == "review_superseded"
    decide(current["packet"])


def test_verified_unreadable_attachments_leave_one_call_for_summary(lab, monkeypatch):
    from workflow_studio_server.broker.attachments import (
        AttachmentBroker,
        AttachmentUnread,
        ScriptedAttachmentModel,
    )
    from workflow_studio_server.pricing_v2 import real

    def unread(*args):
        raise AttachmentUnread("unsupported_format")

    broker = AttachmentBroker(real.mock_source(), ScriptedAttachmentModel())
    monkeypatch.setattr(broker, "_parse_file", unread)
    lab.studio.broker_client.limits["model_calls_per_run"] = 1
    lab.worker = admission.real_admitter(lab.studio, broker=broker)
    run = lab.run()
    assert admission._verified(run)
    extraction, summary = run["receipts"][-2:]
    assert extraction["operation"] == "direct:" + pack.EXTRACT
    assert extraction["status"] == "ok" and extraction["answered_by"]["data"] == "synthetic"
    assert summary["status"] == "ok" and run["packet"]["draft"] is not None
    assert lab.run() == run
    assert lab.studio.get("model_use", run["id"], TEAM) == {"calls": 1, "tokens": 8000}
    assert sum(row["tokens"] for row in lab.studio.items("model_use_day", "_deployment")) == 8000
