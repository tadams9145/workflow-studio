"""Recovery of pricing work without a second request. Synthetic sources and a real file store."""

import json
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities, freshness
from workflow_studio_server.api import create_app
from workflow_studio_server.api_limits import ApiLimits, request_budget
from workflow_studio_server.contracts import Denied
from workflow_studio_server.health import WorkerWatch
from workflow_studio_server.interfaces.access import Caller
from workflow_studio_server.interfaces.limits import LIMITS
from workflow_studio_server.pricing_v2 import admission, fixture_source, source
from workflow_studio_server.runtime import Studio
from workflow_studio_server.worker import worker_lifespan
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.security_fixtures import enroll_test_principal

REQUEST = build_corpus().cases[0].request.acr_id
TEAM = "lab"
PERSON = "requester"
START = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture
def release(monkeypatch):
    return active_release(monkeypatch, pin_of(installed_table()))


@pytest.fixture
def studio(tmp_path, release):
    with closing(Studio(tmp_path / "pricing.sqlite")) as s:
        demo_identities.seed_demo(s, TEAM)
        admission.seed_local_scopes(s, TEAM)
        s.clock = lambda: START.isoformat()
        yield s


def send(s, key="first"):
    return admission.submit(s, TEAM, PERSON, REQUEST, key, WORKFLOW)["reference"]


def record(s, ref):
    return s.get(admission.PENDING, ref, TEAM)


def later(s, seconds):
    s.clock = lambda: (START + timedelta(seconds=seconds)).isoformat()


@pytest.mark.asyncio
async def test_http_202_survives_restart_without_another_request(tmp_path, release, monkeypatch):
    path = tmp_path / "recover.sqlite"
    with closing(Studio(path)) as s:
        demo_identities.seed_demo(s, TEAM)
        with TestClient(create_app(s)) as client:
            enroll_test_principal(client, PERSON)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            answer = client.post(
                "/api/pricing-review/v2/requests",
                json={"workflow_id": WORKFLOW, "request_id": REQUEST, "key": "sent"},
            )
            assert answer.status_code == 202
            ref = answer.json()["reference"]
        assert record(s, ref)["state"] == "being_admitted"
        assert not s.items(admission.RUNS, TEAM)
    with closing(Studio(path)) as resumed:
        app = create_app(resumed)
        settled = threading.Event()
        put = resumed.put

        def observe(kind, key, team, body):
            put(kind, key, team, body)
            if kind == admission.PENDING and body["state"] == "admitted":
                settled.set()

        monkeypatch.setattr(resumed, "put", observe)
        async with worker_lifespan(resumed, WorkerWatch(resumed.telemetry))(app):
            assert settled.wait(5)
        assert record(resumed, ref)["state"] == "admitted"
        assert [run["status"] for run in resumed.items(admission.RUNS, TEAM)] == ["in_review"]


def test_oldest_job_is_not_stranded_behind_101_newer_keys(studio):
    studio.queue_capacity = 105
    first = send(studio)
    later(studio, 1)
    for i in range(101):
        send(studio, str(i))
    worker = admission.local_admitter(studio)
    assert admission.process_pending(studio, TEAM, worker, limit=1) == 1
    assert record(studio, first)["state"] == "admitted"
    assert len(studio.items(admission.RUNS, TEAM)) == 1


class Outage(fixture_source.CorpusPricingSource):
    def __init__(self, studio, failed):
        super().__init__(clock=lambda: datetime.fromisoformat(studio.clock()))
        self.failed = failed
        self.count = 0

    def read(self, operation, **params):
        self.count += 1
        if operation == self.failed:
            raise source.SourceError("unavailable")
        return super().read(operation, **params)


@pytest.mark.parametrize("failed", [source.REQUEST, source.LINES])
@pytest.mark.parametrize("recovers", [False, True])
def test_source_wait_is_due_and_has_one_original_deadline(studio, release, failed, recovers):
    studio.review_policy = freshness.Policy(expires_after_seconds=86400)
    release.release["review_policy"] = {"expires_after_seconds": 86400}
    service = Outage(studio, failed)
    worker = admission.local_admitter(studio, source=service)
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    if failed == source.REQUEST:
        assert record(studio, ref)["state"] == "being_admitted"
    else:
        assert studio.get(admission.RUNS, record(studio, ref)["run_id"], TEAM)["status"] == "held"
    attempts = service.count
    later(studio, 59)
    admission.process_pending(studio, TEAM, worker)
    assert service.count == attempts
    later(studio, 60)
    admission.process_pending(studio, TEAM, worker)
    assert service.count > attempts
    attempts = service.count
    service.failed = None
    later(studio, 180 if recovers else 86400)
    admission.process_pending(studio, TEAM, worker)
    saved = record(studio, ref)
    if recovers:
        assert studio.get(admission.RUNS, saved["run_id"], TEAM)["status"] == "in_review"
    else:
        assert service.count == attempts
        if failed == source.REQUEST:
            assert saved["state"] == "refused"
            assert saved["closed"]["reason"] == "source_wait_expired"
        else:
            run = studio.get(admission.RUNS, saved["run_id"], TEAM)
            assert run["status"] == "closed" and run["closed"]["reason"] == "source_wait_expired"


