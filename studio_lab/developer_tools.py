"""Deterministic local review rehearsals across the public SDK and Studio API."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from eva_workflow_sdk import (
    Client,
    DecisionRequest,
    FinanceClient,
    ReviewRecord,
    StudioRequestError,
    WorkflowBundle,
)
from eva_workflow_sdk.client import Transport
from eva_workflow_sdk.contracts import comparison_key, digest
from eva_workflow_sdk.models import RunView
from eva_workflow_sdk.testkit import ReviewCase, ReviewSuite
from fastapi.testclient import TestClient

from . import type_packs
from .api import create_app
from .developer import install_rehearsal_type, publish_test_bundle, run_bundle_tests
from .row_auth import disposable_store_key
from .runtime import Studio

_SUBMISSION_FAULTS = {"malformed_ack", "pre_dispatch_timeout", "post_dispatch_timeout"}


@contextmanager
def _workspace(
    path: Path, key_provider: Callable[[], bytes]
) -> Iterator[tuple[Studio, Client, Client, TestClient]]:
    type_packs.validate()
    studio = Studio(path, key_provider=key_provider, _case_rehearsal=True)
    code = token_urlsafe(24)
    try:
        app = create_app(
            studio,
            fixture_access={
                code: ("lab", "reviewer"),
                "explicit-offline-test-author": ("lab", "author"),
                "explicit-offline-test-approver": ("lab", "approver"),
                "explicit-offline-test-publisher": ("lab", "publisher"),
            },
        )
        with TestClient(app) as author, TestClient(app) as reviewer:
            reviewer_client = Client(reviewer)
            reviewer_client.sign_in_fixture(code)
            author_client = Client(author)
            author_client.sign_in_fixture("explicit-offline-test-author")
            yield studio, author_client, reviewer_client, reviewer
    finally:
        studio.close()


class _LostDecisionResponse:
    def __init__(self, transport: Transport):
        self.transport = transport

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        response = self.transport.request(method, url, **kwargs)
        if method == "POST" and url.endswith("/decisions"):
            raise OSError("Simulated lost decision response.")
        return response


class _MalformedAcknowledgement:
    status_code = 202

    @staticmethod
    def json() -> dict[str, str]:
        return {"status": "queued"}


class _SubmissionFault:
    def __init__(self, transport: Transport, fault: str):
        self.transport = transport
        self.fault = fault

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        submission = method == "POST" and url == "/api/submissions"
        if submission and self.fault == "pre_dispatch_timeout":
            raise TimeoutError("Simulated deadline before dispatch.")
        response = self.transport.request(method, url, **kwargs)
        if submission and response.status_code == 202:
            if self.fault == "post_dispatch_timeout":
                raise TimeoutError("Simulated lost acknowledgement after dispatch.")
            return _MalformedAcknowledgement()
        return response


def _submit(
    studio: Studio,
    author: Client,
    release: str,
    run_key: str,
    case: ReviewCase,
    details: dict[str, str | bool],
) -> RunView | None:
    if case.exercise not in _SUBMISSION_FAULTS:
        return author.submit_run(release, case.inputs, run_key)
    transport = author.transport
    author.transport = _SubmissionFault(transport, case.exercise)
    try:
        author.submit_run(release, case.inputs, run_key)
    except StudioRequestError as error:
        details["application_outcome"] = error.outcome
        if error.outcome != "unknown" or error.request_key != run_key:
            return None
    else:
        return None
    finally:
        author.transport = transport
    prior = studio.get("request", studio.request_key("author", run_key), "lab", required=False)
    details["admitted_before_replay"] = prior is not None
    if (prior is None) != (case.exercise == "pre_dispatch_timeout"):
        return None
    # Explicit replay of the retained intent after the simulated caller recovers.
    run = author.submit_run(release, case.inputs, run_key)
    if (prior is not None and prior["run_id"] != run.id) or len(studio.items("run", "lab")) != 1:
        return None
    return run


def _final_outcome(
    client: Client,
    run: RunView,
    packet: ReviewRecord,
    case: ReviewCase,
    pack: type_packs.TypePack | None,
) -> bool:
    if run.approval is None or run.approval.review_id != packet.packet.id:
        return False
    if case.exercise == "stale_evidence":
        return (
            run.status == "blocked"
            and run.approval.status == "approved"
            and run.result is None
            and run.reason is not None
            and run.reason.code == "review_evidence_stale"
        )
    if case.exercise == "reject":
        return run.status == "rejected" and run.approval.status == "rejected" and run.result is None
    if (
        run.status != "completed"
        or run.approval.status != "approved"
        or run.result is None
        or run.result.review != "approved"
    ):
        return False
    fields = run.result.fields
    receipt = client.get_evidence(run.id, run.result.receipt_id)
    proposal = packet.packet.fields
    if pack is not None:
        proposal = {
            name: value
            for name, value in proposal.items()
            if packet.packet.origins.get(name) != "ai_draft"
        }
    return digest(receipt.payload) == digest(fields) == digest(proposal) and all(
        field in fields and comparison_key(fields[field]) == comparison_key(value)
        for field, value in case.expected_fields.items()
    )


def _exercise(
    bundle: WorkflowBundle, case: ReviewCase, path: Path, details: dict[str, str | bool]
) -> tuple[bool, str]:
    key_provider = disposable_store_key()
    with _workspace(path, key_provider) as (studio, author, reviewer, transport):
        workflow = bundle.content.workflow
        pack = install_rehearsal_type(studio, workflow)
        with TestClient(transport.app) as at, TestClient(transport.app) as pt:
            approver, activator = Client(at), Client(pt)
            approver.sign_in_fixture("explicit-offline-test-approver")
            activator.sign_in_fixture("explicit-offline-test-publisher")
            release = publish_test_bundle(author, bundle, approver=approver, activator=activator)
        pricing = pack is not None and pack.descriptor.id == "pricing-review"
        if pack is not None:
            case = case.model_copy(
                update={"inputs": pack.refresh_input(case.inputs, studio.clock())}
            )
        if pricing:
            dossier = case.inputs["dossier"]
            if case.inputs["generation"] != 1:
                return False, "invalid_starter_generation"
            FinanceClient(author).update_case(
                dossier["acr_id"], dossier, expected_generation=0, request_key=uuid4().hex
            )
        elif pack is not None:
            pack.before_submit(studio, "lab", "author", case.inputs)
        run_key = uuid4().hex
        run = _submit(studio, author, release, run_key, case, details)
        if run is None:
            return False, "submission_replay_mismatch"
        if case.exercise == "unavailable_operation":
            if not bundle.content.operations:
                return False, "no_operation_to_revoke"
            operation_id = bundle.content.operations[0].id
            operation = studio.get("operation", operation_id, "lab")
            studio.put("operation", operation_id, "lab", {**operation, "status": "draft"})
        studio.work_next()
        run = author.get_run(run.id)
        if case.exercise == "unavailable_operation":
            details["application_outcome"] = run.status
            return (
                run.status == "blocked"
                and run.approval is None
                and run.result is None
                and run.reason is not None
                and run.reason.code == "release_unavailable",
                run.status,
            )
        if run.status != "awaiting_review" or run.approval is None or run.result is not None:
            return False, run.status
        packet = reviewer.get_review(run.approval.review_id)
        if packet.status != "pending" or packet.packet.run_id != run.id:
            return False, "invalid_review_packet"
        if pack is not None:
            observed_fields = pack.observe(packet.packet.fields)
            if pricing and observed_fields.get("route") not in {"route", "return"}:
                return False, "invalid_pricing_route"
            details.update(
                {key: value for key, value in observed_fields.items() if value is not None}
            )
            ai_operations = {role.operation for role in pack.descriptor.roles if role.ai_draft}
            if (
                any(node.operation in ai_operations for node in workflow.nodes)
                and packet.packet.origins.get("ai_summary") != "ai_draft"
            ):
                return False, "missing_pricing_draft" if pricing else "missing_type_draft"
        if case.exercise == "expired_review":
            studio.clock = lambda: packet.packet.expires_at
            studio.work_next()
            run = author.get_run(run.id)
            details["application_outcome"] = run.status
            return (
                run.status == "blocked"
                and run.result is None
                and run.reason is not None
                and run.reason.code == "review_expired"
                and reviewer.get_review(packet.packet.id).status == "expired",
                run.status,
            )
        decision = DecisionRequest(
            packet_digest=packet.packet_digest,
            decision="reject" if case.exercise == "reject" else "approve",
            reason="Reviewed the synthetic fixture during offline rehearsal.",
            idempotency_key=uuid4().hex,
        )
        if case.exercise == "lost_response":
            reviewer.transport = _LostDecisionResponse(transport)
            try:
                reviewer.decide_review(packet.packet.id, decision)
            except StudioRequestError as error:
                if error.request_key != decision.idempotency_key:
                    return False, "missing_decision_key"
            else:
                return False, "response_was_not_lost"
            finally:
                reviewer.transport = transport
            observed = reviewer.get_review(packet.packet.id)
            if observed.status != "approved" or observed.decision is None:
                return False, "decision_not_durable"
        recorded = reviewer.decide_review(packet.packet.id, decision)
        if (
            recorded.decision is None
            or recorded.decision.decision != decision.decision
            or (case.exercise == "lost_response" and recorded != observed)
        ):
            return False, "decision_replay_mismatch"
        if case.exercise == "stale_evidence":
            if not packet.packet.receipt_digests:
                return False, "no_evidence_to_expire"
            timestamp = datetime.fromisoformat(packet.packet.created_at) + timedelta(
                seconds=packet.packet.evidence_max_age_seconds + 1
            )
            studio.clock = timestamp.isoformat
        if case.exercise != "restart":
            studio.work_next()
            final = author.get_run(run.id)
            passed = _final_outcome(author, final, packet, case, pack)
            if pricing and passed and final.status in {"completed", "rejected"}:
                details["outcome"] = "approved" if final.status == "completed" else "returned"
            return passed, final.status
    with _workspace(path, key_provider) as (restarted, author, reviewer, _):
        replay = author.submit_run(release, case.inputs, run_key)
        if replay.id != run.id or reviewer.get_review(packet.packet.id) != recorded:
            return False, "restart_replay_mismatch"
        restarted.work_next()
        final = author.get_run(run.id)
        return _final_outcome(author, final, packet, case, pack), final.status


def run_rehearsal(bundle: WorkflowBundle, suite: ReviewSuite | None) -> dict[str, Any]:
    try:
        type_packs.validate()
    except type_packs.PackFault as fault:
        # Stop here: the SDK command reports any other exception as a failed rehearsal.
        raise SystemExit(f"type_pack_invalid: {fault}") from None
    report = run_bundle_tests(bundle)
    with TemporaryDirectory(prefix="eva-review-rehearsal-") as directory:
        cases = []
        for case in suite.cases if suite else []:
            details: dict[str, str | bool] = {}
            try:
                passed, status = _exercise(
                    bundle, case, Path(directory) / f"{case.name}.sqlite", details
                )
            except (StudioRequestError, ValueError, OSError):
                passed, status = False, "review_rehearsal_failed"
            cases.append(
                {
                    "name": case.name,
                    "exercise": case.exercise,
                    "passed": passed,
                    "status": status,
                    **details,
                }
            )
    report["review_cases"] = cases
    report["review_case_count"] = len(cases)
    combined = report["cases"] + cases
    report["passed"] = bool(combined) and all(case["passed"] for case in combined)
    return report
