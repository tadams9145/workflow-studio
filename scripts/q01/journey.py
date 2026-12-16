"""Private, isolated side of scripts/q01_acceptance.py. Never start a server."""

import hashlib
import json
import socket
import sys
from pathlib import Path

socket.has_ipv6 = False


def no_network(event, args):
    if (event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6)) or event in {
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.connect",
        "socket.bind",
    }:
        raise AssertionError("network")


sys.addaudithook(no_network)

import workflow_studio_sdk  # noqa: E402
import workflow_studio_server  # noqa: E402
import workflow_studio_synthetic  # noqa: E402
from workflow_studio_server.pricing_v2 import admission  # noqa: E402
from workflow_studio_synthetic.cases import build_corpus  # noqa: E402

from .bridge import GENERIC, Consumer  # noqa: E402
from .checks import canonical, cells, check_effects, check_recovery, check_summary  # noqa: E402
from .decisions import generic_decision, pricing_access, pricing_decision  # noqa: E402
from .studio import REQUESTS, TEAM, Lab, ok  # noqa: E402


def digest(data):
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def failure(error):
    # No exception text, paths, requests, identities, responses or credentials.
    trace = error.__traceback__
    line = 0
    while trace:
        if Path(trace.tb_frame.f_code.co_filename).parent == Path(__file__).parent:
            line = trace.tb_lineno
            module = Path(trace.tb_frame.f_code.co_filename).stem
        trace = trace.tb_next
    return f"{module}-{line}" if line else "installed-runtime"


def scenario_inputs(consumer, outcome):
    cell = consumer.cell
    if cell.pricing:
        # Separate records even across languages. Every workspace has a fresh source view.
        ordinals = {"approved": (8, 7), "returned": (4, 25), "expired": (13, 28)}
        ordinal = ordinals[outcome][cell.language == "typescript"]
        return {"request_id": build_corpus().cases[ordinal - 1].request.acr_id}
    if outcome == "approved":
        return json.loads((consumer.project / "example-input.json").read_bytes())
    if cell.kind == "supplier-onboarding":
        return {"supplier_id": "SUP-DEMO-03", "annual_spend": 30000}
    return {"report_date": "2026-03-06"}


def check_public(consumer, key, inputs, run_id, saved):
    release = consumer.release
    answer = consumer.invoke("public", key, inputs)
    eligibility = answer["eligibility"]
    assert eligibility == {
        "workflow_id": release["workflow_id"],
        "release_id": release["id"],
        "release_digest": release["digest"],
        "eligible": True,
        "reason": "active",
        "replacement_id": None,
        "replacement_version": None,
    }
    assert answer["reference"] == consumer.ack["reference"]
    status = answer["status"]
    assert status["reference"] == answer["reference"] and status["run_id"] == run_id
    assert status["run_status"] == "approved" and status["state"] == "admitted"
    assert status["release_digest"] == release["digest"] and status["release_id"] == release["id"]
    assert status["request_id"] == inputs["request_id"]
    assert canonical(answer["result"]) == canonical(saved)


def recover(consumer, row, key, inputs, run_id):
    row["phase"] = "recover-by-key"
    offset = len(consumer.calls)
    observed = consumer.invoke("recover", key, inputs)
    by_key = f"{consumer.submission}/by-key/{key}"
    assert ("GET", by_key, 200) in consumer.calls[offset:]
    assert len(consumer.posts) == 1
    assert observed["run_id"] == run_id
    assert observed["state"] == ("in_review" if consumer.cell.pricing else "awaiting_review")
    assert observed.get("reference") == consumer.ack.get("reference")
    check_recovery(consumer.db, key, run_id, consumer.ack.get("reference"))
    check_effects(consumer.db, None, None)
    row["recovered_by_key"] = True


def pricing_scenario(lab, consumer, release, row, key, inputs, outcome):
    service = lab.service
    reference = consumer.ack["reference"]
    record = service.get(admission.PENDING, reference, TEAM)
    assert record["request_key"] == key and record["submitter"] == lab.ids["requester"]
    assert record["source_request_id"] == inputs["request_id"]
    if outcome == "approved":
        # The discarded acknowledgement left an intent with no run or reference.
        # Check the pending lookup now, then require recovery after a quiet restart.
        assert record["state"] == "being_admitted" and not service.keys(admission.RUNS, TEAM)
        row["phase"] = "pending-by-key"
        consumer.recover_pending(key, inputs)
        assert ok(lab.as_role("other").get(f"{REQUESTS}/by-key/{key}")) == {"state": "unrecorded"}
        assert service.get(admission.PENDING, reference, TEAM)["state"] == "being_admitted"
        assert not service.keys(admission.RUNS, TEAM)
        row["pending_recovered_by_key"] = True
        row["phase"] = "writer-restart"
        lab.restart()
        service = lab.service
    lab.work()
    record = service.get(admission.PENDING, reference, TEAM)
    assert record["state"] == "admitted" and not record["existing"]
    run_id = record["run_id"]
    assert service.get(admission.RUNS, run_id, TEAM)["status"] == "in_review"
    if outcome == "approved":
        recover(consumer, row, key, inputs, run_id)
        if not lab.cell.optional:
            row["phase"] = "newer-active-release"
            successor = lab.successor()
            assert successor["version"] > release["version"] and successor["id"] != release["id"]
            row["successor_digest"] = successor["digest"]
            consumer.successor = successor
    row["phase"] = f"{outcome}-review"
    saved = pricing_decision(lab, release, run_id, inputs["request_id"], outcome)
    row["phase"] = f"{outcome}-access"
    pricing_access(lab, release, reference, key, run_id, outcome, saved)
    row["second_caller_denied"].append(outcome)
    if saved is not None:
        row["phase"] = "public-handles"
        check_public(consumer, key, inputs, run_id, saved)
        for fault in ("malformed", "wrong-digest"):
            row["phase"] = fault
            consumer.invoke("consume", key, inputs, fault=fault)
            check_effects(consumer.db, None, None)
            row["rejected_responses"].append(fault)
    return run_id, saved


