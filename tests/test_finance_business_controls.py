"""Test ordered downstream reports and current fixture authority through public APIs."""

from pathlib import Path
from typing import Any

import pytest
from test_finance_business_runtime import TIME, begin, changed, decision, workspace
from workflow_studio_sdk import Client, FinanceClient, StudioRequestError
from workflow_studio_server import finance_domain, finance_events
from workflow_studio_server.runtime import Studio

from examples.finance_review.business import install
from studio_tests.security_fixtures import install_fixture


def event(
    sequence: int, status: str, *, revision: int = 1, source_time: str = TIME
) -> dict[str, Any]:
    return {
        "event_id": f"source-event-{sequence}",
        "sequence": sequence,
        "revision": revision,
        "status": status,
        "source_time": source_time,
    }


def publish_and_claim(
    studio: Studio,
    clients: dict[str, Client],
    dossier: dict[str, Any],
    release: str,
    generation: int = 1,
) -> dict[str, Any]:
    packet = begin(studio, clients, dossier, release, f"submit-000{generation}", generation)
    clients["reviewer"].decide_review(packet.packet.id, decision(packet))
    assert studio.work_next()
    return FinanceClient(clients["author"]).consume(
        packet.packet.run_id, request_key=f"claim-000{generation}"
    )


def test_return_corrected_reassessment_route_and_external_report(tmp_path: Path) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        business = FinanceClient(clients["author"])
        release = install_fixture(install, clients["author"])["id"]
        source = finance_domain.example_dossier(TIME)
        returned = changed(source, "105.00")
        acr = returned["acr_id"]
        business.update_case(acr, returned, expected_generation=0, request_key="source-0001")
        with pytest.raises(StudioRequestError) as unclaimed:
            business.append_event(acr, event(1, "correction_requested"), request_key="event-0001")
        assert unclaimed.value.code == "finance_event_transition"
        claim = publish_and_claim(studio, clients, returned, release)
        assert claim["recommendation"] == "return"
        business.append_event(acr, event(1, "correction_requested"), request_key="event-0001")
        with pytest.raises(StudioRequestError) as revision:
            business.append_event(acr, event(2, "corrected"), request_key="event-0002")
        assert revision.value.code == "finance_event_revision"

        corrected = changed(source, "130.00", revision=2)
        business.update_case(
            acr,
            corrected,
            expected_generation=1,
            request_key="source-0002",
            reason="Corrected the requested price in the supplied source.",
        )
        assert business.case(acr)["current_disposition"] is None
        business.append_event(acr, event(2, "corrected", revision=2), request_key="event-0002")
        routed = publish_and_claim(studio, clients, corrected, release, generation=2)
        assert routed["recommendation"] == "continue"
        statuses = ["submitted", "approved", "posting_pending", "posting_unknown", "posting_failed"]
        for sequence, status in enumerate(statuses, 3):
            acknowledgement = business.append_event(
                acr, event(sequence, status, revision=2), request_key=f"event-000{sequence}"
            )
            assert acknowledgement["status"] == status
        with pytest.raises(StudioRequestError) as terminal:
            business.append_event(
                acr, event(8, "posting_succeeded", revision=2), request_key="event-0008"
            )
        assert terminal.value.code == "finance_event_transition"
        observer = FinanceClient(clients["observer"])
        # The observer follows the downstream state from the case list; the case's own
        # dossier is request content it may not open (06-SPECS.md section 14).
        [listed] = [row for row in observer.cases()["cases"] if row["acr_id"] == acr]
        assert listed["downstream"]["status"] == "posting_failed"
        with pytest.raises(StudioRequestError) as withheld:
            observer.case(acr)
        assert withheld.value.status_code == 403
        assert len(observer.events(acr)["events"]) == 7