def test_expired_owner_cannot_publish_even_before_takeover(studio, monkeypatch):
    worker = admission.local_admitter(studio)
    ref = send(studio)
    review = worker._review

    def late(team, run):
        result = review(team, run)
        later(studio, admission.CLAIM_SECONDS)
        return result

    monkeypatch.setattr(worker, "_review", late)
    with pytest.raises(Denied) as fenced:
        worker.admit(admission.pending(studio, TEAM, ref))
    assert fenced.value.code == admission.IN_PROGRESS
    assert record(studio, ref)["state"] == "being_admitted"
    assert not studio.items(admission.RUNS, TEAM)
    assert not studio.items(admission.PINS, TEAM)
    monkeypatch.setattr(worker, "_review", review)
    assert admission.process_pending(studio, TEAM, worker) == 1


def test_reservation_survives_a_lost_worker_without_a_second_business_run(studio, monkeypatch):
    worker = admission.local_admitter(studio)
    first, other = send(studio), send(studio, "second")
    reviewed = []
    review = worker._review

    def interrupt(team, run):
        reviewed.append(run["id"])
        if len(reviewed) == 1:
            raise RuntimeError("synthetic interruption")
        return review(team, run)

    monkeypatch.setattr(worker, "_review", interrupt)
    with pytest.raises(RuntimeError):
        worker.admit(admission.pending(studio, TEAM, first))
    assert not studio.items(admission.RUNS, TEAM)
    assert not studio.items(admission.PINS, TEAM)
    assert not studio.items(admission.RECORDS, TEAM)
    with pytest.raises(Denied) as busy:
        worker.admit(admission.pending(studio, TEAM, other))
    assert busy.value.code == admission.IN_PROGRESS
    assert len(reviewed) == 1
    later(studio, 301)
    admission.process_pending(studio, TEAM, worker)
    later(studio, 602)
    admission.process_pending(studio, TEAM, worker)
    assert reviewed == [reviewed[0]] * 2
    assert {record(studio, ref)["run_id"] for ref in (first, other)} == {reviewed[0]}


def test_quota_is_charged_only_for_committed_new_work(studio, monkeypatch):
    studio.queue_capacity = 1
    limits = ApiLimits({LIMITS["person_requests_per_hour"].setting: "1"})
    caller = Caller(PERSON, "person", frozenset())
    put = studio.put

    def fail(kind, key, team, body):
        if kind == admission.SENT:
            raise RuntimeError("synthetic failure")
        put(kind, key, team, body)

    with monkeypatch.context() as patch:
        patch.setattr(studio, "put", fail)
        with request_budget(limits, caller), pytest.raises(RuntimeError):
            send(studio)
    with request_budget(limits, caller):
        ref = send(studio)
    with request_budget(limits, caller):
        assert send(studio) == ref
    with request_budget(limits, caller), pytest.raises(Denied) as full:
        send(studio, "second")
    assert full.value.code == "queue_full"
    admission.process_pending(studio, TEAM, admission.local_admitter(studio))
    with request_budget(limits, caller), pytest.raises(Denied) as spent:
        send(studio, "second")
    assert spent.value.code == "request_rate_limited"
    assert len(studio.items(admission.PENDING, TEAM)) == 1


def test_rehearsal_clock_waits_for_committed_source_retry(studio, tmp_path, monkeypatch):
    from scripts.pricing_v2_freshness_server import observing_retries

    marker = tmp_path / "clock.json.retry"
    monkeypatch.setattr(admission, "PricingAdmitter", observing_retries(marker))
    studio.review_policy = freshness.Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
    worker = admission.local_admitter(studio)
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    run_id = record(studio, ref)["run_id"]
    later(studio, 61)
    admission.request_refresh(studio, TEAM, run_id, PERSON)
    assert not marker.exists()
    reads = []

    def stale_source():
        # The request was acknowledged but the worker hasn't finished its source reads.
        reads.append(studio.clock())
        assert not marker.exists()
        return START

    worker.source.clock = stale_source
    admission.process_pending(studio, TEAM, worker)
    assert reads and set(reads) == {studio.clock()}
    due = START + timedelta(seconds=121)
    assert json.loads(marker.read_text()) == {"run_id": run_id, "not_before": due.isoformat()}
    later(studio, 121)
    worker.source.clock = lambda: due
    admission.process_pending(studio, TEAM, worker)
    run = studio.get(admission.RUNS, run_id, TEAM)
    assert datetime.fromisoformat(run["source_evidence"]["as_of"]) == due


