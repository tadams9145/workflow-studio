"""Crash and count the synthetic pricing path. No service, provider or socket is needed."""

from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from workflow_studio_server import callers, demo_identities
from workflow_studio_server.broker.attachments import AttachmentBroker, ScriptedAttachmentModel
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.interfaces.admission import Admitted, Refused
from workflow_studio_server.interfaces.broker import BrokerAnswer, Observation
from workflow_studio_server.pricing_v2 import admission, pack, real, remote
from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker
from workflow_studio_server.pricing_v2.pipeline import Calls, admission_reads, run_review
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.test_pricing_v2_remote import WITH_DOCUMENT, SyntheticService

READS = [
    "source:request",
    "source:raiser",
    "source:agreement",
    "source:lines",
    "source:attachments",
    "source:agreement-prices",
    "source:machine-rates",
    "source:open-changes",
    "source:approval-levels",
]
JOURNAL = "pricing_v2_operations"
OUTPUTS = "pricing_v2_operation_output"


class Interrupted(BaseException):
    """The process stopped. No broker or application error handler should catch this."""


class Lab:
    def __init__(self, path, release):
        self.path = path
        self.key = disposable_store_key()
        self.release = release
        self.service = SyntheticService(real.mock_source())
        self.start()
        demo_identities.seed_demo(self.studio, "lab")
        admission.seed_local_scopes(self.studio, "lab")
        self.request = self.send("one")

    def send(self, key):
        sent = admission.submit(self.studio, "lab", "requester", WITH_DOCUMENT, key, WORKFLOW)
        return admission.pending(self.studio, "lab", sent["reference"])

    def start(self):
        self.studio = Studio(self.path, key_provider=self.key)
        self.studio.broker_client.retry_pause = 0
        self.worker = remote.remote_admitter(self.studio, self.service, profile="development")

    def restart(self):
        self.studio.close()
        self.start()

    def run(self):
        result = self.worker.admit(self.request)
        assert isinstance(result, Admitted)
        return self.studio.get(admission.RUNS, result.run_id, "lab")

    def calls(self, operation):
        return [call for call in self.service.calls if call.operation.id == operation]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    release = active_release(monkeypatch, pin_of(installed_table()))
    release.release.update(operations=pack.operation_digests(3))
    release.release["type_pin"]["version"] = 3
    world = Lab(tmp_path / "operations.sqlite", release)
    try:
        yield world
    finally:
        world.studio.close()


def test_all_nine_observations_and_both_model_calls_survive_settlement_loss(lab, monkeypatch):
    s = lab.studio
    put = s.put

    def lose_settlement(kind, key, team, body):
        if kind == admission.PENDING and body.get("state") == "admitted":
            raise Interrupted()
        put(kind, key, team, body)

    monkeypatch.setattr(s, "put", lose_settlement)
    with pytest.raises(Interrupted):
        lab.run()
    assert not s.items(admission.RUNS, "lab") and not s.items(admission.PINS, "lab")
    actual = [call.operation.id for call in lab.service.calls]
    assert actual == [*READS, pack.EXTRACT, pack.SUMMARY]
    lab.restart()
    run = lab.run()
    assert [call.operation.id for call in lab.service.calls] == actual
    assert run["status"] == "in_review" and run["source_mark"] == "synthetic"
    assert admission._verified(run)
    receipts = run["receipts"]
    assert [r["operation"] for r in receipts] == actual
    assert len({r["call_id"] for r in receipts}) == len(actual)
    for call, receipt in zip(lab.service.calls, receipts, strict=True):
        assert call.binding.run_id == run["id"]
        assert call.binding.call_id == receipt["call_id"]
        assert receipt["binding"]["inputs_digest"] == digest(dict(call.inputs))
        assert receipt["generation"] == run["evidence_generation"]
        assert receipt["observation"]["output_digest"] == receipt["output_digest"]
        if call.operation.effect == "read":
            assert receipt["answered_by"]["data"] == "synthetic"
    assert set(run["source_evidence"]["bindings"]) == set(READS)
    assert run["packet"]["evidence"]["receipts"] == [r["output_digest"] for r in receipts]
    assert not lab.studio.items(OUTPUTS, "lab")