def test_event_replay_cursor_expiry_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "studio.sqlite"
    monkeypatch.setattr(finance_events, "MAX_DOWNSTREAM_EVENTS", 2)
    with workspace(path) as (studio, clients):
        business = FinanceClient(clients["author"])
        release = install_fixture(install, clients["author"])["id"]
        dossier = finance_domain.example_dossier(TIME)
        acr = dossier["acr_id"]
        business.update_case(acr, dossier, expected_generation=0, request_key="source-0001")
        publish_and_claim(studio, clients, dossier, release)
        first = business.append_event(acr, event(1, "submitted"), request_key="event-0001")
        cursor = business.events(acr, limit=1)["next_cursor"]
        business.append_event(acr, event(2, "approved"), request_key="event-0002")
        following = business.events(acr, cursor=cursor)
        assert [record["sequence"] for record in following["events"]] == [2]
        with pytest.raises(StudioRequestError) as conflict:
            business.append_event(acr, event(1, "rejected"), request_key="event-conflict")
        assert conflict.value.code == "finance_event_conflict"
    with workspace(path) as (_studio, clients):
        business = FinanceClient(clients["author"])
        assert business.events(acr, cursor=following["next_cursor"])["events"] == []
        business.append_event(acr, event(3, "posting_unknown"), request_key="event-0003")
        business.append_event(acr, event(4, "posting_succeeded"), request_key="event-0004")
        with pytest.raises(StudioRequestError) as expired:
            business.events(acr, cursor=cursor)
        assert expired.value.status_code == 410 and expired.value.code == "finance_cursor_expired"
        snapshot = business.case(acr)["downstream"]
        retained = business.events(acr)
        assert [record["sequence"] for record in retained["events"]] == [3, 4]
        assert retained["snapshot"] == snapshot
        historical = {**first, "current": False}
        assert (
            business.append_event(acr, event(1, "submitted"), request_key="event-0001")
            == historical
        )
        assert (
            business.append_event(acr, event(1, "submitted"), request_key="event-replay")
            == historical
        )
        assert business.events(acr) == retained
        other_case = finance_domain.example_dossier(TIME)
        other_case["acr_id"] = "ACR-9999"
        business.update_case(
            "ACR-9999", other_case, expected_generation=0, request_key="other-case"
        )
        with pytest.raises(StudioRequestError) as scope:
            business.events("ACR-9999", cursor=retained["next_cursor"])
        assert scope.value.code == "invalid_cursor"


def test_event_rejects_gap_revision_time_and_viewer_write(tmp_path: Path) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        business = FinanceClient(clients["author"])
        release = install_fixture(install, clients["author"])["id"]
        dossier = finance_domain.example_dossier(TIME)
        acr = dossier["acr_id"]
        business.update_case(acr, dossier, expected_generation=0, request_key="source-0001")
        publish_and_claim(studio, clients, dossier, release)
        with pytest.raises(StudioRequestError) as unauthorized:
            FinanceClient(clients["observer"]).append_event(
                acr, event(1, "submitted"), request_key="observer-event"
            )
        assert unauthorized.value.status_code == 403
        for report, code in [
            (event(2, "approved"), "finance_event_gap"),
            (event(1, "submitted", revision=2), "finance_event_revision"),
            (event(1, "approved"), "finance_event_transition"),
            (event(1, "submitted", source_time="2026-11-16T12:00:01Z"), "finance_event_time"),
        ]:
            with pytest.raises(StudioRequestError) as denied:
                business.append_event(acr, report, request_key="event-0001")
            assert denied.value.code == code
        assert business.events(acr) == {"events": [], "next_cursor": None, "snapshot": None}
        business.append_event(acr, event(1, "submitted"), request_key="event-0001")
        with pytest.raises(StudioRequestError) as older:
            business.append_event(
                acr,
                event(2, "approved", source_time="2026-11-16T11:59:59Z"),
                request_key="event-0002",
            )
        assert older.value.code == "finance_event_time"