def test_changed_evidence_refresh_preserves_frozen_v3_and_refuses_old_decision(studio, release):
    studio.review_policy = freshness.Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
    release.release["type_pin"]["version"] = 3
    worker = admission.local_admitter(studio)
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    run_id = record(studio, ref)["run_id"]
    old = studio.get(admission.RUNS, run_id, TEAM)["packet"]
    later(studio, 61)
    read = worker.source.read

    def changed(operation, **params):
        response = read(operation, **params)
        if operation == source.LINES:
            response.data[0]["requested_price"] = "0.00"
        return response

    worker.source.read = changed
    worker.refresh(TEAM, run_id)
    new = studio.get(admission.RUNS, run_id, TEAM)["packet"]
    assert new["digest"] != old["digest"]
    assert new["type"]["version"] == old["type"]["version"] == 3
    with pytest.raises(Denied) as stale:
        admission.decide(studio, TEAM, "reviewer", run_id, "approve", packet_digest=old["digest"])
    assert stale.value.code == "review_superseded"


def test_earlier_review_expiry_also_bounds_source_wait(studio):
    worker = admission.local_admitter(studio, source=Outage(studio, source.LINES))
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    run_id = record(studio, ref)["run_id"]
    later(studio, 3600)
    admission.process_pending(studio, TEAM, worker)
    assert studio.get(admission.RUNS, run_id, TEAM)["status"] == "expired"


def test_backfill_is_bounded_and_resumes_legacy_work_with_original_authority(studio):
    from workflow_studio_server.pricing_v2 import recovery, scheduling

    ref = send(studio)
    original = record(studio, ref)
    scheduling.finish(studio, TEAM, f"admission:{ref}")
    worker = admission.local_admitter(studio)
    for i in range(4):
        studio.put(
            admission.PENDING,
            f"old-{i}",
            TEAM,
            {**original, "reference": f"old-{i}", "state": "refused"},
        )
    assert recovery.backfill(studio, limit=2)
    for _ in range(4):
        if not recovery.backfill(studio, limit=2):
            break
    assert not recovery.backfill(studio, limit=2)
    assert record(studio, ref) == original
    assert scheduling.queued(studio) == 1
    admission.process_pending(studio, TEAM, worker)
    run = studio.get(admission.RUNS, record(studio, ref)["run_id"], TEAM)
    assert run["created_at"] == original["at"] and run["status"] == "in_review"
    assert run["packet"]["draft"] is None
    assert {entry["action"] for entry in studio.items("security_audit", TEAM)} >= {
        "start_upgrade",
        "end_upgrade",
    }


def test_acquired_job_survives_a_restart_and_previous_epoch_is_fenced(tmp_path, release):
    path = tmp_path / "interrupted.sqlite"
    with closing(Studio(path)) as s:
        demo_identities.seed_demo(s, TEAM)
        admission.seed_local_scopes(s, TEAM)
        later(s, 0)
        ref = send(s)
        key = f"admission:{ref}"
        assert admission._claim(s, TEAM, key, lambda: True) == 1
    with closing(Studio(path)) as resumed:
        worker = admission.local_admitter(resumed)
        later(resumed, 299)
        assert admission.process_pending(resumed, TEAM, worker) == 0
        later(resumed, 300)
        assert admission.process_pending(resumed, TEAM, worker) == 1
        assert not admission._owns(resumed, TEAM, key, 1)
        assert len(resumed.items(admission.RUNS, TEAM)) == 1


def test_writer_loss_during_review_never_publishes(studio, monkeypatch):
    worker = admission.local_admitter(studio)
    ref = send(studio)
    review = worker._review

    def lose_writer(team, run):
        result = review(team, run)
        monkeypatch.setattr(type(studio.store.lease), "held", property(lambda self: False))
        return result

    monkeypatch.setattr(worker, "_review", lose_writer)
    with pytest.raises(Denied) as lost:
        worker.admit(admission.pending(studio, TEAM, ref))
    assert lost.value.code == admission.IN_PROGRESS
    assert not studio.items(admission.RUNS, TEAM)
    assert record(studio, ref)["state"] == "being_admitted"


