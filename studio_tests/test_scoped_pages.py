"""F15: every visible row remains reachable through the signed, in-process HTTP API."""

from contextlib import ExitStack
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client
from workflow_studio_server import demo_identities, scope_grants
from workflow_studio_server.api import create_app
from workflow_studio_server.pricing_v2 import admission, pack
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release
from studio_tests.security_fixtures import enroll_test_principal, publish_active
from studio_tests.test_pricing_v2_run_scope import MERCURY, _admit
from studio_tests.test_reviews import workflow

ROOT = "/api/pricing-review/v2"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    with ExitStack() as stack:
        service = Studio(tmp_path / "lists.sqlite")
        stack.callback(service.close)
        demo_identities.seed_demo(service, "lab")
        admission.seed_local_scopes(service, "lab")
        active_release(monkeypatch)
        app = create_app(service)

        def login(subject):
            http = stack.enter_context(TestClient(app))
            enroll_test_principal(http, subject)
            return http

        yield service, login


def page(http, path, **filters):
    response = http.get(path, params={"limit": 50, **filters})
    assert response.status_code == 200, response.text[:180]
    result = response.json()
    assert isinstance(result, dict) and set(result) == {"items", "next_cursor"}
    assert len(result["items"]) <= filters.get("limit", 50)
    return result


def test_pricing_status_and_scope_precede_paging_and_revocation_invalidates_cursor(lab):
    service, login = lab
    reviewer = login("reviewer")
    key = _admit(service, "requester", MERCURY, "open")
    base = service.get(admission.RUNS, key, "lab")
    with service.store.write():
        for n in range(156):
            change = {} if n < 51 else {"division": "SYN-NEPTUNE"}
            if n % 3 == 0 and n >= 51:
                change = {"status": "closed"}
            if n % 3 == 1 and n >= 51:
                change = {"workflow_id": "unrelated"}
            other = f"pr2-{n:032x}"
            service.put(admission.RUNS, other, "lab", {**base, "id": other, **change})
    assert key in [item["id"] for item in admission.inbox(service, "lab", "reviewer")]
    path = ROOT + "/inbox"
    first = page(reviewer, path, workflow_id=WORKFLOW)
    assert len(first["items"]) == 50
    cursor = first["next_cursor"]
    assert cursor
    assert [
        r["id"] for r in page(reviewer, path, workflow_id=WORKFLOW, cursor=cursor)["items"]
    ] == [
        "pr2-" + "0" * 32,
        key,
    ]
    assert [
        r["id"]
        for r in page(reviewer, ROOT + "/runs", status="in_review", workflow_id=WORKFLOW)["items"]
    ] == [r["id"] for r in first["items"]]
    for url, extra in (
        (path, {"workflow_id": "other"}),
        (path, {"workflow_id": WORKFLOW, "needs_attention": True}),
        (ROOT + "/runs", {"workflow_id": WORKFLOW}),
        (path, {"workflow_id": WORKFLOW, "cursor": cursor + "="}),
    ):
        result = reviewer.get(url, params={"cursor": cursor, **extra})
        assert result.status_code == 422 and result.json()["code"] == "invalid_cursor"
    scope_grants.change(service, "lab", "release-owner", pack.TYPE_ID, "reviewer", [])
    revoked = reviewer.get(path, params={"cursor": cursor, "workflow_id": WORKFLOW})
    assert revoked.status_code == 422 and revoked.json()["code"] == "invalid_cursor"
    assert page(reviewer, path) == {"items": [], "next_cursor": None}
    assert reviewer.get(ROOT + "/runs/" + key).status_code == 404


