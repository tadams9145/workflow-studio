"""Local checks for the upgrade drill. Its actual UAT-3 archive run is a separate command."""

import secrets
import sqlite3
from contextlib import closing

import pytest
from workflow_studio_server.runtime import Studio

from scripts import qualify_studio_upgrade as launcher
from scripts import studio_upgrade_scenario as scenario


def test_historical_process_is_only_for_an_empty_seed_directory(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    assert launcher.source_for("seed", tmp_path) == source
    for step in (
        "resolve_canvas",
        "resolve_python",
        "upgrade",
        "drain",
        "resume",
        "restore",
        "replay",
        "verify",
    ):
        assert launcher.source_for(step, tmp_path) == launcher.ROOT
    with pytest.raises(ValueError):
        launcher.source_for("downgrade", tmp_path)
    (tmp_path / "seed.sqlite").touch()
    with pytest.raises(FileExistsError):
        launcher.source_for("seed", tmp_path)


@pytest.mark.parametrize("column", ["body", "digest", "missing"])
def test_preservation_verifies_exact_body_and_signature_even_for_equivalent_json(tmp_path, column):
    path = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE documents (kind, id, team, body, digest)")
        db.execute("""INSERT INTO documents VALUES ('release', 'r', 'lab', '{}', 'check')""")
    before = launcher.frozen_rows(path)
    assert len(before) == 1
    with closing(sqlite3.connect(path)) as db, db:
        if column == "body":
            db.execute("UPDATE documents SET body = '{ }'")
        elif column == "digest":
            db.execute("UPDATE documents SET digest = 'another check'")
        else:
            db.execute("DELETE FROM documents")
    with pytest.raises(AssertionError, match="release"):
        launcher.require_preserved(before, path)


def test_consumer_replay_must_match_existing_effect(tmp_path):
    path = tmp_path / "effects.sqlite"
    original = {"request_id": "example", "route": "one"}
    assert scenario.consume(path, "first", original)
    assert not scenario.consume(path, "first", original)
    assert scenario.consume(path, "second", original)
    with pytest.raises(AssertionError, match="effect"):
        scenario.consume(path, "first", {**original, "route": "different"})


@pytest.fixture
def seeded(tmp_path):
    # The suite forbids subprocesses. Exercise the same transitions in process, with two
    # explicitly unowned drafts. The executable separately seeds its real historical source.
    key = secrets.token_bytes(32)
    state = scenario.run("seed", tmp_path, {}, key)
    with closing(Studio(tmp_path / "seed.sqlite", key_provider=lambda: key)) as service:
        for workflow in (scenario.HISTORICAL, "service-brief"):
            draft = service.get("draft", workflow, "lab")
            draft.pop("authoring_surface")
            with service.store.write() as tx:
                tx.put("draft", workflow, "lab", draft)
    return key, state


def test_current_source_drill_exercises_restored_anchor_and_effect_gap(tmp_path, seeded):
    key, state = seeded
    result = launcher.exercise(
        tmp_path, state, lambda phase, s: scenario.run(phase, tmp_path, s, key)
    )
    assert result["replay_anchor"] > result["restore_anchor"]
    assert result["restored_effect"] == "suppressed"
    assert result["restored_conflict"] == "rejected"
    assert result["second_decision"] == "not_in_review"
    assert result["approved"] == 2 and result["returned"] == 2
    assert result["effects"] == 2
    assert result["restore_gap"] == 1
    assert result["legacy_owner"] == "unresolved"
    assert result["historical_projection"] == "same_pin"
    assert "old_writer" not in result
    assert result["historical_seed_guard"] == "nonempty_directory_refused"
    assert result["sqlite_second_open"] == "store_in_use"
    for owner, other in (("canvas", "python"), ("python", "canvas")):
        proof = result["legacy_resolution"][owner]
        assert proof["recorded_author"] == "author"
        assert proof["saved_revision"] == proof["revision"] + 1
        assert proof["other_surface"] == other
        assert proof["other_save"] == "authoring_surface_mismatch"
        assert proof["second_resolution"] == "draft_conflict"
        assert proof["unrecorded_author"] == "permission_denied"
        with closing(
            Studio(tmp_path / f"resolve_{owner}.sqlite", key_provider=lambda: key)
        ) as copy:
            record = copy.get("draft", "service-brief", "lab")
            assert (
                record["authoring_surface"] == owner
                and record["revision"] == proof["saved_revision"]
            )
            assert copy.get("draft_surface_resolution", "service-brief", "lab")["actor"] == "author"
    for name in ("seed", "current", "restore"):
        with closing(Studio(tmp_path / f"{name}.sqlite", key_provider=lambda: key)) as original:
            assert "authoring_surface" not in original.get("draft", "service-brief", "lab")
            assert (
                original.get("draft_surface_resolution", "service-brief", "lab", required=False)
                is None
            )
    assert result["tombstone"] == "abandoned"
    assert result["exact_retries"] == 4
    assert result["changed_retry"] == "request_key_reused"
    assert result["resume_anchor"] == result["verify_anchor"]
    assert result["unchanged_rows"] > 10
    assert result["rollback"] == "roll_forward"
    with pytest.raises(RuntimeError, match="resolution evidence for python"):
        launcher.require_upgrade(
            {
                **result,
                "historical_projection": "export_blocked",
                "scheduler": "legacy_backfilled",
                "legacy_resolution": {"canvas": result["legacy_resolution"]["canvas"]},
            }
        )


def test_resolution_copies_cannot_change_frozen_releases(tmp_path, seeded):
    key, state = seeded

    def step(phase, data):
        answer = scenario.run(phase, tmp_path, data, key)
        if phase == "resolve_canvas":
            with closing(sqlite3.connect(tmp_path / "resolve_canvas.sqlite")) as db, db:
                db.execute("DELETE FROM documents WHERE kind = 'release'")
        return answer

    with pytest.raises(AssertionError, match="historical release document"):
        launcher.exercise(tmp_path, state, step)


@pytest.mark.parametrize(
    ("projection", "scheduler"),
    [
        ("same_pin", "legacy_backfilled"),
        ("export_blocked", "unavailable"),
        ("export_blocked", "already_scheduled"),
    ],
)
def test_real_drill_requires_both_historical_adapters(projection, scheduler):
    with pytest.raises(RuntimeError):
        launcher.require_upgrade({"historical_projection": projection, "scheduler": scheduler})


def test_reapplied_effect_on_restored_database_cannot_pass_using_intact_copy(
    tmp_path, seeded, monkeypatch
):
    key, state = seeded
    original = scenario._effect

    def lose_receipt(service, path, row):
        # Hide a second application from any check looking only at the final row count.
        if service.store.path.name == "restore.sqlite" and row["key"] == state["intents"][2]["key"]:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM effects WHERE run_id=?", (row["run"],))
        return original(service, path, row)

    monkeypatch.setattr(scenario, "_effect", lose_receipt)
    with pytest.raises(AssertionError, match="effect was replayed"):
        launcher.exercise(
            tmp_path, state, lambda phase, data: scenario.run(phase, tmp_path, data, key)
        )


def test_changed_consumer_digest_stops_restored_copy_before_a_new_decision(tmp_path, seeded):
    key, state = seeded

    def step(phase, data):
        answer = scenario.run(phase, tmp_path, data, key)
        if phase == "restore":
            with closing(sqlite3.connect(tmp_path / "effects.sqlite")) as db, db:
                db.execute(
                    "UPDATE effects SET outcome=? WHERE run_id=?",
                    ("0" * 64, data["intents"][2]["run"]),
                )
        return answer

    with pytest.raises(AssertionError, match="anchored result"):
        launcher.exercise(tmp_path, state, step)
    with closing(Studio(tmp_path / "restore.sqlite", key_provider=lambda: key)) as restored:
        for row in state["intents"][2:]:
            assert restored.get(scenario.admission.RUNS, row["run"], "lab")["status"] == "in_review"


def test_mere_reconciliation_is_not_a_replay_receipt():
    with pytest.raises(RuntimeError, match="restored consumer"):
        launcher.require_upgrade(
            {
                "historical_projection": "export_blocked",
                "scheduler": "legacy_backfilled",
                "restored_effect": "suppressed",
                "restored_conflict": "rejected",
            }
        )


def test_upgrade_rejects_the_old_launcher_claim_without_distinct_ownership_and_lock_evidence():
    with pytest.raises(RuntimeError, match="historical"):
        launcher.require_upgrade(
            {
                "historical_projection": "export_blocked",
                "scheduler": "legacy_backfilled",
                "restored_effect": "suppressed",
                "restored_conflict": "rejected",
                "second_decision": "not_in_review",
                "old_writer": "blocked",
            }
        )
