"""Paged lists through the API (06-SPECS section 2.2 item 5; lane 7B2)."""

import base64

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest
from workflow_studio_server import reviews
from workflow_studio_server.api import create_app
from workflow_studio_server.api_limits import ApiLimits
from workflow_studio_server.paging import encode
from workflow_studio_server.runtime import Studio

from storage_tests.contract import KEY
from studio_tests.security_fixtures import enroll_test_principal, publish_active
from studio_tests.test_reviews import ACCESS, REVIEWER, workflow

RUNS = 120


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    # 95 runs in a burst pass the broker's per-minute ceilings (06-SPECS.md 4.5); the fixture
    # raises them for its own Studio only, which reads them once as it starts.
    with pytest.MonkeyPatch.context() as budget:
        budget.setenv("BROKER_LIMIT_MODEL_CALLS_PER_MINUTE", "1000")
        budget.setenv("BROKER_LIMIT_SOURCE_READS_PER_MINUTE", "1000")
        studio = Studio(
            tmp_path_factory.mktemp("paging") / "paging.sqlite", key_provider=lambda: KEY
        )
    # More submissions than one person may make in an hour (lane 7G's limit); the fixture
    # raises the limits for itself only.
    limits = ApiLimits(
        {
            "STUDIO_LIMIT_PERSON_REQUESTS_PER_HOUR": "1000",
            "STUDIO_LIMIT_API_CALLS_PER_MINUTE": "10000",
        }
    )
    app = create_app(studio, fixture_access=ACCESS, limits=limits)
    with TestClient(app) as author:
        enroll_test_principal(author)
        client = Client(author)
        spec = workflow()
        client.save(spec, 0)
        release = publish_active(client, spec.id, 1)["id"]
        # 120 runs: 40 completed after a decision, 55 waiting for a review, 25 queued. A local
        # workspace holds at most 100 unfinished runs.
        for n in range(95):
            client.submit_run(release, {"case_id": "CASE-1042"}, f"paging-{n:03}")
            assert studio.work_next()
        for raw in studio.items("review", "lab", -1)[-40:]:
            saved = reviews.ReviewRecord.model_validate(raw)
            reviews.decide(
                studio,
                "lab",
                "reviewer",
                saved.packet.id,
                DecisionRequest(
                    packet_digest=saved.packet_digest,
                    decision="approve",
                    reason="Checked the synthetic proposal and source evidence.",
                    idempotency_key=f"paging-decision-{saved.packet.id[-8:]}",
                ),
            )
            assert studio.work_next()
        for n in range(95, RUNS):
            client.submit_run(release, {"case_id": "CASE-1042"}, f"paging-{n:03}")
        with TestClient(app) as reviewer:
            Client(reviewer).sign_in_fixture(REVIEWER)
            yield studio, author, reviewer, client, release
    studio.close()