def test_attention_is_server_timed_and_never_projects_or_expires_another_division(lab):
    service, login = lab
    reviewer = login("reviewer")
    key = _admit(service, "requester", MERCURY, "old")
    base = service.get(admission.RUNS, key, "lab")
    old = (datetime.fromisoformat(service.clock()) - timedelta(days=2)).isoformat()
    service.put(
        admission.RUNS,
        key,
        "lab",
        {
            **base,
            "source_evidence": {**base["source_evidence"], "as_of": old},
        },
    )
    with service.store.write():
        for n in range(302):
            run = f"pr2-{n:032x}"
            service.put(admission.RUNS, run, "lab", {**base, "id": run})
        service.put(
            admission.RUNS,
            "hidden",
            "lab",
            {
                **base,
                "id": "hidden",
                "division": "SYN-NEPTUNE",
                "created_at": old,
            },
        )
    result = page(reviewer, ROOT + "/inbox", needs_attention=True)
    assert [row["id"] for row in result["items"]] == [key]
    assert result["items"][0]["overdue"] is True
    assert result["next_cursor"] is None
    assert service.get(admission.RUNS, "hidden", "lab")["status"] == "in_review"
    assert page(reviewer, ROOT + "/inbox")["items"][0]["overdue"] is False


def test_request_pages_only_include_the_current_sender_and_keep_the_null_cursor(lab):
    service, login = lab
    requester = login("requester")
    with service.store.write():
        for n in range(1100):
            ref = f"request-{n}"
            service.put(
                admission.PENDING,
                ref,
                "lab",
                {
                    "submitter": "requester" if n < 51 else "developer",
                    "source_request_id": f"SYN-{n}",
                    "state": "being_admitted",
                    "reference": ref,
                    "workflow_id": WORKFLOW,
                },
            )
    path = ROOT + "/requests"
    first = page(requester, path, status="being_admitted")
    assert len(first["items"]) == 50
    last = page(requester, path, status="being_admitted", cursor=first["next_cursor"])
    assert [row["reference"] for row in last["items"]] == ["request-0"]
    assert last["next_cursor"] is None
    assert len(requester.get(path).json()) == 51
    assert len(admission.mine(service, "lab", "requester")) == 50


def test_release_and_draft_filters_direct_lookups_and_cursor_identity(lab, monkeypatch):
    service, login = lab
    author = login("author")
    spec = workflow()
    draft = service.save("lab", spec, 0)
    old = publish_active(service, "lab", spec.id, 1)
    with service.store.write() as tx:
        for n in range(111):
            name = f"other-{n}"
            tx.put("draft", name, "lab", {**draft, "spec": {**draft["spec"], "id": name}})
            key = f"rel_{n:024x}"
            tx.put("release", key, "lab", {**old, "workflow_id": name, "id": key})
    assert len(author.get("/api/releases").json()) >= 112
    assert len(author.get("/api/workflows").json()) >= 112
    drafts = page(author, "/api/workflows")
    assert len(drafts["items"]) == 50
    assert page(author, "/api/workflows", workflow_id=spec.id)["items"] == [draft]
    assert author.get(f"/api/workflows/{spec.id}").json() == draft
    path = f"/api/workflows/{spec.id}/current-release"
    expected = {k: v for k, v in old.items() if k != "material"} | {"status": "active"}
    assert page(author, "/api/releases", workflow_id=spec.id, status="active") == {
        "items": [expected],
        "next_cursor": None,
    }
    assert author.get("/api/releases/" + old["id"]).json() == expected
    wrong = login("reviewer").get("/api/workflows", params={"cursor": drafts["next_cursor"]})
    assert wrong.status_code == 422 and wrong.json()["code"] == "invalid_cursor"
    monkeypatch.setattr(service, "items", lambda *a, **kw: pytest.fail("unbounded list"))
    assert author.get(path).json() == expected
    assert author.get("/api/workflows/unknown/current-release").json() is None
    assert (
        page(author, "/api/releases", workflow_id="other-1")["items"][0]["workflow_id"] == "other-1"
    )


def test_generic_overdue_and_workflow_filters_match_review_status_and_runs(lab):
    service, login = lab
    author, reviewer = login("author"), login("reviewer")
    spec = workflow()
    client = Client(author)
    client.save(spec, 0)
    release = publish_active(client, spec.id, 1)
    run = client.submit_run(release["id"], {"case_id": "CASE-1042"}, "old-review")
    assert service.work_next()
    for path in ("/api/reviews", "/api/review-status"):
        assert page(reviewer, path, needs_attention=True)["items"] == []
    later = datetime.fromisoformat(service.clock()) + timedelta(days=1)
    service.clock = lambda: later.isoformat()
    for path in ("/api/reviews", "/api/review-status"):
        assert len(page(reviewer, path, workflow_id=spec.id, needs_attention=True)["items"]) == 1
        assert page(reviewer, path, workflow_id="other", needs_attention=True)["items"] == []
    assert page(author, "/api/runs", workflow_id=spec.id)["items"][0]["id"] == run.id
    assert page(author, "/api/runs", workflow_id="other")["items"] == []


