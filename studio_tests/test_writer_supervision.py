"""Progress for each scheduler and its timers under independently stalled calls."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import timedelta
from threading import Event, current_thread

from workflow_studio_server import worker
from workflow_studio_server.health import WorkerWatch
from workflow_studio_server.pricing_v2 import admission, scheduling
from workflow_studio_server.runtime import Studio
from workflow_studio_server.telemetry import Telemetry

from studio_tests.security_fixtures import publish_active
from studio_tests.test_pricing_durable_work import (
    START,
    TEAM,
    Outage,
    later,
    record,
    send,
)
from studio_tests.test_pricing_durable_work import (
    release as release,
)
from studio_tests.test_pricing_durable_work import (
    studio as studio,
)


@contextmanager
def closing_writer(studio, clock, housekeeping=None):
    writer = worker.Writer(studio, clock=lambda: clock[0], housekeeping=housekeeping)
    try:
        yield writer
    finally:
        writer.release()


def _finish(thread):
    thread.join(timeout=3)
    assert not thread.is_alive()


def _hold_first_read(studio):
    started, resume = Event(), Event()
    source = Outage(studio, None)
    read = source.read

    def blocked(*args, **kwargs):
        if not started.is_set():
            started.set()
            assert resume.wait(5)
        return read(*args, **kwargs)

    source.read = blocked
    studio.pricing_worker = admission.local_admitter(studio, source=source)
    return started, resume


def test_single_timeout_is_fenced_once_and_does_not_disable_dispatch(studio, monkeypatch):
    clock = [0.0]
    generic = []
    events = []
    studio.telemetry = Telemetry(events.append)
    monkeypatch.setattr(studio, "work_next", lambda: generic.append(clock[0]))
    started, resume = _hold_first_read(studio)
    lost = send(studio)
    with closing_writer(studio, clock) as writer:
        assert writer.step()
        first = writer.pricing._thread
        try:
            assert started.wait(3)
            original = writer.pricing.execution
            clock[0] = worker.MAX_JOB_SECONDS + 1
            second = send(studio, "second-pricing-job")
            for _ in range(4):
                writer.step()
            assert original.cancelled.is_set()
            assert len(generic) == 5
            assert writer.pricing._thread is not first
            if writer.pricing._thread is not None:
                _finish(writer.pricing._thread)
            assert record(studio, second)["state"] == "admitted"
            assert sum(event["event"] == "pricing_timeout" for event in events) == 1
        finally:
            resume.set()
            _finish(first)
        assert record(studio, lost)["state"] == "being_admitted"
        later(studio, scheduling.CLAIM_SECONDS + 1)
        assert writer.step()
        _finish(writer.pricing._thread)
        assert record(studio, lost)["state"] == "admitted"
        assert record(studio, lost)["run_id"] == record(studio, second)["run_id"]


def test_a_turn_that_finishes_during_cancellation_can_be_followed_by_another():
    wake = Event()
    slot = worker.PricingSlot(wake)
    started = Event()

    def finish_after_timeout():
        started.set()
        assert slot.cancelled.wait(3)

    try:
        slot.start(0, finish_after_timeout)
        assert started.wait(2)
        old = slot.cancelled
        assert not slot.available(worker.MAX_JOB_SECONDS)
        _finish(slot._thread)
        assert slot.available(worker.MAX_JOB_SECONDS + 1)
        assert old.is_set() and not slot.cancelled.is_set()
        next_turn = Event()
        slot.start(worker.MAX_JOB_SECONDS + 1, next_turn.set)
        assert next_turn.wait(2)
    finally:
        slot.stop()


def test_long_generic_turn_does_not_delay_pricing_renewals_or_expiry(studio, monkeypatch):
    clock = [0.0]
    entered, resume = Event(), Event()
    started, release_read = _hold_first_read(studio)

    def generic():
        entered.set()
        assert resume.wait(5)
        return False

    monkeypatch.setattr(studio, "work_next", generic)
    in_flight = send(studio)
    expires = send(studio, "expires-before-dispatch")
    deadline = f"expire:admission:{expires}"
    scheduling.finish(studio, TEAM, deadline)
    scheduling.enqueue(studio, TEAM, deadline, START + timedelta(seconds=60))
    with closing_writer(studio, clock) as writer, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            turn = pool.submit(writer.supervised_step)
            assert started.wait(2) and entered.wait(2)
            turn.result(timeout=1)
            for elapsed in (60, 120, 180, 240, 301):
                later(studio, elapsed)
                clock[0] = elapsed
                writer.supervised_step()
                assert record(studio, expires)["state"] == "refused"
                assert scheduling.owns(studio, TEAM, f"admission:{in_flight}", 1)
        finally:
            resume.set()
            release_read.set()


def test_housekeeping_continues_promptly_then_sleeps_without_repeating_expiry(studio, monkeypatch):
    clock, calls, sweeps = [0.0], [], []
    monkeypatch.setattr(studio, "work_next", lambda: False)
    studio.pricing_worker = admission.local_admitter(studio)
    monkeypatch.setattr(worker.recovery, "backfill", lambda _: False)
    monkeypatch.setattr(worker.recovery, "expire", lambda _: sweeps.append(clock[0]) or 0)

    def housekeeping():
        calls.append(clock[0])
        if len(calls) < 3:
            return True
        return None

    with closing_writer(studio, clock, housekeeping) as writer:
        assert writer.step()
        assert writer.step()
        assert not writer.step()
        assert not writer.step()
        assert calls == [0.0, 0.0, 0.0]
        assert sweeps == [0.0]
        clock[0] = 60
        assert not writer.step()
        assert calls[-1] == 60 and sweeps == [0.0, 60]


def test_shutdown_during_refresh_prevents_the_next_claim(tmp_path, monkeypatch):
    from workflow_studio_server import versions

    started, resume = Event(), Event()
    active = []

    def held(*args, **kwargs):
        active.append(current_thread())
        started.set()
        assert resume.wait(5)
        return False

    monkeypatch.setattr(worker, "DRAIN_SECONDS", 0.05)
    with closing(Studio(tmp_path / "shutdown.sqlite")) as service:
        rel = publish_active(service, TEAM, "service-brief", 1)
        queued = service.submit(TEAM, rel["id"], {"case_id": "CASE-1042"}, "queued-before-stop")
        monkeypatch.setattr(versions, "reread_stale", held)
        try:
            with worker.supervised_worker(service, WorkerWatch(service.telemetry)):
                assert started.wait(3)
        finally:
            resume.set()
            for thread in active:
                _finish(thread)
        assert service.view(TEAM, queued["id"])["status"] == "queued"


def test_shutdown_between_lookup_and_pricing_claim_leaves_the_ticket_due(studio, monkeypatch):
    active = []
    started, resume = Event(), Event()
    claim = admission._claim

    def blocked(*args):
        active.append(current_thread())
        started.set()
        assert resume.wait(5)
        return claim(*args)

    monkeypatch.setattr(worker, "DRAIN_SECONDS", 0.05)
    monkeypatch.setattr(admission, "_claim", blocked)
    studio.pricing_worker = admission.local_admitter(studio)
    ref = send(studio)
    try:
        with worker.supervised_worker(studio, WorkerWatch(studio.telemetry)):
            assert started.wait(3)
    finally:
        resume.set()
        for thread in active:
            _finish(thread)
    assert scheduling.due(studio) == [(TEAM, f"admission:{ref}")]
    assert record(studio, ref)["state"] == "being_admitted"


def test_two_stalled_calls_bound_resources_but_leave_generic_turns_live(studio, monkeypatch):
    clock = [0.0]
    entered = [Event(), Event()]
    resume = [Event(), Event()]
    stalled = []
    generic = []
    watch = WorkerWatch(studio.telemetry, clock=lambda: clock[0])

    def blocked(*args):
        index = len(stalled)
        stalled.append(current_thread())
        entered[index].set()
        assert resume[index].wait(5)

    monkeypatch.setattr(admission, "process_job", blocked)
    monkeypatch.setattr(studio, "work_next", lambda: generic.append(clock[0]))
    studio.pricing_worker = admission.local_admitter(studio)
    send(studio)
    writer = worker.Writer(studio, clock=lambda: clock[0], watch=watch)
    try:
        for index in range(2):
            assert writer.step()
            assert entered[index].wait(3)
            clock[0] += worker.MAX_JOB_SECONDS + 1
        watch.report()
        for _ in range(5):
            assert not writer.step()
        assert len(generic) == 7
        assert len(stalled) == 2 and watch.state() == (True, False)
        resume[0].set()
        _finish(stalled[0])
        monkeypatch.setattr(admission, "process_job", lambda *args: None)
        assert writer.step()
        assert watch.state() == (True, True)
    finally:
        for signal in resume:
            signal.set()
        writer.release()
        for thread in stalled:
            _finish(thread)


def test_generic_deadlines_progress_while_a_turn_is_stalled(tmp_path, monkeypatch):
    from studio_tests.test_version_lifecycle import active, later, waiting

    started, resume = Event(), Event()
    clock = [0.0]

    def generic():
        started.set()
        assert resume.wait(5)
        return False

    with closing(Studio(tmp_path / "deadline.sqlite")) as service:
        spec, rel = active(service)
        run, _ = waiting(service, spec, rel, "delayed-generic")
        monkeypatch.setattr(service, "work_next", generic)
        with closing_writer(service, clock) as writer:
            try:
                writer.supervised_step()
                assert started.wait(3)
                later(service, days=2)
                clock[0] = 60
                assert writer.supervised_step()
                assert service.get("run", run["id"], TEAM)["status"] == "blocked"
            finally:
                resume.set()


def test_shutdown_during_generic_reply_defers_it_to_writer_recovery(tmp_path, monkeypatch):
    started, resume = Event(), Event()
    active = []
    monkeypatch.setattr(worker, "DRAIN_SECONDS", 0.05)
    with closing(Studio(tmp_path / "generic.sqlite")) as service:
        rel = publish_active(service, TEAM, "service-brief", 1)
        queued = service.submit(TEAM, rel["id"], {"case_id": "CASE-1042"}, "active-before-stop")
        invoke = service.invoke

        def blocked(*args):
            answer = invoke(*args)
            if not started.is_set():
                active.append(current_thread())
                started.set()
                assert resume.wait(5)
            return answer

        monkeypatch.setattr(service, "invoke", blocked)
        try:
            with worker.supervised_worker(service, WorkerWatch(service.telemetry)):
                assert started.wait(3)
        finally:
            resume.set()
            for thread in active:
                _finish(thread)
        interrupted = service.get("run", queued["id"], TEAM)
        assert interrupted["status"] == "running" and not interrupted["receipts"]
        service.recover_worker()
        assert service.work_next()
        result = service.view(TEAM, queued["id"])
        assert result["status"] == "completed" and len(result["receipts"]) == 5


def test_missing_source_after_restart_still_closes_expired_requests(studio, monkeypatch):
    def no_dispatch(*args):
        raise AssertionError("No pricing source is configured")

    monkeypatch.setattr(admission, "process_job", no_dispatch)
    ref = send(studio)
    studio.pricing_worker = None
    clock = [0.0]
    with closing_writer(studio, clock) as writer:
        writer.step()
        assert record(studio, ref)["state"] == "being_admitted"
        assert writer.pricing._thread is None
        later(studio, 86401)
        clock[0] = 86401
        writer.step()
        assert writer.pricing._thread is None
    request = record(studio, ref)
    assert request["state"] == "refused"
    assert request["closed"]["reason"] == "source_wait_expired"
    assert not scheduling.queued(studio)