def test_slow_pricing_io_does_not_block_generic_work_or_renewal(studio, monkeypatch):
    from workflow_studio_server.worker import supervised_worker

    slow = Outage(studio, None)
    started, resume, progress = threading.Event(), threading.Event(), threading.Event()
    read = slow.read

    def delayed(*args, **kwargs):
        started.set()
        assert resume.wait(5)
        return read(*args, **kwargs)

    def generic():
        if started.is_set():
            progress.set()
        return False

    slow.read = delayed
    monkeypatch.setattr(studio, "work_next", generic)
    studio.pricing_worker = admission.local_admitter(studio, source=slow)
    ref = send(studio)
    with supervised_worker(studio, WorkerWatch(studio.telemetry)):
        try:
            assert started.wait(3)
            assert progress.wait(3)
            later(studio, 295)
            assert studio.pricing_slot.execution.renew()
            later(studio, 301)
            assert admission._owns(studio, TEAM, f"admission:{ref}", 1)
        finally:
            resume.set()


def test_queued_refresh_survives_lost_wake_and_stale_reader(studio):
    from workflow_studio_server import callers

    studio.review_policy = freshness.Policy(evidence_max_age_seconds=60)
    worker = admission.local_admitter(studio)
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    run_id = record(studio, ref)["run_id"]
    before = studio.get(admission.RUNS, run_id, TEAM)
    later(studio, 301)
    admission.request_refresh(studio, TEAM, run_id, "reviewer")
    callers.change_block(studio, TEAM, "release-owner", "reviewer", True)
    assert admission.process_pending(studio, TEAM, worker) == 0
    assert studio.get(admission.RUNS, run_id, TEAM) == before
    admission.request_refresh(studio, TEAM, run_id, PERSON)
    assert admission.process_pending(studio, TEAM, worker) == 0
    assert studio.get(admission.RUNS, run_id, TEAM)["source_evidence"] != before["source_evidence"]


def test_timer_expires_waiting_review_without_opening_a_packet(studio):
    from workflow_studio_server.pricing_v2 import recovery

    ref = send(studio)
    admission.process_pending(studio, TEAM, admission.local_admitter(studio))
    later(studio, 3600)
    assert recovery.expire(studio) == 1
    run_id = record(studio, ref)["run_id"]
    assert studio.get(admission.RUNS, run_id, TEAM)["status"] == "expired"
    assert recovery.expire(studio) == 0


def test_older_active_pin_is_selected_and_suspension_does_not_break_replay(tmp_path):
    from contextlib import ExitStack

    from workflow_studio_server import versions
    from workflow_studio_server.contracts import Workflow

    from studio_tests.test_pricing_v2_release_journey import WORKFLOW as flow
    from studio_tests.test_pricing_v2_release_journey import _release

    with ExitStack() as stack:
        s = stack.enter_context(closing(Studio(tmp_path / "pins.sqlite")))
        demo_identities.seed_demo(s, TEAM)
        app = create_app(s)

        def login(subject):
            client = stack.enter_context(TestClient(app))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        old, owner = _release(s, login)
        spec = Workflow.model_validate(s.get("draft", flow, TEAM)["spec"])
        spec.name = "Newer pricing review"
        s.save(TEAM, spec, 1, actor="analyst")
        analyst = login("analyst")
        path = f"/api/workflows/{flow}/cases"
        panel = analyst.get(path, params={"revision": 2}).json()
        tested = analyst.post(f"{path}/test", json={"revision": 2, "cases": panel["cases"]})
        assert tested.status_code == 200
        outcome = tested.json()
        confirmed = analyst.post(
            f"{path}/confirm",
            json={
                "revision": 2,
                "results_digest": outcome["run"]["results_digest"],
                "summary_digest": outcome["summary"]["digest"],
            },
        )
        assert confirmed.status_code == 200
        new = s.publish(TEAM, flow, 2, actor="analyst")
        assert owner.post(f"/api/releases/{new['id']}/activate").status_code == 200
        assert versions.current(s, TEAM, flow)["id"] == new["id"] != old
        args = (s, TEAM, PERSON, REQUEST, "pinned", flow)
        accepted = admission.submit(*args, release_id=old)
        assert record(s, accepted["reference"])["release"]["release_id"] == old
        assert owner.post(f"/api/releases/{old}/quarantine").status_code == 200
        assert admission.submit(*args, release_id=old) == accepted
        with pytest.raises(Denied) as suspended:
            admission.submit(s, TEAM, PERSON, REQUEST, "new", flow, release_id=old)
        assert suspended.value.code == "release_inactive"


