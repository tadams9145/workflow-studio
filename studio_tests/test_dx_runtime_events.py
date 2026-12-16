"""Transactional, scoped event feeds through the real in-process API."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest
from workflow_studio_sdk.event_models import EventPage
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import digest
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.run_events import MAX_RETAINED_EVENTS, append_event
from workflow_studio_server.runtime import Studio, now

from studio_tests.security_fixtures import enroll_test_principal, publish_active

REVIEW_CODE = "synthetic-event-reviewer-code"


@contextmanager
def workspace(path: Path) -> Iterator[tuple[Studio, TestClient]]:
    studio = Studio(path)
    try:
        with TestClient(
            create_app(studio, fixture_access={REVIEW_CODE: ("lab", "reviewer")})
        ) as client:
            enroll_test_principal(client)
            yield studio, client
    finally:
        studio.close()


def _submit(studio, transport, key="event-test-key"):
    release = publish_active(studio, "lab", "service-brief", 1)
    client = Client(transport)
    return client.submit_run(release["id"], {"case_id": "CASE-1042"}, key)


def _path(run_id):
    return f"/api/runs/{run_id}/events"


def _page(transport, run_id, cursor=None, limit=100):
    query = {"limit": limit}
    if cursor is not None:
        query["cursor"] = cursor
    response = transport.get(_path(run_id), params=query)
    assert response.status_code == 200, response.text
    return EventPage.model_validate(response.json())


def _items(page):
    return [(event.sequence, event.type, event.status) for event in page.events]


def test_pages_reopen_and_independent_consumers_keep_their_boundaries(tmp_path):
    db = tmp_path / "events.sqlite"
    with workspace(db) as (studio, transport):
        run = _submit(studio, transport)
        first = _page(transport, run.id, limit=1)
        assert _items(first) == [(1, "submitted", "queued")]
        assert (first.run_id, first.release_id, first.release_digest) == (
            run.id,
            run.release_id,
            run.release_digest,
        )
        assert not first.has_more
        before = studio.db.total_changes
        replay = _submit(studio, transport)
        assert replay.id == run.id
        assert _page(transport, run.id) == first
        assert studio.db.total_changes == before
        assert studio.work_next()
        second = _page(transport, run.id, first.next_cursor, limit=1)
        assert _items(second) == [(2, "worker_started", "running")]
        assert second.has_more
        assert "_event_feed" not in transport.get(f"/api/runs/{run.id}").json()
        token, _ = transport.app.state.sessions.mint("lab", "observer")
        with TestClient(transport.app, cookies={"studio_session": token}) as independent:
            assert _page(independent, run.id, limit=1).events == first.events
            assert _page(independent, run.id, first.next_cursor, limit=1) == second

    with workspace(db) as (studio, transport):
        Client(transport)
        before = studio.db.total_changes
        final = _page(transport, run.id, second.next_cursor)
        assert _items(final) == [(3, "completed", "completed")]
        assert not final.has_more
        empty = _page(transport, run.id, final.next_cursor)
        assert empty.events == [] and empty.next_cursor == final.next_cursor and not empty.has_more
        assert (empty.run_id, empty.release_id, empty.release_digest) == (
            run.id,
            run.release_id,
            run.release_digest,
        )
        assert _page(transport, run.id).events == first.events + second.events + final.events
        assert studio.db.total_changes == before


def test_scope_and_permissions_are_checked_before_cursor_parsing(tmp_path):
    db = tmp_path / "scope.sqlite"
    with workspace(db) as (studio, transport):
        run = _submit(studio, transport)
        other_run = _submit(studio, transport, "other-event-key")
        cursor = _page(transport, run.id).next_cursor
        tampered = ("B" if cursor[0] == "A" else "A") + cursor[1:]
        for token in (tampered, cursor + "=", "", "z" * 129):
            response = transport.get(_path(run.id), params={"cursor": token})
            assert response.status_code == 422 and response.json()["code"] == "invalid_cursor"
        crossed = transport.get(_path(other_run.id), params={"cursor": cursor})
        assert crossed.status_code == 422 and crossed.json()["code"] == "invalid_cursor"
        assert transport.get(_path(run.id), params={"limit": 101}).status_code == 422
        assert transport.get(_path(run.id), params={"limit": 0}).status_code == 422

        with TestClient(transport.app) as anonymous:
            assert anonymous.get(_path(run.id), params={"cursor": "bad="}).status_code == 401
        token, _ = transport.app.state.sessions.mint("other", "observer")
        with TestClient(transport.app, cookies={"studio_session": token}) as other:
            assert other.get(_path(run.id), params={"cursor": "bad="}).status_code == 404
            raw = studio.get("run", run.id, "lab")
            release = studio.release("lab", run.release_id)
            material = {**release["material"], "team": "other"}
            release_digest = digest(material)
            events = [{**event, "release_digest": release_digest} for event in raw["_event_feed"]]
            studio.put(
                "run",
                run.id,
                "other",
                {**raw, "team": "other", "release_digest": release_digest, "_event_feed": events},
            )
            assert other.get(_path(run.id), params={"cursor": cursor}).status_code == 404
            studio.put(
                "release",
                run.release_id,
                "other",
                {**release, "material": material, "digest": release_digest},
            )
            assert _page(other, run.id).release_digest == release_digest
            crossed = other.get(_path(run.id), params={"cursor": cursor})
            assert crossed.status_code == 422 and crossed.json()["code"] == "invalid_cursor"
        token, _ = transport.app.state.sessions.mint("lab", "observer")
        studio.put("principal", "observer", "lab", {"enabled": False, "permissions": ["read"]})
        with TestClient(transport.app, cookies={"studio_session": token}) as denied:
            assert denied.get(_path(run.id), params={"cursor": "bad="}).status_code == 403

    with workspace(tmp_path / "second-workspace.sqlite") as (studio, transport):
        studio.put("release", run.release_id, "lab", release)
        studio.put("run", run.id, "lab", raw)
        Client(transport)
        crossed = transport.get(_path(run.id), params={"cursor": cursor})
        assert crossed.status_code == 422 and crossed.json()["code"] == "invalid_cursor"


def test_legacy_execution_events_are_metadata_only_and_documented(tmp_path):
    with workspace(tmp_path / "legacy-events.sqlite") as (studio, transport):
        release = publish_active(studio, "lab", "service-brief", 1)
        run = Client(transport).start_run(release["id"], {"case_id": "CASE-1042"})
        response = transport.get(_path(run.id))
        assert response.status_code == 200
        assert "CASE-1042" not in response.text and "Northstar" not in response.text
        assert _items(EventPage.model_validate(response.json())) == [
            (1, "submitted", "running"),
            (2, "completed", "completed"),
        ]
        schema = transport.get("/api/openapi.json").json()["paths"]["/api/runs/{run_id}/events"][
            "get"
        ]
        assert (
            schema["responses"]["410"]["content"]["application/json"]["example"]["code"]
            == "cursor_expired"
        )
        example = schema["responses"]["200"]["content"]["application/json"]["example"]
        assert _items(EventPage.model_validate(example)) == [(1, "submitted", "queued")]


def test_retention_expires_only_positions_before_the_retained_boundary(tmp_path):
    with workspace(tmp_path / "retention.sqlite") as (studio, transport):
        run = _submit(studio, transport)
        first = _page(transport, run.id)
        raw = studio.get("run", run.id, "lab")
        raw["status"] = "running"
        append_event(raw, "worker_started", now(), None)
        studio.put("run", run.id, "lab", raw)
        second = _page(transport, run.id, first.next_cursor)
        assert _items(second) == [(2, "worker_started", "running")]

        for _ in range(MAX_RETAINED_EVENTS):
            append_event(raw, "retry_scheduled", now(), None)
        studio.put("run", run.id, "lab", raw)
        assert len(studio.get("run", run.id, "lab")["_event_feed"]) == 1000
        expired = transport.get(_path(run.id), params={"cursor": first.next_cursor})
        assert expired.status_code == 410 and expired.json()["code"] == "cursor_expired"
        assert transport.get(f"/api/runs/{run.id}").status_code == 200
        earliest = _page(transport, run.id)
        assert len(earliest.events) == 100 and earliest.has_more
        assert earliest.events[0].sequence == 3
        assert _page(transport, run.id, second.next_cursor) == earliest
        cursor = earliest.next_cursor
        events = list(earliest.events)
        while len(events) < MAX_RETAINED_EVENTS:
            page = _page(transport, run.id, cursor)
            events.extend(page.events)
            cursor = page.next_cursor
        assert [event.sequence for event in events] == list(range(3, 1003))
        assert len({event.event_id for event in events}) == 1000
        assert _page(transport, run.id, cursor).events == []


def test_historical_run_reconciliation_is_read_only_stable_and_has_no_invented_history(tmp_path):
    db = tmp_path / "historical.sqlite"
    with workspace(db) as (studio, transport):
        run = _submit(studio, transport)
        raw = studio.get("run", run.id, "lab")
        del raw["_event_feed"]
        studio.put("run", run.id, "lab", raw)
        before = studio.db.total_changes
        baseline = _page(transport, run.id)
        assert _items(baseline) == [(1, "reconciled", "queued")]
        assert _page(transport, run.id) == baseline
        assert studio.db.total_changes == before
    with workspace(db) as (studio, transport):
        Client(transport)
        assert _page(transport, run.id) == baseline
        assert studio.work_next()
        assert _items(_page(transport, run.id, baseline.next_cursor)) == [
            (2, "worker_started", "running"),
            (3, "completed", "completed"),
        ]
        assert _page(transport, run.id).events[0] == baseline.events[0]


def test_crash_and_recovery_append_visible_states_in_order(tmp_path, monkeypatch):
    class Interrupted(BaseException):
        pass

    def stop_after_claim(stage, _run_id, _node_id=""):
        if stage == "claimed":
            raise Interrupted()

    db = tmp_path / "recovery.sqlite"
    with workspace(db) as (studio, transport):
        run = _submit(studio, transport)
        monkeypatch.setattr(studio, "_boundary", stop_after_claim)
        with pytest.raises(Interrupted):
            studio.work_next()
        before = _page(transport, run.id)
        assert _items(before) == [(1, "submitted", "queued"), (2, "worker_started", "running")]
    with workspace(db) as (studio, transport):
        Client(transport)
        assert _items(_page(transport, run.id, before.next_cursor)) == [
            (3, "recovery_queued", "recovering")
        ]
        assert studio.work_next()
        after = _page(transport, run.id)
        assert after.events[:2] == before.events
        assert _items(after)[2:] == [
            (3, "recovery_queued", "recovering"),
            (4, "worker_started", "running"),
            (5, "completed", "completed"),
        ]


def test_failed_publish_transaction_does_not_commit_result_receipt_or_event(tmp_path):
    with workspace(tmp_path / "publish-rollback.sqlite") as (studio, transport):
        run = _submit(studio, transport)
        studio.db.execute(
            """CREATE TRIGGER fail_event_commit BEFORE UPDATE ON documents
            WHEN NEW.kind='run' AND json_extract(NEW.body, '$.status')='completed'
            BEGIN SELECT RAISE(ABORT, 'test rollback'); END"""
        )
        assert studio.work_next()
        final = studio.view("lab", run.id)
        assert final["status"] == "blocked" and final["result"] is None
        assert "publish" not in final["receipts"]
        assert not any(
            record["operation_id"] == "publish" for record in studio.items("receipt", "lab")
        )
        assert _items(_page(transport, run.id)) == [
            (1, "submitted", "queued"),
            (2, "worker_started", "running"),
            (3, "blocked", "blocked"),
        ]


def test_failed_admission_transaction_rolls_back_event_and_run(tmp_path):
    with workspace(tmp_path / "admission-rollback.sqlite") as (studio, transport):
        release = publish_active(studio, "lab", "service-brief", 1)
        client = Client(transport)
        studio.db.execute(
            """CREATE TRIGGER fail_run_admission BEFORE INSERT ON documents
            WHEN NEW.kind='request' BEGIN SELECT RAISE(ABORT, 'test rollback'); END"""
        )
        response = transport.post(
            "/api/submissions",
            json={
                "release_id": release["id"],
                "inputs": {"case_id": "CASE-1042"},
                "idempotency_key": "failed-run-admission",
            },
            headers={"x-studio-csrf": client.csrf},
        )
        assert response.status_code == 500
        assert studio.items("run", "lab") == []
        assert studio.items("request", "lab") == []
        studio.db.execute("DROP TRIGGER fail_run_admission")
        run = client.submit_run(release["id"], {"case_id": "CASE-1042"}, "failed-run-admission")
        assert _items(_page(transport, run.id)) == [(1, "submitted", "queued")]


def test_failed_review_transaction_rolls_back_decision_and_event_then_replays_once(tmp_path):
    with workspace(tmp_path / "review-rollback.sqlite") as (studio, transport):
        spec = review_template()
        studio.save("lab", spec, 0)
        release = publish_active(studio, "lab", spec.id, 1)
        author = Client(transport)
        run = author.submit_run(release["id"], spec.example_input, "review-event-key")
        assert studio.work_next()
        waiting = author.get_run(run.id)
        assert waiting.approval is not None and waiting.status == "awaiting_review"
        before = _page(transport, run.id)
        assert _items(before)[-1] == (3, "review_waiting", "awaiting_review")
        studio.db.execute(
            """CREATE TRIGGER fail_review_event BEFORE UPDATE ON documents
            WHEN NEW.kind='run' AND json_extract(NEW.body, '$.status')='queued'
            BEGIN SELECT RAISE(ABORT, 'test rollback'); END"""
        )
        with TestClient(transport.app) as reviewer_transport:
            reviewer = Client(reviewer_transport)
            reviewer.sign_in_fixture(REVIEW_CODE)
            packet = reviewer.get_review(waiting.approval.review_id)
            decision = DecisionRequest(
                packet_digest=packet.packet_digest,
                decision="reject",
                reason="Synthetic review exercise.",
                idempotency_key="review-event-decision",
            )
            path = f"/api/reviews/{packet.packet.id}/decisions"
            failed = reviewer_transport.post(
                path, json=decision.model_dump(), headers={"x-studio-csrf": reviewer.csrf}
            )
            assert failed.status_code == 500
            assert reviewer.get_review(packet.packet.id) == packet
            assert _page(transport, run.id) == before
            studio.db.execute("DROP TRIGGER fail_review_event")
            recorded = reviewer.decide_review(packet.packet.id, decision)
            assert reviewer.decide_review(packet.packet.id, decision) == recorded
        assert studio.work_next()
        assert _items(_page(transport, run.id, before.next_cursor)) == [
            (4, "review_decided", "queued"),
            (5, "worker_started", "running"),
            (6, "review_rejected", "rejected"),
        ]
