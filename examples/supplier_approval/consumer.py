"""Run the supplier approval example against a local Studio started with --demo.

Supply the developer, release-owner, requester and reviewer fixture access codes
in that order on standard input. Studio prints the codes in the server terminal.
It also prints an analyst code, which this example does not use: the supplier
workflow is not a certified workflow type, so a developer builds it.
"""

import argparse
import json
import socket
import sys
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from workflow_studio_sdk import Client, DecisionRequest, ReviewRecord, WorkflowBundle
from workflow_studio_sdk.client import Transport


class SupplierApproval:
    """Use only public SDK methods; no runtime, worker or database access."""

    def __init__(self, client: Client):
        self.client = client

    def install_demo(self, bundle: WorkflowBundle, *, approver: Client, activator: Client) -> str:
        """Explicit local fixture setup, performed by the synthetic author."""
        identifier = bundle.content.workflow.id
        drafts = [d for d in self.client.workflows() if d["spec"]["id"] == identifier]
        if drafts:
            if self.client.export_bundle(identifier).digest != bundle.digest:
                raise ValueError("Existing supplier workflow differs; use a fresh demo workspace.")
            draft = drafts[0]
        else:
            draft = self.client.import_bundle(bundle)
        for operation in bundle.content.operations:
            approver.approve(operation.id)
        release = cast(str, self.client.publish(identifier, draft["revision"])["id"])
        activator.activate(release)
        return release

    def submit(self, release_id: str) -> dict[str, str]:
        """Stable keys recover these same three runs when this demo is repeated."""
        return {
            outcome: self.client.submit_run(
                release_id,
                {
                    "supplier_id": supplier,
                    "request": {"needed_by": "2027-02-01", "budget": "250.00"},
                },
                key=f"supplier-approval-{outcome}-001",
            ).id
            for outcome, supplier in (
                ("approve", "SUP-01"),
                ("reject", "SUP-02"),
                ("stale", "SUP-STALE"),
            )
        }

    def packet(self, run_id: str) -> ReviewRecord:
        run = self.client.get_run(run_id)
        if run.approval is None:
            raise ValueError("This supplier run has no review packet.")
        packet = self.client.get_review(run.approval.review_id)
        if packet.packet.run_id != run.id:
            raise ValueError("Supplier review does not match the requested run.")
        # Inspect every source through the permitted evidence API before deciding.
        for receipt_id in packet.packet.receipt_digests:
            self.client.get_evidence(run.id, receipt_id)
        return packet

    def decide(self, packet: ReviewRecord, action: Literal["approve", "reject"]) -> ReviewRecord:
        request = DecisionRequest(
            packet_digest=packet.packet_digest,
            decision=action,
            reason=(
                "Reviewed the fictional supplier profile, regional checklist and exact request."
                if action == "approve"
                else "The fictional supplier request needs revised terms."
            ),
            idempotency_key=f"supplier-decision-{action}-001",
        )
        result = self.client.decide_review(packet.packet.id, request)
        # An explicit identical replay must return the same recorded decision.
        assert self.client.decide_review(packet.packet.id, request) == result
        return result

    def report(self, run_ids: dict[str, str]) -> dict[str, Any]:
        approved = self.client.get_run(run_ids["approve"])
        rejected = self.client.get_run(run_ids["reject"])
        stale = self.client.get_run(run_ids["stale"])
        packet = self.packet(approved.id)
        assert approved.status == "completed" and approved.result is not None
        assert approved.result.review == "approved"
        assert approved.result.fields == packet.packet.fields
        assert approved.result.fields["budget"] == "250.00"
        assert approved.result.fields["profile"]["credit_limit"] == "1250.00"
        assert rejected.status == "rejected" and rejected.result is None
        assert stale.status == "blocked" and stale.result is None and stale.approval is None
        assert stale.reason and stale.reason.code == "stale_source"
        result = self.client.get_evidence(approved.id, approved.result.receipt_id)
        supplier_ref = result.lineage["supplier"].receipt_id
        policy_ref = result.lineage["checklist"].receipt_id
        assert supplier_ref and policy_ref
        supplier = self.client.get_evidence(approved.id, supplier_ref)
        policy = self.client.get_evidence(approved.id, policy_ref)
        assert supplier.operation_id == "supplier.lookup.v1"
        assert policy.operation_id == "supplier.policy.v1"
        assert policy.lineage["region"].receipt_id == supplier.id
        assert result.lineage["supplier"].path == ["name"]
        review = self.client.get_evidence(approved.id, approved.receipts["review"])
        assert packet.decision is not None and review.payload["decision_id"] == packet.decision.id
        return {
            "passed": True,
            "approved_run": approved.id,
            "approved_status": approved.status,
            "review_id": packet.packet.id,
            "decision_id": packet.decision.id,
            "exact_reviewed_fields": True,
            "exact_decimal_strings": True,
            "rejected_run": rejected.id,
            "rejected_status": rejected.status,
            "stale_run": stale.id,
            "stale_reason": stale.reason.code,
            "receipt_trace": [result.id, supplier.id, policy.id, review.id],
            "decision_replay": True,
        }