def test_fenced_attempt_hook_receives_one_stable_run_and_admission_observations(studio):
    from workflow_studio_server.pricing_v2 import scheduling

    calls_seen = []

    def bind(calls, execution):
        with studio.lock, studio.store.write():
            job = execution.verify()
            calls_seen.append((job["run_id"], job["generation"], execution.epoch))
            if "reservation" in job:
                saved = studio.get(scheduling.RESERVATIONS, job["reservation"], TEAM)
                assert len(saved["receipts"]) == 3
                assert saved["observations"]["request"]["edition"] == saved["run"]["edition"]

    studio.pricing_bind_calls = bind
    counted = Outage(studio, None)
    ref = send(studio)
    admission.process_pending(studio, TEAM, admission.local_admitter(studio, source=counted))
    run_id = record(studio, ref)["run_id"]
    assert calls_seen == [(run_id, 0, 1)] * 2
    assert counted.count == 9
    assert not studio.items(scheduling.RESERVATIONS, TEAM)


def test_expiry_while_claim_is_in_flight_refuses_and_drops_private_reservation(studio, monkeypatch):
    from workflow_studio_server.pricing_v2 import recovery, scheduling

    worker = admission.local_admitter(studio)
    ref = send(studio)
    review = worker._review

    def expire(team, run):
        result = review(team, run)
        later(studio, 3601)
        assert recovery.expire(studio) == 1
        return result

    monkeypatch.setattr(worker, "_review", expire)
    with pytest.raises(Denied):
        worker.admit(admission.pending(studio, TEAM, ref))
    assert record(studio, ref)["state"] == "refused"
    for kind in (admission.RUNS, admission.PINS, admission.RECORDS, scheduling.RESERVATIONS):
        assert not studio.items(kind, TEAM)
    assert scheduling.queued(studio) == 0
    assert not studio.items("pricing_v2_operation_output", TEAM)


def test_hourly_admission_limit_survives_a_restart(tmp_path, release):
    path = tmp_path / "quota.sqlite"
    caller = Caller(PERSON, "person", frozenset())
    config = {LIMITS["person_requests_per_hour"].setting: "1"}
    with closing(Studio(path)) as s:
        demo_identities.seed_demo(s, TEAM)
        later(s, 0)
        with request_budget(ApiLimits(config), caller):
            ref = send(s)
    with closing(Studio(path)) as s:
        later(s, 3599)
        with request_budget(ApiLimits(config), caller):
            assert send(s) == ref
        with request_budget(ApiLimits(config), caller), pytest.raises(Denied) as full:
            send(s, "another")
        assert full.value.code == "request_rate_limited"
        later(s, 3600)
        with request_budget(ApiLimits(config), caller):
            assert send(s, "another") != ref


def test_expired_claim_stops_before_the_next_dispatch(studio):
    slow = Outage(studio, None)
    original = slow.read

    def advance(*args, **kwargs):
        response = original(*args, **kwargs)
        later(studio, admission.CLAIM_SECONDS)
        return response

    slow.read = advance
    worker = admission.local_admitter(studio, source=slow)
    ref = send(studio)
    with pytest.raises(Denied) as stale:
        worker.admit(admission.pending(studio, TEAM, ref))
    assert stale.value.code == admission.IN_PROGRESS
    assert slow.count == 1
    assert not studio.items(admission.RUNS, TEAM)


def test_held_retry_never_rebinds_to_another_division(studio):
    failing = Outage(studio, source.LINES)
    worker = admission.local_admitter(studio, source=failing)
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    run_id = record(studio, ref)["run_id"]
    failing.failed = None
    original = failing.read

    def changed(operation, **params):
        observed = original(operation, **params)
        if operation == source.AGREEMENT:
            observed.data["division"] = "SYN-NEPTUNE"
        return observed

    failing.read = changed
    later(studio, 60)
    admission.process_pending(studio, TEAM, worker)
    run = studio.get(admission.RUNS, run_id, TEAM)
    assert run["status"] == "held" and not run["packet"]
    assert not studio.items(admission.PINS, TEAM)


def test_repeated_packet_opens_cannot_reset_a_source_backoff(studio):
    from workflow_studio_server.pricing_v2 import scheduling

    studio.review_policy = freshness.Policy(evidence_max_age_seconds=60)
    service = Outage(studio, None)
    worker = admission.local_admitter(studio, source=service)
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    run_id = record(studio, ref)["run_id"]
    old = studio.get(admission.RUNS, run_id, TEAM)
    service.failed = source.REQUEST
    later(studio, 61)
    admission.request_refresh(studio, TEAM, run_id, PERSON)
    admission.process_pending(studio, TEAM, worker)
    observed = service.count
    for reader in ("reviewer", PERSON):
        admission.request_refresh(studio, TEAM, run_id, reader)
        assert not scheduling.due(studio)
        admission.process_pending(studio, TEAM, worker)
    assert service.count == observed
    later(studio, 121)
    service.failed = None
    admission.process_pending(studio, TEAM, worker)
    fresh = studio.get(admission.RUNS, run_id, TEAM)
    assert fresh["source_evidence"]["as_of"] == studio.clock()
    assert fresh["packet"] == old["packet"]
    assert fresh["receipts"] == old["receipts"]


