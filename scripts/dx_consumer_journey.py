"""Installed-environment side of the release consumer rehearsal."""

import json
import re
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import partial
from pathlib import Path

import httpx
from workflow_studio_sdk import Client, DecisionRequest, Workflow, WorkflowBundle
from workflow_studio_sdk.contracts import digest
from workflow_studio_sdk.integration import generate_integration_project, write_integration_project
from workflow_studio_sdk.release_contract import ReleaseContract

PY_LOST_ACK = """
import json, os, sys
from pathlib import Path
from workflow_studio_sdk import Client, LoopbackTransport
from store import Store
from worker import execute
from workflow import bind

origin, key, mode = sys.argv[1:]
with LoopbackTransport(origin) as transport:
    class Wrapped:
        def request(self, method, url, **kwargs):
            response = transport.request(method, url, **kwargs)
            if method == 'POST' and url == '/api/submissions':
                assert response.status_code == 202
                if mode == 'crash':
                    os._exit(73)
                raise OSError('Simulated loss after server admission.')
            return response
    with Client(Wrapped()) as client:
        client.sign_in_fixture(sys.stdin.readline().strip())
        store = Store(Path('worker.sqlite'), environment=origin)
        try:
            inputs = json.loads(Path('example-input.json').read_text())
            print(json.dumps(execute(bind(client), store, 'submit', key, inputs)))
        finally:
            store.close()
"""

TS_LOST_ACK = """
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Client, createLoopbackTransport } from '@workflow-studio/client';
import { Store } from './store.mjs';
import { execute } from './worker.mjs';
import { bind } from './workflow.ts';

const [origin, key, mode] = process.argv.slice(1);
const transport = createLoopbackTransport(origin);
const client = new Client(async (path, options) => {
  const response = await transport(path, options);
  if (options.method === 'POST' && path === '/api/submissions') {
    assert.equal(response.status, 202);
    if (mode === 'crash') process.exit(73);
    throw new Error('Simulated loss after server admission.');
  }
  return response;
});
const store = new Store('worker.sqlite', {environment: origin});
try {
  await client.connect();
  await client.signInFixture(readFileSync(0, 'utf8').trim());
  const inputs = JSON.parse(readFileSync('example-input.json', 'utf8'));
  console.log(JSON.stringify(await execute(bind(client), store, 'submit', key, inputs)));
} finally {
  store.close();
  client.close();
  transport.close();
}
"""

PY_TRACE = """
import sys
from workflow_studio_sdk import Client
from workflow import bind

with Client.loopback(sys.argv[1]) as client:
    client.sign_in_fixture(sys.stdin.readline().strip())
    handle = bind(client).reopen(sys.argv[2])
    assert handle.inspect().status == 'completed'
    assert len(handle.trace().receipts) >= 2
"""

TS_TRACE = """
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Client, createLoopbackTransport } from '@workflow-studio/client';
import { bind } from './workflow.ts';

const [origin, runId] = process.argv.slice(1);
const client = new Client(createLoopbackTransport(origin));
try {
  await client.connect();
  await client.signInFixture(readFileSync(0, 'utf8').trim());
  const handle = bind(client).reopen(runId);
  assert.equal((await handle.inspect()).status, 'completed');
  assert.ok((await handle.trace()).receipts.length >= 2);
} finally {
  client.close();
}
"""


PY_BRIDGE = """
import json, sys
from io import StringIO
from dataclasses import asdict
from workflow_studio_sdk import Client
from worker import main
from workflow import bind

telemetry = []
def trace(event):
    telemetry.append(asdict(event))
    raise RuntimeError('Simulated instrumentation failure.')

def open_client(_=None):
    return Client(Transport(), instrumentation=trace)

class Transport:
    def request(self, method, url, **kwargs):
        print(json.dumps(dict(method=method, url=url, body=kwargs['json'], headers=kwargs['headers'])), flush=True)
        response = json.loads(input())
        if response.get('timeout'):
            raise TimeoutError('Simulated acknowledgement deadline.')
        return type('Response', (), {'status_code': response['status'], 'json': lambda self: json.loads(response['text'])})()

def run():
    action, key, input_path, consumer, limit = sys.argv[1:]
    code = input()
    if action == 'trace':
        with open_client() as client:
            client.sign_in_fixture(code)
            handle = bind(client).reopen(key)
            assert handle.inspect().status == 'completed'
            assert len(handle.trace().receipts) >= 2
            return {}
    args = ['--origin', 'http://127.0.0.1:8788', '--database', 'worker.sqlite', action, '--key', key]
    if input_path:
        args.extend(['--input', input_path])
    if consumer:
        args.extend(['--consumer', consumer])
    if action == 'events':
        args.extend(['--limit', limit])
    return main(args, identity=StringIO(code), open_client=open_client)


try:
    print(json.dumps({'result': run(), 'telemetry': telemetry}), flush=True)
except Exception:
    raise SystemExit(1) from None
"""

