"""A run waits for its source, on a slowing interval, for up to 24 hours (lane 7D; 4.4)."""

from datetime import UTC, datetime, timedelta

import pytest
from workflow_studio_sdk.models import RunView
from workflow_studio_server import finance_domain
from workflow_studio_server.broker.adapters import FixtureSource, SourceRefused, Unreachable
from workflow_studio_server.runtime import SOURCE_WAIT_CLOSED, Studio, source_retry_after

from studio_tests.test_pricing_runtime import _studio, _submit

START = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)


class Flaky(FixtureSource):
    """The synthetic source, with one read failing on demand."""

    def __init__(self, inner: FixtureSource, operation_id: str, mode: str) -> None:
        self.inner, self.operation_id, self.mode = inner, operation_id, mode
        self.failing = True
        self.reads = 0

    def version(self, workspace, operation):
        return self.inner.version(workspace, operation)

    def read(self, operation, inputs):
        if operation.id == self.operation_id:
            self.reads += 1
            if self.failing and self.mode == "down":
                raise Unreachable(True)
            if self.failing:
                raise SourceRefused("stale_source", "Upstream words that never cross.")
        return self.inner.read(operation, inputs)


class Clock:
    def __init__(self) -> None:
        self.moment = START

    def __call__(self) -> datetime:
        return self.moment


def _flaky(service: Studio, operation_id: str, mode: str) -> tuple[Flaky, Clock]:
    flaky = Flaky(service.broker.sources["fixture"], operation_id, mode)
    service.broker.sources["fixture"] = flaky
    clock = Clock()
    service.hold_clock = clock
    return flaky, clock


def _run(service, run_id):
    run = service.get("run", run_id, "lab")
    RunView.model_validate(service.view("lab", run_id))  # Every state fits the SDK's contract.
    return run


@pytest.mark.parametrize("mode", ["down", "refused"])
def test_a_later_read_that_fails_holds_the_run_and_the_source_coming_back_resumes_it(
    tmp_path, mode
):
    service, release = _studio(tmp_path)
    try:
        # With an open price change the in-flight read admits the request; the rules come later.
        flaky, clock = _flaky(service, finance_domain.ASSESS_OPERATION, mode)
        run = _submit(service, release, opa_status="in_flight")
        held = _run(service, run["id"])
        assert held["status"] == "queued" and held["_source_hold"]["retries"] == 1
        assert held["_source_hold"]["code"] == (
            "source_unavailable" if mode == "down" else "stale_source"
        )
        assert flaky.reads == (3 if mode == "down" else 1)  # Twice more at once, or not at once.
        assert held["_execution"]["attempt"] == 0  # The hold used no worker attempt.
        assert not any(s["node_id"] == "assess" for s in held["steps"])
        # Not before it is due.
        assert not service.work_next()
        clock.moment += source_retry_after(0) - timedelta(seconds=1)
        assert not service.work_next()
        flaky.failing = False
        clock.moment += timedelta(seconds=1)
        assert service.work_next()
        done = _run(service, run["id"])
        assert done["status"] == "awaiting_review" and "_source_hold" not in done
        assert [s["node_id"] for s in done["steps"]].count("assess") == 2  # started, completed
    finally:
        service.close()


def test_the_interval_slows_and_is_bounded_and_the_request_closes_after_24_hours(tmp_path):
    service, release = _studio(tmp_path)
    try:
        flaky, clock = _flaky(service, finance_domain.ASSESS_OPERATION, "down")
        run = _submit(service, release, opa_status="in_flight")
        waits = []
        while True:
            held = _run(service, run["id"])
            if held["status"] != "queued":
                break
            due = datetime.fromisoformat(held["_source_hold"]["next_at"])
            waits.append(due - clock.moment)
            clock.moment = due
            service.work_next()
        assert waits[:4] == [timedelta(minutes=m) for m in (1, 2, 4, 8)]
        assert max(waits) == timedelta(hours=1) and len(waits) < 40
        closed = _run(service, run["id"])
        assert closed["status"] == "blocked" and closed["reason"]["code"] == SOURCE_WAIT_CLOSED
        assert clock.moment - START >= timedelta(hours=24)
        assert clock.moment - START < timedelta(hours=25)
        assert "_source_hold" not in closed
        events = service.events("lab", run["id"], None, 100)
        assert events.events[-1].type == "blocked" and len(events.events) < 100
    finally:
        service.close()


def test_a_hold_survives_a_restart(tmp_path):
    service, release = _studio(tmp_path)
    key = service._ring
    path = tmp_path / "runs.sqlite"
    flaky, clock = _flaky(service, finance_domain.ASSESS_OPERATION, "down")
    run = _submit(service, release, opa_status="in_flight")
    since = _run(service, run["id"])["_source_hold"]["since"]
    service.close()

    reopened = Studio(path, key_provider=lambda: key)
    try:
        reopened.clock = service.clock
        clock = Clock()
        reopened.hold_clock = clock
        held = _run(reopened, run["id"])
        assert held["status"] == "queued" and held["_source_hold"]["since"] == since
        assert not reopened.work_next()  # Still not due after the restart.
        clock.moment += timedelta(minutes=1)
        assert reopened.work_next()
        assert _run(reopened, run["id"])["status"] == "awaiting_review"
    finally:
        reopened.close()


def test_a_refusal_at_admission_refuses_the_request_and_is_not_tried_again(tmp_path):
    service, release = _studio(tmp_path)
    try:
        # With no open price change, the rules read is the first read: it admits the request.
        flaky, clock = _flaky(service, finance_domain.ASSESS_OPERATION, "refused")
        run = _submit(service, release)
        refused = _run(service, run["id"])
        assert refused["status"] == "blocked" and refused["reason"]["code"] == "stale_source"
        assert "Upstream" not in refused["reason"]["message"]
        assert "_source_hold" not in refused and flaky.reads == 1
        clock.moment += timedelta(hours=2)
        assert not service.work_next() and flaky.reads == 1
    finally:
        service.close()


def test_a_run_outside_the_worker_never_waits(tmp_path):
    from studio_tests.test_pricing_runtime import publish_active

    service, _ = _studio(tmp_path)
    try:
        flaky, _ = _flaky(service, "case.lookup.v1", "down")
        release = publish_active(service, "lab", "service-brief", 1)
        run = service.run("lab", release["id"], {"case_id": "CASE-1042"}, "sync-run")
        assert run["status"] == "blocked" and flaky.reads == 3
        assert "_source_hold" not in service.get("run", run["id"], "lab")
    finally:
        service.close()
