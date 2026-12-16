"""Run under the installed Python with -I. Only the SDK and standard library are needed."""

import json
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import workflow_studio_sdk as sdk

type Row = dict[str, Any]


def require(ok: bool) -> None:
    if not ok:
        raise RuntimeError("Unexpected response during the synthetic guide handoff.")


def pricing(requester: sdk.Client, reviewer: sdk.Client, contract: sdk.ReleaseContract) -> str:
    workflow: sdk.PricingWorkflow[Row, Row] = sdk.PricingWorkflow(requester, contract)
    require(workflow.check_release()["eligible"])
    request_id = contract.release.material.spec.example_input["request_id"]
    require(isinstance(request_id, str) and request_id.startswith("SYN-ACR-"))
    key = "pricing-review-0001"
    handle = workflow.submit({"request_id": request_id}, request_key=key)
    recovered = workflow.recover(key, request_id)
    if recovered is None or recovered.reference != handle.reference:
        raise RuntimeError("Unexpected pricing reference.")
    deadline = time.monotonic() + 30
    while True:
        state = recovered.status()
        if state["state"] == "admitted" and state["run_status"] == "in_review":
            break
        require(
            time.monotonic() < deadline
            and (
                state["state"] == "being_admitted"
                or (state["state"] == "admitted" and state["run_status"] == "queued")
            )
        )
        time.sleep(0.2)

    # Pricing decisions are a separate reviewer HTTP API. The caller binding only reads results.
    path = "/api/pricing-review/v2/runs/" + state["run_id"]

    def review(method: str, suffix: str, body: Row | None = None) -> Row:
        response = reviewer.transport.request(
            method,
            path + suffix,
            json=body,
            headers={"x-studio-csrf": reviewer.csrf},
            follow_redirects=False,
        )
        require(response.status_code == 200)
        data: Row = response.json()
        return data

    packet = review("GET", "/packet")
    require(
        packet["run"] == {"id": state["run_id"], "status": "in_review"}
        and packet["type"] == {"id": "pricing-review", "version": 2}
        and packet["request"]["request_id"] == request_id
        and packet["evidence"]["synthetic"] is True
        and packet["route"]["id"] == "standard-review"
        and packet["outcome"] == "eligible"
        and packet["freshness"]["state"] == "current"
        and packet["decision_eligibility"] == "eligible"
    )
    decision = review("POST", "/decision", {"action": "approve", "packet_digest": packet["digest"]})
    result = recovered.result()
    require(
        decision["status"] == "approved"
        and decision["run_id"] == state["run_id"]
        and result == decision["result"]
        and result["packet_digest"] == packet["digest"]
        and result["request_id"] == request_id
        and result["resubmission"] == state["resubmission"]
        and review("GET", "")["decision"]["reviewer"] == "reviewer"
    )
    return str(decision["status"])


def supplier(requester: sdk.Client, reviewer: sdk.Client, contract: sdk.ReleaseContract) -> str:
    release = contract.release
    inputs = {"supplier_id": "SUP-DEMO-01", "annual_spend": 1000}
    admitted = requester.submit_run(release.id, inputs, key="supplier-review-0001")
    waiting = requester.wait_for_run(admitted.id, timeout=30)
    if waiting.status != "awaiting_review" or waiting.approval is None:
        raise RuntimeError("Missing supplier review.")
    review = reviewer.get_review(waiting.approval.review_id)
    packet = review.packet
    require(
        waiting.result is None
        and waiting.inputs == inputs
        and packet.submitter == "requester"
        and packet.run_id == admitted.id
        and packet.release_id == release.id
        and packet.release_digest == release.digest
        and review.packet_digest == waiting.approval.packet_digest
    )
    decision = reviewer.decide_review(
        packet.id,
        sdk.DecisionRequest(
            packet_digest=review.packet_digest,
            decision="approve",
            reason="Checked the synthetic supplier request.",
            idempotency_key="guide-approval-01",
        ),
    )
    require(decision.decision is not None and decision.decision.reviewer == "reviewer")
    done = requester.wait_for_run(admitted.id, timeout=30)
    require(
        done.status == "completed"
        and done.release_id == release.id
        and done.release_digest == release.digest
        and done.result is not None
        and done.result.review == "approved"
        and done.result.fields == packet.fields
        and bool(requester.trace_evidence(done.id, done.result.receipt_id).receipts)
    )
    return done.status


def exercise(origin: str, codes: dict[str, str], releases: dict[str, Row]) -> dict[str, str]:
    with ExitStack() as stack:

        def person(role: str) -> sdk.Client:
            client = stack.enter_context(sdk.Client.loopback(origin))
            client.sign_in_fixture(codes[role], expected_subject=role)
            return client

        developer, requester, reviewer = map(person, ("developer", "requester", "reviewer"))
        results = {}
        for kind, consume in (("pricing-review", pricing), ("supplier-onboarding", supplier)):
            expected = releases[kind]
            contract = developer.get_release_contract(expected["id"])
            release = contract.release
            pin = release.material.spec.certified_type
            require(
                release.workflow_id == expected["workflow_id"]
                and release.version == 1
                and release.id == expected["id"]
                and release.digest == expected["digest"]
                and pin is not None
                and pin.model_dump() == expected["pin"]
                and developer.get_type(kind, version=pin.version).pin() == pin
            )
            results[kind] = consume(requester, reviewer, contract)
        return results


if __name__ == "__main__":
    require(sys.flags.isolated == 1 and Path(sdk.__file__).resolve().is_relative_to(sys.prefix))
    handoff = json.load(sys.stdin)
    print(json.dumps(exercise(sys.argv[1], handoff["codes"], handoff["releases"])))
