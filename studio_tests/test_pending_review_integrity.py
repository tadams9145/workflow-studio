"""Pending packet damage must not wait for expiry or turn idle polls into scans."""

from contextlib import closing
from datetime import datetime, timedelta

import pytest
from workflow_studio_server import due_work
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.testing import connection

from studio_tests.test_version_lifecycle import active, waiting


@pytest.mark.parametrize("damage", ["signature", "removed", "unreadable"])
def test_dispatch_checks_waiting_binding_without_loading_bodies_on_idle(tmp_path, damage):
    with closing(Studio(tmp_path / "damage.sqlite")) as studio:
        spec, release = active(studio)
        run, _ = waiting(studio, spec, release, "damaged")
        db = connection(studio)
        predicate = " WHERE kind='review' AND team='lab' AND id=?"
        change = {
            "signature": "UPDATE documents SET digest='invalid'",
            "removed": "DELETE FROM documents",
            "unreadable": "UPDATE documents SET body='not JSON'",
        }
        db.execute(change[damage] + predicate, (run["_review_id"],))
        statements = []
        db.set_trace_callback(statements.append)
        try:
            assert not studio.work_next()
        finally:
            db.set_trace_callback(None)
        assert not any("SELECT body,digest" in statement for statement in statements)
        healthy = studio.submit("lab", release["id"], spec.example_input, "healthy")
        assert studio.work_next()
        assert studio.get("run", healthy["id"], "lab")["status"] == "awaiting_review"
        assert studio.get("run", run["id"], "lab")["reason"]["code"] == "review_integrity"


def test_missing_packet_time_is_found_among_earlier_waits_in_one_bounded_turn(
    tmp_path, monkeypatch
):
    with closing(Studio(tmp_path / "backlog.sqlite")) as studio:
        spec, release = active(studio)
        damaged, _ = waiting(studio, spec, release, "damaged")
        db = connection(studio)
        # Unverifiable earlier waits must not delay a directly discoverable
        # packet failure. A future retry by itself does not justify reading them.
        future = (datetime.fromisoformat(studio.clock()) + timedelta(minutes=5)).isoformat()
        with studio.store.write() as tx:
            for n in range(101):
                tx.put(
                    "run",
                    f"wait-{n}",
                    "lab",
                    {
                        "id": f"wait-{n}",
                        "status": "awaiting_review",
                        "_review_id": f"p-{n}",
                        "_refresh_at": future,
                        "_review_expires_at": future,
                    },
                )
            tx.put("run", "later", "lab", {"status": "queued", "not_before": future})
        db.execute("UPDATE documents SET digest='invalid' WHERE kind='run' AND id LIKE 'wait-%'")
        db.execute(
            "UPDATE documents SET body='{}' WHERE kind='review' AND id=?", (damaged["_review_id"],)
        )
        checked = []
        original = studio._verified_run

        def track(team, key):
            checked.append((key, team))
            return original(team, key)

        monkeypatch.setattr(studio, "_verified_run", track)
        assert not studio.work_next()
        assert checked == []
        healthy = studio.submit("lab", release["id"], spec.example_input, "healthy")
        with studio.lock:
            assert due_work.deadlines(studio)
        assert (damaged["id"], "lab") in checked and len(checked) <= due_work.BATCH_SIZE
        assert studio.get("run", damaged["id"], "lab")["reason"]["code"] == "review_integrity"
        assert studio.work_next()
        assert studio.get("run", healthy["id"], "lab")["status"] == "awaiting_review"
