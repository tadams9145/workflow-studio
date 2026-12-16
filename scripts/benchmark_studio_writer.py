"""Offline P06 writer benchmark. Run with python -m scripts.benchmark_studio_writer.

Use a disposable, synchronous SQLite file, real review checkpoints and in-process ASGI
transports. Completing a fixed burst releases a delayed generic confirmation.
No network listener, external source or paid model is used.
The JSON on stdout is aggregate evidence. No inputs, keys, SQL or local paths are emitted.
"""

import argparse
import hashlib
import json
import math
import platform
import secrets
import signal
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic

from fastapi.testclient import TestClient
from workflow_studio_sdk import Binding
from workflow_studio_server import demo_identities, freshness
from workflow_studio_server.api import create_app
from workflow_studio_server.broker import service
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.table import shipped_table
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.health import Health, WorkerWatch
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.pricing_v2 import admission, scheduling, source
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection
from workflow_studio_server.telemetry import Telemetry
from workflow_studio_server.worker import supervised_worker

from studio_tests.security_fixtures import enroll_test_principal, publish_active
from studio_tests.test_broker_service import RULE, _remote, verify
from studio_tests.test_pricing_v2_release_journey import CORPUS, ROOT, WORKFLOW, _release
from studio_tests.test_remote_freshness import Clock

REPO = Path(__file__).resolve().parents[1]
TEAM = "lab"
GENERIC = "/api/submissions"
PRICING = f"{ROOT}/requests"
BACKLOG = 4
HISTORY = 1_000


def fingerprint():
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-optional-locks", f"--git-dir={REPO / '.git'}", *args],
            cwd=REPO,
            timeout=15,
            text=True,
        ).strip()

    for name in ("sdk", "server", "synthetic"):
        module = sys.modules[f"workflow_studio_{name}"]
        if (
            not Path(module.__file__)
            .resolve()
            .is_relative_to(REPO / f"packages/workflow-studio-{name}/src")
        ):
            raise ValueError("Run with all three Studio packages from this checkout.")
    paths = {Path(__file__).resolve(), REPO / "uv.lock", REPO / "pyproject.toml"}
    for root in (
        "studio_tests",
        *(f"packages/workflow-studio-{p}/src" for p in ("sdk", "server", "synthetic")),
    ):
        paths.update(
            p
            for p in (REPO / root).rglob("*")
            if p.is_file() and p.suffix in {".py", ".json", ".csv", ".sql"}
        )
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(REPO).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return {
        "head": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "checkout_clean": not git("status", "--porcelain"),
        "input_sha256": digest.hexdigest(),
    }


def distribution(seconds):
    values = sorted(seconds)
    assert values
    return {
        "samples": len(values),
        "p95_ms": round(1_000 * values[math.ceil(len(values) * 0.95) - 1], 3),
        "max_ms": round(1_000 * values[-1], 3),
    }


class MeasuredLock:
    """The real reentrant lock, including manual release and reacquire around broker calls."""

    def __init__(self, lock):
        self.lock = lock
        self.depth = 0
        self.waits, self.holds = [], []

    def acquire(self, *args, **kwargs):
        before = monotonic()
        if not self.lock.acquire(*args, **kwargs):
            return False
        if self.depth == 0:
            self.started = monotonic()
            self.waits.append(self.started - before)
        self.depth += 1
        return True

    def release(self):
        self.depth -= 1
        if not self.depth:
            self.holds.append(monotonic() - self.started)
        self.lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_):
        self.release()


@contextmanager
def opened(path, key, clock, broker):
    with ExitStack() as stack:
        studio = Studio(path, key_provider=lambda: key, broker_factory=lambda _: broker)
        stack.callback(studio.close)
        studio.clock = clock
        studio.review_policy = freshness.Policy(evidence_max_age_seconds=60)
        events = []
        studio.telemetry = Telemetry(events.append)
        watch = WorkerWatch(studio.telemetry)
        app = create_app(studio, health=Health(studio.store_health, watch, studio.telemetry))

        def login(subject):
            client = stack.enter_context(TestClient(app))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        yield studio, login, watch, events