def test_writer_standby_does_not_claim_or_recover_until_it_acquires(studio, monkeypatch):
    from workflow_studio_server.worker import Writer

    clock = [0.0]
    asks = []
    recovered = []
    lease = [False]
    monkeypatch.setattr(type(studio.store.lease), "held", property(lambda self: lease[0]))

    def acquire():
        asks.append(clock[0])
        lease[0] = len(asks) > 1
        return lease[0]

    monkeypatch.setattr(studio.store, "acquire_lease", acquire, raising=False)
    monkeypatch.setattr(studio, "recover_worker", lambda: recovered.append(clock[0]))
    monkeypatch.setattr(studio, "work_next", lambda: bool(lease[0]))
    writer = Writer(studio, clock=lambda: clock[0])
    try:
        assert not writer.step()
        clock[0] = 0.9
        assert not writer.step()
        assert asks == [0.0] and not recovered
        clock[0] = 1.0
        assert writer.step()
        assert asks == [0.0, 1.0] and recovered == [1.0]
    finally:
        writer.release()


def test_waiter_checks_the_private_reservation_before_spending_again(studio, monkeypatch):
    source_reads = Outage(studio, None)
    worker = admission.local_admitter(studio, source=source_reads)
    first, follower = send(studio), send(studio, "duplicate")
    review = worker._review
    attempts = []

    def lose_connection(team, run):
        attempts.append(run["id"])
        if len(attempts) == 1:
            raise RuntimeError("synthetic restart")
        return review(team, run)

    monkeypatch.setattr(worker, "_review", lose_connection)
    with pytest.raises(RuntimeError):
        worker.admit(admission.pending(studio, TEAM, first))
    for second in (0, 6, 12):
        later(studio, second)
        with pytest.raises(Denied):
            worker.admit(admission.pending(studio, TEAM, follower))
    assert source_reads.count == 6
    later(studio, 15)
    worker.admit(admission.pending(studio, TEAM, first))
    later(studio, 320)
    admission.process_pending(studio, TEAM, worker)
    assert record(studio, follower)["run_id"] == attempts[0]
    assert record(studio, follower)["existing"] is True


def test_revocation_on_resume_releases_reservation_without_source_or_publication(
    studio, monkeypatch
):
    from workflow_studio_server import scope_grants
    from workflow_studio_server.pricing_v2 import pack, scheduling

    counted = Outage(studio, None)
    worker = admission.local_admitter(studio, source=counted)
    first = send(studio)

    def stop(team, run):
        raise RuntimeError("synthetic restart")

    monkeypatch.setattr(worker, "_review", stop)
    with pytest.raises(RuntimeError):
        worker.admit(admission.pending(studio, TEAM, first))
    assert studio.items(scheduling.RESERVATIONS, TEAM)
    scope_grants.change(studio, TEAM, "release-owner", pack.TYPE_ID, PERSON, [])
    admission.process_pending(studio, TEAM, worker)
    assert record(studio, first)["state"] == "refused"
    assert not studio.items(scheduling.RESERVATIONS, TEAM)
    assert not studio.items(admission.RUNS, TEAM)
    assert not studio.items(admission.PINS, TEAM)
    assert counted.count == 3


def test_a_second_key_during_review_waits_then_requalifies_once(studio, monkeypatch):
    worker = admission.local_admitter(studio)
    first, other = send(studio), send(studio, "follower")
    review = worker._review
    dispatched = []

    def after_review(team, run):
        dispatched.append(run["id"])
        reviewed = review(team, run)
        with pytest.raises(Denied) as busy:
            worker.admit(admission.pending(studio, TEAM, other))
        assert busy.value.code == admission.IN_PROGRESS
        assert not studio.items(admission.RUNS, TEAM)
        assert not studio.items(admission.RECORDS, TEAM)
        return reviewed

    monkeypatch.setattr(worker, "_review", after_review)
    worker.admit(admission.pending(studio, TEAM, first))
    later(studio, 6)
    admission.process_pending(studio, TEAM, worker)
    assert dispatched == [record(studio, first)["run_id"]]
    assert record(studio, other)["run_id"] == dispatched[0]
    assert record(studio, other)["existing"] is True


def test_application_limit_and_removed_registration_before_dispatch(studio):
    from workflow_studio_server import callers

    caller = Caller(PERSON, "application", frozenset({"read", "submit"}))
    limits = ApiLimits({LIMITS["application_requests_per_hour"].setting: "1"})
    callers.change_application(
        studio,
        TEAM,
        "release-owner",
        PERSON,
        callers.RegisterApplication(display_name="Synthetic client", workflow_ids=[WORKFLOW]),
    )
    with request_budget(limits, caller):
        ref = send(studio)
    with request_budget(limits, caller), pytest.raises(Denied) as spent:
        send(studio, "another")
    assert spent.value.code == "request_rate_limited"
    callers.change_application(studio, TEAM, "release-owner", PERSON, None)
    counted = Outage(studio, None)
    admission.process_pending(studio, TEAM, admission.local_admitter(studio, source=counted))
    assert record(studio, ref)["state"] == "refused"
    assert counted.count == 0


