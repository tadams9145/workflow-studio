"""Run exact Studio projects with installed clients against disposable Studio HTTP."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path

import httpx
from fixtures import division, guarded_division, result, support, support_input, workflow
from workflow_studio_sdk import Client, DecisionRequest, StudioRequestError
from workflow_studio_sdk.integration import generate_integration_project

PY_LOST = """
import json, sys
from pathlib import Path
from workflow_studio_sdk import Client, LoopbackTransport
from store import Store
from worker import execute
from workflow import bind

origin, key = sys.argv[1:]
with LoopbackTransport(origin) as transport:
    class LostAcknowledgement:
        def request(self, method, url, **kwargs):
            response = transport.request(method, url, **kwargs)
            if method == "POST" and url == "/api/submissions":
                assert response.status_code == 202
                raise OSError("Synthetic acknowledgement loss after admission.")
            return response
    with Client(LostAcknowledgement()) as client:
        client.sign_in_fixture(sys.stdin.readline().strip())
        store = Store(Path("worker.sqlite"), environment=origin)
        try:
            inputs = json.loads(Path("unseen.json").read_text())
            print(json.dumps(execute(bind(client), store, "submit", key, inputs)))
        finally:
            store.close()
"""

TS_LOST = """
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Client, createLoopbackTransport } from '@workflow-studio/client';
import { Store } from './store.mjs';
import { execute } from './worker.mjs';
import { bind } from './workflow.ts';