@pytest.mark.parametrize(
    "lost", ["source:raiser", "source:agreement-prices", pack.EXTRACT, pack.SUMMARY]
)
def test_lost_answer_retries_only_its_slot_under_the_original_identity(lab, monkeypatch, lost):
    invoke = lab.service.invoke

    def interrupt(call):
        answer = invoke(call)
        if call.operation.id == lost and len(lab.calls(lost)) == 1:
            raise Interrupted()
        return answer

    monkeypatch.setattr(lab.service, "invoke", interrupt)
    with pytest.raises(Interrupted):
        lab.run()
    lab.restart()
    run = lab.run()
    assert run["status"] == "in_review" and admission._verified(run)
    assert Counter(c.operation.id for c in lab.service.calls) == Counter(
        [*READS, pack.EXTRACT, pack.SUMMARY, lost]
    )
    first, second = lab.calls(lost)
    assert first.binding.same_call(second.binding)
    assert (first.binding.attempt, second.binding.attempt) == (1, 2)
    (receipt,) = [r for r in run["receipts"] if r["operation"] == lost]
    assert receipt["attempt"] == 2
    if first.operation.effect == "generate":
        use = lab.studio.get("model_use", run["id"], "lab")
        assert use["calls"] == 3 and use["tokens"] >= first.limits.max_model_tokens


def test_three_unanswered_attempts_cannot_be_reset_by_restart(lab, monkeypatch):
    invoke = lab.service.invoke

    def lose_every_summary(call):
        answer = invoke(call)
        if call.operation.id == pack.SUMMARY:
            raise Interrupted()
        return answer

    monkeypatch.setattr(lab.service, "invoke", lose_every_summary)
    for _ in range(3):
        with pytest.raises(Interrupted):
            lab.run()
        lab.restart()
    run = lab.run()
    assert run["packet"]["draft"] is None
    assert [c.binding.attempt for c in lab.calls(pack.SUMMARY)] == [1, 2, 3]
    assert len({c.binding.call_id for c in lab.calls(pack.SUMMARY)}) == 1
    assert len(lab.service.calls) == 13
    assert lab.studio.get("model_use", run["id"], "lab")["calls"] == 4


@pytest.mark.parametrize(
    ("limit", "value", "expected"),
    [
        ("model_calls_per_run", 1, [pack.EXTRACT]),
        ("model_tokens_per_run", 1, []),
        ("model_tokens_per_day", 1, []),
    ],
)
def test_each_model_limit_is_enforced_before_dispatch(lab, limit, value, expected):
    lab.studio.broker_client.limits[limit] = value
    run = lab.run()
    assert [
        c.operation.id for c in lab.service.calls if c.operation.effect == "generate"
    ] == expected
    assert run["status"] == "in_review" and run["packet"]["draft"] is None
    assert run["receipts"][-1]["status"] == "limited" and admission._verified(run)
    assert any("budget" in note for note in run["packet"]["notes"])


def test_reservations_cover_an_unanswered_direct_extraction_and_limit_the_summary(lab, monkeypatch):
    class CountingModel(ScriptedAttachmentModel):
        calls = 0

        def invoke(self, operation_id, inputs):
            self.calls += 1
            if self.calls == 1:
                raise Interrupted()
            return super().invoke(operation_id, inputs)

    model = CountingModel()
    broker = AttachmentBroker(real.mock_source(), model)
    summary = []
    invoke = InProcessPricingBroker.invoke

    def counting(self, call):
        if call.operation.id == pack.SUMMARY:
            summary.append(call)
        return invoke(self, call)

    monkeypatch.setattr(InProcessPricingBroker, "invoke", counting)
    lab.worker = admission.real_admitter(lab.studio, broker=broker)
    with pytest.raises(Interrupted):
        lab.run()
    (usage,) = lab.studio.items("model_use", "lab")
    assert usage == {"calls": 1, "tokens": 8000}
    lab.restart()
    lab.studio.broker_client.limits["model_calls_per_run"] = 2
    lab.worker = admission.real_admitter(lab.studio, broker=broker)
    run = lab.run()
    assert model.calls == 2 and not summary
    assert run["packet"]["attachments"][0]["read"]
    (receipt,) = [
        r
        for r in run["receipts"]
        if r["operation_ref"]["id"] == pack.EXTRACT and r["operation"] == "direct:" + pack.EXTRACT
    ]
    assert receipt["status"] == "ok" and receipt["attempt"] == 2
    assert receipt["answered_by"]["served"] == "scripted"