def test_shutdown_rejects_a_late_answer_then_a_new_writer_recovers(studio, monkeypatch):
    from workflow_studio_server import worker

    source_reads = Outage(studio, None)
    entered, resume = threading.Event(), threading.Event()
    original = source_reads.read

    def delayed(*args, **kwargs):
        entered.set()
        assert resume.wait(5)
        return original(*args, **kwargs)

    source_reads.read = delayed
    monkeypatch.setattr(worker, "DRAIN_SECONDS", 0.05)
    studio.pricing_worker = admission.local_admitter(studio, source=source_reads)
    ref = send(studio)
    running = None
    try:
        with worker.supervised_worker(studio, WorkerWatch(studio.telemetry)):
            assert entered.wait(3)
            running = studio.pricing_slot._thread
        assert running.is_alive()
    finally:
        resume.set()
        if running is not None:
            running.join(timeout=3)
            assert not running.is_alive()
    assert source_reads.count == 1
    assert record(studio, ref)["state"] == "being_admitted"
    assert not studio.items(admission.RUNS, TEAM)
    later(studio, admission.CLAIM_SECONDS + 1)
    assert admission.process_pending(studio, TEAM, studio.pricing_worker) == 1
    assert record(studio, ref)["state"] == "admitted"


def test_reopen_after_review_reuses_the_private_identity_and_three_verified_reads(
    tmp_path, release, monkeypatch
):
    from workflow_studio_server.pricing_v2 import scheduling

    path = tmp_path / "private.sqlite"
    with closing(Studio(path)) as s:
        demo_identities.seed_demo(s, TEAM)
        admission.seed_local_scopes(s, TEAM)
        later(s, 0)
        worker = admission.local_admitter(s)
        ref = send(s)
        put = s.put

        def fail(kind, key, team, body):
            if kind == admission.PENDING and body.get("state") == "admitted":
                raise RuntimeError("before settlement")
            put(kind, key, team, body)

        monkeypatch.setattr(s, "put", fail)
        with pytest.raises(RuntimeError):
            admission.process_pending(s, TEAM, worker)
        (reservation,) = s.items(scheduling.RESERVATIONS, TEAM)
        assert not s.items(admission.RUNS, TEAM)
    with closing(Studio(path)) as resumed:
        later(resumed, 301)
        counted = Outage(resumed, None)
        worker = admission.local_admitter(resumed, source=counted)
        assert admission.process_pending(resumed, TEAM, worker) == 1
        assert record(resumed, ref)["run_id"] == reservation["run"]["id"]
        # All nine signed answers survived. Even the six post-admission reads must replay.
        assert counted.count == 0
        assert not resumed.items(scheduling.RESERVATIONS, TEAM)


def test_waiter_that_inherits_the_record_can_resume_its_own_reservation(studio, monkeypatch):
    from workflow_studio_server.pricing_v2 import scheduling

    worker = admission.local_admitter(studio)
    first, other = send(studio), send(studio, "follower")
    review = worker._review
    visited = []

    def interrupt(team, run):
        visited.append(run["id"])
        if len(visited) < 3:
            raise RuntimeError("interrupted")
        return review(team, run)

    monkeypatch.setattr(worker, "_review", interrupt)
    with pytest.raises(RuntimeError):
        worker.admit(admission.pending(studio, TEAM, first))
    with pytest.raises(Denied):
        worker.admit(admission.pending(studio, TEAM, other))
    # The first admission closes before publishing. The next key can now reserve.
    with studio.lock, studio.store.write():
        original = record(studio, first)
        studio.put(admission.PENDING, first, TEAM, {**original, "state": "refused"})
        scheduling.finish(studio, TEAM, f"admission:{first}")
        scheduling.finish(studio, TEAM, f"expire:admission:{first}")
    later(studio, 6)
    with pytest.raises(RuntimeError):
        worker.admit(admission.pending(studio, TEAM, other))
    later(studio, 307)
    assert admission.process_pending(studio, TEAM, worker) == 1
    assert visited[0] != visited[1] == visited[2]
    assert record(studio, other)["run_id"] == visited[1]


