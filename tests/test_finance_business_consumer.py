"""Independent packaged Finance ACR checks launched by finance_business_check.py."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from functools import partial
from importlib.metadata import version
from pathlib import Path
from secrets import token_urlsafe
from types import ModuleType
from typing import Any, cast

import httpx
from fastapi.testclient import TestClient
from test_finance_consumer_journey import (
    Desk,
    Journey,
    Response,
    StudioHarness,
    failure,
    load_packaged_host,
    success,
)
from workflow_studio_sdk import Client, DecisionRequest, ReleaseContract, StudioRequestError
from workflow_studio_sdk.bundles import WorkflowBundle
from workflow_studio_sdk.codegen import generate_client
from workflow_studio_sdk.release_comparison import compare_releases
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

type Object = dict[str, Any]
type LineAnswer = tuple[str, str | None, bool | None, bool | None]
type ComparisonCase = tuple[str, str, list[Object], str, str, list[LineAnswer], str]

CLOCK = datetime.fromisoformat("2026-11-16T12:00:00+00:00")
POLICY = "demo-machine-v1"
WORKFLOW = "finance-acr-business-v1"
LEGACY = "finance-acr-review"
TIMEOUT_MARKER = "synthetic-verification-acknowledgement-lost"
REASON = "Independent synthetic packet assessment for rehearsal"
CHANGE_REASON = "Corrected requested price in source document"


def timestamp(seconds: int = 0) -> str:
    return (CLOCK + timedelta(seconds=seconds)).isoformat()


def base_line(**overrides: Any) -> Object:
    return {
        "id": "LINE-1",
        "kind": "machine_price",
        "current": "100.00",
        "requested": "120.00",
        "pc1": "110.00",
        "preferred": "115.00",
        "currency": "USD",
        "unit": "each",
        "document_id": "DOC-1",
        **overrides,
    }


def authored_dossier(acr: int, *changes: Object, **overrides: Any) -> Object:
    """The inputs are authored here from the frozen grammar and hand-calculated oracle."""
    dossier = {
        "acr_id": f"ACR-{acr}",
        "revision": 1,
        "agreement_id": "AGR-9901",
        "division": "DEMO",
        "source_as_of": timestamp(),
        "effective_on": "2026-11-17",
        "opa_status": "none",
        "policy_id": POLICY,
        "coverage_complete": True,
        "changes": list(changes) if changes else [base_line()],
        **overrides,
    }
    header_fields = (
        "acr_id",
        "revision",
        "agreement_id",
        "division",
        "source_as_of",
        "effective_on",
        "opa_status",
    )
    line_fields = ("id", "kind", "current", "requested", "pc1", "preferred", "currency", "unit")
    header = "ACR|" + "|".join(str(dossier[field]) for field in header_fields)
    lines = [
        "CHANGE|" + "|".join("MISSING" if line[f] is None else str(line[f]) for f in line_fields)
        for line in dossier["changes"]
    ]
    return {**dossier, "documents": [{"id": "DOC-1", "text": "\n".join([header, *lines])}]}


def package_contract(project: Path) -> ReleaseContract:
    return ReleaseContract.load((project / "generated/release.contract.json").read_bytes())


def generated_python(project: Path, contract: ReleaseContract, *, verify: bool = True) -> Any:
    path = project / "generated/workflow.py"
    source = path.read_bytes()
    if verify:
        assert source == generate_client(contract, "python").encode()
    module = ModuleType("isolated_generated_acr_consumer")
    exec(compile(source, str(path), "exec"), vars(module))
    return module


def installed_versions() -> dict[str, str]:
    packages = {
        "workflow-studio-sdk": "workflow_studio_sdk",
        "workflow-studio-server": "workflow_studio_server",
        "eva-finance-desk": "finance_desk.app",
    }
    prefix = Path(sys.prefix).resolve()
    for module_name in packages.values():
        module_file = importlib.import_module(module_name).__file__
        assert module_file is not None and Path(module_file).resolve().is_relative_to(prefix)
    return {name: version(name) for name in packages}


def sdk_denial(action: Callable[[], Any], *codes: str) -> StudioRequestError:
    try:
        action()
    except StudioRequestError as exc:
        assert not codes or exc.code in codes, (exc.code, codes, exc.status_code)
        return exc
    raise AssertionError(f"Expected public SDK denial ({', '.join(codes)}).")


class Harness:
    """Isolated real Studio API with a controllable clock and one-shot transport cut."""

    def __init__(self, db: Path):
        self.db = db
        self.time = timestamp()
        self.identities = {
            "author": ("lab", "author"),
            "reviewer": ("lab", "reviewer"),
            "observer": ("lab", "observer"),
            "supervisor": ("lab", "supervisor"),
            "outsider": ("other", "reviewer"),
        }
        self.codes = {name: token_urlsafe(24) for name in self.identities}
        self.writes: list[tuple[str, str, Any]] = []
        self.fault: tuple[str, str] | None = None
        self.alter_run: Callable[[Object], None] | None = None
        self.transports: list[TestClient] = []
        self.open()

    def open(self) -> None:
        self.service = Studio(self.db)
        self.service.clock = lambda: self.time
        self.app = create_app(
            self.service,
            fixture_access={
                self.codes[role]: identity for role, identity in self.identities.items()
            },
        )

    def close(self) -> None:
        for transport in self.transports:
            transport.close()
        self.transports.clear()
        self.service.close()

    def restart(self) -> None:
        self.close()
        self.open()

    def drain(self) -> None:
        for _ in range(60):
            if not self.service.work_next():
                return
        raise AssertionError("Studio work did not settle within the verification bound.")

    def browser(self) -> TestClient:
        transport = TestClient(self.app, raise_server_exceptions=False)
        self.transports.append(transport)
        return transport

    def upstream(self) -> Client:
        return Client(Transport(self, self.browser()))

    def sdk(self, role: str = "author") -> Client:
        client = self.upstream()
        client.sign_in_fixture(self.codes[role])
        return client

    def finance(self, role: str = "author") -> Any:
        # The legacy package runs this file too and has no FinanceClient.
        from workflow_studio_sdk import FinanceClient

        return FinanceClient(self.sdk(role))


class Transport:
    def __init__(self, host: Harness, browser: TestClient):
        self.host = host
        self.browser = browser

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool,
    ) -> Response:
        if method != "GET" and url != "/api/session/identity":
            self.host.writes.append((method, url, json))
        response = self.browser.request(
            method, url, json=json, headers=headers, follow_redirects=follow_redirects
        )
        if self.host.fault == (method, url) and response.is_success:
            self.host.fault = None
            raise TimeoutError(TIMEOUT_MARKER)
        if (
            method == "GET"
            and self.host.alter_run
            and re.fullmatch(r"/api/runs/run_[0-9a-f]{24}", url)
        ):
            altered = response.json()
            self.host.alter_run(altered)
            return httpx.Response(200, json=altered)
        return response


def decision(
    review: Any, key: str, choice: str = "approve", *, packet_digest: str | None = None
) -> Any:
    return DecisionRequest.model_validate(
        {
            "packet_digest": packet_digest or review.packet_digest,
            "decision": choice,
            "reason": REASON,
            "idempotency_key": key,
        }
    )


def save_case(finance: Any, dossier: Object, key: str, generation: int = 0) -> Object:
    return cast(
        Object,
        finance.update_case(
            dossier["acr_id"],
            dossier,
            expected_generation=generation,
            request_key=key,
            **({"reason": CHANGE_REASON} if generation else {}),
        ),
    )


def pending(
    host: Harness, bound: Any, dossier: Object, generation: int, key: str
) -> tuple[Any, Any]:
    handle = bound.submit({"generation": generation, "dossier": dossier}, request_key=key)
    host.drain()
    run = handle.inspect()
    assert run.status == "awaiting_review" and run.approval and run.result is None, (
        run.status,
        getattr(run.reason, "code", None),
    )
    review = host.sdk().get_review(run.approval.review_id)
    assert review.status == "pending"
    return handle, review


def verify_proposal(
    review: Any,
    dossier: Object,
    expected: str,
    expected_lines: list[LineAnswer],
    change_type: str = "machine_price",
) -> Object:
    fields = cast(Object, review.packet.fields)
    assert fields["recommendation"] == expected and fields["synthetic"] is True
    for key in ("acr_id", "agreement_id", "revision", "source_as_of", "policy_id"):
        assert fields[key] == dossier[key]
    assert len(fields["policy_digest"]) == 64 and fields["note"].strip()
    assert fields["context"] == {
        key: dossier[key] for key in ("division", "effective_on", "opa_status")
    }
    route = fields["route"]
    assert route["change_type"] == change_type
    if expected == "continue":
        assert route == {
            "action": "route",
            "change_type": change_type,
            "approval_level": "DEMO-ZCAF-1",
            "recipient_role": "Demo COE approver",
            "corrections": [],
        }
    else:
        assert route["action"] == "return" and route["approval_level"] is None
        assert route["recipient_role"] == "Demo sales admin"
        correction_ids = [
            change["id"]
            for change, line in zip(dossier["changes"], expected_lines, strict=True)
            if line[0] != "passes"
        ]
        assert len(route["corrections"]) == len(correction_ids)
        assert all(
            line_id in correction
            for line_id, correction in zip(correction_ids, route["corrections"], strict=True)
        )
    assert len(fields["findings"]) == len(expected_lines) == len(dossier["changes"])
    for index, (line, (outcome, delta, meets_pc1, meets_preferred), source) in enumerate(
        zip(fields["findings"], expected_lines, dossier["changes"], strict=True), start=2
    ):
        assert line["id"] == source["id"] and line["kind"] == source["kind"]
        assert line["outcome"] == outcome
        document = dossier["documents"][0]
        assert line["citation"] == {
            "document_id": document["id"],
            "document_digest": hashlib.sha256(document["text"].encode()).hexdigest(),
            "line": index,
        }
        if delta is None:
            assert line["comparison"] is None and line["rule_id"] == "demo-opa-hold-v1"
        else:
            assert line["rule_id"] == "demo-price-reference-v1"
            assert line["comparison"] == {
                **{
                    k: source[k]
                    for k in ("current", "requested", "pc1", "preferred", "currency", "unit")
                },
                "delta": delta,
                "meets_pc1": meets_pc1,
                "meets_preferred": meets_preferred,
            }
    return fields


def accept(host: Harness, handle: Any, review: Any, key: str) -> Object:
    reviewer = host.sdk("reviewer")
    approved = reviewer.decide_review(review.packet.id, decision(review, f"{key}-decision"))
    assert approved.decision and approved.decision.reason == REASON
    host.drain()
    outcome = handle.observe(timeout=1)
    assert outcome.state == "completed" and outcome.approved
    assert outcome.fields == review.packet.fields
    evidence = handle.trace()
    assert len(evidence.receipts) >= 2
    assert evidence.receipts[0].payload == review.packet.fields
    assert outcome.run.receipts["review"] in {
        receipt.id for receipt in handle.trace(outcome.run.receipts["review"]).receipts
    }
    finance = host.finance()
    handoff = finance.consume(handle.id, request_key=f"{key}-consume")
    assert handoff["current"] and handoff["synthetic"]
    assert handoff["fields"] == outcome.fields and handoff["packet_digest"] == review.packet_digest
    assert handoff["decision_id"] == approved.decision.id
    assert handoff["run_id"] == handle.id and handoff["release_id"] == outcome.run.release_id
    assert finance.consume(handle.id, request_key=f"{key}-consume") == handoff
    alternate = finance.consume(handle.id, request_key=f"{key}-alternate-consume")
    assert alternate["claim_id"] == handoff["claim_id"]
    return cast(Object, handoff)


def verify_cases(host: Harness, bound: Any) -> tuple[str, Object, Object]:
    finance = host.finance()
    route_dossier = authored_dossier(9201)
    route_case = save_case(finance, route_dossier, "route-source")
    assert route_case["generation"] == 1
    route_run, route_review = pending(host, bound, route_dossier, 1, "route-submit")
    route_fields = verify_proposal(
        route_review, route_dossier, "continue", [("passes", "20.00", True, True)]
    )
    assert route_fields["policy_digest"] == finance.policy()["digest"]
    handoff = accept(host, route_run, route_review, "route-base")
    assert handoff["fields"] == route_fields
    same_input = save_case(finance, route_dossier, "route-noop-source", 1)
    assert same_input["current_disposition"]["current"]

    # Preserve the case and agreement identifiers. Only source facts change.
    changed = authored_dossier(9201, base_line(requested="105.00"))
    assert save_case(finance, changed, "return-source", 1)["generation"] == 2
    replay = save_case(finance, route_dossier, "route-noop-source", 1)
    assert replay["generation"] == 1
    retained = replay["current_disposition"]
    assert retained["run_id"] == route_run.id and retained["current"] is False
    assert finance.case(changed["acr_id"])["current_disposition"] is None
    historical = finance.consume(route_run.id, request_key="route-base-consume")
    assert historical["claim_id"] == handoff["claim_id"] and historical["current"] is False
    sdk_denial(
        lambda: finance.consume(route_run.id, request_key="old-claim-new-key"),
        "finance_case_superseded",
    )
    returned, return_review = pending(host, bound, changed, 2, "return-submit")
    verify_proposal(return_review, changed, "return", [("below_reference", "5.00", False, False)])
    assert (
        accept(host, returned, return_review, "return-base")["fields"]["recommendation"] == "return"
    )

    disputed, dispute = pending(host, bound, changed, 2, "dispute-submit")
    host.sdk("reviewer").decide_review(
        dispute.packet.id, decision(dispute, "dispute-reject", "reject")
    )
    host.drain()
    rejected = disputed.inspect()
    assert rejected.status == "rejected" and rejected.result is None
    sdk_denial(lambda: finance.consume(disputed.id, request_key="dispute-consume"))
    return returned.id, changed, route_fields


def verify_comparisons(host: Harness, bound: Any) -> tuple[dict[str, str], str]:
    finance = host.finance()
    observed = {}
    approved_opa_run = None
    cases: tuple[ComparisonCase, ...] = (
        (
            "opa_machine",
            "in_flight",
            [base_line()],
            "return",
            "machine_price",
            [("opa_in_flight", None, None, None)],
            "opa-in-flight",
        ),
        (
            "opa_simple",
            "in_flight",
            [base_line(kind="simple_add")],
            "continue",
            "simple_add",
            [("passes", "20.00", True, True)],
            "opa-in-flight",
        ),
        (
            "opa_mixed",
            "in_flight",
            [base_line(), base_line(id="LINE-2", kind="simple_add")],
            "return",
            "mixed",
            [("opa_in_flight", None, None, None), ("passes", "20.00", True, True)],
            "opa-in-flight",
        ),
        (
            "threshold_equal",
            "none",
            [base_line(requested="115.00")],
            "continue",
            "machine_price",
            [("passes", "15.00", True, True)],
            "assess",
        ),
        (
            "only_pc1_met",
            "none",
            [base_line(requested="110.00")],
            "return",
            "machine_price",
            [("below_reference", "10.00", True, False)],
            "assess",
        ),
        (
            "round_even_down",
            "none",
            [base_line(requested="120.005")],
            "continue",
            "machine_price",
            [("passes", "20.00", True, True)],
            "assess",
        ),
        (
            "round_even_up",
            "none",
            [base_line(requested="120.015")],
            "continue",
            "machine_price",
            [("passes", "20.02", True, True)],
            "assess",
        ),
        (
            "explicit_zero",
            "none",
            [base_line(current="0.00", requested="0.00", pc1="0.00", preferred="0.00")],
            "continue",
            "machine_price",
            [("passes", "0.00", True, True)],
            "assess",
        ),
    )
    for case_no, (label, opa, lines, proposal, changes, expected, expected_path) in enumerate(
        cases, start=9210
    ):
        dossier = authored_dossier(case_no, *lines, opa_status=opa)
        save_case(finance, dossier, f"{label}-source")
        handle, review = pending(host, bound, dossier, 1, f"{label}-submit")
        verify_proposal(review, dossier, proposal, expected, changes)
        step_ids = {step.node_id for step in handle.inspect().steps}
        assert "opa" in step_ids and expected_path in step_ids
        assert "assess" in step_ids
        assert ("opa-in-flight" in step_ids) == (opa == "in_flight")
        if label == "opa_machine":
            handoff = accept(host, handle, review, "opa-machine-approved")
            assert handoff["fields"]["findings"][0]["comparison"] is None
            approved_opa_run = handle.id
        observed[label] = proposal
    assert isinstance(approved_opa_run, str)
    return observed, approved_opa_run


def verify_source_boundaries(host: Harness, bound: Any) -> dict[str, str]:
    finance = host.finance()
    results = {}
    cutoff = authored_dossier(9240, source_as_of=timestamp(-1800))
    assert save_case(finance, cutoff, "exact-cutoff-source")["source_fresh"]
    pending(host, bound, cutoff, 1, "exact-cutoff-submit")
    results["cutoff_1800_seconds"] = "awaiting_review"
    for label, dossier, code in (
        ("older_source", authored_dossier(9241, source_as_of=timestamp(-1801)), "stale_source"),
        ("future_source", authored_dossier(9242, source_as_of=timestamp(1)), "future_source"),
        (
            "incomplete_coverage",
            authored_dossier(9243, coverage_complete=False),
            "incomplete_source",
        ),
    ):
        assert not save_case(finance, dossier, f"{label}-source")["source_fresh"]
        error = sdk_denial(
            partial(
                bound.submit, {"generation": 1, "dossier": dossier}, request_key=f"{label}-submit"
            ),
            code,
        )
        assert error.outcome == "rejected"
        assert finance.case(dossier["acr_id"])["current_run"] is None
        results[label] = code

    conflict = authored_dossier(9244)
    conflict["documents"][0]["text"] = conflict["documents"][0]["text"].replace("120.00", "119.00")
    unsupported_document = authored_dossier(9245)
    unsupported_document["documents"][0]["text"] = (
        "A scanned agreement would require a different interpreter."
    )
    for label, dossier, code in (
        ("conflicting_source", conflict, "conflicting_source"),
        ("unsupported_document", unsupported_document, "unsupported_document"),
        (
            "unsupported_currency",
            authored_dossier(9246, base_line(currency="EUR")),
            "unsupported_currency",
        ),
        ("unsupported_unit", authored_dossier(9247, base_line(unit="case")), "unsupported_unit"),
        (
            "unsupported_change",
            authored_dossier(9248, base_line(kind="renewal")),
            "unsupported_change",
        ),
        ("missing_pc1", authored_dossier(9249, base_line(pc1=None)), "missing_facts"),
        (
            "ambiguous_duplicate_changes",
            authored_dossier(9253, base_line(), base_line(requested="105.00")),
            "conflicting_source",
        ),
        (
            "unsupported_policy",
            authored_dossier(9250, policy_id="unconfigured-policy"),
            "unsupported_policy",
        ),
    ):
        save_case(finance, dossier, f"{label}-source")
        handle = bound.submit({"generation": 1, "dossier": dossier}, request_key=f"{label}-submit")
        host.drain()
        result = handle.observe(timeout=1)
        assert result.state == "blocked" and result.run.reason.code == code, (
            label,
            result.state,
            getattr(result.run.reason, "code", None),
        )
        assert result.fields is None and result.run.approval is None
        sdk_denial(partial(finance.consume, handle.id, request_key=f"{label}-consume"))
        results[label] = code

    for index, (label, agreement) in enumerate(
        (("missing_agreement", ""), ("oversized_agreement", "AGR-" + "9" * 100)),
        start=9254,
    ):
        malformed = authored_dossier(index, agreement_id=agreement)
        error = sdk_denial(
            partial(save_case, finance, malformed, f"{label}-source"), "finance_invalid_dossier"
        )
        assert error.status_code == 422 and error.outcome == "rejected"
        sdk_denial(partial(finance.case, malformed["acr_id"]), "finance_case_unregistered")
        results[label] = str(error.code)

    dossier = authored_dossier(9251, source_as_of=timestamp(-1799))
    save_case(finance, dossier, "pending-age-source")
    handle, review = pending(host, bound, dossier, 1, "pending-age-submit")
    host.time = timestamp(2)
    try:
        decision_time = datetime.fromisoformat(host.time)
        assert decision_time < datetime.fromisoformat(review.packet.expires_at)
        evidence = host.sdk()
        ages = [
            (
                decision_time
                - datetime.fromisoformat(evidence.get_evidence(handle.id, receipt).captured_at)
            ).total_seconds()
            for receipt in review.packet.receipt_digests
        ]
        assert ages and all(0 <= age <= 2 for age in ages)
        sdk_denial(
            lambda: host.sdk("reviewer").decide_review(
                review.packet.id, decision(review, "pending-age-review")
            ),
            "stale_source",
        )
        assert handle.inspect().result is None
        results["fresh_packet_stale_source"] = "stale_source"
    finally:
        host.time = timestamp()
    return results


def verify_supersession(host: Harness, generated: Any) -> dict[str, Any]:
    finance = host.finance()
    author = host.sdk()
    bound = generated.bind(author)
    dossier = authored_dossier(9260)
    save_case(finance, dossier, "super-source")
    handle, review = pending(host, bound, dossier, 1, "super-submit")
    changes = [
        authored_dossier(9260, base_line(requested="108.00")),
        authored_dossier(9260, base_line(requested="125.00")),
    ]

    def attempt(index: int) -> tuple[int, int | str]:
        try:
            return index, save_case(host.finance(), changes[index], f"super-change-{index}", 1)[
                "generation"
            ]
        except StudioRequestError as error:
            return index, error.code or ""

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = dict(workers.map(attempt, range(2)))
    assert set(outcomes.values()) == {2, "finance_case_conflict"}
    winner = next(index for index in outcomes if outcomes[index] == 2)
    latest = finance.case(dossier["acr_id"])
    assert latest["generation"] == 2 and latest["dossier"] == changes[winner]
    assert latest["current_run"] is None and latest["current_disposition"] is None
    assert latest["history"][0]["run"]["run_id"] == handle.id
    sdk_denial(
        lambda: host.sdk("reviewer").decide_review(
            review.packet.id, decision(review, "super-review")
        ),
        "finance_case_superseded",
    )
    # Bypass generated binding and exercise the public SDK direct admission route.
    sdk_denial(
        lambda: author.submit_run(
            generated.manifest["release_id"],
            {"generation": 1, "dossier": dossier},
            "super-old-submit",
        ),
        "finance_case_superseded",
    )
    assert save_case(finance, changes[winner], "super-noop", 2)["generation"] == 2
    replay = save_case(finance, changes[winner], f"super-change-{winner}", 1)
    assert replay["generation"] == 2 and replay["dossier"] == changes[winner]

    racing = authored_dossier(9261)
    save_case(finance, racing, "approving-source")
    approving, approval = pending(host, bound, racing, 1, "approving-submit")
    replacement = authored_dossier(9261, base_line(requested="121.00"), revision=2)

    def approve() -> str:
        try:
            response = host.sdk("reviewer").decide_review(
                approval.packet.id, decision(approval, "approving-decision")
            )
            return str(response.status)
        except StudioRequestError as error:
            return error.code or ""

    with ThreadPoolExecutor(max_workers=2) as workers:
        approval_outcome = workers.submit(approve)
        update_outcome = workers.submit(
            save_case, host.finance(), replacement, "approving-replace", 1
        )
        assert update_outcome.result()["generation"] == 2
        assert approval_outcome.result() in {"approved", "finance_case_superseded"}
    host.drain()
    if approval_outcome.result() == "approved":
        exact = host.sdk("reviewer").decide_review(
            approval.packet.id, decision(approval, "approving-decision")
        )
        assert exact.status == "approved"
    latest = finance.case(racing["acr_id"])
    assert latest["current_disposition"] is None
    assert approving.inspect().result is None
    sdk_denial(lambda: finance.consume(approving.id, request_key="approving-consume"))
    return {
        "concurrent_source_updates": sorted(str(v) for v in outcomes.values()),
        "approval_race_winner": approval_outcome.result(),
        "obsolete_publication": "absent",
    }


def verify_review(host: Harness, bound: Any) -> dict[str, Any]:
    dossier = authored_dossier(9271)
    save_case(host.finance(), dossier, "review-auth-source")
    handle, review = pending(host, bound, dossier, 1, "review-auth-submit")
    reviewer = host.sdk("reviewer")
    request = decision(review, "review-auth-accept")
    author = host.service.get("principal", "author", "lab")
    host.service.put(
        "principal", "author", "lab", {**author, "permissions": [*author["permissions"], "review"]}
    )
    try:
        error = sdk_denial(lambda: host.sdk().decide_review(review.packet.id, request))
        assert error.status_code == 403
    finally:
        host.service.put("principal", "author", "lab", author)
    for role, status in (("observer", 403), ("outsider", 404)):
        denial = sdk_denial(partial(host.sdk(role).decide_review, review.packet.id, request))
        assert denial.status_code == status
    identity = host.service.get("principal", "reviewer", "lab")
    host.service.put("principal", "reviewer", "lab", {**identity, "permissions": ["read"]})
    try:
        denial = sdk_denial(lambda: reviewer.decide_review(review.packet.id, request))
        assert denial.status_code == 403
    finally:
        host.service.put("principal", "reviewer", "lab", identity)
    tampered = decision(review, "review-auth-tamper", packet_digest="0" * 64)
    denial = sdk_denial(lambda: reviewer.decide_review(review.packet.id, tampered))
    assert denial.status_code == 409
    assert reviewer.get_review(review.packet.id).status == "pending"
    handoff = accept(host, handle, review, "review-auth-ok")
    finance = host.finance()
    host.service.put("principal", "reviewer", "lab", {**identity, "permissions": ["read"]})
    try:
        disposition = finance.case(dossier["acr_id"])["current_disposition"]
        assert disposition["run_id"] == handle.id and disposition["current"] is False
        denied = sdk_denial(
            partial(finance.consume, handle.id, request_key="review-auth-revoked-claim")
        )
        assert denied.status_code == 403
        replay = finance.consume(handle.id, request_key="review-auth-ok-consume")
        assert replay == {**handoff, "current": False}
    finally:
        host.service.put("principal", "reviewer", "lab", identity)
    return {
        "verified_packet_digest": handoff["packet_digest"],
        "denied_paths": 6,
        "revoked_reviewer_handoff_eligibility": False,
    }


def verify_recovery(host: Harness, generated: Any) -> str:
    dossier = authored_dossier(9281)
    acr = dossier["acr_id"]
    path = f"/api/finance/cases/{acr}"
    finance = host.finance()
    host.fault = ("PUT", path)
    error = sdk_denial(
        lambda: save_case(finance, dossier, "recovery-origin-source"), "transport_error"
    )
    assert error.outcome == "unknown" and error.request_key == "recovery-origin-source"
    assert host.fault is None and finance.case(acr)["generation"] == 1

    before = {row["id"] for row in host.sdk().history()}
    bound = generated.bind(host.sdk())
    inputs = {"generation": 1, "dossier": dossier}
    host.fault = ("POST", "/api/submissions")
    error = sdk_denial(
        lambda: bound.submit(inputs, request_key="recovery-origin-submit"), "transport_error"
    )
    assert error.outcome == "unknown" and error.request_key == "recovery-origin-submit"
    host.restart()
    finance = host.finance()
    assert save_case(finance, dossier, "recovery-origin-source")["generation"] == 1
    bound = generated.bind(host.sdk())
    handle, review = pending(host, bound, dossier, 1, "recovery-origin-submit")
    assert {row["id"] for row in host.sdk().history()} - before == {handle.id}

    reviewer = host.sdk("reviewer")
    request = decision(review, "recovery-origin-review")
    host.fault = ("POST", f"/api/reviews/{review.packet.id}/decisions")
    error = sdk_denial(lambda: reviewer.decide_review(review.packet.id, request), "transport_error")
    assert error.outcome == "unknown" and error.request_key == "recovery-origin-review"
    host.restart()
    reviewer = host.sdk("reviewer")
    approval = reviewer.decide_review(review.packet.id, request)
    host.drain()
    bound = generated.bind(host.sdk())
    handle = bound.reopen(handle.id)
    assert handle.observe(timeout=1).fields == review.packet.fields
    assert approval.decision and approval.decision.idempotency_key == request.idempotency_key

    finance = host.finance()
    key = "recovery-origin-consume"
    host.fault = ("POST", f"/api/finance/runs/{handle.id}/consume")
    error = sdk_denial(lambda: finance.consume(handle.id, request_key=key), "transport_error")
    assert error.outcome == "unknown" and error.request_key == key
    host.restart()

    def claim(duplicate: str) -> Object:
        return cast(Object, host.finance().consume(handle.id, request_key=duplicate))

    with ThreadPoolExecutor(max_workers=2) as workers:
        claims = list(workers.map(claim, (key, "recovery-second-consume")))
    assert claims[0] == claims[1] and claims[0]["current"]
    before_writes = len(host.writes)
    assert generated.bind(host.sdk()).reopen(handle.id).inspect().status == "completed"
    assert host.finance().case(acr)["current_disposition"]["run_id"] == handle.id
    assert len(host.writes) == before_writes
    return str(claims[0]["claim_id"])


def verify_desk(host: Harness, project: Path, directory: Path) -> dict[str, Any]:
    loader = load_packaged_host(project)
    database = directory / "business-desk.sqlite"

    @contextmanager
    def desks(*roles: str) -> Iterator[tuple[Desk, ...]]:
        app = loader.load_application(
            project,
            project / "generated",
            database,
            "http://testserver",
            workspace_mode="business",
            client_factory=host.upstream,
        )
        with TestClient(app) as _lifespan:
            browsers = [TestClient(app, raise_server_exceptions=False) for _ in roles]
            try:
                desks = tuple(
                    Desk(browser, tuple(host.codes.values()) + (TIMEOUT_MARKER,))
                    for browser in browsers
                )
                for desk, role in zip(desks, roles, strict=True):
                    if role != "anonymous":
                        desk.sign_in(host.codes[role], *host.identities[role])
                yield desks
            finally:
                for browser in browsers:
                    browser.close()

    dossier = authored_dossier(9291)
    case_path = f"/business/cases/{dossier['acr_id']}"
    key = "desk-business-source"
    with desks("anonymous", "author") as (anonymous, author):
        index = anonymous.browser.get("/")
        assert index.content == (project / "frontend/index.html").read_bytes()
        references = re.findall(r'(?:src|href)="(/assets/[^"]+)"', index.text)
        assert any(path.endswith(".js") for path in references)
        assert any(path.endswith(".css") for path in references)
        assets = {}
        for path in references:
            response = anonymous.browser.get(path)
            assert (
                response.is_success
                and response.content == (project / "frontend" / path[1:]).read_bytes()
            )
            assets[path] = hashlib.sha256(response.content).hexdigest()
        failure(anonymous.request("GET", "/business/cases"), 401)
        assert author.get("/session")["workspace_mode"] == "business"
        host.fault = ("PUT", f"/api/finance/cases/{dossier['acr_id']}")
        failure(
            author.request(
                "PUT",
                case_path,
                headers={"x-desk-csrf": author.csrf},
                json={
                    "dossier": dossier,
                    "expected_generation": 0,
                    "request_key": key,
                },
            )
        )
        assert host.fault is None

    with desks("author", "reviewer", "observer") as (author, reviewer, observer):
        intents = author.get("/business/intents")["intents"]
        (intent,) = [item for item in intents if item["request_key"] == key]
        assert intent["state"] == "unknown" and intent["payload"]["dossier"] == dossier
        source = success(author.post(f"/business/intents/{key}/replay"))
        assert source["generation"] == 1
        assessment = success(
            author.post(
                "/business/assessments",
                {
                    "generation": 1,
                    "dossier": dossier,
                    "request_key": "desk-business-submit",
                },
            )
        )
        assessment_path = f"/business/assessments/{assessment['id']}"
        host.drain()
        review = reviewer.get(assessment_path)["review"]
        assert review["packet"]["fields"]["findings"][0]["comparison"]["delta"] == "20.00"
        success(
            reviewer.post(
                f"{assessment_path}/decisions",
                {
                    "packet_digest": review["packet_digest"],
                    "decision": "approve",
                    "reason": REASON,
                    "request_key": "desk-business-approve",
                },
            )
        )
        host.drain()
        reply = success(
            author.post(f"{assessment_path}/consume", {"request_key": "desk-business-consume"})
        )
        handoff = reply["handoff"]
        assert handoff["fields"] == review["packet"]["fields"] and handoff["current"]
        assert author.get(assessment_path)["handoff"] == handoff

        cached = observer.get("/business/assessments")["assessments"]
        assert any(item["id"] == assessment["id"] for item in cached)
        assert observer.get("/business/intents") == {"intents": []}
        prior_grant = host.service.get("finance_grant", "observer", "lab")
        host.service.put("finance_grant", "observer", "lab", {**prior_grant, "divisions": []})
        try:
            assert host.service.get("principal", "observer", "lab")["permissions"] == ["read"]
            for resource in ("/business/assessments", "/business/intents"):
                failure(observer.request("GET", resource), 403, "finance_role_denied")
        finally:
            host.service.put("finance_grant", "observer", "lab", prior_grant)
    return {
        "assets": assets,
        "claim_id": handoff["claim_id"],
        "lost_case_update_replayed_key": key,
        "cached_desk_reads_after_division_revocation": "denied",
    }


def schema_corpus(example: Object) -> dict[str, tuple[str, bool]]:
    def mutate(name: str, value: Any, *path: Any) -> tuple[str, tuple[str, bool]]:
        snapshot = deepcopy(base)
        target: Any = snapshot
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        return name, (json.dumps(snapshot), False)

    base: Object = {"generation": 1, "dossier": authored_dossier(9292)}
    clean = json.dumps(base, separators=(",", ":"))
    nullable = deepcopy(base)
    nullable["dossier"]["changes"][0]["pc1"] = None
    missing = deepcopy(base)
    del missing["dossier"]["changes"][0]["pc1"]
    missing_root = deepcopy(base)
    del missing_root["dossier"]
    changes = ("dossier", "changes", 0)
    return {
        "exact_generated_example": (json.dumps(example), True),
        "authored_valid": (clean, True),
        "required_nullable_money": (json.dumps(nullable), True),
        "missing_money": (json.dumps(missing), False),
        "missing_dossier": (json.dumps(missing_root), False),
        "float_generation": (clean.replace('"generation":1', '"generation":1.0', 1), False),
        "exponent_generation": (clean.replace('"generation":1', '"generation":1e0', 1), False),
        **dict(
            [
                mutate("boolean_generation", True, "generation"),
                mutate("unsafe_generation", 2**53, "generation"),
                mutate("null_dossier", None, "dossier"),
                mutate("unknown_dossier_field", "extra", "dossier", "unexpected"),
                mutate("unknown_document_field", "extra", "dossier", "documents", 0, "unexpected"),
                mutate("unknown_change_field", "extra", *changes, "unexpected"),
                mutate("numeric_money", 120.0, *changes, "requested"),
                mutate("exponent_money_string", "1.2e2", *changes, "requested"),
                mutate("money_precision", "120.0000001", *changes, "requested"),
                mutate("money_leading_zero", "0120.00", *changes, "requested"),
                mutate("null_required_currency", None, *changes, "currency"),
                mutate("wrong_document_text", [], "dossier", "documents", 0, "text"),
                mutate("null_source_timestamp", None, "dossier", "source_as_of"),
                mutate("numeric_source_timestamp", 1794830400, "dossier", "source_as_of"),
                mutate("invalid_effective_date", "2026-02-29", "dossier", "effective_on"),
                mutate("oversized_changes", [base_line()] * 9, "dossier", "changes"),
                mutate(
                    "oversized_documents",
                    [{"id": "DOC-1", "text": "a"}] * 5,
                    "dossier",
                    "documents",
                ),
            ]
        ),
    }


NODE_PROBE = """
import assert from "node:assert/strict";
import { createInterface } from "node:readline";
import { Client, FinanceClient } from "@workflow-studio/client";
import { parseWireJson } from "./node_modules/@workflow-studio/client/dist/canonical.js";
import { bind, manifest } from "./compiled/workflow.js";
const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const read = async () => JSON.parse((await lines.next()).value);
const send = (object) => console.log(JSON.stringify(object));
const test = await read();
let outputVariant = "valid";
let calls = 0;
const client = new Client(async (path, options) => {
  calls++;
  send({ path, method: options.method, headers: options.headers, body: options.body, outputVariant });
  const reply = await read();
  return { status: reply.status, text: async () => reply.body, json: async () => JSON.parse(reply.body) };
});
const bound = bind(client);
const inputs = {};
for (const [name, raw] of Object.entries(test.inputs)) {
  try { bound.validateInputs(parseWireJson(raw)); inputs[name] = true; }
  catch { inputs[name] = false; }
}
assert.equal(calls, 0);
await client.connect();
await client.signInFixture(test.code);
const finance = new FinanceClient(client);
assert.equal((await client.getReleaseContract(manifest.release_id)).release.digest, manifest.release_digest);
assert.equal((await finance.policy()).digest, test.policyDigest);
const source = await finance.updateCase(test.dossier.acr_id, test.dossier, {
  expectedGeneration: 0, requestKey: "typescript-acr-source",
});
assert.equal(source.generation, 1);
const submitted = await bound.submit({ generation: 1, dossier: test.dossier }, {
  requestKey: "typescript-acr-submit",
});
assert.equal((await submitted.inspect()).status, "awaiting_review");
const outputs = {};
for (const variant of test.outputs) {
  outputVariant = variant;
  try {
    const run = await bound.reopen(test.approvedRun).inspect();
    outputs[variant] = true;
    assert.equal(run.result.fields.findings[0].comparison.delta, "5.00");
  } catch {
    outputs[variant] = false;
  }
}
outputVariant = "valid";
const opa = await bound.reopen(test.approvedOpaRun).inspect();
assert.equal(opa.result.fields.findings[0].comparison, null);
assert.equal(opa.result.fields.route.approval_level, null);
const stored = await finance.case(test.dossier.acr_id);
assert.equal(stored.current_run.run_id, submitted.id);
const page = await finance.events(test.dossier.acr_id, { limit: 1 });
assert.equal(page.events.length, 0);
client.close();
send({ report: { inputs, outputs, submittedRun: submitted.id, transportCalls: calls } });
lines.return();
process.stdin.destroy();
"""


def output_mutations() -> dict[str, Callable[[Object], None]]:
    def comparison(run: Object) -> Object:
        return cast(Object, run["result"]["fields"]["findings"][0]["comparison"])

    def wrong_amount_type(run: Object) -> None:
        comparison(run)["requested"] = 105.0

    def omit_amount(run: Object) -> None:
        del comparison(run)["pc1"]

    def add_unexpected_property(run: Object) -> None:
        comparison(run)["internal"] = "unknown"

    def remove_route(run: Object) -> None:
        del run["result"]["fields"]["route"]
        del run["result"]["origins"]["route"]

    def revise_valid_amount(run: Object) -> None:
        comparison(run)["delta"] = "5.01"

    return {
        "numeric_output_money": wrong_amount_type,
        "missing_nested_output_money": omit_amount,
        "extra_nested_output_property": add_unexpected_property,
        "missing_output_route": remove_route,
        "schema_valid_exact_packet_mismatch": revise_valid_amount,
    }


def node_probe(
    host: Harness, project: Path, payload: Object, mutations: dict[str, Callable[[Object], None]]
) -> Object:
    script = project / "probe.mjs"
    script.write_text(NODE_PROBE)
    environment = {"PATH": os.environ["PATH"]}
    with (
        tempfile.TemporaryFile(mode="w+t") as errors,
        subprocess.Popen(
            ["node", str(script)],
            cwd=project,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            bufsize=1,
        ) as process,
        selectors.DefaultSelector() as selector,
    ):
        assert process.stdin is not None and process.stdout is not None
        selector.register(process.stdout, selectors.EVENT_READ)

        def write(value: Object) -> None:
            assert process.stdin is not None
            process.stdin.write(json.dumps(value) + "\n")
            process.stdin.flush()

        write(payload)
        browser = host.browser()
        try:
            for _ in range(80):
                assert selector.select(timeout=20), "TypeScript ASGI exchange timed out."
                line = process.stdout.readline()
                if not line:
                    break
                message = json.loads(line)
                if "report" in message:
                    assert process.wait(timeout=10) == 0
                    return cast(Object, message["report"])
                path, method = message["path"], message["method"]
                assert path.startswith("/api/") and not path.startswith("//")
                response = browser.request(
                    method, path, content=message.get("body"), headers=message["headers"]
                )
                body = response.text
                if method == "POST" and path == "/api/submissions" and response.is_success:
                    host.drain()
                if (variant := message["outputVariant"]) in mutations and re.fullmatch(
                    r"/api/runs/run_[0-9a-f]{24}", path
                ):
                    assert response.is_success
                    altered = cast(Object, response.json())
                    mutations[variant](altered)
                    body = json.dumps(altered)
                write({"status": response.status_code, "body": body})
            errors.seek(0)
            raise AssertionError(f"TypeScript packaged probe failed. {errors.read()[-2500:]}")
        finally:
            if process.poll() is None:
                process.kill()


def verify_schema(
    host: Harness,
    project: Path,
    contract: ReleaseContract,
    generated: Any,
    approved_run: str,
    approved_opa_run: str,
) -> Object:
    corpus = schema_corpus(contract.release.material.spec.example_input)
    bound = generated.bind(host.sdk())
    local_bound = generated.bind(cast(Client, None))
    expected = {name: accept_case for name, (_, accept_case) in corpus.items()}
    python_results = {}
    for name, (raw, _) in corpus.items():
        try:
            local_bound.validate_inputs(json.loads(raw))
        except StudioRequestError:
            python_results[name] = False
        else:
            python_results[name] = True
    assert python_results == expected, python_results

    # Send malformed sets past both generated clients to the authoritative release endpoint.
    # The valid base uses the exact same saved case, independently submitted by TypeScript below.
    browser = host.browser()
    author = Client(browser)
    author.sign_in_fixture(host.codes["author"])
    save_case(host.finance(), authored_dossier(9292), "schema-server-source")
    server = {}
    for index, (name, (raw, accepted)) in enumerate(corpus.items()):
        if accepted:
            continue
        request = (
            '{"release_id":"'
            + contract.release.id
            + '","idempotency_key":"schema-denial-'
            + str(index)
            + '","inputs":'
            + raw
            + "}"
        )
        response = browser.post(
            "/api/submissions",
            content=request,
            headers={"content-type": "application/json", "x-studio-csrf": author.csrf},
        )
        assert response.status_code == 422, (name, response.status_code, response.json())
        server[name] = cast(Object, response.json())["code"]
    assert host.finance().case("ACR-9292")["current_run"] is None
    exact_example = contract.release.material.spec.example_input
    assert local_bound.validate_inputs(exact_example) == exact_example
    assert exact_example["generation"] == 1
    save_case(host.finance(), exact_example["dossier"], "schema-exact-example-source")
    example_run = bound.submit(exact_example, request_key="schema-exact-example-submit")
    host.drain()
    assert example_run.inspect().status == "awaiting_review"

    assert (
        bound.reopen(approved_opa_run).inspect().result.fields["findings"][0]["comparison"] is None
    )
    mutations = output_mutations()
    assert (
        bound.reopen(approved_run).inspect().result.fields["findings"][0]["comparison"]["delta"]
        == "5.00"
    )
    expected_outputs = {"valid": True, **dict.fromkeys(mutations, False)}
    for mutate in mutations.values():
        host.alter_run = mutate
        try:
            sdk_denial(lambda: bound.reopen(approved_run).inspect())
        finally:
            host.alter_run = None

    observed = node_probe(
        host,
        project,
        {
            "inputs": {name: raw for name, (raw, _) in corpus.items()},
            "outputs": list(expected_outputs),
            "code": host.codes["author"],
            "policyDigest": host.finance().policy()["digest"],
            "approvedRun": approved_run,
            "approvedOpaRun": approved_opa_run,
            "dossier": authored_dossier(9293),
        },
        mutations,
    )
    assert observed["inputs"] == expected and observed["outputs"] == expected_outputs, observed
    return {
        "python_and_typescript_input_parity": expected,
        "server_invalid_inputs": server,
        "python_and_typescript_output_parity": expected_outputs,
        "validation_transport_calls": 0,
        "typescript_executed_generated_submit": observed["submittedRun"],
        "typescript_transport_calls": observed["transportCalls"],
        "legitimate_null_output_comparison": "accepted_by_both",
        "exact_generated_example_run": example_run.id,
    }


def verify_roles(host: Harness, bound: Any) -> Object:
    dossier = authored_dossier(9301)
    acr = dossier["acr_id"]
    author = host.finance()
    save_case(author, dossier, "roles-source")
    supervisor = host.finance("supervisor")
    observer = host.finance("observer")
    roles = {role["subject"]: role["role"] for role in supervisor.policy()["roles"]}
    assert roles["author"] == "specialist" and roles["reviewer"] == "independent_coe"
    assert roles["observer"] == "controls_observer" and roles["supervisor"] == "supervisor"
    for role in ("author", "reviewer", "observer"):
        client = host.finance(role)
        denial = sdk_denial(
            partial(
                client.assign, acr, "author", expected_generation=1, request_key=f"{role}-assign"
            )
        )
        assert denial.status_code == 403
    wrong_division = authored_dossier(9302, division="OUTSIDE")
    sdk_denial(
        lambda: save_case(author, wrong_division, "rights-wrong-division"), "finance_role_denied"
    )
    denied = sdk_denial(lambda: host.finance("outsider").case(acr))
    assert denied.status_code == 404
    assigned = supervisor.assign(
        acr, "author", expected_generation=1, request_key="roles-super-assignment"
    )
    assert assigned["assignment"]["assignee"] == "author"
    assert assigned["assignment"]["assigned_by"] == "supervisor"
    assert observer.case(acr)["assignment"] == assigned["assignment"]
    host.time = timestamp(12)
    try:
        reassigned = supervisor.assign(
            acr, "supervisor", expected_generation=1, request_key="roles-super-reassignment"
        )
        history = reassigned["assignment_history"]
        assert [item["assignee"] for item in history] == ["supervisor", "author"]
        assert [item["assigned_at"] for item in history] == [timestamp(12), timestamp()]
        assert all(item["assigned_by"] == "supervisor" for item in history)
        assert observer.case(acr)["assignment_history"] == history
    finally:
        host.time = timestamp()
    sdk_denial(
        lambda: supervisor.assign(
            acr, "observer", expected_generation=1, request_key="roles-bad-assignee"
        )
    )

    identity = host.service.get("principal", "supervisor", "lab")
    host.service.put(
        "principal",
        "supervisor",
        "lab",
        {
            **identity,
            "permissions": [
                grant for grant in identity["permissions"] if grant != "finance_assign"
            ],
        },
    )
    try:
        assert (
            sdk_denial(
                lambda: supervisor.assign(
                    acr, "author", expected_generation=1, request_key="roles-revoked-assign"
                )
            ).status_code
            == 403
        )
    finally:
        host.service.put("principal", "supervisor", "lab", identity)
    host.time = timestamp(127)
    try:
        snapshot = observer.case(acr)
        assert (
            snapshot["age_seconds"] == 127
            and snapshot["sla"] == snapshot["risk"] == "not_configured"
        )
    finally:
        host.time = timestamp()

    run, review = pending(host, bound, dossier, 1, "roles-approve-submit")
    accept(host, run, review, "roles-first")
    rejected, next_review = pending(host, bound, dossier, 1, "roles-reject-submit")
    host.sdk("reviewer").decide_review(
        next_review.packet.id, decision(next_review, "roles-other-reject", "reject")
    )
    host.drain()
    summary = observer.case(acr)
    assert summary["current_run"]["run_id"] == rejected.id
    assert summary["current_run"]["status"] == "rejected"
    assert summary["current_disposition"]["run_id"] == run.id
    assert summary["current_disposition"]["current"]
    return {
        "eligible_assignment": assigned["assignment"]["assignee"],
        "assignment_history": history,
        "role_grant_revocation": "denied",
        "simulated_age_seconds": 127,
        "sla_and_risk": snapshot["sla"],
        "case_and_assessment_lifecycles": "separately_verified",
    }


def event(sequence: int, revision: int, status: str, *, seconds: int = -60) -> Object:
    return {
        "event_id": f"verification-event-{sequence}",
        "sequence": sequence,
        "revision": revision,
        "status": status,
        "source_time": timestamp(seconds + sequence),
    }


def verify_events(host: Harness, generated: Any) -> Object:
    finance = host.finance()
    bound = generated.bind(host.sdk())
    bad = authored_dossier(9310, base_line(requested="105.00"))
    acr = bad["acr_id"]
    save_case(finance, bad, "events-return-source")
    returned, return_review = pending(host, bound, bad, 1, "events-return-submit")
    accept(host, returned, return_review, "events-return")

    def append(sequence: int, revision: int, status: str, *, key: str | None = None) -> Object:
        return cast(
            Object,
            finance.append_event(
                acr,
                event(sequence, revision, status),
                request_key=key or f"event-{sequence}-request",
            ),
        )

    first = append(1, 1, "correction_requested")
    assert first["source_time"] == timestamp(-59) and first["received_at"] == host.time
    assert append(1, 1, "correction_requested") == first
    assert append(1, 1, "correction_requested", key="event-duplicate-replay") == first
    sdk_denial(
        lambda: append(1, 1, "submitted", key="event-conflicting-payload"), "finance_event_conflict"
    )
    sdk_denial(lambda: append(3, 1, "corrected"), "finance_event_gap")
    sdk_denial(
        lambda: host.finance("observer").append_event(
            acr, event(2, 1, "corrected"), request_key="event-observer-denied"
        )
    )
    assert finance.case(acr)["downstream"]["sequence"] == 1
    old = finance.events(acr, limit=1)
    assert [item["sequence"] for item in old["events"]] == [1]
    cursor = old["next_cursor"]
    assert cursor

    corrected = authored_dossier(9310, revision=2)
    changed = save_case(finance, corrected, "events-corrected-source", 1)
    historical_event = {**first, "current": False}
    assert changed["generation"] == 2 and changed["downstream"] == historical_event
    assert append(1, 1, "correction_requested") == historical_event
    sdk_denial(lambda: append(2, 1, "corrected"), "finance_event_revision")
    assert append(2, 2, "corrected")["current"] is True
    handle, review = pending(host, bound, corrected, 2, "events-corrected-submit")
    accept(host, handle, review, "events-corrected")
    host.fault = ("POST", f"/api/finance/cases/{acr}/events")
    uncertain = sdk_denial(lambda: append(3, 2, "submitted"), "transport_error")
    assert uncertain.outcome == "unknown" and uncertain.request_key == "event-3-request"
    host.restart()
    finance = host.finance()
    assert append(3, 2, "submitted")["sequence"] == 3
    sdk_denial(
        lambda: append(2, 1, "corrected", key="old-revision-after-new"), "finance_event_conflict"
    )
    assert append(4, 2, "approved")["status"] == "approved"
    for label, offset in (("later-than-receipt", 0), ("earlier-than-prior", -200)):
        sdk_denial(
            partial(
                finance.append_event,
                acr,
                event(5, 2, "posting_pending", seconds=offset),
                request_key=f"event-{label}",
            ),
            "finance_event_time",
        )
    assert append(5, 2, "posting_pending")["status"] == "posting_pending"
    unknown = append(6, 2, "posting_unknown")
    assert unknown["status"] == "posting_unknown"
    assert finance.case(acr)["downstream"]["status"] == "posting_unknown"
    failed = append(7, 2, "posting_failed")
    assert failed["status"] == "posting_failed"
    sdk_denial(lambda: append(8, 2, "posting_succeeded"), "finance_event_transition")
    assert finance.case(acr)["downstream"]["status"] == "posting_failed"

    recovered: list[int] = []
    while len(recovered) < 6:
        page = finance.events(acr, cursor=cursor, limit=2)
        recovered.extend(item["sequence"] for item in page["events"])
        cursor = page["next_cursor"]
        assert cursor
    assert recovered == list(range(2, 8))
    assert finance.events(acr, cursor=cursor)["events"] == []

    success_case = authored_dossier(9312)
    success_acr = success_case["acr_id"]
    save_case(finance, success_case, "events-success-source")
    bound = generated.bind(host.sdk())
    handle, review = pending(host, bound, success_case, 1, "events-success-submit")
    accept(host, handle, review, "events-success")
    sdk_denial(lambda: finance.events(success_acr, cursor=cursor), "invalid_cursor")
    for sequence, status in enumerate(("submitted", "approved", "posting_succeeded"), start=1):
        reported = finance.append_event(
            success_acr, event(sequence, 1, status), request_key=f"event-success-{sequence}"
        )
        assert reported["status"] == status
    assert finance.case(success_acr)["downstream"]["status"] == "posting_succeeded"
    return {
        "ordered_sequences_after_reconnect": recovered,
        "original_event_after_material_change": historical_event,
        "retained_status_after_unknown": failed["status"],
        "independently_reported_success": "posting_succeeded",
        "unknown_acknowledgement_replayed_key": uncertain.request_key,
    }


def verify_event_retention(host: Harness, generated: Any) -> Object:
    """Build a real retained stream through legal case corrections and return claims."""
    finance = host.finance()
    bound = generated.bind(host.sdk())
    acr = "ACR-9311"
    key = "retention-review"
    for revision in range(1, 53):
        dossier = authored_dossier(9311, base_line(requested="105.00"), revision=revision)
        save_case(finance, dossier, f"retention-source-{revision}", revision - 1)
        if revision > 1:
            sequence = revision * 2 - 2
            finance.append_event(
                acr,
                event(sequence, revision, "corrected", seconds=-200),
                request_key=f"retention-event-{sequence}",
            )
        handle, review = pending(host, bound, dossier, revision, f"retention-submit-{revision}")
        accept(host, handle, review, f"{key}-{revision}")
        sequence = revision * 2 - 1
        finance.append_event(
            acr,
            event(sequence, revision, "correction_requested", seconds=-200),
            request_key=f"retention-event-{sequence}",
        )
        if revision == 1:
            old_cursor = finance.events(acr, limit=1)["next_cursor"]
            assert old_cursor
    error = sdk_denial(lambda: finance.events(acr, cursor=old_cursor), "finance_cursor_expired")
    assert error.status_code == 410
    reconciled = finance.case(acr)["downstream"]
    page = finance.events(acr, limit=100)
    assert page["snapshot"] == reconciled
    assert reconciled["sequence"] == 103 and reconciled["revision"] == 52
    assert [item["sequence"] for item in page["events"]] == list(range(4, 104))
    return {"most_recent_sequence": 103, "first_retained_sequence": 4, "expired_cursor": 410}


def legacy_seed(project: Path, directory: Path) -> Object:
    installed = installed_versions()
    db = directory / "legacy-studio.sqlite"
    shutil.copyfile(project / "seed/studio.sqlite", db)
    studio = Studio(db)
    host = StudioHarness(studio)
    try:
        journey = Journey(project, directory, host)
        assets = journey.check_frontend_assets()
        with journey.desks("author") as (author,):
            path, review = journey.pending(author, "continue", "legacy-to-business-verification")
            run_id = author.get(path)["run_id"]
        report = {
            "installed_packages": installed,
            "pending_run": run_id,
            "pending_review": review["packet"]["id"],
            "release_id": journey.contract.release.id,
            "compiled_assets_served": assets,
        }
        (directory / "legacy-state.json").write_text(json.dumps(report))
        return report
    finally:
        host.close()
        studio.close()


def verify_coexistence(project: Path, legacy: Path, directory: Path) -> Object:
    old = package_contract(legacy)
    current = package_contract(project)
    status = compare_releases(old, current)
    assert status.status == "breaking"
    assert [change.code for change in status.changes] == ["workflow_identity_changed"]
    assert old.release.workflow_id == LEGACY and current.release.workflow_id == WORKFLOW

    state = json.loads((directory / "legacy-state.json").read_bytes())
    host = Harness(directory / "legacy-studio.sqlite")
    host.time = datetime.now(CLOCK.tzinfo).isoformat()
    try:
        loader = load_packaged_host(project)
        try:
            loader.load_application(
                project,
                project / "generated",
                directory / "desk.sqlite",
                "http://testserver",
                client_factory=host.upstream,
                workspace_mode="business",
                adopt_release=True,
                acknowledge_behavior_change=True,
            )
        except ValueError as error:
            assert "separate desk database" in str(error)
        else:
            raise AssertionError("Business mode accepted the established legacy store.")
        author = host.sdk()
        assert author.get_release_contract(old.release.id).dumps() == old.dumps()
        legacy_bound = generated_python(legacy, old, verify=False).bind(author)
        old_handle = legacy_bound.reopen(state["pending_run"])
        assert old_handle.inspect().status == "awaiting_review"

        bundle = WorkflowBundle.load((project / "workflow.bundle.json").read_bytes())
        draft = author.import_bundle(bundle)
        for operation in bundle.content.operations:
            author.approve(operation.id)
        fresh_release = author.publish(WORKFLOW, draft["revision"])
        assert fresh_release["digest"] == current.release.digest
        assert fresh_release["id"] != old.release.id
        assert author.get_release_contract(old.release.id).dumps() == old.dumps()

        # Publishing a new software release by itself leaves material source eligibility intact.
        dossier = authored_dossier(9331, source_as_of=host.time)
        finance = host.finance()
        save_case(finance, dossier, "coexist-business-source")
        business_run = author.submit_run(
            fresh_release["id"],
            {"generation": 1, "dossier": dossier},
            "coexist-business-submit",
        )
        host.drain()
        awaiting = author.get_run(business_run.id)
        assert awaiting.status == "awaiting_review" and awaiting.approval
        spec = deepcopy(draft["spec"])
        spec["description"] = "Display-only documentation change in a test release."
        revised = author.save(spec, draft["revision"])
        presentation = author.publish(WORKFLOW, revised["revision"])
        assert presentation["id"] != fresh_release["id"]
        assert presentation["version"] == fresh_release["version"] + 1
        snapshot = finance.case(dossier["acr_id"])
        assert snapshot["generation"] == 1 and snapshot["current_run"]["run_id"] == business_run.id

        reviewer = host.sdk("reviewer")
        business_review = reviewer.get_review(awaiting.approval.review_id)
        reviewer.decide_review(
            business_review.packet.id, decision(business_review, "coexist-business-decision")
        )
        host.drain()
        assert finance.consume(business_run.id, request_key="coexist-business-consume")["current"]
        old_review = reviewer.get_review(state["pending_review"])
        reviewer.decide_review(old_review.packet.id, decision(old_review, "retained-legacy-review"))
        host.drain()
        historical = old_handle.observe(timeout=1)
        assert historical.approved and historical.fields["recommendation"] == "continue"
        assert historical.run.release_id == old.release.id
        return {
            "legacy_release_id": old.release.id,
            "business_release_id_colocated": fresh_release["id"],
            "legacy_run_completed_on_original_release": historical.run.id,
            "identity_change": status.status,
            "business_pending_eligible_after_software_publication": business_run.id,
            "legacy_store_refused_business_adoption": True,
        }
    finally:
        host.close()


def business_journey(project: Path, legacy: Path, directory: Path, ts_project: Path) -> Object:
    installed = installed_versions()
    contract = package_contract(project)
    assert contract.release.workflow_id == WORKFLOW
    generated = generated_python(project, contract)
    assert (project / "generated/workflow.ts").read_bytes() == generate_client(
        contract, "typescript"
    ).encode()
    studio_db = directory / "business-studio.sqlite"
    shutil.copyfile(project / "seed/studio.sqlite", studio_db)
    host = Harness(studio_db)
    try:
        author = host.sdk()
        assert author.get_release_contract(contract.release.id).dumps() == contract.dumps()
        bound = generated.bind(author)
        approved_run, changed, fields = verify_cases(host, bound)
        comparisons, opa_approved_run = verify_comparisons(host, bound)
        boundaries = verify_source_boundaries(host, bound)
        supersession = verify_supersession(host, generated)
        review = verify_review(host, bound)
        recovery_claim = verify_recovery(host, generated)
        desk = verify_desk(host, project, directory)
        schema = verify_schema(
            host, ts_project, contract, generated, approved_run, opa_approved_run
        )
        events = {
            **verify_events(host, generated),
            "retention": verify_event_retention(host, generated),
        }
        roles = verify_roles(host, generated.bind(host.sdk()))
        return {
            "installed_packages": installed,
            "F01": fields,
            "F02": {
                "same_acr_mutation_requested": changed["changes"][0]["requested"],
                "approved_return_run": approved_run,
                "assessment_rejection": "no_published_result_or_claim",
                "old_case_acknowledgement_disposition": "historical",
            },
            "F03_and_decimal_boundary": comparisons,
            "F04_and_F05": boundaries,
            "F06": supersession,
            "F07": review,
            "F08": {"recovered_claim_id": recovery_claim, "desk": desk},
            "F09": verify_coexistence(project, legacy, directory),
            "F10": events,
            "F11": roles,
            "F12": {
                "compiled_assets_sha256": desk["assets"],
                "human_timing_and_finance_acceptance": "unmeasured",
            },
            "schema": schema,
        }
    finally:
        host.close()


def main() -> None:
    mode, project_arg, legacy_arg, directory_arg, ts_arg = sys.argv[1:]
    project, legacy, directory, ts_project = map(
        Path, (project_arg, legacy_arg, directory_arg, ts_arg)
    )
    result = (
        legacy_seed(legacy, directory)
        if mode == "legacy"
        else business_journey(project, legacy, directory, ts_project)
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