def pages(http, path, **params):
    seen, cursor = [], None
    while True:
        query = dict(params, **({"cursor": cursor} if cursor else {}))
        body = http.get(path, params=query).json()
        assert set(body) == {"items", "next_cursor"}
        assert len(body["items"]) <= params.get("limit", 50)
        seen.append(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return seen


def test_an_unpaged_list_is_whole_and_newest_first(lab):
    _studio, author, _reviewer, _client, _release = lab
    runs = author.get("/api/runs").json()
    assert isinstance(runs, list) and len(runs) == RUNS  # not cut off at 100
    created = [run["created_at"] for run in runs]
    assert created == sorted(created, reverse=True)


def test_pages_cover_the_list_once_in_order(lab):
    _studio, author, _reviewer, _client, _release = lab
    whole = author.get("/api/runs").json()
    split = pages(author, "/api/runs", limit=50)
    assert [len(page) for page in split] == [50, 50, 20]
    assert [run for page in split for run in page] == whole
    exact = pages(author, "/api/runs", limit=40)
    assert [len(page) for page in exact] == [40, 40, 40]  # the last full page ends the list


def test_status_selects_in_the_store_and_inboxes_page_too(lab):
    _studio, author, reviewer, _client, _release = lab
    waiting = [
        r for page in pages(author, "/api/runs", limit=50, status="awaiting_review") for r in page
    ]
    queued = [r for page in pages(author, "/api/runs", limit=50, status="queued") for r in page]
    assert len(waiting) == 55 and {r["status"] for r in waiting} == {"awaiting_review"}
    assert len(queued) == 25 and {r["status"] for r in queued} == {"queued"}
    done = author.get("/api/runs", params={"status": "completed", "limit": 50}).json()
    assert len(done["items"]) == 40 and done["next_cursor"] is None
    inbox = pages(reviewer, "/api/reviews", limit=50, status="pending")
    assert [len(page) for page in inbox] == [50, 5]
    assert len(reviewer.get("/api/reviews").json()) == 95
    statuses = pages(reviewer, "/api/review-status", limit=50)
    assert [len(page) for page in statuses] == [50, 45]


def test_paged_reviews_hide_packets_and_statuses_from_an_observer(lab):
    _studio, _author, reviewer, _client, _release = lab
    with TestClient(reviewer.app) as observer:
        enroll_test_principal(observer, "observer")
        for path in ("/api/reviews", "/api/review-status"):
            answer = observer.get(path, params={"limit": 2})
            assert answer.status_code == 200
            assert answer.json() == {"items": [], "next_cursor": None}


def test_a_cursor_alone_reads_a_page_of_50(lab):
    _studio, author, _reviewer, _client, _release = lab
    first = author.get("/api/runs", params={"limit": 10}).json()
    second = author.get("/api/runs", params={"cursor": first["next_cursor"]}).json()
    assert len(second["items"]) == 50
    assert {r["id"] for r in first["items"]}.isdisjoint(r["id"] for r in second["items"])


def test_new_rows_never_appear_inside_a_continuation(lab):
    studio, author, _reviewer, client, release = lab
    first = author.get("/api/runs", params={"limit": 50}).json()
    added = client.submit_run(release, {"case_id": "CASE-1042"}, "paging-late")
    rest = [
        r
        for page in pages(author, "/api/runs", limit=50, cursor=first["next_cursor"])
        for r in page
    ]
    ids = [r["id"] for r in first["items"]] + [r["id"] for r in rest]
    assert added.id not in ids and len(ids) == len(set(ids)) == RUNS
    assert author.get("/api/runs", params={"limit": 1}).json()["items"][0]["id"] == added.id


@pytest.mark.parametrize("limit", [0, -1, 51, "many"])
def test_a_limit_outside_1_to_50_is_refused(lab, limit):
    _studio, author, _reviewer, _client, _release = lab
    refused = author.get("/api/runs", params={"limit": limit})
    assert refused.status_code == 422 and refused.json()["code"] == "invalid_request"


def test_an_unknown_status_is_refused(lab):
    _studio, author, _reviewer, _client, _release = lab
    refused = author.get("/api/runs", params={"status": "pending", "limit": 5})
    assert refused.status_code == 422 and refused.json()["code"] == "invalid_request"


def test_a_cursor_is_refused_when_altered_or_used_elsewhere(lab):
    _studio, author, reviewer, _client, _release = lab
    cursor = author.get("/api/runs", params={"limit": 5}).json()["next_cursor"]
    raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    forged = (
        base64.urlsafe_b64encode(raw.replace(b"/api/runs", b"/api/rune", 1)).decode().rstrip("=")
    )
    other_key = encode(b"k" * 32, "/api/runs", None, "999999")
    assert forged != cursor
    attempts = [
        (author, "/api/runs", {"cursor": cursor[:-2] + "AA"}),
        (author, "/api/runs", {"cursor": forged}),
        (author, "/api/runs", {"cursor": "not a cursor"}),
        (author, "/api/runs", {"cursor": cursor, "status": "queued"}),
        (reviewer, "/api/reviews", {"cursor": cursor}),
        (reviewer, "/api/review-status", {"cursor": cursor}),
        (author, "/api/runs", {"cursor": other_key}),
    ]
    for http, path, params in attempts:
        refused = http.get(path, params=params)
        assert refused.status_code == 422, (path, params)
        assert refused.json()["code"] == "invalid_cursor"
    assert author.get("/api/runs", params={"cursor": cursor}).status_code == 200