const [origin, key] = process.argv.slice(1);
const transport = createLoopbackTransport(origin);
const client = new Client(async (path, options) => {
  const response = await transport(path, options);
  if (options.method === 'POST' && path === '/api/submissions') {
    assert.equal(response.status, 202);
    throw new Error('Synthetic acknowledgement loss after admission.');
  }
  return response;
});
const store = new Store('worker.sqlite', {environment: origin});
try {
  await client.connect();
  await client.signInFixture(readFileSync(0, 'utf8').trim());
  const inputs = JSON.parse(readFileSync('unseen.json', 'utf8'));
  console.log(JSON.stringify(await execute(bind(client), store, 'submit', key, inputs)));
} finally {
  store.close();
  client.close();
  transport.close();
}
"""


@contextmanager
def session(transport, codes, role):
    with transport, Client(transport) as sdk:
        sdk.sign_in_fixture(codes[role], expected_subject=role)
        yield Studio(transport, sdk)


class Studio:
    def __init__(self, transport, sdk):
        self.transport = transport
        self.sdk = sdk

    def request(self, method, path, body=None, status=200):
        response = self.transport.request(
            method,
            "/api" + path,
            json=body,
            headers={"x-studio-csrf": self.sdk.csrf},
        )
        payload = response.json()
        assert response.status_code == status, (method, path, response.status_code, payload)
        return payload

    def save_rule(self, definition, revision, workflow_id=None, reasons=None):
        record = self.request(
            "PUT",
            f"/logic/definitions/{definition['id']}",
            {
                "revision": revision,
                "visibility": "private" if workflow_id else "shared",
                "workflow_id": workflow_id,
                "definition": definition,
                "case_reasons": reasons or {},
            },
        )
        return record

    def qualify(self, record):
        path = f"/logic/definitions/{record['id']}"
        args = {field: record[field] for field in ("revision", "digest")}
        batch = self.request("POST", path + "/test", args)
        assert batch["passed"], batch
        if batch["analysis"]["status"] == "inconclusive":
            args["acknowledgement"] = {
                "digest": record["digest"],
                "analyzer": batch["analysis"]["analyzer"],
            }
        return self.request("POST", path + "/publish", args)

    def publish(self, spec, owner, revision=0):
        workflow_id = spec["id"]
        draft = self.request(
            "PUT",
            f"/logic/workflows/{workflow_id}",
            {
                "revision": revision,
                "spec": spec,
            },
        )
        release = self.request(
            "POST",
            f"/workflows/{workflow_id}/publish",
            {
                "revision": draft["revision"],
            },
        )
        active = owner.sdk.activate(release["id"])
        assert active["status"] == "active" and active["release_digest"] == release["digest"]
        return self.sdk.get_release_contract(release["id"])

    def run(self, run_id):
        return self.request("GET", f"/runs/{run_id}")

    def decide(self, run, decision, key):
        packet = run["approval"]
        return self.sdk.decide_review(
            packet["review_id"],
            DecisionRequest(
                packet_digest=packet["packet_digest"],
                decision=decision,
                reason="Fictional support exercise reviewed independently.",
                idempotency_key=key,
            ),
        )


def initial_releases(author, owner):
    rule = support(1)
    first = author.qualify(author.save_rule(rule, 0, "ticket-intake"))
    intake = author.publish(workflow("ticket-intake", first, review=True), owner)
    promoted = author.qualify(author.save_rule(rule, 1))
    assert promoted == first
    reassignment = author.publish(workflow("ticket-reassignment", promoted), owner)
    probe = author.qualify(author.save_rule(division(), 0, "division-probe"))
    division_release = author.publish(workflow("division-probe", probe, review=True), owner)
    guarded = author.qualify(author.save_rule(guarded_division(), 0, "guarded-division"))
    guarded_release = author.publish(workflow("guarded-division", guarded), owner)
    return {
        "intake-v1": (intake, first),
        "reassignment-v1": (reassignment, first),
        "division": (division_release, probe),
        "guarded-division": (guarded_release, guarded),
    }


def adopt_v2(author, owner):
    rule = support(1)
    second_rule = support(2)
    reasons = {
        current["id"]: "Fictional response target changed from 60 to 45 minutes."
        for previous, current in zip(rule["cases"], second_rule["cases"], strict=True)
        if previous["expect"] != current["expect"]
    }
    candidate = author.save_rule(second_rule, 2, reasons=reasons)
    inherited = author.request(
        "POST",
        "/logic/definitions/choose-support-queue/test",
        {
            "revision": candidate["revision"],
            "digest": candidate["digest"],
            "cases": rule["cases"],
        },
    )
    assert not inherited["passed"]
    assert {case["id"] for case in inherited["cases"] if not case["passed"]} == reasons.keys()
    second = author.qualify(candidate)
    assert second["version"] == 2
    intake = author.publish(workflow("ticket-intake", second, review=True), owner, revision=1)
    return intake, second


def prepare(author, contract, rule, language, project, version, codes):
    release = contract.release
    assert contract.schema_version == 2
    path = f"/releases/{release.id}/integration?language={language}"
    export = author.request("GET", path)
    assert export == author.request("GET", path)
    assert export["manifest"] == contract.manifest(version)
    if rule and "definition" in rule:
        expected = {
            "logic_digests": {
                rule["digest"]: {
                    "id": rule["id"],
                    "version": rule["version"],
                    "evaluator": "workflow-studio.eval/1",
                    "language": "workflow-studio.logic/1",
                    "profile": "bounded/1",
                }
            }
        }
    else:
        expected = rule
    assert all(export["manifest"][field] == value for field, value in expected.items())
    assert export["files"] == generate_integration_project(contract, language)
    file_hashes = {}
    for name, source in export["files"].items():
        destination = project / name
        assert destination.resolve().is_relative_to(project)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.encode("utf-8"))
        assert all(code not in source for code in codes.values())
        file_hashes[name] = hashlib.sha256(destination.read_bytes()).hexdigest()
    return {
        "release_id": release.id,
        "release_digest": release.digest,
        "dependency_pins": expected,
        "project_sha256": file_hashes,
    }


class Worker:
    def __init__(self, project, origin, language, code):
        self.project = project
        self.origin = origin
        self.python = language == "python"
        self.code = code
        self.cli = [sys.executable, "worker.py"] if self.python else ["node", "worker.mjs"]

    def child(self, args, *, expected=0, use_code=False):
        execution = subprocess.run(
            args,
            cwd=self.project,
            text=True,
            capture_output=True,
            timeout=40,
            input=self.code + "\n" if use_code else "",
        )
        if execution.returncode != expected or self.code in execution.stdout + execution.stderr:
            raise RuntimeError(
                f"{self.project.name}: {args[0]} {args[1]} expected {expected}, "
                f"exited {execution.returncode}. Child output withheld."
            )
        return execution.stdout

    def write_input(self, inputs):
        (self.project / "unseen.json").write_text(json.dumps(inputs), encoding="utf-8")

    def invoke(self, action, key, *, inputs=None, expected=0):
        args = [
            *self.cli,
            "--origin",
            self.origin,
            "--database",
            "worker.sqlite",
            action,
            "--key",
            key,
        ]
        if inputs is not None:
            self.write_input(inputs)
            args += ["--input", "unseen.json"]
        output = self.child(args, expected=expected, use_code=True)
        return json.loads(output) if expected == 0 else None

    def lose_ack(self, key, inputs):
        self.write_input(inputs)
        args = (
            [sys.executable, "-c", PY_LOST]
            if self.python
            else ["node", "--input-type=module", "-e", TS_LOST, "--"]
        )
        return json.loads(self.child([*args, self.origin, key], use_code=True))

    def row(self, key):
        with sqlite3.connect(self.project / "worker.sqlite") as store:
            row = store.execute(
                "SELECT release_id, release_digest, inputs, run_id FROM intents WHERE request_key=?",
                (key,),
            ).fetchone()
            assert row, key
            release, digest, inputs, run = row
            return release, digest, json.loads(inputs), run

    def effects(self):
        with sqlite3.connect(self.project / "worker.sqlite") as store:
            return {
                run: json.loads(fields)
                for run, fields in store.execute("SELECT run_id, fields FROM effects")
            }


def verify(requester, reviewer, worker, contract, label):
    key = "consumer-" + worker.project.name
    inputs, expected = {
        "intake-v1": (support_input(31), result("standard", "within_target", 29)),
        "intake-v2": (support_input(52), result("urgent", "target_elapsed", -7)),
        "reassignment-v1": (support_input(52), result("standard", "within_target", 8)),
        "division": ({"numerator": "7.00", "denominator": "0.00"}, None),
        "guarded-division": (
            {"numerator": "7.00", "denominator": "0.00"},
            {"quotient": None, "status": "needs_information"},
        ),
    }[label]
    release = contract.release
    intended = (release.id, release.digest, inputs)
    history = {run["id"] for run in requester.sdk.history()}
    if label == "intake-v2":
        unknown = {"state": "unknown", "request_key": key}
        assert worker.lose_ack(key, inputs) == unknown
        assert worker.row(key) == (*intended, None)
        assert worker.invoke("inspect", key) == unknown
        assert worker.invoke("submit", key, inputs=inputs) == unknown
        new_runs = {run["id"] for run in requester.sdk.history()} - history
        assert len(new_runs) == 1
        snapshot = worker.invoke("recover", key)
        assert {snapshot["run_id"]} == new_runs
        assert worker.invoke("replay", key) == snapshot
        worker.invoke("submit", key, inputs=support_input(53), expected=1)
    else:
        snapshot = worker.invoke("submit", key, inputs=inputs)

    run_id = snapshot["run_id"]
    assert worker.row(key) == (*intended, run_id)
    assert {run["id"] for run in requester.sdk.history()} - history == {run_id}
    run = requester.run(run_id)
    assert run["release_id"] == release.id and run["release_digest"] == release.digest
    evidence = requester.request("GET", f"/runs/{run_id}/evidence/{run['receipts']['calculate']}")
    if label == "division":
        assert run["status"] == snapshot["state"] == "blocked"
        assert run.get("approval") is None and run["result"] is None
        assert evidence["logic"]["error"]["code"] == "divide_by_zero"
        assert evidence["logic"]["error"]["clause_id"] == "quotient"
        assert worker.invoke("consume", key)["effect_recorded"] is False
        assert not worker.effects()
        return {
            "run_id": run_id,
            "status": "blocked",
            "failure": "divide_by_zero",
            "review_created": False,
        }
    assert evidence["payload"] == expected

    rejected = None
    if label.startswith("intake"):
        assert snapshot["state"] == "awaiting_review"
        packet = reviewer.sdk.get_review(run["approval"]["review_id"]).packet
        assert packet.fields == expected and packet.release_digest == release.digest
        assert worker.invoke("consume", key)["effect_recorded"] is False
        try:
            requester.decide(run, "approve", key + "-denied")
        except StudioRequestError as error:
            assert error.status_code == 403
        else:
            raise AssertionError("The submitter was allowed to approve their own result.")
        reviewer.decide(run, "approve", key + "-approve")
        rejection = worker.invoke("submit", key + "-reject", inputs=inputs)
        rejected = requester.run(rejection["run_id"])
        reviewer.decide(rejected, "reject", key + "-decision")
        refusal = worker.invoke("consume", key + "-reject")
        assert refusal["state"] == "rejected" and not refusal["effect_recorded"]
        rejected = requester.run(rejection["run_id"])
        assert rejected["result"] is None

    completed = worker.invoke("inspect", key)
    assert completed["state"] == "completed" and completed["run_id"] == run_id
    assert completed["approved"] == label.startswith("intake")
    assert worker.invoke("consume", key)["effect_recorded"] is True
    assert worker.invoke("consume", key)["effect_recorded"] is False
    assert requester.run(run_id)["result"]["fields"] == expected
    assert worker.effects() == {run_id: expected}
    return {
        "run_id": run_id,
        "status": "completed",
        "fields": expected,
        "rejected_run_id": rejected["id"] if rejected else None,
        "lost_ack_reconciled": label == "intake-v2",
    }


def verify_release_check(worker, latest):
    baseline = worker.project / "release-contract.json"
    lock = worker.project / "consumer-lock.json"
    original = lock.read_bytes()
    candidate = worker.project / "candidate.json"
    candidate.write_text(latest.dumps(), encoding="utf-8")
    if worker.python:
        args = [
            str(Path(sys.executable).with_name("workflow-studio")),
            "compare-releases",
            baseline.name,
            candidate.name,
            "--lock",
            lock.name,
        ]
    else:
        args = ["node", "check-release.mjs", candidate.name]
    report = json.loads(worker.child(args, expected=3))
    assert report["status"] == "review_required" and lock.read_bytes() == original
    assert any(change["code"] == "logic_changed" for change in report["changes"])
    return report["status"]


def main():
    origin, destination, tsc, version = sys.argv[1:]
    codes = json.load(sys.stdin)
    root = Path(destination)
    import workflow_studio_sdk

    assert Path(workflow_studio_sdk.__file__).is_relative_to(Path(sys.prefix))
    for name in ("workflow_studio_server", "fastapi", "langgraph"):
        assert find_spec(name) is None, name

    def person(role):
        return session(httpx.Client(base_url=origin, trust_env=False, timeout=10), codes, role)

    with (
        person("developer") as author,
        person("release-owner") as owner,
        person("requester") as requester,
        person("reviewer") as reviewer,
    ):
        initial = initial_releases(author, owner)
        reports = {}

        def run_projects(published, check=verify):
            for language in ("python", "typescript"):
                for label, (contract, rule) in published.items():
                    project = root / f"{language}-{label}"
                    project.mkdir()
                    files = prepare(author, contract, rule, language, project, version, codes)
                    worker = Worker(project, origin, language, codes["requester"])
                    if language == "python":
                        worker.child([sys.executable, "-m", "unittest", "test_worker"])
                    else:
                        worker.child(["node", "--test", "worker.test.mjs"])
                        worker.child(
                            [
                                tsc,
                                "--strict",
                                "--noEmit",
                                "--target",
                                "es2022",
                                "--module",
                                "nodenext",
                                "workflow.ts",
                            ]
                        )
                    reports[project.name] = {
                        **files,
                        **check(requester, reviewer, worker, contract, label),
                    }

        run_projects(initial)
        latest = adopt_v2(author, owner)
        run_projects({"intake-v2": latest})
        for project, report in reports.items():
            if project.endswith("intake-v1"):
                assert requester.run(report["run_id"])["result"]["fields"] == report["fields"]
                report["reopened_after_v2_adoption"] = True
                old = Worker(root / project, origin, project.split("-")[0], codes["requester"])
                report["release_check"] = verify_release_check(old, latest[0])
            if project.endswith("reassignment-v1"):
                release_id = report["release_id"]
                assert any(item["id"] == release_id for item in author.request("GET", "/releases"))
                replay = Worker(root / project, origin, project.split("-")[0], codes["requester"])
                post_adoption = replay.invoke(
                    "submit", f"post-adoption-{project}", inputs=support_input(52)
                )
                assert (
                    requester.run(post_adoption["run_id"])["result"]["fields"] == report["fields"]
                )
                report["run_after_v2_adoption"] = post_adoption["run_id"]
        print(json.dumps(reports, indent=2))


if __name__ == "__main__":
    main()
