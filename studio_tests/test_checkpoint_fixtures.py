"""Every kept set resumes on this build (AR-22, F12).

Open each synthetic run at the time the set was written. The PostgreSQL suite also uses
the same replay checks after restoring the verified documents through the store interface.
"""

import json
from datetime import datetime, timedelta
from importlib.metadata import version
from pathlib import Path

import pytest
from workflow_studio_sdk import DecisionRequest, ReviewRecord
from workflow_studio_sdk import __version__ as sdk_version
from workflow_studio_server import __version__ as server_version
from workflow_studio_server import reviews
from workflow_studio_server.row_auth import as_ring
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store import IDENTITY, SQLiteStore

from scripts import write_checkpoint_fixtures as writer

SETS = sorted(path.parent for path in writer.FIXTURES.glob("*/manifest.json"))
RUNS = [
    pytest.param(kept, run, id=f"{kept.name}-{run['waits']}")
    for kept in SETS
    for run in json.loads((kept / "manifest.json").read_text(encoding="utf-8"))["runs"]
]
ORIGINAL = {"queued", "claimed", "after-step", "retry", "review", "decided"}
EXTRA = {"interrupt", "resume", "pre-flush", "post-flush"}
LIBRARIES = {"workflow-studio-server", "workflow-studio-sdk", "langgraph", "langchain-core"}


def _manifest(kept: Path) -> dict:
    return json.loads((kept / "manifest.json").read_text(encoding="utf-8"))


def test_the_first_set_is_kept_and_each_set_names_what_wrote_it():
    assert SETS and SETS[0].name == "1.0.0"
    for kept in SETS:
        manifest = _manifest(kept)
        waits = {run["waits"] for run in manifest["runs"]}
        if kept.name == "1.0.0":
            assert manifest["schema_version"] == 1
            assert set(manifest["libraries"]) == LIBRARIES
            assert waits == ORIGINAL
        else:
            assert manifest["schema_version"] == 2
            assert set(manifest["libraries"]) == LIBRARIES | {"langgraph-checkpoint"}
            assert manifest["build"] == manifest["libraries"]["workflow-studio-server"]
            assert manifest["layout"] >= 2 and manifest["executor"] >= 1
            assert waits == ORIGINAL | EXTRA


def test_this_builds_workflow_library_has_a_kept_set():
    """Keep a new set when the layout, executor or either LangGraph package changes."""
    current = {
        "workflow-studio-server": server_version,
        "workflow-studio-sdk": sdk_version,
        **{name: version(name) for name in ("langgraph", "langgraph-checkpoint", "langchain-core")},
    }
    assert any(
        manifest.get("layout") == writer.LAYOUT
        and manifest.get("executor") == writer.EXECUTOR
        and manifest.get("build") == current["workflow-studio-server"]
        and manifest["libraries"] == current
        for manifest in map(_manifest, SETS)
    ), f"Write a checkpoint set for {current} with scripts/write_checkpoint_fixtures.py"


def restore_files(tmp_path, kept, run):
    point = run["store"].removesuffix(".sqlite")
    database = tmp_path / run["store"]
    anchors = tmp_path / f"{run['store']}.anchors.sqlite"
    writer.restore(kept / f"{point}.sql", database)
    writer.restore(kept / f"{point}.anchors.sql", anchors)
    return database, anchors


def copy_fixture(database, destination):
    """Seed a *fresh* test database only, verifying signatures before and after transfer.

    Audit hashes and anchors name the original store identity. Bind that identity before
    reopening to write any other documents. Preserve row order and audit sequences.
    """
    source = SQLiteStore(database, key=as_ring(writer.fixture_key()))
    try:
        target = destination()
        try:
            assert [row[:3] for row in target.rows()] == [IDENTITY]
            with target.write() as tx:
                tx.put(*IDENTITY, source.get(*IDENTITY))
        finally:
            target.close()
        target = destination()
        try:
            with target.write() as tx:
                for kind, key, team, _ in source.rows():
                    if (kind, key, team) != IDENTITY:
                        body, _, seq = source.signed(kind, key, team)
                        tx.insert(kind, key, team, body, sequence=seq)
            assert list(target.rows()) == list(source.rows())
        finally:
            target.close()
    finally:
        source.close()