def test_assignments_require_supervisor_and_current_eligible_assignee(tmp_path: Path) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        business = FinanceClient(clients["author"])
        supervisor = FinanceClient(clients["supervisor"])
        dossier = finance_domain.example_dossier(TIME)
        acr = dossier["acr_id"]
        business.update_case(acr, dossier, expected_generation=0, request_key="source-0001")
        with pytest.raises(StudioRequestError) as unauthorized:
            business.assign(acr, "author", expected_generation=1, request_key="assign-0001")
        assert unauthorized.value.status_code == 403
        with pytest.raises(StudioRequestError) as wrong_role:
            supervisor.assign(acr, "reviewer", expected_generation=1, request_key="assign-0001")
        assert wrong_role.value.code == "finance_role_denied"
        original = supervisor.assign(
            acr, "author", expected_generation=1, request_key="assign-0001"
        )
        studio.clock = lambda: "2026-11-16T12:00:31Z"
        latest = supervisor.assign(
            acr, "supervisor", expected_generation=1, request_key="assign-0002"
        )
        assert latest["age_seconds"] == 31
        assert latest["sla"] == latest["risk"] == "not_configured"
        assert latest["assignment"] == latest["assignment_history"][0]
        assert [entry["assignee"] for entry in latest["assignment_history"]] == [
            "supervisor",
            "author",
        ]
        assert (
            supervisor.assign(acr, "author", expected_generation=1, request_key="assign-0001")
            == original
        )
        assert supervisor.case(acr)["assignment"] == latest["assignment"]
        studio.put(
            "finance_grant", "author", "lab", {"divisions": ["OTHER"], "approval_levels": []}
        )
        with pytest.raises(StudioRequestError) as wrong_division:
            supervisor.assign(acr, "author", expected_generation=1, request_key="assign-0003")
        assert wrong_division.value.code == "finance_role_denied"


def test_direct_review_checks_approval_level_and_read_scope(tmp_path: Path) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        business = FinanceClient(clients["author"])
        release = install_fixture(install, clients["author"])["id"]
        dossier = finance_domain.example_dossier(TIME)
        business.update_case(
            dossier["acr_id"], dossier, expected_generation=0, request_key="source-0001"
        )
        packet = begin(studio, clients, dossier, release, "submit-0001")
        studio.put(
            "finance_grant",
            "reviewer",
            "lab",
            {"divisions": ["DEMO"], "approval_levels": ["DEMO-ZCAF-2"]},
        )
        with pytest.raises(StudioRequestError) as level:
            clients["reviewer"].decide_review(packet.packet.id, decision(packet))
        assert level.value.code == "finance_role_denied"
        studio.put("finance_grant", "observer", "lab", {"divisions": [], "approval_levels": []})
        assert clients["observer"].reviews() == []
        assert clients["observer"].history() == []
        with pytest.raises(StudioRequestError) as history:
            clients["observer"].get_run(packet.packet.run_id)
        assert history.value.code == "finance_role_denied"


def test_case_and_assignment_acknowledgements_recompute_eligibility(tmp_path: Path) -> None:
    with workspace(tmp_path / "studio.sqlite") as (studio, clients):
        business = FinanceClient(clients["author"])
        supervisor = FinanceClient(clients["supervisor"])
        release = install_fixture(install, clients["author"])["id"]
        dossier = finance_domain.example_dossier(TIME)
        acr = dossier["acr_id"]
        business.update_case(acr, dossier, expected_generation=0, request_key="source-0001")
        claim = publish_and_claim(studio, clients, dossier, release)
        report = business.append_event(acr, event(1, "submitted"), request_key="event-0001")
        assert report["generation"] == 1 and report["current"]
        same = business.update_case(acr, dossier, expected_generation=1, request_key="same-source")
        assigned = supervisor.assign(acr, "author", expected_generation=1, request_key="assignment")
        assert same["current_disposition"]["current"] and assigned["current_disposition"]["current"]
        business.update_case(
            acr,
            changed(dossier, "105.00"),
            expected_generation=1,
            request_key="source-0002",
            reason="Price changed at the same source revision.",
        )
        studio.clock = lambda: "2026-11-16T12:30:01Z"
        for historical in [
            business.update_case(acr, dossier, expected_generation=1, request_key="same-source"),
            supervisor.assign(acr, "author", expected_generation=1, request_key="assignment"),
        ]:
            assert historical["generation"] == 1
            assert not historical["source_fresh"]
            assert historical["current_run"] is None
            assert historical["current_disposition"]["run_id"] == claim["run_id"]
            assert not historical["current_disposition"]["current"]
            assert historical["downstream"] == {**report, "current": False}
        live = business.case(acr)
        assert live["generation"] == 2 and live["current_disposition"] is None
        assert live["revision"] == report["revision"] and not live["downstream"]["current"]
        assert business.events(acr)["snapshot"] == live["downstream"]
        assert (
            business.append_event(acr, event(1, "submitted"), request_key="event-0001")
            == live["downstream"]
        )
        with pytest.raises(StudioRequestError) as stale_report:
            business.append_event(acr, event(2, "approved"), request_key="event-0002")
        assert stale_report.value.code == "finance_event_revision"
