"""F16 rollout from schema 1 and earlier scheduling layouts, interruption and rollback reads on disposable PostgreSQL."""

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from shutil import copyfile
from time import monotonic

import pytest
from workflow_studio_server.row_auth import as_ring
from workflow_studio_server.store import migrate as migrations
from workflow_studio_server.store.postgres import (
    SCHEMA_NUMBER,
    PostgresStore,
    StoreUnavailable,
    connect,
    parse_url,
)

from storage_tests.pg_contract import ADMIN_URL, _url, database  # noqa: F401
from studio_tests.test_checkpoint_fixtures import copy_fixture, writer

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="STUDIO_TEST_DATABASE_URL is not set")

_RING = as_ring(writer.fixture_key())


def _seed_schema_one(url, tmp_path):
    directory = tmp_path / "schema1"
    directory.mkdir()
    first = migrations.MIGRATIONS / "0001_documents.sql"
    copyfile(first, directory / first.name)
    assert migrations.migrate(url, directory=directory) == 1

    # Transfer the retained release's actual signed wait and its store identity.
    # The shared helper verifies each signature and preserves the audit sequences.
    source = tmp_path / "review.sqlite"
    writer.restore(writer.FIXTURES / "1.0.0" / "review.sql", source)

    def opened():
        return PostgresStore(url, key=_RING, build_schema=1)

    copy_fixture(source, opened)
    with closing(opened()) as old:
        assert old.schema_number() == 1
        with old.write() as tx:
            tx.insert(
                "run",
                "deferred",
                "lab",
                {"status": "queued", "not_before": "2026-12-11T07:30:00.999999-05:00"},
            )
            tx.insert(
                "run",
                "source-wait",
                "lab",
                {
                    "status": "recovering",
                    "_source_hold": {
                        "since": "2026-12-11T17:30:00+05:30",
                        "next_at": "2026-12-11T18:01:00+05:30",
                    },
                },
            )
            tx.insert(
                "run",
                "newer-wait",
                "lab",
                {
                    "status": "queued",
                    "_source_hold": {
                        "since": "2026-12-11T07:10:00-05:00",
                        "next_at": "2026-12-11T07:32:00-05:00",
                    },
                },
            )
        return _waiting(old)


def _advance_to(url, tmp_path, initial):
    if initial == 1:
        return
    directory = tmp_path / "earlier"
    directory.mkdir()
    for migration in migrations.load()[:initial]:
        path = migrations.MIGRATIONS / f"{migration.name}.sql"
        if migration.number == 3 and initial == 3:
            # Keep the deployed 27b63fab definition. The later file with the
            # same number cannot replace indexes in an already migrated store.
            path = Path(__file__).parent / "fixtures" / "schema3" / path.name
        copyfile(path, directory / path.name)
    assert migrations.migrate(url, directory=directory) == initial


def _waiting(store):
    (key,) = store.queued("lab", ["awaiting_review"])
    run = store.signed("run", key, "lab")
    assert run[0]["status"] == "awaiting_review"
    review = store.signed("review", run[0]["_review_id"], "lab")
    assert review[0]["status"] == "pending" and review[0]["packet"]["run_id"] == key
    return run, review


def _snapshot(url):
    # Read through a separate connection to see only committed state. Include
    # physical index IDs and ledger times so a drop/rebuild cannot pass as a no-op.
    with closing(connect(parse_url(url))) as db:
        return {
            "schema": db.run("SELECT number,oldest_supported FROM studio_schema WHERE id=1"),
            "ledger": db.run(
                "SELECT number,name,applied_at FROM studio_migrations ORDER BY number"
            ),
            "indexes": db.run(
                "SELECT i.relname,i.oid,x.indisready,x.indisvalid,pg_get_indexdef(i.oid) "
                "FROM pg_index x "
                "JOIN pg_class i ON i.oid=x.indexrelid "
                "WHERE x.indrelid=CAST('documents' AS regclass) ORDER BY i.relname"
            ),
            "revisions": db.run(
                "SELECT to_regclass('studio_audit_revisions') IS NOT NULL, "
                "to_regprocedure('studio_note_audit_revision()') IS NOT NULL, "
                "EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=CAST('documents' AS regclass) "
                "AND tgname='studio_document_revision' AND tgenabled='O')"
            ),
            "documents": db.run(
                "SELECT seq,kind,id,team,body,digest,CAST(data AS text),status,changed_at,"
                "not_before,waits_for,shape,claimed_by FROM documents ORDER BY seq"
            ),
        }


def _check_rollback_reader(url, schema, waiting):
    with closing(PostgresStore(url, key=_RING, build_schema=1, writer=False)) as old:
        assert old.schema_number() == schema and not old.lease.held
        assert _waiting(old) == waiting
        assert old.get("run", "deferred", "lab")["status"] == "queued"
        assert old.get("run", "source-wait", "lab")["status"] == "recovering"