def run_demo(
    bundle: WorkflowBundle,
    *,
    developer: Client,
    release_owner: Client,
    requester: Client,
    reviewer: Client,
    forbidden_attempts: Sequence[str] = (),
) -> dict[str, Any]:
    """Install and run the synthetic scenarios with separate signed-in roles."""
    release = SupplierApproval(developer).install_demo(
        bundle, approver=release_owner, activator=release_owner
    )
    submission = SupplierApproval(requester)
    review = SupplierApproval(reviewer)
    runs = submission.submit(release)
    for identifier in runs.values():
        requester.wait_for_run(identifier)
    review.decide(review.packet(runs["approve"]), "approve")
    review.decide(review.packet(runs["reject"]), "reject")
    requester.wait_for_run(runs["approve"])
    requester.wait_for_run(runs["reject"])
    report = review.report(runs)
    assert submission.submit(release) == runs
    report.update(submission_replay=True, forbidden_attempts=len(forbidden_attempts))
    assert not forbidden_attempts
    return report


def _guard_loopback(url: str) -> list[str]:
    address = urlsplit(url)
    if (
        address.scheme != "http"
        or address.hostname != "127.0.0.1"
        or not address.port
        or address.path not in ("", "/")
        or address.query
        or address.fragment
        or address.username
        or address.password
    ):
        raise ValueError("Use an explicit loopback address.")
    socket.has_ipv6 = False
    attempts: list[str] = []

    def audit(event: str, arguments: tuple[Any, ...]) -> None:
        if event == "socket.connect" and arguments[1] == ("127.0.0.1", address.port):
            return
        if event == "socket.getaddrinfo" and arguments[:2] == ("127.0.0.1", address.port):
            return
        if event in {
            "socket.connect",
            "socket.bind",
            "socket.sendto",
            "socket.getaddrinfo",
            "socket.gethostbyname",
            "socket.gethostbyaddr",
            "socket.getnameinfo",
            "subprocess.Popen",
            "os.system",
            "os.exec",
            "os.posix_spawn",
            "os.fork",
            "os.forkpty",
        }:
            attempts.append(event)
            raise RuntimeError("The supplier consumer permits only its explicit loopback server.")

    sys.addaudithook(audit)
    return attempts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("loopback", help="Explicit http://127.0.0.1:PORT")
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    attempts = _guard_loopback(args.loopback)
    import httpx

    def code(role: str) -> str:
        if sys.stdin.isatty():
            import getpass

            return getpass.getpass(f"{role} fixture access code from the server terminal: ")
        return sys.stdin.readline().strip()

    bundle = WorkflowBundle.load(args.bundle.read_bytes())
    with ExitStack() as stack:

        def sign_in(role: str) -> Client:
            access_code = code(role)
            transport = stack.enter_context(
                httpx.Client(base_url=args.loopback, timeout=15, trust_env=False)
            )
            client = Client(cast(Transport, transport))
            client.sign_in_fixture(access_code)
            return client

        report = run_demo(
            bundle,
            developer=sign_in("Developer"),
            release_owner=sign_in("Release owner"),
            requester=sign_in("Requester"),
            reviewer=sign_in("Reviewer"),
            forbidden_attempts=attempts,
        )
    report["mode"] = "synthetic/loopback"
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
