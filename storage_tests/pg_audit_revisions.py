"""Verify the audit revision fence with an older build and a restricted PostgreSQL role."""

from contextlib import closing
from shutil import copyfile

import pytest
from workflow_studio_server.contracts import Denied
from workflow_studio_server.store import migrate
from workflow_studio_server.store.postgres import SCHEMA_NUMBER, PostgresStore, connect, parse_url

from storage_tests.contract import KEY
from storage_tests.pg_contract import ADMIN_URL, _url, app_role, database  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="STUDIO_TEST_DATABASE_URL is not set")


def test_unsubmitted_forms_are_distinct_from_missing_accepted_requests(
    database,  # noqa: F811
):
    url = _url(database)
    migrate.migrate(url)
    with closing(PostgresStore(url, key=KEY)) as store:
        form = {"release_id": "rel_" + "a" * 24, "form_digest": "b" * 64, "inputs": {}}
        with store.write() as tx:
            tx.put("type_request", "c" * 64, "lab", form)
            tx.put("type_request", "d" * 64, "lab", {**form, "run_id": None})
            tx.put(
                "run",
                "continued",
                "lab",
                {
                    "team": "lab",
                    "id": "continued",
                    "_continues": {
                        "run_id": "r000",
                        "review_id": "original",
                        "sources": [{"after": "v2"}],
                    },
                },
            )
            for n in range(104):
                run_id = f"r{n:03}"
                tx.put("run", run_id, "lab", {"id": run_id})
                tx.put("request", f"k{n}", "lab", {"run_id": run_id})
        store.verify_retention_bindings("lab")
        with store.write() as tx:
            tx.delete("request", "k103", "lab")
        with pytest.raises(Denied, match="integrity_failed"):
            store.verify_retention_bindings("lab")


def test_legacy_rows_and_app_writes_participate_in_the_revision_fence(
    app_role,  # noqa: F811
    database,  # noqa: F811
    tmp_path,
):
    schema1 = tmp_path / "schema1"
    schema1.mkdir()
    first = migrate.MIGRATIONS / "0001_documents.sql"
    copyfile(first, schema1 / first.name)
    admin_url = _url(database)
    app_url = _url(database, app_role)
    assert migrate.migrate(admin_url, directory=schema1, grant_to=app_role) == 1
    with closing(PostgresStore(app_url, key=KEY, build_schema=1)) as legacy:
        with legacy.write() as tx:
            tx.insert("request", "key", "lab", {"run_id": "r"})
        signed = legacy.signed("request", "key", "lab")

    assert migrate.migrate(admin_url, grant_to=app_role) == SCHEMA_NUMBER
    with closing(PostgresStore(app_url, key=KEY)) as current:
        assert current.signed("request", "key", "lab") == signed
        before = current.retention_revision("lab")
        assert before is not None
        with current.write() as tx:
            assert current.retention_revision("lab", writing=True) == before
            tx.put("note", "test", "lab", {"n": 1})
            tx.put("run", "other", "elsewhere", {"id": "other"})
        assert current.retention_revision("lab") == before
        with pytest.raises(RuntimeError, match="synthetic"):
            with current.write() as tx:
                tx.put("type_request", "key", "lab", {"synthetic": True})
                assert current.retention_revision("lab", writing=True) != before
                raise RuntimeError("synthetic")
        assert current.retention_revision("lab") == before
        with current.write() as tx:
            tx.put("type_request", "key", "lab", {"synthetic": True})
            after = current.retention_revision("lab", writing=True)
        assert current.retention_revision("lab") == after != before

    with closing(PostgresStore(app_url, key=KEY, build_schema=1)) as legacy:
        assert legacy.signed("request", "key", "lab") == signed
        with legacy.write() as tx:
            tx.put("run", "r", "lab", {"id": "r"})

    with closing(PostgresStore(app_url, key=KEY)) as current:
        updated = current.retention_revision("lab")
        assert updated.authority > after.authority
        with closing(connect(parse_url(admin_url))) as external:
            external.run("UPDATE documents SET body='{}' WHERE kind='request' AND id='key'")
            changed = current.retention_revision("lab")
            assert changed.bindings > updated.bindings
            # A direct move invalidates both workspace views. A concurrent write
            # in a different workspace must never make the local witness unavailable.
            external.run("BEGIN")
            try:
                external.run("UPDATE documents SET body='{}' WHERE team='elsewhere'")
                assert current.retention_revision("lab") == changed
            finally:
                external.run("ROLLBACK")
            external.run("UPDATE documents SET team='third' WHERE kind='request'")
            assert current.retention_revision("lab") != changed
            assert current.retention_revision("third").bindings > 0