def _check_scheduling(url, waiting):
    with closing(PostgresStore(url, key=_RING)) as current:
        assert current.lease.held and current.schema_number() == SCHEMA_NUMBER
        assert _waiting(current) == waiting
        packet = waiting[1][0]["packet"]
        due = datetime.fromisoformat(packet["expires_at"])
        schedule = current.schedule
        assert schedule.expiry(due, 3600, 8) == [(packet["run_id"], "lab")]
        assert schedule.refresh(due, 8) == [(packet["run_id"], "lab")]
        counts = schedule.queue()
        assert counts[:3] == (3, 0, 2)
        assert counts[5] == "2026-12-11T12:00:00+00:00"
        since = datetime.fromisoformat("2026-12-11T12:00:00+00:00")
        assert schedule.holds(since - timedelta(microseconds=1), 8) == []
        assert schedule.holds(since, 8) == [("source-wait", "lab")]
        assert schedule.holds(since + timedelta(minutes=10), 1) == [("source-wait", "lab")]
        assert schedule.holds(since + timedelta(minutes=10), 1) == [("newer-wait", "lab")]
        assert schedule.ready("2026-12-11T12:30:00.999998+00:00") == []
        assert schedule.ready("2026-12-11T12:30:00.999999+00:00") == [("deferred", "lab")]


def _check_indexes(before, upgraded, initial):
    assert all(ready and valid for _, _, ready, valid, _ in upgraded["indexes"])
    old = {row[0]: row for row in before["indexes"]}
    current = {row[0]: row for row in upgraded["indexes"]}
    assert {
        "documents_journal",
        "generic_ready",
        "generic_expiry",
        "generic_held",
        "generic_refresh",
        "generic_age_running",
        "generic_age_queued",
        "generic_age_held",
        "list_release_version",
    } <= current.keys()
    assert "_review_expires_at" in current["generic_expiry"][-1]
    assert "make_interval" in current["generic_age_held"][-1]
    changed = {name for name in old if old[name][1] != current[name][1]}
    if initial == 3:
        assert "packet" in old["generic_expiry"][-1] and "generic_age_held" not in old
        assert {
            "generic_ready",
            "generic_expiry",
            "generic_held",
            "generic_created",
            "generic_release",
            "generic_retired",
        } <= changed
    if initial == 4:
        assert "generic_age_held" in changed
    return len(current.keys() - old.keys()), len(changed)


@pytest.mark.parametrize("initial", [1, 3, 4, 5])
def test_signed_wait_survives_interrupted_upgrade_retry_and_rollback_reader(
    database,  # noqa: F811
    tmp_path,
    capsys,
    initial,
):
    from pg8000.exceptions import DatabaseError

    url = _url(database)
    waiting = _seed_schema_one(url, tmp_path)
    _advance_to(url, tmp_path, initial)
    before = _snapshot(url)
    assert before["schema"] == [[initial, 1]]
    assert [row[0] for row in before["ledger"]] == list(range(1, initial + 1))
    assert before["revisions"] == [[False, False, False]]
    latest = migrations.load()[-1]
    assert SCHEMA_NUMBER == latest.number == 6
    with pytest.raises(
        StoreUnavailable, match=rf"needs schema {SCHEMA_NUMBER}.*supports 1 to {initial}"
    ):
        with closing(PostgresStore(url, key=_RING)):
            pytest.fail("The current writer opened a database before all schema changes landed.")

    # Fail after the last DDL statement. Only the deliberate error counts.
    interrupted = tmp_path / "interrupted"
    interrupted.mkdir()
    for path in migrations.MIGRATIONS.glob("*.sql"):
        copyfile(path, interrupted / path.name)
    with (interrupted / f"{latest.name}.sql").open("a") as statement:
        statement.write("\nSELECT 1 / 0;\n")
    started = monotonic()
    with pytest.raises(DatabaseError) as failed:
        migrations.migrate(url, directory=interrupted)
    abort_seconds = monotonic() - started
    assert failed.value.args[0]["C"] == "22012"
    assert _snapshot(url) == before
    _check_rollback_reader(url, initial, waiting)

    started = monotonic()
    assert migrations.migrate(url) == SCHEMA_NUMBER
    upgrade_seconds = monotonic() - started
    upgraded = _snapshot(url)
    assert upgraded["schema"] == [[SCHEMA_NUMBER, 1]]
    assert [row[0] for row in upgraded["ledger"]] == list(range(1, SCHEMA_NUMBER + 1))
    assert upgraded["ledger"][:initial] == before["ledger"]
    assert upgraded["documents"] == before["documents"]
    assert upgraded["revisions"] == [[True, True, True]]
    added, rebuilt = _check_indexes(before, upgraded, initial)
    _check_scheduling(url, waiting)
    _check_rollback_reader(url, SCHEMA_NUMBER, waiting)
    started = monotonic()
    assert migrations.migrate(url) == SCHEMA_NUMBER
    repeat_seconds = monotonic() - started
    assert _snapshot(url) == upgraded
    with capsys.disabled():
        print(
            f"\nPostgreSQL schema {initial} to {SCHEMA_NUMBER}, {len(before['documents'])} signed rows, "
            f"{added} new indexes, {rebuilt} replaced. Aborted migration {abort_seconds * 1000:.1f} ms, "
            f"upgrade {upgrade_seconds * 1000:.1f} ms, repeat {repeat_seconds * 1000:.1f} ms."
        )