def seed(studio, login, waiting):
    demo_identities.seed_demo(studio, TEAM)
    pricing, _ = _release(studio, login)
    spec = review_template()
    studio.save(TEAM, spec, 0)
    generic = publish_active(studio, TEAM, spec.id, 1)["id"]
    # Use the same signed, minimal history as the storage-stage speed test. The waiting
    # reviews below are independent paused runs, each with a real packet and checkpoint.
    with studio.store.write() as tx:
        for n in range(HISTORY):
            tx.insert("run", f"history-{n}", TEAM, {"status": "completed", "steps": [n] * 50})
    spec.id = "backlog-review"
    spec.nodes, spec.edges = spec.nodes[-2:], spec.edges[-1:]
    for node in spec.nodes:
        node.bindings = {"case_id": Binding(source="input", field="case_id")}
    studio.save(TEAM, spec, 0)
    simple = publish_active(studio, TEAM, spec.id, 1)["id"]
    packets = []
    for n in range(waiting):
        run = studio.submit(TEAM, simple, spec.example_input, f"wait-{n}")
        assert studio.work_next()
        paused = studio.get("run", run["id"], TEAM)
        assert paused["status"] == "awaiting_review"
        packets.append(studio.get("review", paused["_review_id"], TEAM))
    stale = studio.submit(TEAM, generic, spec.example_input, "will-age")
    assert studio.work_next()
    stale = studio.get("run", stale["id"], TEAM)
    assert stale["status"] == "awaiting_review"
    return generic, pricing, packets, stale


def submit(client, route, release, n):
    if route == GENERIC:
        body = {"inputs": {"case_id": "CASE-1042"}, "idempotency_key": f"generic-{n}"}
    else:
        body = {
            "workflow_id": WORKFLOW,
            "request_id": CORPUS.cases[n].request.acr_id,
            "key": f"pricing-{n}",
        }
    sent = monotonic()
    reply = client.post(route, json={"release_id": release, **body})
    received = monotonic()
    assert reply.status_code == 202, reply.status_code
    return reply.json()["id" if route == GENERIC else "reference"], sent, received


class Interrupted(BaseException):
    pass


def interrupt(studio, first):
    def stop(stage, identity, *_):
        if stage == "claimed":
            assert identity == first
            raise Interrupted

    studio._boundary = stop
    try:
        studio.work_next()
    except Interrupted:
        assert studio.get("run", first, TEAM)["status"] == "running"
        return
    raise AssertionError("The injected interruption did not reach the committed claim")


class Activity:
    """Measure actual generic turns and pricing admissions, including time waiting for I/O."""

    def __init__(self, studio, total, decisions, delayed):
        self.delayed = delayed
        self.claims = {}
        self.generic, self.pricing = [], []
        self.first_price, self.price_done, self.generic_done = Event(), Event(), Event()
        self.expected_generic = total + decisions
        self.expected_pricing = total
        self.generic_work = studio.work_next
        self.pricing_work = studio.pricing_worker._admit
        studio._boundary = self.boundary
        studio.work_next = self.turn
        studio.pricing_worker._admit = self.admit

    def boundary(self, stage, identity, *_):
        if stage == "claimed":
            self.claims[identity] = monotonic()
            self.claimed = True

    def turn(self):
        self.claimed = False
        began = monotonic()
        more = self.generic_work()
        if self.claimed:
            self.generic.append((began, monotonic()))
            if len(self.generic) == self.expected_generic:
                self.generic_done.set()
        return more

    def admit(self, pending, key, epoch):
        began = self.claims[pending.reference] = monotonic()
        result = self.pricing_work(pending, key, epoch)
        self.pricing.append((began, monotonic()))
        if self.delayed.is_set():
            self.first_price.set()
        if len(self.pricing) == self.expected_pricing:
            self.price_done.set()
        return result

    def report(self, start, end):
        # Sum the union, because the two worker slots can be busy simultaneously.
        busy, until = 0, start
        for began, finished in sorted(self.generic + self.pricing):
            busy += max(0, finished - max(until, began))
            until = max(until, finished)
        return {
            "window_ms": round(1_000 * (end - start), 3),
            "busy_ms": round(1_000 * busy, 3),
            "busy_fraction": round(busy / (end - start), 5),
            "generic_ms": round(1_000 * sum(b - a for a, b in self.generic), 3),
            "pricing_ms": round(1_000 * sum(b - a for a, b in self.pricing), 3),
        }