def test_two_keys_racing_an_interrupted_settlement_send_one_review(studio, monkeypatch):
    from collections import Counter

    from workflow_studio_server.pricing_v2 import pack
    from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker

    sent = []
    invoke = InProcessPricingBroker.invoke

    def count(self, call):
        sent.append(call)
        return invoke(self, call)

    monkeypatch.setattr(InProcessPricingBroker, "invoke", count)
    worker = admission.local_admitter(studio)
    first, other = send(studio), send(studio, "second")
    review = worker._review

    def race(team, run):
        review(team, run)
        with pytest.raises(Denied) as busy:
            worker.admit(admission.pending(studio, TEAM, other))
        assert busy.value.code == admission.IN_PROGRESS
        raise RuntimeError("settlement interrupted")

    monkeypatch.setattr(worker, "_review", race)
    with pytest.raises(RuntimeError):
        worker.admit(admission.pending(studio, TEAM, first))
    assert not studio.items(admission.RUNS, TEAM)
    count_before_restart = len(sent)
    monkeypatch.setattr(worker, "_review", review)
    worker.admit(admission.pending(studio, TEAM, first))
    assert len(sent) == count_before_restart
    later(studio, 6)
    admission.process_pending(studio, TEAM, worker)
    (run,) = studio.items(admission.RUNS, TEAM)
    assert record(studio, first)["run_id"] == record(studio, other)["run_id"] == run["id"]
    assert record(studio, other)["existing"]
    assert Counter(c.operation.id for c in sent if c.operation.effect == "generate") == {
        pack.SUMMARY: 1
    }
    assert sum(c.operation.effect == "read" for c in sent) == 9 + 3 + 3
    assert studio.get("model_use", run["id"], TEAM)["calls"] == 1
    assert not studio.items("pricing_v2_operation_output", TEAM)


@pytest.mark.parametrize("remaining", [0, 1])
def test_refresh_reconciles_the_same_run_budget_and_version(studio, release, remaining):
    from workflow_studio_server.pricing_v2 import pack

    studio.review_policy = freshness.Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
    release.release["type_pin"]["version"] = 3
    worker = admission.local_admitter(studio)
    ref = send(studio)
    admission.process_pending(studio, TEAM, worker)
    run_id = record(studio, ref)["run_id"]
    before = studio.get(admission.RUNS, run_id, TEAM)
    usage = studio.get("model_use", run_id, TEAM)["calls"]
    studio.broker_client.limits["model_calls_per_run"] = usage + remaining
    later(studio, 61)
    read = worker.source.read

    def changed(operation, **params):
        reply = read(operation, **params)
        if operation == source.LINES:
            reply.data[0]["requested_price"] = "0.00"
        return reply

    worker.source.read = changed
    worker.refresh(TEAM, run_id)
    after = studio.get(admission.RUNS, run_id, TEAM)
    assert after["packet"]["type"]["version"] == 3
    assert after["evidence_generation"] == before["evidence_generation"] + 1
    assert after["packet"]["digest"] != before["packet"]["digest"]
    assert admission._verified(after)
    assert studio.get("model_use", run_id, TEAM)["calls"] == usage + remaining
    (summary,) = [r for r in after["receipts"] if r["operation"] == pack.SUMMARY]
    assert summary["status"] == ("ok" if remaining else "limited")
    assert all(r["binding"]["run_id"] == run_id for r in after["receipts"])


@pytest.mark.parametrize("damage", ["edition", "observations", "receipt", "journal"])
def test_lost_private_reservation_evidence_cannot_start_new_work(studio, monkeypatch, damage):
    from workflow_studio_server.pricing_v2 import scheduling

    counted = Outage(studio, None)
    worker = admission.local_admitter(studio, source=counted)
    ref = send(studio)
    review = worker._review

    def stop(team, run):
        raise RuntimeError("before review")

    monkeypatch.setattr(worker, "_review", stop)
    with pytest.raises(RuntimeError):
        worker.admit(admission.pending(studio, TEAM, ref))
    job = studio.get(scheduling.JOBS, f"admission:{ref}", TEAM)
    reserved = job["reservation"]
    saved = studio.get(scheduling.RESERVATIONS, reserved, TEAM)
    if damage == "edition":
        saved["run"]["edition"] = "other"
    elif damage == "observations":
        saved["observations"]["raiser"]["directory_id"] = "other"
    elif damage == "receipt":
        saved["receipts"][0]["generation"] += 1
    else:
        with studio.store.write() as tx:
            tx.delete("pricing_v2_operations", job["run_id"], TEAM)
    studio.put(scheduling.RESERVATIONS, reserved, TEAM, saved)
    monkeypatch.setattr(worker, "_review", review)
    with pytest.raises(Denied):
        worker.admit(admission.pending(studio, TEAM, ref))
    assert counted.count == 3
    assert not studio.items(admission.RUNS, TEAM)
    assert not studio.items(admission.PINS, TEAM)