def test_transient_answers_and_timeouts_share_one_attempt_limit(lab, monkeypatch):
    invoke = lab.service.invoke

    def outage(call):
        answer = invoke(call)
        if call.operation.id != pack.SUMMARY:
            return answer
        if call.binding.attempt == 1:
            raise TimeoutError
        now = lab.studio.clock()
        return BrokerAnswer("unavailable", Observation(None, now, now, None))

    monkeypatch.setattr(lab.service, "invoke", outage)
    run = lab.run()
    assert [c.binding.attempt for c in lab.calls(pack.SUMMARY)] == [1, 2, 3]
    assert lab.studio.get("model_use", run["id"], "lab")["calls"] == 4
    assert run["receipts"][-1]["attempt"] == 3 and run["packet"]["draft"] is None


def test_an_expired_claim_cannot_commit_a_reply_or_dispatch_the_next_read(lab, monkeypatch):
    s = lab.studio
    invoke = lab.service.invoke
    later = datetime.fromisoformat(s.clock()) + timedelta(seconds=admission.CLAIM_SECONDS + 1)

    def expire(call):
        answer = invoke(call)
        if call.operation.id == "source:lines":
            monkeypatch.setattr(s, "clock", lambda: later.isoformat())
        return answer

    monkeypatch.setattr(lab.service, "invoke", expire)
    with pytest.raises(Denied) as stopped:
        lab.run()
    assert stopped.value.code == admission.IN_PROGRESS
    assert [c.operation.id for c in lab.service.calls] == READS[:4]
    assert not s.items(admission.RUNS, "lab")
    (journal,) = s.items(JOURNAL, "lab")
    assert not journal["slots"]["source:lines"].get("receipt")


def test_revocation_during_a_call_stops_before_another_dispatch(lab, monkeypatch):
    invoke = lab.service.invoke

    def revoke(call):
        answer = invoke(call)
        if call.operation.id == "source:lines":
            callers.change_block(lab.studio, "lab", "release-owner", "requester", True)
        return answer

    monkeypatch.setattr(lab.service, "invoke", revoke)
    assert lab.worker.admit(lab.request) == Refused()
    assert [c.operation.id for c in lab.service.calls] == READS[:4]
    for kind in (admission.RUNS, admission.PINS, OUTPUTS):
        assert not lab.studio.items(kind, "lab")


@pytest.mark.parametrize("fault", ["generation", "edition", "input", "attempt"])
def test_rebound_or_late_receipts_cannot_complete_a_slot(lab, monkeypatch, fault):
    s = lab.studio
    invoke = lab.service.invoke

    def change(call):
        answer = invoke(call)
        if call.operation.id == "source:lines":
            row = s.get(JOURNAL, call.binding.run_id, "lab")
            slot = row["slots"][call.operation.id]
            if fault == "generation":
                row["generation"] += 1
            elif fault == "edition":
                row["edition"] = "other"
            elif fault == "input":
                slot["intent"]["binding"]["inputs_digest"] = "0" * 64
            else:
                slot["attempts"].append(slot["attempts"][-1])
            s.put(JOURNAL, call.binding.run_id, "lab", row)
        return answer

    monkeypatch.setattr(lab.service, "invoke", change)
    with pytest.raises(Denied):
        lab.run()
    assert [c.operation.id for c in lab.service.calls] == READS[:4]
    assert not s.items(admission.RUNS, "lab")


def test_edition_mismatch_and_mutated_admission_are_rejected_before_any_other_call():
    calls = Calls(InProcessPricingBroker(real.mock_source()), "lab", "run", "real")
    admitted = admission_reads(calls, WITH_DOCUMENT)
    for other in [
        {"edition": "wrong"},
        {"request_id": "different"},
        {"admitted": replace(admitted, raiser={"authorized": True})},
    ]:
        arguments = dict(request_id=WITH_DOCUMENT, admitted=admitted)
        arguments.update(other)
        with pytest.raises(Denied):
            run_review(calls, **arguments)
        assert len(calls.receipts) == 3


