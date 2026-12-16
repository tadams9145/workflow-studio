"""The storage contract and the one-writer rules on a real PostgreSQL server.

Not collected by the guarded suites (the file name does not start with ``test_``). The
pipeline's storage stage runs it against a throwaway server:

    STUDIO_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:8806/postgres \\
        python -m pytest --noconftest -p no:cacheprovider -o python_files='pg_*.py' storage_tests

Every test makes its own database and drops it afterwards. For the Entra sign-in test, the
stage also makes a role that must sign in with a password (a SCRAM line for it in
pg_hba.conf) and names it in STUDIO_TEST_TOKEN_ROLE.
"""

import os
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from workflow_studio_server.contracts import Denied
from workflow_studio_server.store import migrate as migrations
from workflow_studio_server.store.postgres import (
    SCHEMA_NUMBER,
    LeaseLost,
    PostgresStore,
    StoreUnavailable,
    connect,
    parse_url,
)

from storage_tests.contract import *  # noqa: F403
from storage_tests.contract import KEY, Ring

ADMIN_URL = os.environ.get("STUDIO_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="STUDIO_TEST_DATABASE_URL is not set")
os.environ.setdefault("STUDIO_STORE_MAC_KEY", KEY.hex())


def _admin():
    return connect(parse_url(ADMIN_URL), application="studio-test-admin")


def _url(database: str, user: str | None = None) -> str:
    target = parse_url(ADMIN_URL)
    return f"postgresql://{user or target.user}@{target.host}:{target.port}/{database}"


@pytest.fixture
def database():
    name = "studio_t_" + uuid4().hex[:12]
    admin = _admin()
    admin.run(f"CREATE DATABASE {name}")
    try:
        yield name
    finally:
        admin.run(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.close()


@pytest.fixture
def url(database):
    migrations.migrate(_url(database))
    return _url(database)


@pytest.fixture
def holder():
    opened = []
    yield opened
    for store in opened:
        store.close()


@pytest.fixture
def store(url, holder):
    opened = PostgresStore(url, key=KEY)
    holder.append(opened)
    return opened


@pytest.fixture
def tamper(url):
    def tamper(kind, key, team, text):
        db = connect(parse_url(url))
        db.run(
            "UPDATE documents SET body=:text WHERE kind=:kind AND id=:key AND team=:team",
            text=text,
            kind=kind,
            key=key,
            team=team,
        )
        db.close()

    return tamper


@pytest.fixture
def reopen(store, url, holder):
    def reopen(shapes=None):
        for opened in holder:
            opened.close()
        again = PostgresStore(url, key=KEY, shapes=shapes)
        holder.append(again)
        return again

    return reopen


@pytest.fixture
def raw(url):
    def raw(kind, key, team):
        db = connect(parse_url(url))
        [[text]] = db.run(
            "SELECT body FROM documents WHERE kind=:kind AND id=:key AND team=:team",
            kind=kind,
            key=key,
            team=team,
        )
        db.close()
        return text

    return raw


@pytest.fixture
def resign(store, url):
    from workflow_studio_server.contracts import encoded

    def resign(kind, key, team, stored):
        text = encoded(stored)
        db = connect(parse_url(url))
        db.run(
            "INSERT INTO documents (kind, id, team, body, data, digest) VALUES "
            "(:kind, :key, :team, :body, CAST(:data AS jsonb), :digest) ON CONFLICT (kind, id, "
            "team) DO UPDATE SET body=excluded.body, data=excluded.data, digest=excluded.digest",
            kind=kind,
            key=key,
            team=team,
            body=text,
            data=text,
            digest=store._sign(kind, key, team, stored),
        )
        db.close()

    return resign


def test_failed_commit_discards_uncommitted_claim_progress(store):
    from pg8000.exceptions import DatabaseError

    now = "2026-12-11T00:00:00+00:00"
    with store.write() as tx:
        tx.put("run", "ready", "lab", {"status": "queued"})
        store._run("CREATE TEMP TABLE commit_probe (n int UNIQUE DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(DatabaseError) as failed, store.write():
        assert store.claim_next("worker", now).run_id == "ready"
        store.schedule.rejected_hint()
        store.schedule.more_claims = True
        store._run("INSERT INTO commit_probe VALUES (1), (1)")
    assert failed.value.args[0]["C"] == "23505"
    assert not store.schedule.more_claims
    assert store.claim_next("next", now).run_id == "ready"


# The one writer (AR-23) ------------------------------------------------------------


def test_a_second_process_cannot_write_while_the_first_holds_the_lease(store, url, holder):
    standby = PostgresStore(url, key=KEY)
    holder.append(standby)
    assert store.lease.held and not standby.lease.held
    with store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
    assert standby.get("note", "a", "lab") == {"n": 1}  # a standby reads
    with pytest.raises(Denied) as refused, standby.write() as tx:
        tx.put("note", "b", "lab", {"n": 1})
    assert (refused.value.code, refused.value.status) == ("not_writer", 503)
    assert standby.lease.retry_after_seconds() >= 1
    assert not standby.acquire_lease()


def test_when_the_writer_stops_the_standby_becomes_the_writer_and_nothing_is_lost(
    store, url, holder
):
    standby = PostgresStore(url, key=KEY)
    holder.append(standby)
    with store.write() as tx:
        for n in range(20):
            tx.put("run", f"r{n}", "lab", {"status": "queued", "n": n})
    # The stop signal: finish the transaction in hand, release the lease, exit.
    store.release_lease()
    store.close()
    deadline = time.monotonic() + 5
    while not standby.acquire_lease():
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert standby.lease.held
    assert [standby.get("run", f"r{n}", "lab")["n"] for n in range(20)] == list(range(20))
    with standby.write() as tx:
        tx.put("note", "after", "lab", {"n": 1})


def test_a_cut_writer_connection_writes_nothing_more_and_stops(store, url, holder):
    lost = []
    writer = store
    writer._on_lease_lost = lambda: lost.append(True)
    [[pid]] = writer._db.run("SELECT pg_backend_pid()")
    with writer.write() as tx:
        tx.put("note", "kept", "lab", {"n": 1})
    with pytest.raises(LeaseLost), writer.write() as tx:
        tx.put("note", "open", "lab", {"n": 1})
        admin = _admin()
        admin.run("SELECT pg_terminate_backend(:pid)", pid=pid)
        admin.close()
        tx.put("note", "after-cut", "lab", {"n": 1})
    assert lost == [True] and not writer.lease.held
    with pytest.raises(Denied):
        with writer.write() as tx:
            tx.put("note", "later", "lab", {"n": 1})
    reader = PostgresStore(url, key=KEY, writer=False)
    holder.append(reader)
    assert reader.get("note", "kept", "lab") == {"n": 1}
    assert reader.get("note", "open", "lab", required=False) is None
    assert reader.get("note", "after-cut", "lab", required=False) is None
    # The server released the lease with the connection.
    assert reader.acquire_lease()


def test_retry_instants_and_queued_claims_survive_writer_takeover(store, url, holder):
    before = "2026-12-11T12:30:00.999998+00:00"
    due = "2026-12-11T12:30:00.999999+00:00"
    with store.write() as tx:
        tx.put(
            "run",
            "deferred",
            "lab",
            {"status": "queued", "not_before": "2026-12-11T07:30:00.999999-05:00"},
        )
        tx.put(
            "run",
            "held",
            "lab",
            {
                "status": "recovering",
                "_source_hold": {
                    "since": "2026-12-11T12:00:00+00:00",
                    "next_at": "2026-12-11T18:00:00.999999+05:30",
                },
            },
        )
    assert store.claim_next("early", before) is None
    assert store.claim_next("interrupted", due).run_id == "deferred"
    assert store.claim_next("interrupted", due).run_id == "held"
    assert store.claim_next("interrupted", due) is None
    standby = PostgresStore(url, key=KEY)
    holder.append(standby)
    assert not standby.lease.held
    assert store.claim_next("no-takeover", due) is None
    store.release_lease()
    assert standby.acquire_lease()
    assert standby.schedule.queue()[:3] == (2, 0, 1)
    assert standby.claim_next("new-writer", before) is None
    assert standby.claim_next("new-writer", due).run_id == "deferred"
    with standby.write():
        standby.schedule.released("deferred", "lab")
    assert standby.claim_next("new-writer", due).run_id == "deferred"
    assert standby.claim_next("new-writer", due).run_id == "held"
    assert standby.claim_next("new-writer", due) is None


def test_concurrent_claims_never_share_a_run(store, url, holder):
    with store.write() as tx:
        for n in range(40):
            tx.put("run", f"r{n:02}", "lab", {"status": "queued"})
    claims = []
    lock = threading.Lock()

    def claim(worker):
        while (got := store.claim_next(worker, "2026-12-11T00:00:00+00:00")) is not None:
            with lock:
                claims.append(got.run_id)

    threads = [threading.Thread(target=claim, args=(f"w{n}",)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(claims) == [f"r{n:02}" for n in range(40)]


# Schema (section 2.2 item 7) --------------------------------------------------------


def test_a_build_one_schema_lower_starts_and_one_outside_the_range_refuses(
    database, holder, tmp_path
):
    directory = tmp_path / "migrations"
    directory.mkdir()
    source = Path(migrations.MIGRATIONS)
    (directory / "0001_documents.sql").write_text((source / "0001_documents.sql").read_text())
    (directory / "0002_add_index.sql").write_text(
        "-- oldest_supported: 1\nCREATE INDEX documents_changed ON documents (changed_at);\n"
    )
    url = _url(database)
    assert migrations.migrate(url, directory=directory) == 2
    older = PostgresStore(url, key=KEY, build_schema=1)
    holder.append(older)
    assert older.schema_number() == 2
    older.close()
    with pytest.raises(StoreUnavailable):
        PostgresStore(url, key=KEY, build_schema=3)
    (directory / "0003_drop_old_shape.sql").write_text(
        "-- oldest_supported: 2\nDROP INDEX documents_changed;\n"
    )
    assert migrations.migrate(url, directory=directory) == 3
    with pytest.raises(StoreUnavailable):
        PostgresStore(url, key=KEY, build_schema=1)
    assert migrations.migrate(url, directory=directory) == 3  # nothing left to apply


def test_two_migration_jobs_cannot_run_at_once(database):
    url = _url(database)
    holder = connect(parse_url(url))
    holder.run("SELECT pg_advisory_lock(:key)", key=migrations.MIGRATION_KEY)
    try:
        with pytest.raises(StoreUnavailable):
            migrations.migrate(url)
    finally:
        holder.close()
    assert migrations.migrate(url) == SCHEMA_NUMBER


def test_journal_migration_keeps_old_rows_readable_and_orders_both_kinds(database, tmp_path):
    from contextlib import closing

    from workflow_studio_server.recording import entry_id

    directory = tmp_path / "schema1"
    directory.mkdir()
    original = migrations.MIGRATIONS / "0001_documents.sql"
    (directory / original.name).write_text(original.read_text())
    url = _url(database)
    assert migrations.migrate(url, directory=directory) == 1
    with closing(PostgresStore(url, key=KEY, build_schema=1)) as old:
        with old.write() as tx:
            for n in (3, 1, 2):
                kind = "audit_access" if n == 3 else "security_audit"
                tx.insert(kind, entry_id(n), "lab", {"sequence": n})
            tx.insert("security_audit", entry_id(4), "other", {"sequence": 4})
            tx.insert("request", "form", "lab", {"run_id": "r1"})
        before = old._run("SELECT kind,id,team,body,digest FROM documents ORDER BY seq")
    assert migrations.migrate(url) == SCHEMA_NUMBER
    with closing(PostgresStore(url, key=KEY, build_schema=1)) as previous:
        assert (
            previous._run("SELECT kind,id,team,body,digest FROM documents ORDER BY seq") == before
        )
    with closing(PostgresStore(url, key=KEY)) as upgraded:
        assert upgraded.journal_head("lab") == ("audit_access", entry_id(3))
        assert upgraded.journal_count("lab") == 3
        assert upgraded.journal_teams() == ["lab", "other"]
        rows = upgraded.journal_range("lab", after=entry_id(1), reverse=True, limit=2)
        assert [row[2]["sequence"] for row in rows] == [3, 2]
        assert list(upgraded.related_keys("request", "lab", "r1")) == ["form"]
        with upgraded.write() as tx:
            tx.insert("security_audit", entry_id(3), "lab", {"sequence": 3})
        with pytest.raises(Denied, match="integrity_failed"):
            upgraded.journal_range("lab", reverse=True, limit=1)


def test_retention_rechecks_independent_postgres_bindings_after_a_committed_batch(
    url, tmp_path, tamper
):
    from contextlib import closing
    from datetime import timedelta

    from workflow_studio_server import content_access
    from workflow_studio_server.row_auth import as_ring
    from workflow_studio_server.runtime import Studio

    policy = content_access.RetentionPolicy(requests=timedelta(days=1))
    now = "2026-12-08T00:00:00+00:00"
    writer = PostgresStore(url, key=as_ring(KEY), anchor_file=tmp_path / "anchors.sqlite")
    with closing(Studio(writer, key_provider=lambda: KEY, fixtures=False)) as studio:
        with writer.write() as tx:
            for n in range(4):
                key = f"r{n}"
                tx.insert(
                    "run",
                    key,
                    "lab",
                    {
                        "id": key,
                        "team": "lab",
                        "status": "blocked",
                        "finished_at": "2026-12-02T00:00:00+00:00",
                        "receipts": {},
                    },
                )
                tx.insert("request", key, "lab", {"run_id": key})
                tx.insert("type_request", key, "lab", {"synthetic": True})
        for expected in ("r3", "r2"):
            report = content_access.retention_due(studio, "lab", policy, now=now, batch_size=1)
            assert report.more and report.deleted["requests"] == [expected]
            assert content_access.retention_proven(studio, "lab", expected)
            assert studio.get("type_request", expected, "lab", required=False) is None
        state = studio.get("retention_state", "daily_progress", "lab")
        assert studio.get("retention_state", "daily", "lab", required=False) is None
        before = studio.audit_chain.tail("lab")
        tamper("request", "r1", "lab", '{"run_id":"elsewhere"}')
        with pytest.raises(Denied, match="integrity_failed"):
            content_access.retention_due(studio, "lab", policy, now=now, batch_size=1)
        assert studio.get("retention_state", "daily_progress", "lab") == state
        assert studio.audit_chain.tail("lab") == before
        assert studio.get("run", "r1", "lab")
        assert studio.get("type_request", "r1", "lab")
        assert not content_access.retention_proven(studio, "lab", "r1")


def test_journal_upgrade_does_not_erase_or_choke_on_a_damaged_binding(database, tmp_path):
    from contextlib import closing

    directory = tmp_path / "schema1"
    directory.mkdir()
    original = migrations.MIGRATIONS / "0001_documents.sql"
    (directory / original.name).write_text(original.read_text())
    url = _url(database)
    assert migrations.migrate(url, directory=directory) == 1
    with closing(PostgresStore(url, key=KEY, build_schema=1)) as old:
        with old.write() as tx:
            tx.insert("request", "form", "lab", {"run_id": "r1"})
            tx.insert("type_request", "form", "lab", {"synthetic": True})
        old._run("UPDATE documents SET body='{' WHERE kind='request' AND id='form'")
    assert migrations.migrate(url) == SCHEMA_NUMBER
    with closing(PostgresStore(url, key=KEY)) as upgraded:
        with pytest.raises(Denied, match="integrity_failed"):
            upgraded.verify_retention_bindings("lab")
        assert upgraded.get("type_request", "form", "lab") == {"synthetic": True}


@pytest.fixture
def app_role():
    # Requested before ``database``, so it is dropped after the database is gone.
    role = "studio_app_" + uuid4().hex[:8]
    admin = _admin()
    admin.run(f"CREATE ROLE {role} LOGIN")
    try:
        yield role
    finally:
        admin.run(f"DROP ROLE IF EXISTS {role}")
        admin.close()


def test_the_application_role_cannot_change_a_table(app_role, database, holder):
    migrations.migrate(_url(database), grant_to=app_role)
    app = PostgresStore(_url(database, app_role), key=KEY)
    holder.append(app)
    with app.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
    assert app.get("note", "a", "lab") == {"n": 1}
    for statement in (
        "ALTER TABLE documents ADD COLUMN extra TEXT",
        "DROP TABLE documents",
        "CREATE TABLE intruder (n INTEGER)",
        "UPDATE studio_schema SET number = 99",
    ):
        with pytest.raises(Exception) as refused:
            app._db.run(statement)
        assert "permission denied" in str(refused.value) or "must be owner" in str(refused.value)
    app.close()


def test_a_password_in_the_url_is_refused():
    with pytest.raises(ValueError):
        parse_url("postgresql://studio:secret@127.0.0.1:5432/studio")


def test_a_key_ring_binds_the_audit_sequence(store):
    ring_store = store
    ring_store._signer = Ring("k1", KEY)
    with ring_store.write() as tx:
        tx.put("principal", "p", "lab", {"enabled": True}, sequence=7)
    assert ring_store.signed("principal", "p", "lab") == ({"enabled": True}, "k1", 7)


# The Studio on PostgreSQL ------------------------------------------------------------


def test_the_studio_runs_a_reviewed_run_and_a_decision_requeues_it_on_postgresql(
    url, holder, tmp_path
):
    from workflow_studio_sdk import DecisionRequest
    from workflow_studio_server import reviews
    from workflow_studio_server.row_auth import as_ring
    from workflow_studio_server.runtime import Studio

    from studio_tests.security_fixtures import publish_active
    from studio_tests.test_reviews import workflow

    store = PostgresStore(url, key=as_ring(KEY), anchor_file=tmp_path / "anchors.sqlite")
    holder.append(store)
    studio = Studio(store, key_provider=lambda: KEY)
    spec = workflow()
    studio.save("lab", spec, 0)
    release = publish_active(studio, "lab", spec.id, 1)["id"]
    run = studio.submit("lab", release, {"case_id": "CASE-1042"}, "pg-review")
    assert studio.work_next()
    assert studio.get("run", run["id"], "lab")["status"] == "awaiting_review"
    saved = reviews.ReviewRecord.model_validate(studio.items("review", "lab")[0])
    request = DecisionRequest(
        packet_digest=saved.packet_digest,
        decision="approve",
        reason="Checked the synthetic proposal and source evidence.",
        idempotency_key="pg-decision",
    )
    reviews.decide(studio, "lab", "reviewer", saved.packet.id, request)
    assert studio.get("run", run["id"], "lab")["status"] == "queued"
    assert studio.work_next()
    assert studio.view("lab", run["id"])["status"] == "completed"
    studio.close()

    # A restart on the same database recovers and reads the finished run.
    again = PostgresStore(url, key=as_ring(KEY), anchor_file=tmp_path / "anchors.sqlite")
    holder.append(again)
    restarted = Studio(again, key_provider=lambda: KEY)
    assert restarted.view("lab", run["id"])["status"] == "completed"
    restarted.close()


# Speed (section 2.2 item 11), measured locally; the pipeline's figure is a separate proof.


def test_reads_and_writes_with_1000_runs_and_200_waiting_reviews(store, capsys):
    with store.write() as tx:
        for n in range(1000):
            tx.put("run", f"run{n:04}", "lab", {"status": "completed", "steps": [n] * 50})
        for n in range(200):
            tx.put("review", f"rev{n:03}", "lab", {"status": "pending", "packet": {"n": n}})
    reads, writes = [], []
    for n in range(200):
        start = time.perf_counter()
        store.get("run", f"run{n * 5:04}", "lab")
        store.list_page("review", "lab", status="pending")
        reads.append(time.perf_counter() - start)
        start = time.perf_counter()
        with store.write() as tx:
            tx.put("run", f"run{n:04}", "lab", {"status": "queued", "n": n})
        writes.append(time.perf_counter() - start)
    p95 = lambda values: sorted(values)[int(len(values) * 0.95)]  # noqa: E731
    with capsys.disabled():
        print(
            f"\n7B2 local speed: read p95 {p95(reads) * 1000:.1f} ms, write p95 {p95(writes) * 1000:.1f} ms"
        )
    assert p95(reads) < 0.5 and p95(writes) < 1.0


# Normal start-up: settings -> open_service -> create_hosted_app ---------------------


@pytest.fixture
def hosted_on_postgresql(url, tmp_path):
    from contextlib import ExitStack

    from fastapi.testclient import TestClient
    from workflow_studio_server import hosted

    from studio_tests.test_pricing_hosted import PUBLIC, principal

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    config = hosted.load_config(
        {
            "STUDIO_SIGN_IN_MODE": "entra",
            "STUDIO_LISTEN_HOST": "0.0.0.0",
            "STUDIO_PORT": "8000",
            "STUDIO_PUBLIC_BASE_URL": PUBLIC,
            "STUDIO_DATABASE_URL": url,
            "STUDIO_AUDIT_ANCHOR_FILE": str(tmp_path / "anchors.sqlite"),
        }
    )
    assert config.database_url == url and config.database is None
    with ExitStack() as stack:

        def start():
            service = hosted.open_service(config, tmp_path)
            stack.callback(service.close)
            app = hosted.create_hosted_app(config, service, ui_directory=ui, worker=False)
            return service, app

        service, app = start()

        def sign_in(oid, *roles, target=app):
            client = stack.enter_context(TestClient(target, base_url=PUBLIC))
            client.headers.update(principal(oid, *roles))
            session = client.get("/api/session")
            assert session.status_code == 200, session.text
            client.headers["x-studio-csrf"] = session.json()["csrf"]
            return client

        yield service, app, sign_in, start


def test_the_review_flow_runs_through_normal_start_up_on_postgresql(hosted_on_postgresql):
    from workflow_studio_server.store.postgres import PostgresStore

    from studio_tests import test_pricing_hosted

    service, app, sign_in, _start = hosted_on_postgresql
    assert isinstance(service.store, PostgresStore) and service.store.lease.held
    test_pricing_hosted.test_the_seven_step_choreography_runs_with_object_id_subjects(
        (service, app, sign_in)
    )


def test_a_second_studio_started_normally_is_a_standby(hosted_on_postgresql):
    from studio_tests.test_pricing_hosted import REQUESTER

    service, _app, sign_in, start = hosted_on_postgresql
    standby, standby_app = start()
    assert service.store.lease.held and not standby.store.lease.held
    # The writer has already recorded this person's roles, so the standby's sign-in reads.
    sign_in(REQUESTER, "Requester")
    client = sign_in(REQUESTER, "Requester", target=standby_app)
    assert client.get("/api/runs").status_code == 200
    refused = client.post("/api/submissions", json={})
    assert refused.status_code == 503 and refused.headers["Retry-After"] == "1"
    assert refused.json()["code"] == "not_writer"
    health = client.get("/healthz?probe=ready")
    assert health.status_code == 200  # a standby is ready and reports it is not the writer


# AR-26 on PostgreSQL: the store side of the writer's row rewrite (the task itself is
# packages/workflow-studio-server/src/workflow_studio_server/row_upgrade.py on the 7E branch, bac0f79). This drives the same store calls the
# task makes: rows, shape, signed, tx.put(sequence=original), progress in the batch's own
# transaction, a batch interrupted mid-way, and a restart that resumes.


class _Envelope:
    """note goes to shape 2 by an envelope-only upgrade: the product body is unchanged."""

    def __init__(self, current):
        from workflow_studio_server.store.interface import KindShape

        self.note = KindShape(current=current, readable=2)

    def of(self, kind):
        from workflow_studio_server.store.interface import KindShape

        return self.note if kind == "note" else KindShape()

    def upgrade(self, kind, shape, body):
        return dict(body)


def _rewrite(store, *, batch=100, stop_after=None):
    from workflow_studio_server.store import IDENTITY

    progress = store.get("row_upgrade", "progress", "_store", required=False) or {"rewritten": 0}
    done = 0
    keys = [(k, i, t) for k, i, t, _ in store.rows("note") if (k, i, t) != IDENTITY]
    for start in range(0, len(keys), batch):
        with store.write() as tx:
            for kind, key, team in keys[start : start + batch]:
                if store.shape(kind, key, team) >= 2:
                    continue
                body, _name, sequence = store.signed(kind, key, team)
                tx.put(kind, key, team, body, sequence=sequence)
                done += 1
                if stop_after is not None and done > stop_after:
                    raise RuntimeError("the writer stopped mid-batch")
            progress["rewritten"] = sum(
                1 for k, i, t, _ in store.rows("note") if store.shape(k, i, t) == 2
            )
            tx.put("row_upgrade", "progress", "_store", progress)
    return done


def test_the_writer_rewrites_rows_in_batches_and_resumes_after_a_stop(url, holder):
    from workflow_studio_server.contracts import digest

    first = PostgresStore(url, key=Ring("k1", KEY))
    holder.append(first)
    with first.write() as tx:
        for n in range(250):
            tx.put("note", f"n{n:03}", "lab", {"text": f"note {n}"}, sequence=n + 1)
    before = {f"n{n:03}": (digest(first.get("note", f"n{n:03}", "lab")), n + 1) for n in range(250)}
    first.close()

    writer = PostgresStore(url, key=Ring("k1", KEY), shapes=_Envelope(current=2))
    holder.append(writer)
    with pytest.raises(RuntimeError):
        _rewrite(writer, stop_after=150)  # stops inside the second batch of 100
    shapes = [writer.shape("note", f"n{n:03}", "lab") for n in range(250)]
    assert shapes.count(2) == 100 and shapes.count(1) == 150  # the second batch rolled back
    assert writer.get("row_upgrade", "progress", "_store")["rewritten"] == 100
    writer.close()

    restarted = PostgresStore(url, key=Ring("k1", KEY), shapes=_Envelope(current=2))
    holder.append(restarted)
    assert _rewrite(restarted) == 150  # resumes from what was committed
    assert _rewrite(restarted) == 0
    for n in range(250):
        key = f"n{n:03}"
        body, name, sequence = restarted.signed("note", key, "lab")
        assert restarted.shape("note", key, "lab") == 2 and name == "k1"
        # The historical authority binding holds: same product digest, same audit sequence.
        assert (digest(body), sequence) == before[key]
    assert restarted.get("row_upgrade", "progress", "_store")["rewritten"] == 250
    # The build before, taught shape 2 but writing shape 1, still reads every row.
    restarted.close()
    older = PostgresStore(url, key=Ring("k1", KEY), shapes=_Envelope(current=1))
    holder.append(older)
    assert older.get("note", "n249", "lab") == {"text": "note 249"}


# Entra sign-in (section 2.2 item 9) against a synthetic identity endpoint on this machine.
# The storage stage makes a role that must sign in with a password (SCRAM) and names it in
# STUDIO_TEST_TOKEN_ROLE; its password is set to the synthetic token for each test.

TOKEN_ROLE = os.environ.get("STUDIO_TEST_TOKEN_ROLE", "")


@pytest.fixture
def identity_endpoint():
    import http.server
    import json
    import secrets
    import threading
    import time

    issued = {"token": "synthetic-" + secrets.token_hex(16), "calls": 0}
    header = "synthetic-" + secrets.token_hex(8)

    class Endpoint(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            issued["calls"] += 1
            if self.headers.get("X-IDENTITY-HEADER") != header:
                self.send_response(401)
                self.end_headers()
                return
            body = json.dumps(
                {"access_token": issued["token"], "expires_on": str(int(time.time()) + 3600)}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    environ = {
        "IDENTITY_ENDPOINT": f"http://127.0.0.1:{server.server_address[1]}/msi/token",
        "IDENTITY_HEADER": header,
    }
    try:
        yield issued, environ
    finally:
        server.shutdown()


@pytest.mark.skipif(not TOKEN_ROLE, reason="STUDIO_TEST_TOKEN_ROLE is not set")
def test_entra_sign_in_uses_a_fresh_token_as_the_password(database, identity_endpoint, tmp_path):
    from workflow_studio_server import hosted

    issued, environ = identity_endpoint
    migrations.migrate(_url(database), grant_to=TOKEN_ROLE)
    admin = _admin()
    admin.run(f"ALTER ROLE {TOKEN_ROLE} PASSWORD '{issued['token']}'")
    admin.close()
    settings = {
        "STUDIO_DATABASE_URL": _url(database, TOKEN_ROLE),
        "STUDIO_DATABASE_AUTH": "entra",
        "STUDIO_AUDIT_ANCHOR_FILE": str(tmp_path / "anchors.sqlite"),
        **environ,
    }
    config = hosted.load_config(settings)
    assert config.database_auth == "entra" and issued["calls"] == 0  # settings call nothing
    service = hosted.open_service(config, tmp_path, settings)
    try:
        assert service.store.lease.held and issued["calls"] == 1
        assert service.store._db.run("SELECT current_user") == [[TOKEN_ROLE]]
    finally:
        service.close()
    # A token the database does not accept stops the start; the token is never shown.
    issued["token"] = "synthetic-wrong-token"
    with pytest.raises(StoreUnavailable) as refused:
        hosted.open_service(hosted.load_config(settings), tmp_path, settings)
    assert "synthetic-wrong-token" not in str(refused.value)
    # Without the platform's endpoint, entra sign-in never starts.
    with pytest.raises(hosted.HostedConfigError) as named:
        hosted.load_config({k: v for k, v in settings.items() if not k.startswith("IDENTITY_")})
    assert named.value.code == "database_auth_unavailable"


def test_a_hosted_writer_that_loses_its_connection_stops_and_a_standby_takes_over(
    url, tmp_path, holder
):
    from workflow_studio_server import hosted

    settings = {
        "STUDIO_DATABASE_URL": url,
        "STUDIO_AUDIT_ANCHOR_FILE": str(tmp_path / "anchors.sqlite"),
    }
    config = hosted.load_config(settings)
    stops = []
    writer = hosted.open_service(config, tmp_path, settings, on_lease_lost=lambda: stops.append(1))
    standby = hosted.open_service(config, tmp_path, settings, on_lease_lost=lambda: None)
    try:
        assert writer.store.lease.held and not standby.store.lease.held
        [[pid]] = writer.store._db.run("SELECT pg_backend_pid()")
        admin = _admin()
        admin.run("SELECT pg_terminate_backend(:pid)", pid=pid)
        admin.close()
        with pytest.raises(LeaseLost):
            writer.put("note", "after-cut", "lab", {"n": 1})
        assert stops == [1] and not writer.store.lease.held
        with pytest.raises(Denied):
            writer.put("note", "later", "lab", {"n": 1})
        # The server released the lock with the session, so a standby becomes the writer.
        assert standby.store.acquire_lease()
        standby.put("note", "from-standby", "lab", {"n": 1})
        assert standby.get("note", "after-cut", "lab", required=False) is None
    finally:
        writer.close()
        standby.close()