TS_BRIDGE = """
import assert from 'node:assert/strict';
import { createInterface } from 'node:readline';
import { Client } from '@workflow-studio/client';
import { main } from './worker.mjs';
import { bind } from './workflow.ts';

const lines = createInterface({ input: process.stdin });
const reader = lines[Symbol.asyncIterator]();
const [action, key, inputPath, consumer, limit] = process.argv.slice(2);
const telemetry = [];
const transport = async (url, options) => {
  console.log(JSON.stringify({ method: options.method, url, body: options.body ? JSON.parse(options.body) : null, headers: options.headers }));
  const { value } = await reader.next();
  const response = JSON.parse(value);
  if (response.timeout) throw new DOMException("Simulated acknowledgement deadline.", "TimeoutError");
  return { status: response.status, text: async () => response.text, json: async () => JSON.parse(response.text) };
};
const openClient = () => new Client(transport, { instrumentation: (event) => {
  telemetry.push(event);
  throw new Error("Simulated instrumentation failure.");
}});
try {
  const { value: code } = await reader.next();
  if (action === 'trace') {
    const client = openClient();
    try {
      await client.connect();
      await client.signInFixture(code);
      const handle = bind(client).reopen(key);
      assert.equal((await handle.inspect()).status, 'completed');
      assert.ok((await handle.trace()).receipts.length >= 2);
      console.log(JSON.stringify({ result: {}, telemetry }));
    } finally {
      client.close();
    }
  } else {
    const args = ['--origin', 'http://127.0.0.1:8788', '--database', 'worker.sqlite', action, '--key', key];
    if (inputPath) args.push('--input', inputPath);
    if (consumer) args.push('--consumer', consumer);
    if (action === 'events') args.push('--limit', limit);
    const result = await main(args, { readCode: async () => code, openClient });
    console.log(JSON.stringify({ result, telemetry }));
  }
} catch {
  process.exitCode = 1;
} finally {
  lines.close();
  process.stdin.pause();
}
"""


