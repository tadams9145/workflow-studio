"""The AR-26 writer task (packages/workflow-studio-server/src/workflow_studio_server/row_upgrade.py, lane 7E) on PostgreSQL.

The audit owner's writer-task tests from studio_tests/test_row_upgrade.py run here
unchanged; only the way they make a Studio differs: on a PostgreSQL store, with the
independent anchor journal beside each test's path. Run with the PostgreSQL suite:

    STUDIO_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:<port>/postgres \\
        python -m pytest --noconftest -p no:cacheprovider -o python_files='pg_*.py' storage_tests
"""

import pytest
from workflow_studio_server.row_auth import as_ring
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.postgres import PostgresStore

import studio_tests.test_row_upgrade as ar26
from storage_tests.pg_contract import ADMIN_URL, _admin, _url, database, url  # noqa: F401
from studio_tests.test_row_upgrade import (  # noqa: F401
    test_a_rewrite_refuses_to_change_the_historical_authority_digest,
    test_a_standby_cannot_start_a_row_rewrite,
    test_failed_batch_rolls_back_and_startup_resumes_the_same_task,
    test_writer_startup_rewrites_older_shapes_and_keeps_the_audit_binding,
)

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="STUDIO_TEST_DATABASE_URL is not set")

_CURRENT = {}


def _studio_on(database_url, path, shapes=None):
    store = PostgresStore(
        database_url,
        key=as_ring(ar26.KEY),
        shapes=shapes,
        anchor_file=path.with_name(path.name + ".anchors.sqlite"),
    )
    return Studio(store, key_provider=lambda: ar26.KEY)


@pytest.fixture(autouse=True)
def on_postgresql(url, monkeypatch):  # noqa: F811
    _CURRENT["url"] = url
    monkeypatch.setattr(
        ar26, "studio_at", lambda path, shapes=None: _studio_on(_CURRENT["url"], path, shapes)
    )
    yield
    _CURRENT.clear()


def test_a_restored_database_behind_its_anchors_is_found_by_the_verifier(
    database,  # noqa: F811
    tmp_path,
):
    path = tmp_path / "studio"
    release, signature = ar26.seed(path, count=3)
    # The backup: the database as it was before the rewrite. Its anchors stay where they are.
    backup = database + "_backup"
    admin = _admin()
    admin.run(f"CREATE DATABASE {backup} TEMPLATE {database}")
    admin.close()
    try:
        s = _studio_on(_url(database), path, ar26.ExampleShapes())
        try:
            assert s.store.shape("release", release, ar26.TEAM) == 2
            assert s.store.signed("release", release, ar26.TEAM) == signature
            assert s.audit_chain.verify(ar26.TEAM)["status"] == "ok"
            rewritten = len(ar26.upgrade_events(s))
            assert rewritten == 2
        finally:
            s.close()
        # Restore the backup over the live database, as an operator would after a loss.
        admin = _admin()
        admin.run(f"DROP DATABASE {database} WITH (FORCE)")
        admin.run(f"ALTER DATABASE {backup} RENAME TO {database}")
        admin.close()
        restored = _studio_on(_url(database), path, ar26.ExampleShapes(current=1))
        try:
            # The audit chain's head is behind the last anchor: decisions wait for a
            # release owner's reconciliation, and the rows still verify as signed.
            assert restored.audit_chain.status(ar26.TEAM) == "restore_required"
            assert restored.store.signed("release", release, ar26.TEAM) == signature
            assert restored.store.shape("release", release, ar26.TEAM) == 1
        finally:
            restored.close()
    finally:
        admin = _admin()
        admin.run(f"DROP DATABASE IF EXISTS {backup} WITH (FORCE)")
        admin.close()