def burst(studio, clients, packets, stale, generic, pricing, submissions):
    """Independent readers, submitters, approver and storage probes start together."""
    reader, author, requester, reviewer = clients
    results = defaultdict(list)
    ready = []
    start = Barrier(5, timeout=15)

    def call(name, fn, *args, **kwargs):
        began = monotonic()
        response = fn(*args, **kwargs)
        results[name].append(monotonic() - began)
        assert response.status_code == 200, response.status_code
        return response.json()

    def read():
        start.wait()
        for _ in packets:
            health = call("readiness", reader.get, "/api/health")
            ready.append(health["ready"] and health["writer"] is True)
            assert (
                call("run_read", reader.get, f"/api/runs/{stale['id']}")["status"]
                == "awaiting_review"
            )

    def post(client, route, release, name):
        start.wait()
        for n in range(BACKLOG, BACKLOG + len(packets)):
            receipt = submit(client, route, release, n)
            submissions[route].append(receipt)
            results[name].append(receipt[2] - receipt[1])

    def decide():
        start.wait()
        for index, saved in enumerate(packets):
            decision = call(
                "decision",
                reviewer.post,
                f"/api/reviews/{saved['packet']['id']}/decisions",
                json={
                    "packet_digest": saved["packet_digest"],
                    "decision": "approve",
                    "reason": "Checked synthetic record",
                    "idempotency_key": f"approve-{index}",
                },
            )
            assert decision["status"] == "approved"

    def storage():
        start.wait()
        for n in range(len(packets)):
            began = monotonic()
            assert studio.store.get("run", f"history-{n}", TEAM)["status"] == "completed"
            page = studio.store.list_page("review", TEAM, status="pending")
            assert page.keys
            results["store_read_and_page"].append(monotonic() - began)
            began = monotonic()
            with studio.store.write() as tx:
                tx.put("benchmark", str(n), TEAM, {"n": n})
            results["store_commit"].append(monotonic() - began)

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [
            pool.submit(read),
            pool.submit(decide),
            pool.submit(storage),
            pool.submit(post, author, GENERIC, generic, "generic_submit"),
            pool.submit(post, requester, PRICING, pricing, "pricing_submit"),
        ]
        for future in futures:
            future.result(timeout=30)
    report = {key: distribution(values) for key, values in sorted(results.items())}
    report["readiness"]["ready_samples"] = sum(ready)
    return report