def test_every_attempt_is_durable_before_io_and_metered_usage_releases_only_its_own_credit(
    lab, monkeypatch
):
    s = lab.studio
    invoke = lab.service.invoke
    day = datetime.fromisoformat(s.clock()).date().isoformat()
    s.put("model_use_day", day, "_deployment", {"tokens": 37})
    s.broker_client.limits["model_tokens_per_day"] = 37 + 8000 + 100
    dispatches = []

    def metered(call):
        assert not s.lock._is_owned()
        slot = s.get(JOURNAL, call.binding.run_id, "lab")["slots"][call.operation.id]
        assert slot["intent"]["binding"]["inputs_digest"] == digest(dict(call.inputs))
        assert slot["attempts"][-1]["status"] == "unanswered"
        assert slot["attempts"][-1]["reserved_tokens"] == call.limits.max_model_tokens
        answer = invoke(call)
        if call.operation.effect != "generate":
            return answer
        dispatches.append(s.get("model_use_day", day, "_deployment")["tokens"])
        return replace(
            answer, observation=replace(answer.observation, input_tokens=75, output_tokens=25)
        )

    monkeypatch.setattr(lab.service, "invoke", metered)
    run = lab.run()
    assert dispatches == [8037, 8137]
    assert s.get("model_use_day", day, "_deployment")["tokens"] == 237
    assert s.get("model_use", run["id"], "lab") == {"calls": 2, "tokens": 200}


@pytest.mark.parametrize(
    "bad", ["intent", "observation", "output", "mark", "successful_without_dispatch"]
)
def test_cached_answers_must_still_match_their_recorded_intent_and_observation(
    lab, monkeypatch, bad
):
    s = lab.studio
    invoke = lab.service.invoke

    def stop(call):
        if call.operation.id == "source:lines":
            raise Interrupted()
        return invoke(call)

    monkeypatch.setattr(lab.service, "invoke", stop)
    with pytest.raises(Interrupted):
        lab.run()
    run_id = lab.service.calls[0].binding.run_id
    row = s.get(JOURNAL, run_id, "lab")
    slot = row["slots"]["source:raiser"]
    if bad == "intent":
        slot["intent"]["binding"]["run_id"] = "unrelated"
    elif bad == "observation":
        slot["receipt"]["observation"]["output_digest"] = "9" * 64
    elif bad == "output":
        key = slot["receipt"]["call_id"]
        answer = s.get(OUTPUTS, key, "lab")
        answer["output"]["data"]["directory_id"] = "different"
        s.put(OUTPUTS, key, "lab", answer)
    elif bad == "mark":
        row["mark"] = "live"
    else:
        slot["attempts"] = []
    s.put(JOURNAL, run_id, "lab", row)
    lab.restart()
    monkeypatch.setattr(lab.service, "invoke", invoke)
    with pytest.raises(Denied) as refused:
        lab.run()
    assert refused.value.code == "receipt_unbound"
    assert len(lab.service.calls) == 3 and not lab.studio.items(admission.RUNS, "lab")


@pytest.mark.parametrize(
    "fault", ["edition", "generation", "release", "division", "packet", "observation"]
)
def test_settlement_refuses_a_review_rebound_after_the_last_call(lab, monkeypatch, fault):
    review = lab.worker._review

    def rebind(team, run):
        done, pin = review(team, run)
        if fault == "edition":
            done["edition"] = "another"
        elif fault == "generation":
            done["evidence_generation"] += 1
        elif fault == "release":
            done["release"] = {**done["release"], "release_digest": "0" * 63 + "1"}
        elif fault == "division":
            done["resubmission"] += 1
        elif fault == "packet":
            done["packet"]["evidence"]["receipts"].pop()
        else:
            done["receipts"][0]["observation"]["output_digest"] = "0" * 64
        return done, pin

    monkeypatch.setattr(lab.worker, "_review", rebind)
    with pytest.raises(Denied):
        lab.run()
    assert not lab.studio.items(admission.RUNS, "lab")
    assert not lab.studio.items(admission.PINS, "lab")


@pytest.mark.parametrize("field", ["binding", "observation", "generation", "edition", "mark"])
def test_a_published_receipt_cannot_be_moved_to_another_call_or_generation(lab, field):
    run = lab.run()
    assert admission._verified(run)
    if field == "binding":
        run["receipts"][0]["binding"]["inputs_digest"] = "0" * 64
    elif field == "observation":
        run["receipts"][1]["observation"]["answered_by"]["version"] = "other"
    elif field == "generation":
        run["receipts"][-1]["generation"] += 1
    elif field == "edition":
        run["edition"] = "changed"
    else:
        run["source_mark"] = "live"
    assert not admission._verified(run)