def test_concurrent_inserts_and_removals_keep_all_surviving_rows_in_order(tmp_path):
    from scripts.scoped_list_scale import exercise

    counts = exercise(101, tmp_path)
    assert counts["waiting_runs"] == 60
    assert counts["inbox_survivors"] == 59
    assert counts["inserts"] == 1 and counts["removals"] == 2
    assert counts["concurrent_requests"] == 1


def test_lifecycle_continuation_names_older_current_and_ignores_other_workflows(lab, monkeypatch):
    s, login = lab
    author = login("author")
    spec = workflow()
    s.save("lab", spec, 0)
    first = publish_active(s, "lab", spec.id, 1)
    published = s.get("release_governance", first["id"], "lab")
    with s.store.write() as tx:
        for n in range(2, 104):
            key = f"rel_{n:024x}"
            item = {**first, "id": key, "version": n}
            if n % 2:
                item["workflow_id"] = "elsewhere"
            tx.insert("release", key, "lab", item)
            tx.insert("release_governance", key, "lab", {**published, "status": "published"})
    path = f"/api/workflows/{spec.id}/versions"
    initial = author.get(path, params={"limit": 50}).json()
    assert initial["current"] == first["id"] and initial["current_version"] == 1
    assert [row["version"] for row in initial["items"]] == list(range(102, 2, -2))
    last = author.get(path, params={"cursor": initial["next_cursor"]}).json()
    assert [row["version"] for row in last["items"]] == [2, 1]
    assert last["next_cursor"] is None
    assert (
        author.get(
            "/api/workflows/elsewhere/versions", params={"cursor": initial["next_cursor"]}
        ).status_code
        == 422
    )
    # A restored active version can have an earlier sequence and a higher version number.
    with s.store.write() as tx:
        for n in (302, 207):
            key = f"rel_{n:024x}"
            tx.insert("release", key, "lab", {**first, "id": key, "version": n})
            tx.insert("release_governance", key, "lab", published)
    monkeypatch.setattr(s, "items", lambda *a, **kw: pytest.fail("read every release"))
    assert Client(author).current_release(spec.id)["version"] == 302


def test_lazy_expiry_candidates_are_filtered_before_the_page_budget(lab):
    service, login = lab
    reviewer = login("reviewer")
    key = _admit(service, "requester", MERCURY, "expiry")
    base = service.get(admission.RUNS, key, "lab")
    with service.store.write() as tx:
        for n in range(275):
            other = f"pr2-{n:032x}"
            tx.insert(admission.RUNS, other, "lab", {**base, "id": other, "status": "queued"})
    later = datetime.fromisoformat(service.clock()) + timedelta(days=30)
    service.clock = lambda: later.isoformat()
    result = page(reviewer, ROOT + "/runs", status="expired")
    assert [item["id"] for item in result["items"]] == [key]
    assert result["next_cursor"] is None


def test_memory_store_scope_and_workflow_filter_precede_the_sequence_window():
    from workflow_studio_server.store.list_queries import Selection, selected_keys
    from workflow_studio_server.store.memory import MemoryStore

    store = MemoryStore()
    try:
        with store.write() as tx:
            for n in range(110):
                tx.insert(
                    admission.RUNS,
                    str(n),
                    "lab" if n != 4 else "other",
                    {
                        "status": "in_review" if n != 2 else "queued",
                        "workflow_id": WORKFLOW if n < 5 else "another",
                        "division": "SYN-MERCURY" if n != 1 else "SYN-NEPTUNE",
                    },
                )

        def read(cursor=None):
            return selected_keys(
                store,
                admission.RUNS,
                "lab",
                status="in_review",
                selection=Selection(WORKFLOW, ("SYN-MERCURY",)),
                cursor=cursor,
                limit=1,
            )

        first = read()
        assert first.keys == ("3",) and first.cursor is not None
        last = read(first.cursor)
        assert last.keys == ("0",) and last.cursor is None
    finally:
        store.close()