def measure(studio, login, watch, events, prepared, submissions, restarted):
    generic, pricing, packets, stale = prepared
    clients = [login(name) for name in ("author", "author", "requester", "reviewer")]
    db = connection(studio)
    sql = Counter()

    def trace(statement):
        sql["trace_events"] += 1
        if statement.startswith("SELECT"):
            sql["selects"] += 1
            if statement.startswith("SELECT id, team FROM documents WHERE kind = 'pricing_v2_"):
                sql["pricing_seeks"] += 1
            if statement.startswith("SELECT body,digest"):
                sql["body_reads"] += 1

    def progress():
        sql["approx_vm_instructions"] += 1_000
        return 0

    entered, resume = Event(), Event()
    read = studio.pricing_worker.source.read
    requested = Counter()

    def count_source(operation, **params):
        requested[operation] += 1
        return read(operation, **params)

    reread = studio.broker_client.reread
    lock = MeasuredLock(studio.lock)
    delay = []

    def delayed(team, run, *args):
        answer = reread(team, run, *args)
        if run["id"] == stale["id"] and not entered.is_set():
            assert answer is not None and not lock.lock._is_owned()
            delay.append(monotonic())
            entered.set()
            assert resume.wait(30)
            delay.append(monotonic())
        return answer

    total = BACKLOG + len(packets)
    activity = Activity(studio, total, len(packets), entered)
    studio.pricing_worker.source.read = count_source
    studio.broker_client.reread = delayed
    studio.lock = studio.store.lock = lock
    db.set_trace_callback(trace)
    db.set_progress_handler(progress, 1_000)
    before = studio.store.schedule.queries
    started = monotonic()
    try:
        with supervised_worker(studio, watch):
            try:
                assert entered.wait(30), "Generic refresh did not reach the simulated broker delay"
                latencies = burst(studio, clients, packets, stale, generic, pricing, submissions)
                assert activity.first_price.wait(15), "Pricing made no progress during the delay"
                assert len(delay) == 1
            finally:
                resume.set()
            assert activity.price_done.wait(90), "Pricing backlog failed to drain"
            assert activity.generic_done.wait(90), "Generic backlog failed to drain"
            finished = monotonic()
    finally:
        resume.set()
        db.set_trace_callback(None)
        db.set_progress_handler(None, 0)
        studio.pricing_worker.source.read = read
        studio.lock = studio.store.lock = lock.lock
        studio.broker_client.reread = reread
        studio.work_next = activity.generic_work
        studio.pricing_worker._admit = activity.pricing_work
    assert not lock.depth and len(delay) == 2
    assert all(requested[op] == total for op in source.SNAPSHOT_READS if op != source.ATTACHMENTS)
    assert not any(e["event"] in ("worker_stop", "worker_restart") for e in events)
    assert len(activity.generic) == total + len(packets) and len(activity.pricing) == total
    assert len(activity.claims) == 2 * total + len(packets)
    sql["generic_scheduling_queries"] = studio.store.schedule.queries - before
    workload = dict(sql)
    sql.clear()
    studio._next_queue_sample = 0.0
    db.set_trace_callback(trace)
    try:
        assert not studio.work_next()
    finally:
        db.set_trace_callback(None)
    assert not sql["body_reads"]
    return {
        "during_delay": latencies,
        "delay_ms": round((delay[1] - delay[0]) * 1_000, 3),
        "pricing_settled_during_delay": sum(delay[0] <= t <= delay[1] for _, t in activity.pricing),
        "pricing_source": {
            "adapter_calls": requested.total(),
            "manifest_reads": requested[source.ATTACHMENTS],
            "file_reads": requested[source.ATTACHMENT],
            "calls_beyond_snapshot": requested.total() - 9 * total,
        },
        "recovery": {
            "reopen_to_start_ms": round((started - restarted) * 1_000, 3),
            "reopen_to_drained_ms": round((finished - restarted) * 1_000, 3),
            "after_release_ms": round((finished - delay[1]) * 1_000, 3),
        },
        "writer": activity.report(started, finished),
        "queue_age": {
            name: {
                "ack_to_claim": distribution(
                    max(0, activity.claims[key] - ack) for key, _, ack in submissions[route]
                ),
                "send_to_claim": distribution(
                    activity.claims[key] - sent for key, sent, _ in submissions[route]
                ),
            }
            for name, route in (("generic", GENERIC), ("pricing", PRICING))
        },
        "shared_lock": {
            "wait": distribution(lock.waits),
            "hold": distribution(lock.holds),
            "total_hold_ms": round(1_000 * sum(lock.holds), 3),
        },
        "sql": {
            "workload": workload,
            "idle_generic_turn": {**sql, "body_reads": sql["body_reads"]},
        },
    }


def reconcile(studio, login, prepared, submissions):
    generic, pricing, packets, stale = prepared
    author, requester = login("author"), login("requester")
    for n, (run_id, _, _) in enumerate(submissions[GENERIC]):
        result = author.get(f"{GENERIC}/by-key/generic-{n}").json()
        run = studio.get("run", run_id, TEAM)
        assert result["run_id"] == run_id and run["release_id"] == generic
        assert result["status"] == run["status"] == "awaiting_review", (
            n,
            result["status"],
            run["status"],
            (run.get("reason") or {}).get("code"),
        )
    reads = 0
    seen = set()
    for n, (reference, _, _) in enumerate(submissions[PRICING]):
        recovered = requester.get(f"{PRICING}/by-key/pricing-{n}").json()
        assert recovered["reference"] == reference and not recovered["existing"]
        assert recovered["release_id"] == pricing and recovered["run_status"] == "in_review"
        assert recovered["request_id"] == CORPUS.cases[n].request.acr_id
        run = studio.get(admission.RUNS, recovered["run_id"], TEAM)
        assert admission._verified(run) and run["id"] not in seen
        seen.add(run["id"])
        snapshot = [r for r in run["receipts"] if r["operation"].startswith("source:")]
        assert len({r["operation"] for r in snapshot}) == len(snapshot) == 9
        reads += len(snapshot)
    for packet in packets:
        completed = studio.get("run", packet["packet"]["run_id"], TEAM)
        assert completed["status"] == "completed" and completed["result"]["review"] == "approved"
    pins = [
        studio.get("receipt_source", rid, TEAM, required=False)
        for rid in stale["receipts"].values()
    ]
    refreshed = [p for p in pins if p]
    assert refreshed and all(p["as_of"] == studio.clock() for p in refreshed)
    assert not studio._pending_run_keys(queued_only=True)
    assert scheduling.queued(studio) == 0 and not studio.keys(scheduling.RESERVATIONS, TEAM)
    return {
        "generic_waiting": len(submissions[GENERIC]),
        "pricing_waiting": len(seen),
        "pricing_snapshot_receipts": reads,
        "approved_and_completed": len(packets),
        "refreshed_sources": len(refreshed),
        "remaining_queued": 0,
    }