@pytest.mark.parametrize("lost", ["source:request", "source:lines"])
def test_repeated_hard_stops_on_a_source_call_allow_no_fourth_attempt(lab, monkeypatch, lost):
    invoke = lab.service.invoke

    def interrupt(call):
        answer = invoke(call)
        if call.operation.id == lost:
            raise Interrupted()
        return answer

    monkeypatch.setattr(lab.service, "invoke", interrupt)
    for _ in range(3):
        with pytest.raises(Interrupted):
            lab.run()
        lab.restart()
    # The scheduler may defer an exhausted source slot to its next due time.
    admission.process_pending(lab.studio, "lab", lab.worker)
    assert [c.binding.attempt for c in lab.calls(lost)] == [1, 2, 3]
    assert len({c.binding.call_id for c in lab.calls(lost)}) == 1
    assert not any(c.operation.effect == "generate" for c in lab.service.calls)
    assert not lab.studio.items(admission.PINS, "lab")


def test_source_hold_and_refusal_have_no_cached_request_content_after_settlement(lab, monkeypatch):
    invoke = lab.service.invoke

    def refuse(call):
        answer = invoke(call)
        if call.operation.id != "source:agreement":
            return answer
        now = lab.studio.clock()
        return BrokerAnswer("refused", Observation(None, now, now, None))

    monkeypatch.setattr(lab.service, "invoke", refuse)
    assert lab.worker.admit(lab.request) == Refused()
    assert [c.operation.id for c in lab.service.calls] == READS[:3]
    assert not lab.studio.items(OUTPUTS, "lab")
    assert not lab.studio.items(admission.RUNS, "lab")


def test_an_overreported_or_negative_usage_answer_never_authorizes_the_draft(lab, monkeypatch):
    invoke = lab.service.invoke

    def overrun(call):
        answer = invoke(call)
        if call.operation.id == pack.SUMMARY:
            return replace(answer, observation=replace(answer.observation, input_tokens=8001))
        return answer

    monkeypatch.setattr(lab.service, "invoke", overrun)
    run = lab.run()
    assert run["packet"]["draft"] is None
    assert run["receipts"][-1]["status"] == "malformed"
    assert lab.studio.get("model_use", run["id"], "lab") == {"calls": 2, "tokens": 16000}


def test_each_admission_watermark_and_source_version_contributes_to_the_packet(lab, monkeypatch):
    invoke = lab.service.invoke
    now = datetime.fromisoformat(lab.studio.clock())
    stamps = [(now - timedelta(seconds=i)).isoformat() for i in [30, 40, 50, 1, 2, 3, 4, 5, 6]]
    observed = {}

    def distinct(call):
        answer = invoke(call)
        if call.operation.effect != "read":
            return answer
        index = READS.index(call.operation.id)
        output = {**answer.output, "as_of": stamps[index]}
        by = replace(answer.observation.answered_by, version=f"synthetic-{index}")
        observed[call.operation.id] = digest({"source": by.__dict__, "data": output["data"]})
        return replace(
            answer,
            output=output,
            observation=replace(answer.observation, output_digest=digest(output), answered_by=by),
        )

    monkeypatch.setattr(lab.service, "invoke", distinct)
    run = lab.run()
    evidence = run["source_evidence"]
    assert evidence["as_of"] == min(stamps) and evidence["latest"] == max(stamps)
    assert run["packet"]["evidence"]["as_of"] == min(stamps)
    assert observed == {key: b["digest"] for key, b in evidence["bindings"].items()}
    assert len(observed) == 9


def test_refresh_resumes_its_own_generation_and_keeps_the_prior_receipts(lab, monkeypatch):
    from workflow_studio_server.freshness import Policy

    run = lab.run()
    key = run["id"]
    before = lab.studio.get(JOURNAL, key, "lab")
    lab.service.calls.clear()
    later = (datetime.fromisoformat(lab.studio.clock()) + timedelta(seconds=90)).isoformat()
    invoke = lab.service.invoke

    def refresh(call):
        answer = invoke(call)
        if call.operation.id == "source:lines" and len(lab.calls("source:lines")) == 1:
            raise Interrupted()
        if call.operation.effect != "read":
            return answer
        output = {**answer.output, "as_of": later}
        return replace(
            answer,
            output=output,
            observation=replace(answer.observation, output_digest=digest(output)),
        )

    def reread():
        lab.studio.review_policy = Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
        lab.studio.clock = lambda: later
        lab.worker.refresh("lab", key)

    monkeypatch.setattr(lab.service, "invoke", refresh)
    with pytest.raises(Interrupted):
        reread()
    lab.restart()
    reread()
    current = lab.studio.get(admission.RUNS, key, "lab")
    assert current["source_evidence"]["as_of"] == later and admission._verified(current)
    assert current["receipts"] == run["receipts"]
    assert current["packet"] == run["packet"]
    assert Counter(c.operation.id for c in lab.service.calls) == Counter([*READS, "source:lines"])
    assert all(c.binding.run_id == key for c in lab.service.calls)
    assert [c.binding.attempt for c in lab.calls("source:lines")] == [1, 2]
    new_ids = {c.binding.call_id for c in lab.service.calls}
    assert new_ids.isdisjoint(r["call_id"] for r in run["receipts"])
    after = lab.studio.get(JOURNAL, key, "lab")
    assert after["generation"] == before["generation"] + 1
    assert lab.studio.items("pricing_v2_operation_history", "lab") == [before]
    assert not lab.studio.items(OUTPUTS, "lab")