def test_generic_review_and_run_continuations_recheck_grants(lab):
    service, login = lab
    author, reviewer = login("author"), login("reviewer")
    spec = workflow()
    client = Client(author)
    client.save(spec, 0)
    release = publish_active(client, spec.id, 1)
    for n in range(2):
        client.submit_run(release["id"], {"case_id": "CASE-1042"}, f"review-{n}")
        assert service.work_next()
    cursors = {
        path: page(reviewer, path, limit=1)["next_cursor"]
        for path in ("/api/reviews", "/api/review-status", "/api/runs")
    }
    assert all(cursors.values())
    scope_grants.change(service, "lab", "release-owner", pack.TYPE_ID, "reviewer", [])
    for path, cursor in cursors.items():
        refused = reviewer.get(path, params={"cursor": cursor})
        assert refused.status_code == 422 and refused.json()["code"] == "invalid_cursor"
        # This generic workflow still requires only the role. A fresh list must work.
        assert len(page(reviewer, path)["items"]) == 2


def test_draft_continuations_require_the_same_authority_on_every_page(lab):
    service, login = lab
    http = login("author")
    service.save("lab", workflow(), 0)
    cursor = page(http, "/api/workflows", limit=1)["next_cursor"]
    assert cursor
    service.revoke("lab", "author", "author_rule", actor="grant_admin")
    response = http.get("/api/workflows", params={"cursor": cursor})
    assert response.status_code == 422 and response.json()["code"] == "invalid_cursor"
    assert page(http, "/api/workflows")["items"]


def test_draft_pages_budget_the_encoded_response_and_never_skip_the_next_draft(lab):
    from workflow_studio_server.contracts import encoded

    service, login = lab
    http = login("author")
    for i in range(3):
        spec = workflow()
        spec.id = f"large-{i}"
        # Non-ASCII text takes six bytes per character on Studio's canonical wire.
        spec.example_input = {"case_id": "é" * 500_000}
        service.save("lab", spec, 0)
    initial = page(http, "/api/workflows")
    assert [r["spec"]["id"] for r in initial["items"]] == ["large-2", "large-1"]
    assert 0 < len(encoded(initial).encode()) <= 8 * 1024 * 1024
    final = page(http, "/api/workflows", cursor=initial["next_cursor"])
    assert final["items"][0]["spec"]["id"] == "large-0"
    assert final["next_cursor"] is None
    assert http.get("/api/workflows").status_code == 413


def test_sqlite_deleting_the_tail_and_reopening_cannot_reuse_a_cursor_position(tmp_path):
    from workflow_studio_server.store import SQLiteStore
    from workflow_studio_server.store.list_queries import Selection, selected_keys

    path = tmp_path / "tail.sqlite"

    def read(store, cursor=None):
        return selected_keys(store, "draft", "lab", selection=Selection(), limit=2, cursor=cursor)

    store = SQLiteStore(path, key=bytes(range(32)))
    try:
        with store.write() as tx:
            for i in range(5):
                tx.insert("draft", str(i), "lab", {"revision": i})
        first = read(store)
        assert first.keys == ("4", "3") and first.cursor
        with store.write() as tx:
            for i in (4, 3, 2):
                tx.delete("draft", str(i), "lab")
    finally:
        store.close()
    store = SQLiteStore(path, key=bytes(range(32)))
    try:
        with store.write() as tx:
            tx.put("draft", "1", "lab", {"revision": 3})
            tx.insert("draft", "new", "lab", {"revision": 1})
        assert read(store, first.cursor).keys == ("1", "0")
        assert store.list_page("draft", "lab", cursor=first.cursor).keys == ("1", "0")
        assert read(store).keys == ("new", "1")
    finally:
        store.close()


