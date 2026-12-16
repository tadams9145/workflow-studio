"""Exercise the generic invoice workflow against an isolated installed Studio."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .bridge import GENERIC, KIT, PYTHON, Consumer
from .checks import canonical, check_effects, check_recovery
from .decisions import generic_decision
from .invoice_checks import OUTCOMES, TYPE, cells, expected, fingerprint
from .studio import TEAM, Lab, ok


class InvoiceLab(Lab):
    def activate(self, release, panel, role):
        pin = release["material"]["spec"]["certified_type"]
        assert (pin["id"], pin["version"]) == (TYPE, 1)
        assert len(panel["cases"]) == 10
        if role == "analyst":
            owner = self.as_role("release-owner")
            blocked = owner.post(f"/api/releases/{release['id']}/activate")
            assert blocked.status_code == 409 and blocked.json()["code"] == "certification_required"
            certificate = ok(
                owner.post(
                    "/api/certifications",
                    json={
                        "type_id": TYPE,
                        "version": 1,
                        "process_owner": "synthetic-owner",
                        "security_reviewer": "synthetic-reviewer",
                        "signed_on": "2026-01-01",
                        "filed_at": "synthetic-example-only",
                    },
                )
            )
            assert certificate["digest"] == pin["digest"]
        # Check the author cannot activate and the independent owner replays all ten
        # examples against the unchanged release and frozen submission evidence.
        return super().activate(release, panel, role)


class InvoiceConsumer(Consumer):
    def exchange(self, event):
        response = super().exchange(event)
        if self.fault == "malformed" and event["path"].startswith("/api/runs/"):
            assert event["method"] == "GET" and response["status"] == 200
            body = json.loads(response["text"])
            fields = body["result"]["fields"]
            assert type(fields["received_units"]) is int
            fields["received_units"] = str(fields["received_units"])
            self.injected = True
            return {**response, "text": canonical(body)}
        return response


def verify_lock(consumer):
    project = consumer.project
    python = consumer.cell.language == "python"
    if python:
        command = [str(PYTHON), "-I", str(KIT / "invoice_types.py")]
    else:
        shutil.copyfile(KIT / "invoice_projection.mts", project / "invoice_projection.mts")
        subprocess.run(
            [
                os.environ["Q01_TSC"],
                "--strict",
                "--noEmit",
                "--target",
                "es2022",
                "--module",
                "nodenext",
                "invoice_projection.mts",
            ],
            cwd=project,
            timeout=30,
            capture_output=True,
            check=True,
        )
        command = ["node", "--no-warnings", "worker.mjs", "check-lock"]

    def invoke():
        return subprocess.run(
            command, cwd=project, timeout=30, input="", text=True, capture_output=True
        )

    target = project / "consumer-lock.json"
    original = target.read_bytes()
    verified = invoke()
    assert verified.returncode == 0 and json.loads(verified.stdout) == {
        "state": "verified",
        "release_id": consumer.release["id"],
    }
    altered = json.loads(original)
    altered["release_digest"] = "0" * 64
    try:
        target.write_text(canonical(altered))
        invalid = invoke()
        assert invalid.returncode == 1 and not invalid.stdout
        if python:
            assert invalid.stderr.strip() == "lock_mismatch"
        else:
            assert json.loads(invalid.stderr) == {
                "error": "invalid_response",
                "outcome": "read_only",
            }
    finally:
        target.write_bytes(original)
    return hashlib.sha256(original).hexdigest()


def grant(lab, role, department):
    subject = lab.ids[role]
    answer = ok(
        lab.as_role("release-owner").put(
            f"/api/access/scope-grants/{TYPE}/{subject}", json={"values": [department]}
        )
    )
    assert answer["subject"] == subject and answer["type_id"] == TYPE
    assert answer["scope"] == "department" and answer["values"] == [department]


def prepare_scopes(lab, release):
    grant(lab, "requester", "OPS")
    grant(lab, "reviewer", "OPS")
    grant(lab, "other", "LAB")
    caller = lab.as_role("requester")
    refusals = []
    for name in ("INV-108", "INV-404"):
        response = caller.post(
            GENERIC,
            json={
                "inputs": {"invoice_id": name},
                "release_id": release["id"],
                "idempotency_key": "p04-no-scope",
            },
        )
        assert response.status_code == 404 and response.json()["code"] == "unavailable"
        refusals.append(response.content)
    assert refusals[0] == refusals[1]
    assert ok(caller.get(f"{GENERIC}/by-key/p04-no-scope")) == {"state": "unrecorded"}
    assert all(
        not lab.service.keys(kind, TEAM) for kind in ("run", "request", "scoped_record_claim")
    )


def decide(lab, release, run_id, inputs, outcome):
    run = ok(lab.as_role("requester").get(f"/api/runs/{run_id}"))
    path = f"/api/reviews/{run['approval']['review_id']}"
    reviewer = lab.as_role("reviewer")
    review = ok(reviewer.get(path))
    assert canonical(review["packet"]["fields"]) == canonical(expected(lab.cell, outcome))
    grant(lab, "reviewer", "LAB")
    assert reviewer.get(path).status_code == 404
    denied = reviewer.post(
        path + "/decisions",
        json={
            "packet_digest": review["packet_digest"],
            "decision": "approve" if outcome == "approved" else "reject",
            "reason": "Checked the synthetic invoice.",
            "idempotency_key": f"p04-revoked-{outcome}",
        },
    )
    assert denied.status_code == 404 and denied.json()["code"] == "unavailable"
    grant(lab, "reviewer", "OPS")
    return generic_decision(lab, release, run_id, inputs, outcome)


def duplicate(lab, release, run_id, key, inputs, outcome):
    caller = lab.as_role("requester")
    body = {"release_id": release["id"], "inputs": inputs, "idempotency_key": key}
    replay = ok(caller.post(GENERIC, json=body))
    assert replay["id"] == run_id and replay["status"] == (
        "completed" if outcome == "approved" else "rejected"
    )
    collision = caller.post(GENERIC, json={**body, "idempotency_key": key + "-duplicate"})
    assert collision.status_code == 409 and collision.json()["code"] == "idempotency_conflict"
    grant(lab, "other", "OPS")
    other = lab.as_role("other")
    hidden = other.post(GENERIC, json={**body, "idempotency_key": key + "-other"})
    assert hidden.status_code == 404 and hidden.json()["code"] == "unavailable"
    assert run_id not in hidden.text
    assert ok(other.get(f"{GENERIC}/by-key/{key}")) == {"state": "unrecorded"}
    grant(lab, "other", "LAB")


def scenario(lab, consumer, release, outcome):
    fields = expected(lab.cell, outcome)
    inputs = {"invoice_id": fields["invoice_id"]}
    key = f"invoice-{outcome}"
    before = len(consumer.posts)
    answer = consumer.invoke("submit", key, inputs, fault="lost")
    assert answer["state"] == "unknown" and answer["request_key"] == key
    assert consumer.posts[before:] == [(GENERIC, 202)]
    run_id = consumer.ack["id"]
    check_recovery(consumer.db, key, None, None)
    check_effects(consumer.db, None, None)

    lab.restart()
    lab.work()
    offset = len(consumer.calls)
    recovered = consumer.invoke("recover", key, inputs)
    assert ("GET", f"{GENERIC}/by-key/{key}", 200) in consumer.calls[offset:]
    assert recovered["run_id"] == run_id and recovered["state"] == "awaiting_review"
    check_recovery(consumer.db, key, run_id, None)
    check_effects(consumer.db, None, None)
    saved = decide(lab, release, run_id, inputs, outcome)
    assert canonical(saved) == canonical(fields if outcome == "approved" else None)

    # Neither an installed consumer's previous access nor a cached run ID is a grant.
    grant(lab, "requester", "LAB")
    offset = len(consumer.calls)
    denied = consumer.invoke("consume", key, inputs)
    # The worker must stop at the refused key lookup, even with a saved run ID.
    calls = consumer.calls[offset:]
    assert ("GET", f"{GENERIC}/by-key/{key}", 404) in calls
    assert consumer.lookup["code"] == "unavailable"
    assert not any(path.startswith("/api/runs/") for _, path, _ in calls)
    assert denied == {"state": "unknown", "request_key": key, "effect_recorded": False}
    check_recovery(consumer.db, key, run_id, None)
    # Check the run route independently so an early stop still proves both refusals.
    hidden = lab.as_role("requester").get(f"/api/runs/{run_id}")
    assert hidden.status_code == 404 and hidden.json()["code"] == "unavailable"
    check_effects(consumer.db, None, None)
    grant(lab, "requester", "OPS")
    if saved is not None:
        consumer.invoke("consume", key, inputs, fault="malformed")
        check_effects(consumer.db, None, None)

    for attempt in range(2):
        if attempt:
            lab.restart()
            duplicate(lab, release, run_id, key, inputs, outcome)
        reply = consumer.invoke("consume", key, inputs)
        assert reply["state"] == ("completed" if saved is not None else "rejected")
        assert reply["run_id"] == run_id
        assert reply["effect_recorded"] is (attempt == 0 and saved is not None)
        check_recovery(consumer.db, key, run_id, None)
        effects = check_effects(
            consumer.db,
            run_id if saved is not None else None,
            saved,
            caller="q01-application" if lab.application else "fixture",
        )
    assert len(consumer.posts) == before + 1
    assert all(
        len(lab.service.keys(kind, TEAM)) == before + 1
        for kind in ("run", "request", "review", "scoped_record_claim")
    )
    return {
        "recovered_by_key": True,
        "reviewed_fields_sha256": fingerprint(fields),
        "effects": effects,
        "revoked_access_denied": True,
        "duplicate_refused": True,
    }


def exercise(directory, cell):
    with InvoiceLab(directory, cell) as lab:
        release = lab.analyst_release()
        equivalent = lab.equivalent(release)
        assert lab.verified_authors()
        assert lab.service.get("draft", "q01-developer", TEAM)["authoring_surface"] == "python"
        project = lab.export(release, cell)
        consumer = InvoiceConsumer(lab, project, release)
        lock_hash = verify_lock(consumer)
        prepare_scopes(lab, release)
        eligibility = consumer.invoke("eligibility", "invoice-check", {})["eligibility"]
        assert eligibility == {
            "workflow_id": release["workflow_id"],
            "release_id": release["id"],
            "release_digest": release["digest"],
            "eligible": True,
            "reason": "active",
            "replacement_id": None,
            "replacement_version": None,
        }
        results = {outcome: scenario(lab, consumer, release, outcome) for outcome in OUTCOMES}
        for name, text in project["files"].items():
            assert (consumer.project / name).read_bytes() == text.encode("utf-8")
        assert (
            ok(lab.as_role("release-owner").get(f"/api/releases/{release['id']}/evidence"))
            == release["evidence"]
        )
        return {
            "cell": cell.label,
            "passed": True,
            "release_digest": release["digest"],
            "equivalent_digest": equivalent,
            "type_digest": release["material"]["spec"]["certified_type"]["digest"],
            "lock_sha256": lock_hash,
            "project_sha256": fingerprint(project["files"]),
            "cases": release["cases"],
            "lock_verified": True,
            "certification_verified": True,
            "other_department_denied": True,
            "invalid_quantity_refused": True,
            "worker_submissions": len(consumer.posts),
            "results": results,
        }


def run():
    import workflow_studio_sdk
    import workflow_studio_server
    import workflow_studio_synthetic

    from .journey import failure

    assert __debug__
    for module in (workflow_studio_sdk, workflow_studio_server, workflow_studio_synthetic):
        assert Path(module.__file__).is_relative_to(sys.prefix)
    rows = []
    for index, cell in enumerate(cells()):
        directory = Path.cwd() / f"invoice-{index}"
        directory.mkdir()
        try:
            row = exercise(directory, cell)
        except Exception as error:
            row = {"cell": cell.label, "passed": False, "failed_at": failure(error)}
        rows.append(row)
        print(cell.label, row.get("failed_at", "passed"), flush=True)
    Path("invoice-results.json").write_text(canonical(rows))