def test_spend_cannot_disappear_between_a_lost_dispatch_and_its_retry(lab, monkeypatch):
    invoke = lab.service.invoke

    def interrupt(call):
        if call.operation.id == pack.EXTRACT:
            raise Interrupted()
        return invoke(call)

    monkeypatch.setattr(lab.service, "invoke", interrupt)
    with pytest.raises(Interrupted):
        lab.run()
    key = lab.service.calls[0].binding.run_id
    lab.studio.put("model_use", key, "lab", {"calls": 0, "tokens": 0})
    monkeypatch.setattr(lab.service, "invoke", invoke)
    lab.restart()
    with pytest.raises(Denied):
        lab.run()
    assert not lab.calls(pack.EXTRACT) and not lab.calls(pack.SUMMARY)


def test_unverified_legacy_budget_never_calls_either_model_even_when_nodes_are_enabled():
    broker = InProcessPricingBroker(real.mock_source())
    calls = Calls(broker, "lab", "legacy", "real")
    result = run_review(calls, WITH_DOCUMENT, model_budget_unverified=True)
    assert result.packet["draft"] is None
    assert [r["operation"] for r in result.receipts] == READS


def test_source_marker_from_admission_still_fences_other_reads_after_restart(lab, monkeypatch):
    invoke = lab.service.invoke

    def interrupt(call):
        if call.operation.id == "source:lines":
            raise Interrupted()
        return invoke(call)

    monkeypatch.setattr(lab.service, "invoke", interrupt)
    with pytest.raises(Interrupted):
        lab.run()
    lab.restart()
    monkeypatch.setattr(lab.service, "invoke", invoke)
    lab.service.mark = "live"
    run = lab.run()
    assert run["status"] == "held" and run["packet"] is None
    assert [c.operation.id for c in lab.service.calls] == READS[:4]
    assert run["receipts"][-1]["status"] == "malformed"


def test_disabled_direct_model_does_not_consume_the_summaries_only_slot(lab):
    lab.studio.broker_client.limits["model_calls_per_run"] = 1
    lab.worker = admission.real_admitter(
        lab.studio, broker=AttachmentBroker(real.mock_source(), None)
    )
    run = lab.run()
    assert run["packet"]["draft"] is not None
    assert [r["operation"] for r in run["receipts"]] == [*READS, pack.SUMMARY]
    assert lab.studio.get("model_use", run["id"], "lab")["calls"] == 1


def test_direct_model_timeouts_are_bounded_and_recorded_even_on_replay(lab):
    class TimeoutModel:
        calls = 0

        def invoke(self, operation_id, inputs):
            self.calls += 1
            raise TimeoutError

    model = TimeoutModel()
    lab.worker = admission.real_admitter(
        lab.studio, broker=AttachmentBroker(real.mock_source(), model)
    )
    run = lab.run()
    assert lab.run() == run
    assert model.calls == 3
    (extraction,) = [
        r
        for r in run["receipts"]
        if r["operation_ref"]["id"] == pack.EXTRACT and r["operation"] == "direct:" + pack.EXTRACT
    ]
    assert (extraction["attempt"], extraction["status"]) == (3, "timeout")
    assert all(row["status"] == "not-verified" for row in run["packet"]["comparison"])
    assert lab.studio.get("model_use", run["id"], "lab")["calls"] == 4