def test_generic_candidate_filter_skips_others_and_future_deadlines_before_the_scan_budget(lab):
    from workflow_studio_server.contracts import digest

    service, login = lab
    author, reviewer = login("author"), login("reviewer")
    spec = workflow()
    next(n for n in spec.nodes if n.kind == "review").review.evidence_max_age_seconds = 60
    client = Client(author)
    client.save(spec, 0)
    release = publish_active(client, spec.id, 1)
    run = client.submit_run(release["id"], {"case_id": "CASE-1042"}, "my-synthetic-review")
    assert service.work_next()
    owned = service.items("review", "lab")[0]
    assert owned["packet"]["run_id"] == run.id
    # Only the existing review's evidence will be due. Other reviews have no source pins.
    with service.store.write() as tx:
        for n in range(260):
            key = f"rev_{n:024x}"
            packet = {
                **owned["packet"],
                "id": key,
                "submitter": "requester",
                "receipt_digests": {},
                "expires_at": (
                    datetime.fromisoformat(service.clock()) + timedelta(hours=23)
                ).isoformat(),
            }
            tx.insert(
                "review", key, "lab", {**owned, "packet": packet, "packet_digest": digest(packet)}
            )
    later = datetime.fromisoformat(service.clock()) + timedelta(minutes=2)
    service.clock = lambda: later.isoformat()
    for path in ("/api/reviews", "/api/review-status"):
        assert len(page(author, path)["items"]) == 1
        assert len(page(reviewer, path, needs_attention=True)["items"]) == 1


def test_current_release_lookup_seeks_an_ordered_index_and_never_sorts_the_workspace(lab):
    from workflow_studio_server.store.list_queries import Selection, selected_keys

    service, _ = lab
    db = service.db
    statements = []
    db.set_trace_callback(statements.append)
    try:
        selected_keys(
            service.store,
            "release",
            "lab",
            selection=Selection("old", release_status="active", by_version=True),
            limit=1,
        )
    finally:
        db.set_trace_callback(None)
    (query,) = [q for q in statements if "SELECT " in q and "release_governance" in q]
    detail = " ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + query))
    assert "list_release_version" in detail, detail
    assert "TEMP B-TREE" not in detail, detail


def test_invoice_department_precedes_every_generic_page_and_revokes_every_continuation(tmp_path):
    from workflow_studio_server.contracts import digest

    from studio_tests.test_invoice_journey import (
        TEAM,
        canvas_release,
        form,
        grant,
        review_run,
        workspace,
    )
    from studio_tests.test_invoice_journey import (
        WORKFLOW as INVOICE,
    )

    with workspace(tmp_path / "invoices.sqlite") as space:
        release = canvas_release(space)["id"]
        assert space.activate(release).status_code == 200
        for role in ("requester", "reviewer"):
            grant(space, role, "*")
        reviewer = space["reviewer"]
        for invoice in ("INV-100", "INV-108"):
            response = form(space, release, invoice, "test-" + invoice)
            assert response.status_code == 202, response.text
            review = review_run(space, response.json()["id"])
            if invoice == "INV-100":
                first = review["packet"]["run_id"]
        hidden = space.studio.get("run", review["packet"]["run_id"], TEAM)
        paths = ("/api/runs", "/api/reviews", "/api/review-status")
        cursors = {path: page(reviewer, path, limit=1)["next_cursor"] for path in paths}
        assert all(cursors.values())
        grant(space, "reviewer", "OPS")
        for path, cursor in cursors.items():
            refused = reviewer.get(path, params={"cursor": cursor})
            assert refused.status_code == 422 and refused.json()["code"] == "invalid_cursor"
        # Model a large unseen backlog. Selection must follow the approved operation's
        # record lookup on the run input, independent of any department in packet fields.
        with space.studio.store.write() as tx:
            for n in range(255):
                run_id, review_id = f"run_{n:024x}", f"rev_{n:024x}"
                tx.insert("run", run_id, TEAM, {**hidden, "id": run_id, "_review_id": review_id})
                packet = {
                    **review["packet"],
                    "id": review_id,
                    "run_id": run_id,
                    "fields": {**review["packet"]["fields"], "department": "OPS"},
                }
                tx.insert(
                    "review",
                    review_id,
                    TEAM,
                    {**review, "packet": packet, "packet_digest": digest(packet)},
                )
        for path in paths:
            result = page(reviewer, path, workflow_id=INVOICE)
            assert len(result["items"]) == 1 and result["next_cursor"] is None
            (item,) = result["items"]
            assert item.get("packet", item).get("run_id", item.get("id")) == first
        grant(space, "reviewer")
        for path in paths:
            assert page(reviewer, path) == {"items": [], "next_cursor": None}