def replay(service, kept, run):
    manifest = _manifest(kept)
    team = manifest["team"]
    moment = datetime.fromisoformat(manifest["written_at"]) + timedelta(minutes=1)
    service.clock = lambda: moment.isoformat()
    service.hold_clock = lambda: moment
    run_id = run["id"]
    before = service.view(team, run_id)
    assert before["status"] == run["opens_as"]
    if manifest["schema_version"] == 2:
        stored = service.get("run", run_id, team)
        assert stored["next_node"] == run["next_node"]
        assert stored["_execution"]["checkpoint"] == {
            **{key: manifest[key] for key in ("build", "layout", "executor")},
            **{
                key: manifest["libraries"][key]
                for key in ("langgraph", "langgraph-checkpoint", "langchain-core")
            },
        }
        if run["waits"] in {"pre-flush", "post-flush"}:
            assert not service.store.checkpoint_ids(team, run_id)
            assert not service.keys("checkpoint_cleanup", "_store")
    committed = {node: before["receipts"][node] for node in run["committed"]}
    if run.get("decide"):
        if run["waits"] == "interrupt":
            assert service.work_next()
            assert service.view(team, run_id)["status"] == "awaiting_review"
        (item,) = service.items("review", team, limit=10_000)
        record = ReviewRecord.model_validate(item)
        reviews.decide(
            service,
            team,
            "reviewer",
            record.packet.id,
            DecisionRequest(
                packet_digest=record.packet_digest,
                decision=run["decide"],
                reason="Resumed a kept checkpoint on the current build.",
                idempotency_key=f"resume-{run['waits']}",
            ),
        )
    evidence = service.items("review", team)
    for _ in range(20):
        if not service.work_next():
            break
    after = service.view(team, run_id)
    assert after["status"] == run["ends"], after.get("reason")
    assert {node: after["receipts"][node] for node in committed} == committed
    assert service.items("review", team) == evidence
    if evidence:
        assert len(evidence) == 1 and evidence[0]["decision"]
        assert sum(row["node_id"] == "review" for row in service.items("receipt", team)) == 1
    assert service.audit_chain.verify(team, cache=False)["status"] == "ok"
    assert not service.store.checkpoint_ids(team, run_id)
    assert service.get("checkpoint_head", run_id, team, required=False) is None
    assert not service.keys("checkpoint_cleanup", "_store")


@pytest.mark.parametrize(("kept", "run"), RUNS)
def test_a_kept_waiting_run_resumes_on_this_build(tmp_path, kept, run):
    database, _ = restore_files(tmp_path, kept, run)
    service = Studio(database, key_provider=writer.fixture_key)
    try:
        replay(service, kept, run)
    finally:
        service.close()


def test_transfer_to_a_fresh_store_preserves_signed_evidence_and_identity(tmp_path):
    kept = SETS[0]
    run = next(r for r in _manifest(kept)["runs"] if r["waits"] == "decided")
    database, anchors = restore_files(tmp_path, kept, run)
    copy_path = tmp_path / "copy.sqlite"
    copy_fixture(database, lambda: SQLiteStore(copy_path, key=as_ring(writer.fixture_key())))
    anchors.rename(tmp_path / "copy.sqlite.anchors.sqlite")
    service = Studio(copy_path, key_provider=writer.fixture_key)
    try:
        replay(service, kept, run)
    finally:
        service.close()


def test_generator_captures_resume_before_the_next_checkpoint_and_before_publish(tmp_path):
    manifest = writer.write(tmp_path)
    row = next(run for run in manifest["runs"] if run["waits"] == "resume")
    assert row["opens_as"] == "recovering"
    assert row["next_node"] == "publish"
    assert "review" in row["committed"] and "publish" not in row["committed"]
    store = SQLiteStore(tmp_path / row["store"], key=as_ring(writer.fixture_key()))
    try:
        head = store.get("checkpoint_head", row["id"], "lab")
        checkpoint = store.get_checkpoint("lab", row["id"], head["id"])
        writes = {write["channel"]: write["value"] for write in checkpoint["writes"]}
        (review,) = store.keys("review", "lab")
        decision = store.get("review", review, "lab")["decision"]
        assert writes["__resume__"] == [decision["id"]]
        assert writes["__interrupt__"][0]["value"] == {"review_id": review}
    finally:
        store.close()