@pytest.mark.parametrize("wrong", ["request", "edition", "missing", "write"])
def test_unapproved_or_misbound_source_operations_are_refused_before_io(lab, wrong):
    from workflow_studio_server.interfaces.broker import OperationRef
    from workflow_studio_server.pricing_v2.broker import source_operation
    from workflow_studio_server.pricing_v2.operations import Operations

    release = lab.release.release
    work = Operations(
        lab.studio,
        "lab",
        "private",
        WITH_DOCUMENT,
        release,
        "requester",
        lambda: None,
        profile="development",
        remote=True,
        edition="edition-a",
    )
    calls = Calls(lab.service, "lab", "private", "real", journal=work)
    inputs = {"request_id": WITH_DOCUMENT, "edition": "edition-a"}
    operation = source_operation("lines")
    if wrong == "request":
        inputs["request_id"] = "other"
    elif wrong == "edition":
        inputs["edition"] = "other"
    elif wrong == "missing":
        inputs.pop("edition")
    else:
        operation = OperationRef("write", "1" * 64, "write")
    with pytest.raises(Denied):
        calls.call("read-request", operation, inputs)
    assert not lab.service.calls


@pytest.mark.parametrize("version", [2, 3])
def test_durable_pipeline_preserves_the_independent_43_case_key(lab, version):
    """Exercise the actual attempt journal, including both editions of a resubmission."""
    import json

    from workflow_studio_server.pricing_v2 import cases
    from workflow_studio_server.pricing_v2.operations import Operations
    from workflow_studio_synthetic import answer_key_bytes
    from workflow_studio_synthetic.cases import build_corpus

    source = real.mock_source()
    served = version == 3
    release = {
        **lab.release.release,
        "operations": pack.operation_digests(version),
        "type_pin": {**lab.release.release["type_pin"], "version": version},
    }
    check = real.checker(lab.studio, "lab", "requester", installed_table(), workflow_id=WORKFLOW)
    outcomes = []
    for ordinal, fixture in enumerate(build_corpus().cases, start=1):
        request = fixture.request
        work = Operations(
            lab.studio,
            "lab",
            f"proof-{ordinal}",
            request.acr_id,
            release,
            "requester",
            lambda: None,
            profile="development",
            remote=served,
            edition=request.edition,
        )
        broker = (
            remote.RemotePricingBroker(lab.service, profile="development")
            if served
            else InProcessPricingBroker(source)
        )
        calls = Calls(broker, "lab", work.run_id, "real", clock=lab.studio.clock, journal=work)
        admitted = admission_reads(calls, request.acr_id, request.edition)
        result = run_review(
            calls,
            request.acr_id,
            admitted=admitted,
            edition=request.edition,
            extractor=remote.RemoteExtractor()
            if served
            else real.extractor(real.attachment_broker(source)),
            checker=check,
            type_version=version,
        )
        assert result.evaluation is not None, ordinal
        assert [r["operation"] for r in result.receipts if r["source"]] == READS
        evaluation = result.evaluation
        outcomes.append(
            cases.CaseOutcome(
                fixture.case_id,
                ordinal,
                evaluation.outcome,
                evaluation.route,
                tuple(f.rule_id for f in evaluation.source_findings()),
                tuple(c for c in evaluation.checks if c["class"] == "ai-assisted"),
            )
        )
        work.finish()
    judged = cases.judge(outcomes, json.loads(answer_key_bytes()))
    assert len(judged) == 43
    assert [(r.ordinal, r.expected, r.observed) for r in judged if not r.passed] == []
    if served:
        assert Counter(
            c.operation.id for c in lab.service.calls if c.operation.effect == "read"
        ) == Counter(READS * 43)


@pytest.mark.parametrize("fault", ["facts", "time", "edition"])
def test_changed_snapshot_cannot_be_used_for_model_work(lab, fault):
    from workflow_studio_server.pricing_v2.operations import Operations
    from workflow_studio_server.pricing_v2.pipeline import read_snapshot

    work = Operations(
        lab.studio,
        "lab",
        "snapshot",
        WITH_DOCUMENT,
        lab.release.release,
        "requester",
        lambda: None,
        profile="development",
        remote=True,
    )
    calls = Calls(lab.service, "lab", work.run_id, "real", journal=work)
    snapshot = read_snapshot(calls, WITH_DOCUMENT, None)
    if fault == "time":
        snapshot.evidence["latest"] = "2026-01-01T00:00:00+00:00"
    elif fault == "edition":
        snapshot.facts.request["edition"] = "wrong"
    else:
        snapshot.facts.lines[0]["requested_price"] = "1234.56"
    with pytest.raises(Denied) as error:
        run_review(calls, WITH_DOCUMENT, snapshot=snapshot, extractor=remote.RemoteExtractor())
    assert error.value.code == "receipt_unbound"
    assert [call.operation.id for call in lab.service.calls] == READS