def test_pricing_offers_select_the_highest_active_version_once_per_workflow(tmp_path, monkeypatch):
    from workflow_studio_server import versions

    from studio_tests.test_invoice_journey import TEAM, workspace
    from studio_tests.test_pricing_v2_release_journey import _release

    with workspace(tmp_path / "offers.sqlite") as space:
        s = space.studio
        original, _ = _release(s, space.__getitem__)
        record = s.get("release", original, TEAM)
        state = s.get("release_governance", original, TEAM)
        # Restore can leave several active rows, in any insertion order.
        with s.store.write() as tx:
            for version in (8, 4, 9):
                key = f"rel_{version:024x}"
                tx.insert("release", key, TEAM, {**record, "id": key, "version": version})
                tx.insert(
                    "release_governance",
                    key,
                    TEAM,
                    {
                        **state,
                        "status": "published" if version == 9 else "active",
                    },
                )
        lookups = []
        current = versions.active_release

        def track(*args):
            lookups.append(args[-1])
            return current(*args)

        monkeypatch.setattr(versions, "active_release", track)
        offered = page(space["requester"], ROOT + "/workflows")
        assert not lookups
        assert [r["release_id"] for r in offered["items"]] == [f"rel_{8:024x}"]
        assert offered["next_cursor"] is None


def test_attention_query_looks_up_just_the_sources_pinned_in_each_packet(lab):
    from workflow_studio_server.store.list_queries import Selection, selected_keys

    service, _ = lab
    statements = []
    db = service.db
    db.set_trace_callback(statements.append)
    try:
        selected_keys(
            service.store,
            "review",
            "lab",
            status="pending",
            selection=Selection(review_deadline=(service.clock(), 3600, 3600, 1800)),
        )
    finally:
        db.set_trace_callback(None)
    (query,) = [q for q in statements if "receipt_source" in q]
    plan = db.execute("EXPLAIN QUERY PLAN " + query).fetchall()
    (lookup,) = [row[3] for row in plan if "SEARCH src" in row[3]]
    assert "id=?" in lookup and "team=?" in lookup, plan
    assert not any("TEMP B-TREE" in row[3] for row in plan), plan


def test_postgres_listing_uses_the_migrated_release_order_and_bound_record_filters(monkeypatch):
    import threading

    from workflow_studio_server.store import migrate
    from workflow_studio_server.store.list_queries import RecordFilter, Selection, selected_keys
    from workflow_studio_server.store.postgres import PostgresStore

    migration = next(m for m in migrate.load() if m.number == 4)
    assert migration.oldest_supported == 1
    assert all(q.startswith("CREATE INDEX") for q in migrate._statements(migration.sql))
    store = object.__new__(PostgresStore)
    store.lock = threading.RLock()
    queries = []

    def execute(sql, **params):
        queries.append((sql, params))
        return []

    monkeypatch.setattr(store, "_run", execute)
    selected_keys(
        store,
        "release",
        "lab",
        selection=Selection("flow", release_status="active", by_version=True),
    )
    selected_keys(
        store,
        "review",
        "lab",
        selection=Selection(
            records=(RecordFilter("a" * 64, "record_id", ("RECORD-123",)),),
            finance=("DEMO",),
            sender="synthetic-user",
            review_deadline=("2026-12-13T03:00:00+00:00", 3600, 600, 1800),
        ),
        status="pending",
        cursor="51",
    )
    (seek, _), (scope, bound) = queries
    order = seek.partition(" ORDER BY ")[2].partition(" DESC")[0].replace("d.data", "data")
    assert order and order in " ".join(migration.sql.split())
    assert "d.kind='release'" in seek and "d.team=:team" in seek
    assert "d.seq < :boundary" in scope and "jsonb_object_keys" in scope
    assert "src.id=pins.key" in scope and "CAST(:checked AS timestamptz)" in scope
    for value in ("RECORD-123", "record_id", "synthetic-user", "DEMO"):
        assert value not in scope and value in bound.values()