def run_bridge(
    app,
    service,
    project,
    python,
    code,
    action,
    key,
    input_path="",
    *,
    mode="",
    expected=0,
    consumer="",
    limit=25,
    event_pages=None,
    event_override=None,
    requests=None,
    telemetry=None,
):
    from threading import Timer

    from fastapi.testclient import TestClient

    if python:
        launch = [sys.executable, "-c", PY_BRIDGE]
    else:
        launch = ["node", "--input-type=module", "-e", TS_BRIDGE, "--", "bridge"]
    result = None
    with (
        TestClient(app) as transport,
        subprocess.Popen(
            [*launch, action, key, input_path, consumer, str(limit)],
            cwd=project,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as child,
    ):
        assert child.stdin is not None and child.stdout is not None
        watchdog = Timer(25, child.kill)
        watchdog.start()
        try:
            child.stdin.write(code + "\n")
            child.stdin.flush()
            for line in child.stdout:
                message = json.loads(line)
                if "result" in message:
                    assert code not in line
                    result = message["result"]
                    assert_safe_telemetry(message["telemetry"], code)
                    if telemetry is not None:
                        telemetry.extend(event["operation"] for event in message["telemetry"])
                    break
                method, url = message["method"], message["url"]
                assert url.startswith("/api/") and method in {"GET", "POST"}
                path = url.split("?", 1)[0]
                if requests is not None:
                    requests.append((method, path))
                reading_events = method == "GET" and path.endswith("/events")
                if method == "GET" and url.startswith("/api/runs/"):
                    service.work_next()
                submitting = method == "POST" and url == "/api/submissions"
                if (submitting and mode == "pre_dispatch_timeout") or (
                    reading_events and mode == "disconnect"
                ):
                    reply = {"timeout": True}
                else:
                    response = transport.request(
                        method, url, json=message["body"], headers=message["headers"]
                    )
                    reply = {"status": response.status_code, "text": response.text}
                    if submitting and mode:
                        assert response.status_code == 202
                        if mode == "crash":
                            child.kill()
                            break
                        if mode == "post_dispatch_timeout":
                            reply = {"timeout": True}
                        elif mode in {"lost", "malformed_ack"}:
                            reply["text"] = (
                                "{}" if mode == "malformed_ack" else "malformed acknowledgement"
                            )
                        elif mode == "unavailable_operation":
                            operation_id = "starter.quote.v1"
                            operation = service.get("operation", operation_id, "lab")
                            service.put(
                                "operation", operation_id, "lab", {**operation, "status": "draft"}
                            )
                    if reading_events and response.status_code == 200:
                        if event_pages is not None:
                            event_pages.append(response.json())
                        if event_override is not None:
                            reply["text"] = json.dumps(event_override)
                        elif mode in {"out_of_order", "gap"}:
                            page = response.json()
                            if mode == "out_of_order":
                                assert len(page["events"]) >= 2
                                page["events"][0], page["events"][1] = (
                                    page["events"][1],
                                    page["events"][0],
                                )
                            else:
                                assert page["events"]
                                for event in page["events"]:
                                    event["sequence"] += 1
                            reply["text"] = json.dumps(page)
                child.stdin.write(json.dumps(reply) + "\n")
                child.stdin.flush()
            child.stdin.close()
            return_code = child.wait(timeout=5)
        finally:
            watchdog.cancel()
            if child.poll() is None:
                child.kill()
        if return_code != expected:
            raise RuntimeError(
                f"Installed {project.name} {action} failed with {return_code}. Child output withheld."
            )
    return result


def assert_safe_telemetry(events, code):
    allowed = {
        "operation",
        "status",
        "duration_ms",
        "durationMs",
        "run_id",
        "runId",
        "release_id",
        "releaseId",
        "step_id",
        "stepId",
    }
    statuses = {
        "ok",
        "error",
        "queued",
        "running",
        "recovering",
        "awaiting_review",
        "completed",
        "blocked",
        "rejected",
    }
    assert code not in json.dumps(events)
    for event in events:
        assert set(event) <= allowed
        assert event["operation"] in {"submit_run", "get_run", "get_run_events", "get_evidence"}
        assert event["status"] in statuses
        assert 0 <= event.get("duration_ms", event.get("durationMs")) <= 300_000
        for snake, camel, pattern in (
            ("run_id", "runId", r"run_[a-f0-9]{24}"),
            ("release_id", "releaseId", r"rel_[a-f0-9]{24}"),
            ("step_id", "stepId", r"[a-z][a-z0-9_.-]{0,63}"),
        ):
            value = event.get(snake, event.get(camel))
            assert value is None or re.fullmatch(pattern, value)


def event_state(database, consumer):
    with sqlite3.connect(database) as store:
        checkpoint = store.execute(
            "SELECT cursor, sequence, reconciled_status FROM event_checkpoints WHERE consumer = ?",
            (consumer,),
        ).fetchone()
        effects = store.execute(
            "SELECT event_id, sequence FROM event_effects WHERE consumer = ? ORDER BY sequence",
            (consumer,),
        ).fetchall()
    return checkpoint, effects


def check_event_reads(worker, database, key, run_id):
    requests = []
    captured = []
    telemetry = []
    first = worker(
        "events",
        key,
        consumer="audit",
        limit=1,
        event_pages=captured,
        requests=requests,
        telemetry=telemetry,
    )
    assert telemetry == ["get_run_events"]
    assert first == {
        "state": "events",
        "run_id": run_id,
        "consumer": "audit",
        "recorded": 1,
        "has_more": True,
    }
    second = worker("events", key, consumer="audit", limit=1, requests=requests)
    assert second["recorded"] == 1 and second["has_more"]
    checkpoint = event_state(database, "audit")
    assert [sequence for _, sequence in checkpoint[1]] == [1, 2]

    duplicate = worker("events", key, consumer="audit", limit=1, event_override=captured[0])
    assert duplicate["recorded"] == 0 and event_state(database, "audit") == checkpoint
    worker("events", key, consumer="audit", limit=1, mode="gap", expected=1)
    worker("events", key, consumer="audit", limit=1, mode="disconnect", expected=1)
    assert event_state(database, "audit") == checkpoint
    last = worker("events", key, consumer="audit", limit=1)
    assert last["recorded"] == 1 and not last["has_more"]
    assert worker("events", key, consumer="audit", limit=1)["recorded"] == 0

    worker("events", key, consumer="independent", mode="out_of_order", expected=1)
    assert event_state(database, "independent") == (None, [])
    assert worker("events", key, consumer="independent")["recorded"] == 3
    assert event_state(database, "independent")[1] == event_state(database, "audit")[1]

    assert worker("events", key, consumer="retention", limit=1)["recorded"] == 1
    assert worker("reconcile-events", key, consumer="retention")["state"] == "cursor_current"
    assert all(method == "GET" or path == "/api/session/identity" for method, path in requests)
    return ["restart", "duplicate", "gap", "disconnect", "out_of_order", "independent_consumers"]


def check_expired_events(worker, database, key, run_id, report):
    requests = []
    old_checkpoint = event_state(database, "retention")
    expired = worker("events", key, consumer="retention", requests=requests)
    assert expired["state"] == "cursor_expired"
    assert event_state(database, "retention") == old_checkpoint
    reconciled = worker("reconcile-events", key, consumer="retention", requests=requests)
    assert reconciled == {
        "state": "reconciled",
        "run_id": run_id,
        "consumer": "retention",
        "run_status": "completed",
    }
    assert event_state(database, "retention") == ((None, None, "completed"), old_checkpoint[1])
    retained = worker("events", key, consumer="retention", requests=requests)
    assert retained["recorded"] == 2 and not retained["has_more"]
    checkpoint, effects = event_state(database, "retention")
    assert checkpoint[2] == "completed" and len(effects) == 3 and effects[0] == old_checkpoint[1][0]
    assert ("GET", f"/api/runs/{run_id}") in requests
    assert all(method == "GET" or path == "/api/session/identity" for method, path in requests)
    report.extend(["expiry_reconciliation", "instrumentation_privacy_and_failure_isolation"])


def check_language(
    language, workspace, origin, requester, reviewer, codes, package, tsc, app=None, service=None
):
    project = workspace.parent / language
    python = language == "python"
    executable = [sys.executable, "worker.py"] if python else ["node", "worker.mjs"]
    before = {run["id"] for run in requester.history()}
    database = project / "worker.sqlite"

    def child(arguments, *, code=None, expected=0, label):
        process = subprocess.run(
            arguments,
            cwd=project,
            input=(code + "\n") if code else "",
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if process.returncode != expected or any(
            code in process.stdout or code in process.stderr for code in codes.values()
        ):
            raise RuntimeError(f"{language} {label} failed. Child output withheld.")
        return process.stdout

    def worker(action, key, input_path=None, *, expected=0):
        if app is not None:
            return run_bridge(
                app,
                service,
                project,
                python,
                codes["requester"],
                action,
                key,
                input_path or "",
                expected=expected,
            )
        result = child(
            executable
            + ["--origin", origin, "--database", str(database), action, "--key", key]
            + (["--input", input_path] if input_path else []),
            code=codes["requester"],
            expected=expected,
            label=action,
        )
        return json.loads(result) if expected == 0 else None

    def parallel(action, key, input_path=None):
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(worker, action, key, input_path) for _ in range(2)]
            return [job.result() for job in jobs]

    def decide(snapshot, decision):
        review_id = snapshot["review_id"]
        review = reviewer.get_review(review_id)
        assert review.status == "pending"
        reviewer.decide_review(
            review_id,
            DecisionRequest(
                packet_digest=review.packet_digest,
                decision=decision,
                reason="Packaged consumer fixture decision",
                idempotency_key=f"decision-{snapshot['request_key']}",
            ),
        )

    if python:
        child([sys.executable, "-m", "unittest", "test_worker"], label="generated tests")
    else:
        target = project / "node_modules/@workflow-studio/client"
        target.parent.mkdir(parents=True)
        shutil.copytree(package, target)
        child(["node", "--test", "worker.test.mjs"], label="generated tests")
        child(
            [
                tsc,
                "--strict",
                "--noEmit",
                "--target",
                "es2022",
                "--module",
                "nodenext",
                "workflow.ts",
            ],
            label="generated client typecheck",
        )

    key = f"{language}-approve"
    example = "example-input.json"
    assert all(
        item["state"] in {"awaiting_review", "unknown"} for item in parallel("submit", key, example)
    )
    paused = worker("inspect", key)
    assert paused["state"] == "awaiting_review" and paused["approved"] is False
    assert worker("consume", key)["effect_recorded"] is False
    assert worker("submit", key, example) == paused
    assert len({run["id"] for run in requester.history()} - before) == 1
    event_report = None
    if app is None:
        decide(paused, "approve")
        completed = worker("inspect", key)
    else:
        event_worker = partial(run_bridge, app, service, project, python, codes["requester"])
        event_report = check_event_reads(event_worker, database, key, paused["run_id"])
        from unittest.mock import patch

        with patch("workflow_studio_server.run_events.MAX_RETAINED_EVENTS", 2):
            decide(paused, "approve")
            completed = worker("inspect", key)
        check_expired_events(event_worker, database, key, paused["run_id"], event_report)
    assert completed["state"] == "completed" and completed["approved"] is True
    assert completed["run_id"] == paused["run_id"] and completed["effect_recorded"] is False
    consumed = parallel("consume", key)
    assert sorted(item["effect_recorded"] for item in consumed) == [False, True]
    assert all(item["run_id"] == paused["run_id"] for item in consumed)
    assert worker("consume", key)["effect_recorded"] is False
    trace = (
        [sys.executable, "-c", PY_TRACE]
        if python
        else ["node", "--input-type=module", "-e", TS_TRACE]
    )
    if app is not None:
        run_bridge(app, service, project, python, codes["requester"], "trace", completed["run_id"])
    else:
        child(
            trace + [origin, completed["run_id"]], code=codes["requester"], label="read-only trace"
        )

    stale = "stale-input.json"
    (project / stale).write_text(json.dumps({"request_id": "REQ-STALE"}), encoding="utf-8")
    worker("submit", key, stale, expected=1)
    blocked_key = f"{language}-blocked"
    assert worker("submit", blocked_key, stale)["state"] == "blocked"
    assert worker("consume", blocked_key)["effect_recorded"] is False

    reject_key = f"{language}-reject"
    pending = worker("submit", reject_key, example)
    decide(pending, "reject")
    rejected = worker("consume", reject_key)
    assert rejected["state"] == "rejected" and rejected["effect_recorded"] is False

    lost_ack = (
        [sys.executable, "-c", PY_LOST_ACK]
        if python
        else ["node", "--input-type=module", "-e", TS_LOST_ACK]
    )
    for mode, expected in (("lost", 0), ("crash", 73)):
        recovery_key = f"{language}-{mode}"
        history = {run["id"] for run in requester.history()}
        unknown = {"state": "unknown", "request_key": recovery_key}
        if app is not None:
            result = run_bridge(
                app,
                service,
                project,
                python,
                codes["requester"],
                "submit",
                recovery_key,
                example,
                mode=mode,
                expected=0 if mode == "lost" else -9,
            )
        else:
            output = child(
                lost_ack + [origin, recovery_key, mode],
                code=codes["requester"],
                expected=expected,
                label=mode,
            )
            result = json.loads(output) if mode == "lost" else None
        if mode == "lost":
            assert result == unknown
        assert worker("inspect", recovery_key) == unknown
        assert worker("submit", recovery_key, example) == unknown
        (admitted,) = {run["id"] for run in requester.history()} - history
        recovered = worker("recover", recovery_key)
        assert recovered["state"] == "awaiting_review" and recovered["run_id"] == admitted
        assert worker("replay", recovery_key) == recovered
        assert {run["id"] for run in requester.history()} - history == {admitted}

    expanded = []
    if app is not None:

        def submit_fault(case, telemetry=None):
            return run_bridge(
                app,
                service,
                project,
                python,
                codes["requester"],
                "submit",
                f"{language}-{case}",
                example,
                mode=case,
                telemetry=telemetry,
            )

        for case in ("malformed_ack", "pre_dispatch_timeout", "post_dispatch_timeout"):
            fault_key = f"{language}-{case}"
            history = {run["id"] for run in requester.history()}
            unknown = {"state": "unknown", "request_key": fault_key}
            telemetry = []
            assert submit_fault(case, telemetry=telemetry) == unknown
            assert telemetry == ["submit_run"]
            assert worker("inspect", fault_key) == unknown
            assert worker("submit", fault_key, example) == unknown
            admitted = {run["id"] for run in requester.history()} - history
            assert len(admitted) == (0 if case == "pre_dispatch_timeout" else 1)
            with sqlite3.connect(database) as store:
                saved = store.execute(
                    "SELECT inputs, run_id FROM intents WHERE request_key = ?", (fault_key,)
                ).fetchone()
            assert saved is not None and saved[1] is None
            assert json.loads(saved[0]) == json.loads((project / example).read_text())
            recovered = worker("replay", fault_key)
            assert recovered["state"] == "awaiting_review"
            assert {run["id"] for run in requester.history()} - history == {recovered["run_id"]}
            assert not admitted or admitted == {recovered["run_id"]}
            assert worker("consume", fault_key)["effect_recorded"] is False
            expanded.append(case)

        expiry_key = f"{language}-expired_review"
        pending = worker("submit", expiry_key, example)
        review = reviewer.get_review(pending["review_id"])
        clock = service.clock
        try:
            service.clock = lambda: review.packet.expires_at
            expired = worker("consume", expiry_key)
            assert expired["state"] == "blocked" and expired["effect_recorded"] is False
            assert requester.get_run(expired["run_id"]).reason.code == "review_expired"
            assert reviewer.get_review(pending["review_id"]).status == "expired"
        finally:
            service.clock = clock
        expanded.append("expired_review")

        operation = service.get("operation", "starter.quote.v1", "lab")
        try:
            blocked = submit_fault("unavailable_operation")
            assert blocked["state"] == "blocked" and blocked["review_id"] is None
            assert requester.get_run(blocked["run_id"]).reason.code == "release_unavailable"
            assert (
                worker("consume", f"{language}-unavailable_operation")["effect_recorded"] is False
            )
        finally:
            service.put("operation", "starter.quote.v1", "lab", operation)
        expanded.append("unavailable_operation")

    with sqlite3.connect(database) as store:
        intents = store.execute("SELECT COUNT(run_id) FROM intents").fetchone()[0]
        effects = store.execute("SELECT run_id, fields FROM effects").fetchall()
    assert intents == len({run["id"] for run in requester.history()} - before) == 5 + len(expanded)
    assert effects == [
        (completed["run_id"], '{"recommendation":"Send the synthetic quote for review."}')
    ]
    return {
        "admitted_runs": intents,
        "application_effects": len(effects),
        **({"event_scenarios": event_report} if event_report is not None else {}),
        "scenarios": [
            "approve",
            "reject",
            "blocked",
            "lost_ack",
            "process_crash",
            "concurrent_submit",
            "concurrent_consume",
            "read_only_reopen",
            "trace",
            *expanded,
        ],
    }


def release_variants(baseline):
    def change(label, mutate):
        document = baseline.model_dump(mode="json")
        release = document["release"]
        material = release["material"]
        mutate(material["spec"])
        material["spec"] = Workflow.model_validate(material["spec"]).model_dump(mode="json")
        release.update(
            id="rel_" + label * 24,
            version=release["version"] + 1,
            digest=digest(material),
        )
        return ReleaseContract.model_validate(document)

    def optional_input(spec):
        spec["inputs"].append({"name": "note", "required": False})

    def removed_output(spec):
        next(node for node in spec["nodes"] if node["id"] == "publish")["bindings"].pop("summary")

    def required_input(spec):
        spec["inputs"].append({"name": "note"})
        spec["example_input"]["note"] = "Synthetic candidate input."

    def changed_condition(spec):
        next(node for node in spec["nodes"] if node["id"] == "priority")["equals"] = "routine"

    return {
        "optional_input": (change("a", optional_input), 0, "compatible"),
        "removed_output": (change("b", removed_output), 2, "breaking"),
        "required_input": (change("c", required_input), 2, "breaking"),
        "changed_condition": (change("d", changed_condition), 3, "review_required"),
    }


def check_release_ci(project, language, variants):
    if language == "python":
        cli = str(Path(sys.executable).with_name("workflow-studio"))
        prefix = [cli, "compare-releases", "release-contract.json"]
        suffix = ["--lock", "consumer-lock.json"]
    else:
        prefix = ["node", "check-release.mjs"]
        suffix = []

    lock_file = project / "consumer-lock.json"
    original_lock = lock_file.read_bytes()

    def compare(candidate, expected):
        result = subprocess.run(
            [*prefix, candidate, *suffix],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode != expected:
            raise RuntimeError(
                f"{language} release check failed for {candidate}; child output withheld."
            )
        return json.loads(result.stdout) if expected in {0, 2, 3} else None

    results = {}
    for label, (candidate, expected, status) in variants.items():
        filename = f"{label}.json"
        (project / filename).write_text(candidate.dumps(), encoding="utf-8")
        report = compare(filename, expected)
        assert report["schema_version"] == 1 and report["status"] == status
        if status != "compatible":
            assert any(change["path"] and change["remediation"] for change in report["changes"])
        assert lock_file.read_bytes() == original_lock
        results[label] = {"exit": expected, "status": status}

    try:
        tampered = json.loads(original_lock)
        tampered["release_digest"] = "0" * 64
        lock_file.write_text(json.dumps(tampered), encoding="utf-8")
        compare("optional_input.json", 1)
        results["mismatched_lock"] = {"exit": 1}
    finally:
        lock_file.write_bytes(original_lock)
    return results


def active_contract(author, owner, workflow_id, revision):
    release = author.publish(workflow_id, revision)
    active = owner.activate(release["id"])
    assert active["status"] == "active" and active["release_digest"] == release["digest"]
    return author.get_release_contract(release["id"])


def check_branch_projects(workspace, package, codes, author, owner, app, service):
    draft = next(item for item in author.workflows() if item["spec"]["id"] == "service-brief")
    draft = author.save({**draft["spec"], "schema_version": 2}, draft["revision"])
    contract = active_contract(author, owner, "service-brief", draft["revision"])
    variants = release_variants(contract)
    reports = {}

    for language in ("python", "typescript"):
        project = workspace.parent / f"branch-{language}"
        write_integration_project(contract, language, project)
        python = language == "python"
        if not python:
            target = project / "node_modules/@workflow-studio/client"
            target.parent.mkdir(parents=True)
            shutil.copytree(package, target)

        worker = partial(run_bridge, app, service, project, python, codes["requester"])

        for case_id, output in (("CASE-1042", "summary"), ("CASE-1043", "case")):
            key = f"{language}-{case_id}"
            input_name = "branch-input.json"
            (project / input_name).write_text(json.dumps({"case_id": case_id}), encoding="utf-8")
            submitted = worker("submit", key, input_name)
            assert submitted["state"] == "completed" and submitted["approved"] is False
            consumed = worker("consume", key)
            assert consumed["effect_recorded"] is True
            assert worker("consume", key)["effect_recorded"] is False
            with sqlite3.connect(project / "worker.sqlite") as store:
                (fields,) = store.execute(
                    "SELECT fields FROM effects WHERE run_id = ?", (submitted["run_id"],)
                ).fetchone()
            assert set(json.loads(fields)) == {"customer", output}
        reports[language] = {
            "publish_branches": ["publish", "routine"],
            "release_ci": check_release_ci(project, language, variants),
        }
    assert reports["python"] == reports["typescript"]
    return reports


def check_review_suite(starter):
    from workflow_studio_sdk.testkit import ReviewSuite
    from workflow_studio_server.developer_tools import run_rehearsal

    admission_faults = {"malformed_ack", "pre_dispatch_timeout", "post_dispatch_timeout"}
    blocked = {"expired_review", "unavailable_operation"}
    suite = ReviewSuite.load(
        json.dumps(
            {
                "version": 1,
                "cases": [
                    {
                        "name": exercise.replace("_", "-"),
                        "exercise": exercise,
                        "inputs": starter.content.workflow.example_input,
                    }
                    for exercise in sorted(admission_faults | blocked)
                ],
            }
        ),
        starter,
    )
    report = run_rehearsal(starter, suite)
    assert report["passed"]
    cases = {case["exercise"]: case for case in report["review_cases"]}
    for exercise in admission_faults:
        assert cases[exercise]["application_outcome"] == "unknown"
        assert cases[exercise]["admitted_before_replay"] is (exercise != "pre_dispatch_timeout")
    for exercise in blocked:
        assert cases[exercise]["application_outcome"] == "blocked"
    return sorted(cases)


def exercise(
    origin,
    workspace,
    package,
    tsc,
    version,
    codes,
    transport_factory,
    app=None,
    service=None,
):
    starter = WorkflowBundle.load((workspace / "workflow.bundle.json").read_bytes())
    workflow_id = starter.content.workflow.id
    with ExitStack() as stack:

        def signed_in(role):
            transport = stack.enter_context(transport_factory())
            client = stack.enter_context(Client(transport))
            client.sign_in_fixture(codes[role], expected_subject=role)
            return client

        author = signed_in("developer")
        owner = signed_in("release-owner")
        requester = signed_in("requester")
        reviewer = signed_in("reviewer")
        if app is not None:
            author.import_bundle(starter)
        draft = next(item for item in author.workflows() if item["spec"]["id"] == workflow_id)
        for operation in starter.content.operations:
            owner.approve(operation.id)
        contract = active_contract(author, owner, workflow_id, draft["revision"])
        release_id = contract.release.id

        def download(language):
            response = author.transport.get(
                f"/api/releases/{release_id}/integration",
                params={"language": language},
                headers={"x-studio-csrf": author.csrf},
            )
            response.raise_for_status()
            return response.json()

        downloads = {language: download(language) for language in ("python", "typescript")}
        author.save(
            {**draft["spec"], "name": "Changed draft after consumer export"}, draft["revision"]
        )
        assert contract.dumps() == author.get_release_contract(release_id).dumps()

        reports = {}
        for language, exported in downloads.items():
            assert exported == download(language)
            assert exported["manifest"] == contract.manifest(version)
            assert exported["files"] == generate_integration_project(contract, language)
            project = workspace.parent / language
            assert write_integration_project(contract, language, project) == exported["files"]
            for path, text in exported["files"].items():
                assert (project / path).read_text(encoding="utf-8") == text
                assert all(code not in text for code in codes.values())
            reports[language] = check_language(
                language,
                workspace,
                origin,
                requester,
                reviewer,
                codes,
                Path(package),
                tsc,
                app,
                service,
            )
        report = {"immutable_exports": True, "projects": reports}
        if app is not None:
            report["branch_projects"] = check_branch_projects(
                workspace, Path(package), codes, author, owner, app, service
            )
            report["review_suite"] = check_review_suite(starter)
        print(json.dumps(report))


def main() -> None:
    origin, studio_dir, package, tsc, version = sys.argv[1:]
    workspace = Path(studio_dir)
    codes = json.load(sys.stdin)
    if origin == "asgi":
        from secrets import token_urlsafe

        from fastapi.testclient import TestClient
        from workflow_studio_server.api import create_app
        from workflow_studio_server.demo_identities import seed_local_roles
        from workflow_studio_server.row_auth import disposable_store_key
        from workflow_studio_server.runtime import Studio

        codes = {
            subject: token_urlsafe(24)
            for subject in ("developer", "release-owner", "requester", "reviewer")
        }
        service = Studio(workspace / "studio.sqlite", key_provider=disposable_store_key())
        try:
            seed_local_roles(service, "lab")
            app = create_app(
                service, fixture_access={code: ("lab", subject) for subject, code in codes.items()}
            )
            exercise(
                origin,
                workspace,
                package,
                tsc,
                version,
                codes,
                partial(TestClient, app),
                app,
                service,
            )
        finally:
            service.close()
    else:
        transport = partial(
            httpx.Client, base_url=origin, trust_env=False, follow_redirects=False, timeout=5
        )
        exercise(origin, workspace, package, tsc, version, codes, transport)


if __name__ == "__main__":
    main()