@pytest.mark.parametrize("lost", ["source:request", pack.EXTRACT])
def test_missing_slot_cannot_erase_a_prerequisite_for_already_reserved_work(lab, monkeypatch, lost):
    invoke = lab.service.invoke

    def stop(call):
        if call.operation.id == pack.SUMMARY:
            raise Interrupted()
        return invoke(call)

    monkeypatch.setattr(lab.service, "invoke", stop)
    with pytest.raises(Interrupted):
        lab.run()
    run_id = lab.service.calls[0].binding.run_id
    row = lab.studio.get(JOURNAL, run_id, "lab")
    row["slots"].pop(lost)
    lab.studio.put(JOURNAL, run_id, "lab", row)
    lab.restart()
    monkeypatch.setattr(lab.service, "invoke", invoke)
    with pytest.raises(Denied):
        lab.run()
    assert [call.operation.id for call in lab.service.calls] == [*READS, pack.EXTRACT]
    assert not lab.studio.items(admission.RUNS, "lab")


def test_a_reply_cannot_change_the_typed_binding_or_a_dependent_read(lab):
    from workflow_studio_server.pricing_v2.broker import source_operation
    from workflow_studio_server.pricing_v2.operations import Operations

    work = Operations(
        lab.studio,
        "lab",
        "bound",
        WITH_DOCUMENT,
        lab.release.release,
        "requester",
        lambda: None,
        profile="development",
        remote=True,
    )
    calls = Calls(lab.service, "lab", work.run_id, "real", journal=work)
    calls.call("admission", source_operation("request"), {"request_id": WITH_DOCUMENT})
    with pytest.raises(Denied):
        calls.call("admission", source_operation("raiser"), {"raiser_id": "other"})
    assert [call.operation.id for call in lab.service.calls] == READS[:1]


def test_an_invalidated_reservation_cannot_reach_the_direct_model(lab, monkeypatch):
    from workflow_studio_server.pricing_v2.operations import Operations

    class Model(ScriptedAttachmentModel):
        attempts = 0

        def invoke(self, operation_id, inputs):
            self.attempts += 1
            return super().invoke(operation_id, inputs)

    model = Model()
    lab.worker = admission.real_admitter(
        lab.studio, broker=AttachmentBroker(real.mock_source(), model)
    )
    save = Operations._save

    def change_edition(work, row):
        save(work, row)
        if pack.EXTRACT in row["slots"] and "receipt" not in row["slots"][pack.EXTRACT]:
            lab.studio.put(JOURNAL, work.run_id, "lab", {**row, "edition": "changed"})

    monkeypatch.setattr(Operations, "_save", change_edition)
    with pytest.raises(Denied):
        lab.run()
    assert model.attempts == 0


@pytest.mark.parametrize("version", [2, 3])
def test_native_accounting_distinguishes_a_direct_call_and_preserves_its_release_pin(lab, version):
    # The two versions share an operation ID. Only the operation digest distinguishes
    # the approved references. Neither native call is a broker-service dispatch.
    from dataclasses import asdict

    from workflow_studio_server.interfaces.broker import OperationRef

    record = lab.studio.get(admission.PENDING, lab.request.reference, "lab")
    record["release"]["operations"] = pack.operation_digests(version)
    record["release"]["type_pin"]["version"] = version
    lab.studio.put(admission.PENDING, lab.request.reference, "lab", record)
    lab.worker = admission.real_admitter(lab.studio)
    run = lab.run()
    approved = OperationRef(pack.EXTRACT, pack.operation_digests(version)[pack.EXTRACT], "generate")
    (receipt,) = [r for r in run["receipts"] if r["step"] == "extract"]
    assert receipt["operation"] == "direct:extract-from-attachments"
    assert receipt["operation_ref"] == asdict(approved)
    slot = lab.studio.get(JOURNAL, run["id"], "lab")["slots"][pack.EXTRACT]
    assert slot["intent"]["operation"] == asdict(approved)
    assert slot["receipt"] == receipt and slot["direct"]
    assert receipt["output_digest"] in run["packet"]["evidence"]["receipts"]
    assert admission._verified(run)