def scenario(lab, consumer, release, row):
    pricing = lab.cell.pricing
    outcomes = ("approved", "returned", "expired") if pricing else ("approved", "returned")
    row.update(effects={}, second_caller_denied=[], rejected_responses=[])
    for count, outcome in enumerate(outcomes, 1):
        row["phase"] = f"{outcome}-submit"
        inputs = scenario_inputs(consumer, outcome)
        key = f"q01-{outcome}"
        drop = outcome == "approved"
        answer = consumer.invoke("submit", key, inputs, fault="lost" if drop else None)
        if drop:
            assert answer["state"] == "unknown"
            check_recovery(consumer.db, key, None, None)
        check_effects(consumer.db, None, None)
        if pricing:
            run_id, fields = pricing_scenario(lab, consumer, release, row, key, inputs, outcome)
        else:
            run_id = consumer.ack["id"]
            if drop:
                row["phase"] = "writer-restart"
                lab.restart()
                lab.work()
                recover(consumer, row, key, inputs, run_id)
            else:
                assert answer["run_id"] == run_id and answer["state"] == "awaiting_review"
            row["phase"] = f"{outcome}-review"
            assert ok(lab.as_role("other").get(f"{GENERIC}/by-key/{key}")) == {
                "state": "unrecorded"
            }
            fields = generic_decision(lab, release, run_id, inputs, outcome)
            row["second_caller_denied"].append(outcome)
        row["phase"] = f"{outcome}-consume"
        expected = (
            outcome if pricing else {"approved": "completed", "returned": "rejected"}[outcome]
        )
        for attempt in range(2):
            # Every invocation is a fresh process reusing only the original SQLite file.
            reply = consumer.invoke("consume", key, inputs)
            assert reply["state"] == expected and reply["run_id"] == run_id
            assert reply["effect_recorded"] is (attempt == 0 and fields is not None)
            check_recovery(consumer.db, key, run_id, consumer.ack.get("reference"))
            row["effects"][outcome] = check_effects(
                consumer.db,
                run_id if fields is not None else None,
                fields,
                caller="q01-application" if lab.application else "fixture",
            )
        assert len(consumer.posts) == count
    if pricing:
        if not lab.cell.optional:
            row["phase"] = "suspended-pin"
            ok(lab.as_role("release-owner").post(f"/api/releases/{release['id']}/quarantine"))
            report = consumer.invoke("eligibility", key, inputs)["eligibility"]
            assert report["eligible"] is False and report["reason"] == "suspended"
            assert (
                report["release_id"] == release["id"]
                and report["release_digest"] == release["digest"]
            )
            assert report["replacement_id"] == consumer.successor["id"]
            assert report["replacement_version"] == consumer.successor["version"]
        assert len(lab.service.keys(admission.PENDING, TEAM)) == len(outcomes)
        assert len(lab.service.keys(admission.RUNS, TEAM)) == len(outcomes)
        assert len(lab.service.keys(admission.RESULTS, TEAM)) == 1


def exercise(directory, cell, row):
    row["phase"] = "start"
    with Lab(directory, cell) as lab:
        row["phase"] = "author"
        release = lab.analyst_release()
        row.update(release_digest=release["digest"], cases=release["cases"])
        if cell.pricing:
            try:
                row["equivalent_digest"] = lab.equivalent(release)
            except Exception as error:
                row["equivalence_failure"] = failure(error)
        row["phase"] = "ownership"
        row["authoring_verified"] = lab.verified_authors()
        row["cross_surface_refusals"] = lab.cross_surface_refusals()
        row["phase"] = "export"
        project = lab.export(release, cell)
        row["project_sha256"] = digest(project["files"])
        consumer = Consumer(lab, project, release)
        if cell.pricing:
            # Keep contract and routing failures independent, so neither can mask the other.
            try:
                check_summary(release["evidence"]["summary"])
            except Exception as error:
                row["summary_failure"] = failure(error)
            try:
                consumer.check_types()
            except Exception as error:
                row["types_failure"] = failure(error)
        try:
            scenario(lab, consumer, release, row)
        finally:
            row["submissions"] = [
                {
                    "route": {REQUESTS: "pricing", GENERIC: "generic"}.get(path, "unexpected"),
                    "status": status,
                }
                for path, status in consumer.posts
            ]
        row["phase"] = "contract"
        assert row["authoring_verified"]
        assert not any(key.endswith("failure") for key in row)
    row.update(passed=True, phase="complete")


def run():
    assert __debug__
    for module in (workflow_studio_sdk, workflow_studio_server, workflow_studio_synthetic):
        assert Path(module.__file__).is_relative_to(sys.prefix)
    rows = []
    for index, cell in enumerate(cells()):
        if sys.argv[1] not in cell.label:
            continue
        directory = Path.cwd() / f"cell-{index}"
        directory.mkdir()
        row = {"cell": cell.label, "passed": False}
        try:
            exercise(directory, cell, row)
        except Exception as error:
            row["failed_at"] = failure(error)
        rows.append(row)
        print(
            cell.label,
            row["phase"],
            row.get("failed_at", ""),
            row.get("submissions", []),
            flush=True,
        )
    Path("rows.json").write_text(canonical(rows))
