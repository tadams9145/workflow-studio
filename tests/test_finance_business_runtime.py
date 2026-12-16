"""Exercise Studio's business authority through the public SDK."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest, FinanceClient, StudioRequestError
from workflow_studio_sdk.contracts import digest
from workflow_studio_sdk.reviews import ReviewRecord
from workflow_studio_server import finance, finance_domain
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied
from workflow_studio_server.developer import run_bundle_tests
from workflow_studio_server.finance_models import CaseUpdate
from workflow_studio_server.runtime import Studio

from examples.finance_review.business import install, make_bundle
from studio_tests.security_fixtures import install_fixture, publish_active

TIME = "2026-11-16T12:00:00Z"


@contextmanager
def workspace(path: Path) -> Iterator[tuple[Studio, dict[str, Client]]]:
    identities = {
        f"local-{subject}-test-access-code": (team, subject)
        for team, subject in (
            ("lab", "author"),
            ("lab", "reviewer"),
            ("lab", "supervisor"),
            ("lab", "observer"),
        )
    }
    identities["another-team-test-access-code"] = ("other", "author")
    studio = Studio(path)
    studio.clock = lambda: TIME
    try:
        app = create_app(studio, fixture_access=identities)
        with ExitStack() as stack:
            clients = {}
            for code, (team, subject) in identities.items():
                client = Client(stack.enter_context(TestClient(app)))
                client.sign_in_fixture(code)
                clients[subject if team == "lab" else "other"] = client
            yield studio, clients
    finally:
        studio.close()


def changed(dossier: dict[str, Any], requested: str, revision: int = 1) -> dict[str, Any]:
    replacement = finance_domain.example_dossier(dossier["source_as_of"])
    replacement["revision"] = revision
    replacement["changes"][0]["requested"] = requested
    replacement["documents"][0]["text"] = (
        replacement["documents"][0]["text"]
        .replace("|120.00|", f"|{requested}|")
        .replace("|ACR-5101|1|", f"|ACR-5101|{revision}|")
    )
    return replacement


def begin(
    studio: Studio,
    clients: dict[str, Client],
    dossier: dict[str, Any],
    release: str,
    key: str,
    generation: int = 1,
) -> ReviewRecord:
    run = clients["author"].submit_run(release, {"generation": generation, "dossier": dossier}, key)
    assert studio.work_next()
    pending = clients["author"].get_run(run.id)
    assert pending.status == "awaiting_review", pending
    assert pending.approval is not None
    return clients["reviewer"].get_review(pending.approval.review_id)


def decision(
    record: ReviewRecord, outcome: Literal["approve", "reject"] = "approve"
) -> DecisionRequest:
    return DecisionRequest(
        packet_digest=record.packet_digest,
        decision=outcome,
        reason="Checked the exact fictional price change.",
        idempotency_key="decision-" + record.packet.id,
    )


@pytest.mark.parametrize(
    ("requested", "decision_outcome", "recommendation"),
    [
        ("120.00", "approve", "continue"),
        ("105.00", "approve", "return"),
        ("120.00", "reject", "continue"),
    ],
)
def test_published_result_and_claim_match_exact_review(
    tmp_path: Path,
    requested: str,
    decision_outcome: Literal["approve", "reject"],
    recommendation: str,
) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        author = clients["author"]
        business = FinanceClient(author)
        release = install_fixture(install, author)["id"]
        dossier = changed(finance_domain.example_dossier(TIME), requested)
        case = business.update_case(
            dossier["acr_id"], dossier, expected_generation=0, request_key="source-0001"
        )
        assert case["current_run"] is None and case["source_fresh"]
        assert business.cases()["cases"][0]["current_run"] is None
        assert author.history() == []
        review = begin(studio, clients, dossier, release, "submit-0001")
        assert review.packet.fields["recommendation"] == recommendation
        clients["reviewer"].decide_review(review.packet.id, decision(review, decision_outcome))
        assert studio.work_next()
        run = author.get_run(review.packet.run_id)
        if decision_outcome == "reject":
            assert run.status == "rejected" and run.result is None
            with pytest.raises(StudioRequestError) as error:
                business.consume(run.id, request_key="consume-0001")
            assert error.value.code == "finance_claim_unavailable"
            return
        assert run.result is not None and run.result.fields == review.packet.fields
        handoff = business.consume(run.id, request_key="consume-0001")
        assert handoff["current"] and handoff["packet_digest"] == review.packet_digest
        assert handoff["result_digest"] == digest(run.result.fields)
        assert handoff["fields"] == review.packet.fields
        assert business.consume(run.id, request_key="consume-0002") == handoff
        assert business.case(dossier["acr_id"])["current_disposition"]["current"]


def test_material_update_blocks_direct_review_and_preserves_exact_replay(tmp_path: Path) -> None:
    path = tmp_path / "studio.sqlite"
    with workspace(path) as (studio, clients):
        business = FinanceClient(clients["author"])
        release = install_fixture(install, clients["author"])["id"]
        dossier = finance_domain.example_dossier(TIME)
        acr = dossier["acr_id"]
        original = business.update_case(
            acr, dossier, expected_generation=0, request_key="source-0001"
        )
        first = begin(studio, clients, dossier, release, "submit-0001")
        request = decision(first)
        decided = clients["reviewer"].decide_review(first.packet.id, request)
        assert studio.work_next()
        claim = business.consume(first.packet.run_id, request_key="consume-0001")
        second = begin(studio, clients, dossier, release, "submit-0002")
        assert business.case(acr)["current_disposition"]["run_id"] == first.packet.run_id
        revised = changed(dossier, "105.00")
        second_source = business.update_case(
            acr,
            revised,
            expected_generation=1,
            request_key="source-0002",
            reason="Verified price changed.",
        )
        assert second_source["generation"] == 2
        assert second_source["current_run"] is second_source["current_disposition"] is None
        with pytest.raises(StudioRequestError) as stale_review:
            clients["reviewer"].decide_review(second.packet.id, decision(second))
        assert stale_review.value.code == "finance_case_superseded"
        with pytest.raises(StudioRequestError) as stale_consumption:
            business.consume(first.packet.run_id, request_key="consume-new")
        assert stale_consumption.value.code == "finance_case_superseded"
    with workspace(path) as (_studio, clients):
        business = FinanceClient(clients["author"])
        assert (
            business.update_case(acr, dossier, expected_generation=0, request_key="source-0001")
            == original
        )
        assert business.case(acr)["generation"] == 2
        assert clients["reviewer"].decide_review(first.packet.id, request) == decided
        assert business.consume(first.packet.run_id, request_key="consume-0001") == {
            **claim,
            "current": False,
        }
        replay = clients["author"].submit_run(
            release, {"generation": 1, "dossier": dossier}, "submit-0001"
        )
        assert replay.id == first.packet.run_id and replay.status == "completed"
        with pytest.raises(StudioRequestError) as stale_submission:
            clients["author"].submit_run(
                release, {"generation": 1, "dossier": dossier}, "submit-new-1"
            )
        assert stale_submission.value.code == "finance_case_superseded"


def test_case_change_in_publish_commit_window_prevents_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        business = FinanceClient(clients["author"])
        release = install_fixture(install, clients["author"])["id"]
        dossier = finance_domain.example_dossier(TIME)
        acr = dossier["acr_id"]
        business.update_case(acr, dossier, expected_generation=0, request_key="source-0001")
        review = begin(studio, clients, dossier, release, "submit-0001")
        clients["reviewer"].decide_review(review.packet.id, decision(review))

        def invalidate(stage: str, run_id: str, node_id: str = "") -> None:
            if (stage, run_id, node_id) == ("before_commit", review.packet.run_id, "publish"):
                finance.update_case(
                    studio,
                    "lab",
                    "author",
                    acr,
                    CaseUpdate(
                        dossier=changed(dossier, "105.00"),
                        expected_generation=1,
                        request_key="racing-source-update",
                        reason="Source changed.",
                    ),
                )

        monkeypatch.setattr(studio, "_boundary", invalidate)
        assert studio.work_next()
        stopped = clients["author"].get_run(review.packet.run_id)
        assert stopped.reason is not None and stopped.reason.code == "finance_case_superseded"
        assert stopped.result is None and "publish" not in stopped.receipts
        assert business.case(acr)["current_disposition"] is None


@pytest.mark.parametrize(
    ("age", "coverage", "expected"),
    [(1801, True, "stale_source"), (-1, True, "future_source"), (0, False, "incomplete_source")],
)
def test_source_time_and_coverage_are_checked_before_admission(
    tmp_path: Path, age: int, coverage: bool, expected: str
) -> None:
    with workspace(tmp_path / "studio.sqlite") as (_studio, clients):
        author = clients["author"]
        release = install_fixture(install, author)["id"]
        dossier = finance_domain.example_dossier(
            (datetime.fromisoformat(TIME) - timedelta(seconds=age)).isoformat()
        )
        dossier["coverage_complete"] = coverage
        saved = FinanceClient(author).update_case(
            dossier["acr_id"], dossier, expected_generation=0, request_key="source-0001"
        )
        assert not saved["source_fresh"]
        with pytest.raises(StudioRequestError) as error:
            author.submit_run(release, {"generation": 1, "dossier": dossier}, "submit-0001")
        assert error.value.code == expected
        assert author.history() == []


def test_source_cutoff_and_wrong_role_on_direct_decision(tmp_path: Path) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        business = FinanceClient(clients["author"])
        release = install_fixture(install, clients["author"])["id"]
        source = (datetime.fromisoformat(TIME) - timedelta(seconds=1800)).isoformat()
        dossier = finance_domain.example_dossier(source)
        business.update_case(
            dossier["acr_id"], dossier, expected_generation=0, request_key="source-0001"
        )
        review = begin(studio, clients, dossier, release, "submit-0001")
        studio.put(
            "principal",
            "supervisor",
            "lab",
            {"enabled": True, "permissions": ["read", "review", "submit"]},
        )
        with pytest.raises(StudioRequestError) as role_error:
            clients["supervisor"].decide_review(review.packet.id, decision(review))
        assert role_error.value.code == "finance_role_denied"
        studio.clock = lambda: "2026-11-16T12:00:00.000001Z"
        with pytest.raises(StudioRequestError) as stale_error:
            clients["reviewer"].decide_review(review.packet.id, decision(review))
        assert stale_error.value.code == "stale_source"


def test_compare_and_set_writes_and_team_scope(tmp_path: Path) -> None:
    with workspace(tmp_path / "studio.sqlite") as (_studio, clients):
        dossier = finance_domain.example_dossier(TIME)
        acr = dossier["acr_id"]
        business = FinanceClient(clients["author"])
        original = business.update_case(
            acr, dossier, expected_generation=0, request_key="source-0001"
        )
        with pytest.raises(StudioRequestError) as denied:
            FinanceClient(clients["other"]).case(acr)
        assert denied.value.status_code == 404
        repeated = business.update_case(
            acr, dossier, expected_generation=1, request_key="source-repeat"
        )
        assert original == repeated

        def replace(actor: str, amount: str) -> int | str | None:
            try:
                return int(
                    FinanceClient(clients[actor]).update_case(
                        acr,
                        changed(dossier, amount),
                        expected_generation=1,
                        request_key=f"source-0002-{actor}",
                        reason="Reconciled a new price.",
                    )["generation"]
                )
            except StudioRequestError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(replace, "author", "110.00")
            second = pool.submit(replace, "supervisor", "105.00")
            assert {first.result(), second.result()} == {2, "finance_case_conflict"}


def test_pinned_operation_workflow_and_artifact_refuse_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        author = clients["author"]
        bundle = make_bundle()
        release = install_fixture(install, author)
        renamed = bundle.content.workflow.model_copy(update={"id": "unsafe-acr-copy"})
        copy = studio.save("lab", renamed, 0)
        with pytest.raises(Denied) as mismatch:
            publish_active(studio, "lab", renamed.id, copy["revision"])
        assert mismatch.value.code == "finance_release_untrusted"
        assess = next(
            op for op in bundle.content.operations if op.id == finance_domain.ASSESS_OPERATION
        )
        with pytest.raises(Denied) as operation_mismatch:
            studio.register("other", assess.model_copy(update={"label": "Changed operation"}))
        assert operation_mismatch.value.code == "finance_release_untrusted"
        dossier = finance_domain.example_dossier(TIME)
        FinanceClient(author).update_case(
            dossier["acr_id"], dossier, expected_generation=0, request_key="source-0001"
        )
        monkeypatch.setattr(finance_domain, "EVALUATOR_DIGEST", "0" * 64)
        with pytest.raises(StudioRequestError) as drift:
            author.submit_run(release["id"], {"generation": 1, "dossier": dossier}, "submit-0001")
        assert drift.value.code == "finance_release_untrusted"


def test_offline_bundle_rehearsal_registers_each_business_scenario() -> None:
    report = run_bundle_tests(make_bundle())
    assert report["passed"], report
    assert report["case_count"] == 4
