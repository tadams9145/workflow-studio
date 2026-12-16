"""AR-22 / F12 replay on the disposable PostgreSQL stage used by pg_contract."""

import pytest
from workflow_studio_server.row_auth import as_ring
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.postgres import PostgresStore
from workflow_studio_server.worker import Writer

from storage_tests.pg_contract import ADMIN_URL, database, url  # noqa: F401
from studio_tests.test_checkpoint_fixtures import RUNS, copy_fixture, replay, restore_files, writer

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="STUDIO_TEST_DATABASE_URL is not set")


@pytest.mark.parametrize(("kept", "run"), RUNS)
def test_waiting_fixture_survives_writer_takeover_on_postgresql(tmp_path, url, kept, run):  # noqa: F811
    database_path, anchors = restore_files(tmp_path, kept, run)

    def opened():
        return PostgresStore(url, key=as_ring(writer.fixture_key()), anchor_file=anchors)

    copy_fixture(database_path, opened)
    holder = opened()
    try:
        standby = Studio(opened(), key_provider=writer.fixture_key)
        try:
            assert not standby.store.lease.held
            if run["waits"] in {"pre-flush", "post-flush"}:
                assert standby.keys("checkpoint_cleanup", "_store")
                assert standby.store.checkpoint_ids("lab", run["id"])
                assert not Writer(standby).step()
                holder.release_lease()
                assert not Writer(standby).step()
            else:
                holder.release_lease()
                assert standby.store.acquire_lease()
                standby.recover_worker()
            assert standby.store.lease.held
            replay(standby, kept, run)
        finally:
            standby.close()
    finally:
        holder.close()


def test_postgres_cleanup_rollback_preserves_authority_until_takeover(tmp_path, url):  # noqa: F811
    from studio_tests.test_checkpoint_lifecycle import assert_removed, decide, submit

    def opened():
        store = PostgresStore(
            url, key=as_ring(writer.fixture_key()), anchor_file=tmp_path / "anchors.sqlite"
        )
        return Studio(store, key_provider=writer.fixture_key)

    service = opened()
    try:
        run_id = submit(service, review=True)
        assert service.work_next()
        review = decide(service)

        def stop(stage, *_):
            if stage == "checkpoint_cleanup_deleted":
                raise writer.Stop(stage)

        service._boundary = stop
        with pytest.raises(writer.Stop, match="checkpoint_cleanup_deleted"):
            service.work_next()
        evidence = service.store.signed("run", run_id, "lab")
        assert evidence[0]["status"] == "completed" and evidence[2] > 0
        standby = opened()
        try:
            assert not standby.store.lease.held
            assert standby.keys("checkpoint_cleanup", "_store")
            assert standby.get("checkpoint_head", run_id, "lab")
            assert standby.store.checkpoint_ids("lab", run_id)
            service.store.release_lease()
            assert not Writer(standby).step()
            assert standby.store.lease.held
            assert_removed(standby, run_id)
            assert standby.store.signed("run", run_id, "lab") == evidence
            assert standby.get("review", review["packet"]["id"], "lab") == review
            assert standby.audit_chain.verify("lab", cache=False)["status"] == "ok"
        finally:
            standby.close()
    finally:
        service.close()