def footprint(directory):
    files = [p.stat() for p in directory.iterdir() if p.is_file()]
    return {
        "bytes": sum(s.st_size for s in files),
        "allocated_bytes": sum(s.st_blocks * 512 for s in files),
    }


def benchmark(samples=20, waiting=200):
    if not __debug__ or not 1 <= samples <= 20 or not samples <= waiting <= 200:
        raise ValueError("Use normal Python, 1 to 20 samples and samples to 200 waiting reviews.")
    source = fingerprint()
    key, clock = secrets.token_bytes(32), Clock()
    engine = Broker(
        model=ScriptedAdapter(), table=shipped_table(workspace_operations=False), clock=clock
    )
    app = service.create_broker_app(engine, service.CallerGuard(RULE, verify))
    submissions = {GENERIC: [], PRICING: []}
    with TemporaryDirectory(prefix="studio-writer-") as directory, TestClient(app) as http:
        broker = _remote(http)
        path = Path(directory) / "writer.sqlite"
        with opened(path, key, clock, broker) as (studio, login, _, _):
            generic, pricing, packets, stale = seed(studio, login, waiting)
            prepared = generic, pricing, packets[:samples], stale
            studio.audit_chain.flush()
            before = footprint(path.parent)
            author, requester = login("author"), login("requester")
            for n in range(BACKLOG):
                submissions[GENERIC].append(submit(author, GENERIC, generic, n))
                submissions[PRICING].append(submit(requester, PRICING, pricing, n))
            interrupt(studio, submissions[GENERIC][0][0])
            assert scheduling.queued(studio) == BACKLOG
        clock.moment += timedelta(seconds=61)
        restarted = monotonic()
        with opened(path, key, clock, broker) as (studio, login, watch, events):
            report = measure(studio, login, watch, events, prepared, submissions, restarted)
            report["settled"] = reconcile(studio, login, prepared, submissions)
        after = footprint(path.parent)
    end = fingerprint()
    return {
        "source": source,
        "source_stable": source == end,
        "environment": {
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "langgraph": version("langgraph"),
            "platform": platform.system(),
        },
        "scenario": {
            "minimal_completed_runs": HISTORY,
            "waiting_reviews": waiting,
            "additional_aged_review": 1,
            "backlog_per_queue": BACKLOG,
            "concurrent_lanes": 5,
            "samples_per_lane": samples,
        },
        **report,
        "sqlite_and_anchors": {
            "before": before,
            "after": after,
            "delta": {k: after[k] - before[k] for k in before},
        },
        "limits": [
            "Local SQLite and synthetic ASGI only. No hosted, PostgreSQL, service quota or production capacity claim.",
            "The benchmark interrupts one generic claim before execution and reopens the file with pending pricing requests. File shutdown is orderly.",
            "Decisions use independent input-only reviews. Pricing adapter counts include extraction manifest and file reads, excluding HTTP transport internals.",
            "An injected 61-second clock advance ages one review. All reported elapsed times use the monotonic clock.",
            "P95 uses nearest rank. Acknowledgement-to-claim and send-to-claim bound queue wait. The interrupted claim uses its restart claim.",
            "Busy time is wall time in either a nonempty generic turn or pricing admission, including broker waits and excluding supervisor overhead.",
            "SQLite trace events include triggers. VM instructions are sampled every 1,000 instructions. The idle sample covers one generic turn. Lock timings cover outer successful acquisitions.",
            "Storage reads fetch a run and one pending page. Writes commit a signed marker. Disk growth includes the workload, probes and local audit anchors.",
        ],
    }


def _terminate(*_):
    raise SystemExit(143)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--waiting", type=int, default=200)
    options = parser.parse_args()
    print(json.dumps(benchmark(options.samples, options.waiting), indent=2, sort_keys=True))
