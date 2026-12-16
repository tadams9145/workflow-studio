"""Write a set of checkpoint fixtures (AR-22; 06-SPECS section 2.2, item 10).

A set is a SQLite store holding synthetic runs paused at each point where a run can wait,
kept in the repository with the library versions that wrote it, and a manifest that says
where each run waits and how it ends. `studio_tests/test_checkpoint_fixtures.py` resumes
every kept set on the current build. A set is written once, at a release tag or when the
workflow library's version or the checkpoint's layout changes, and never rewritten:

    python scripts/write_checkpoint_fixtures.py

The store's key is derived from a fixed label, so the set holds no secret. Synthetic only.
"""

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

from workflow_studio_sdk import __version__ as sdk_version
from workflow_studio_server import __version__ as server_version
from workflow_studio_server.checkpoint_lifecycle import EXECUTOR, LAYOUT
from workflow_studio_server.checkpoint_lifecycle import LIBRARIES as NATIVE

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "studio_tests/fixtures/checkpoints"
LABEL = b"workflow-studio checkpoint fixtures, synthetic"
TEAM = "lab"
LIBRARIES = {
    "workflow-studio-server": server_version,
    "workflow-studio-sdk": sdk_version,
    **{name: version(name) for name in NATIVE},
}


def fixture_key() -> bytes:
    return hashlib.sha256(LABEL).digest()


class Stop(BaseException):
    """A process stop: it passes every handler in the runtime, as a real one would."""


def _stop_at(stage: str, node: str = "") -> Callable[..., None]:
    def boundary(current: str, _run_id: str, node_id: str = "") -> None:
        if current == stage and (not node or node_id == node):
            raise Stop(current)

    return boundary


def write(directory: Path) -> dict[str, object]:
    """One store for each waiting point, so that no paused run is claimed by another's worker."""
    from workflow_studio_sdk import DecisionRequest, ReviewRecord
    from workflow_studio_server import governance, reviews
    from workflow_studio_server.checkpoints import LocalCheckpoints
    from workflow_studio_server.contracts import Operation
    from workflow_studio_server.fixtures import review_template
    from workflow_studio_server.runtime import RetryableFixtureError, Studio

    def opened(name: str) -> Studio:
        return Studio(directory / f"{name}.sqlite", key_provider=fixture_key)

    def started(name: str, workflow: str, case: str) -> tuple[Studio, str]:
        service = opened(name)
        if workflow == "service-review":
            service.save(TEAM, review_template(), 0)
        release = service.publish(TEAM, workflow, 1)
        if governance.state(service, TEAM, release["id"])["status"] != "active":
            service.activate(TEAM, release["id"], actor="publisher")
        run = service.submit(TEAM, release["id"], {"case_id": case}, f"checkpoint-{name}")
        return service, str(run["id"])

    def stopped(service: Studio, stage: str, node: str = "") -> None:
        with patch.object(service, "_boundary", _stop_at(stage, node)):
            try:
                service.work_next()
            except Stop:
                return
        raise AssertionError(f"the run did not reach {stage}")

    def stop_after_resume(service: Studio) -> None:
        # Pending writes and the next checkpoint can be submitted concurrently. Raising
        # only in put_writes can let publish commit. Hold the next checkpoint instead.
        resumed = Event()

        def boundary(stage: str, _run_id: str, _node: str = "") -> None:
            if stage == "review_resume_saved":
                resumed.set()

        def stop(*_args: object, **_kwargs: object) -> None:
            if not resumed.wait(5):
                raise AssertionError("The resume write did not land.")
            raise Stop("review_resume_saved")

        with (
            patch.object(service, "_boundary", boundary),
            patch.object(LocalCheckpoints, "put", stop),
        ):
            try:
                service.work_next()
            except Stop:
                return
        raise AssertionError("The resume checkpoint was not reached.")

    def awaiting(service: Studio, run_id: str) -> None:
        for _ in range(20):
            if service.view(TEAM, run_id)["status"] == "awaiting_review":
                return
            assert service.work_next()
        raise AssertionError("The review was not reached.")

    runs: list[dict[str, object]] = []
    written_at = None

    def kept(name: str, service: Studio, run_id: str, **expect: object) -> None:
        nonlocal written_at
        written_at = written_at or service.clock()
        run = service.get("run", run_id, TEAM)
        committed = sorted(service.view(TEAM, run_id)["receipts"])
        service.close()
        # Opening a store recovers what a stopped process left; read that from a copy, so the
        # kept store stays exactly as the process left it.
        with tempfile.TemporaryDirectory(prefix="workflow-studio-checkpoint-") as scratch:
            for path in directory.glob(f"{name}.sqlite*"):
                shutil.copyfile(path, Path(scratch) / path.name)
            copy = Studio(Path(scratch) / f"{name}.sqlite", key_provider=fixture_key)
            try:
                opens_as = copy.view(TEAM, run_id)["status"]
            finally:
                copy.close()
        runs.append(
            {
                "store": f"{name}.sqlite",
                "id": run_id,
                "waits": name,
                "opens_as": opens_as,
                "next_node": run["next_node"],
                "committed": committed,
                **expect,
            }
        )

    # Admitted and waiting for a worker.
    service, run_id = started("queued", "service-brief", "CASE-1042")
    kept("queued", service, run_id, ends="completed")

    # A worker claimed it and stopped before its first step.
    service, run_id = started("claimed", "service-brief", "CASE-1042")
    stopped(service, "claimed")
    kept("claimed", service, run_id, ends="completed")

    # Stopped after one step's receipt was committed; that step is not run again.
    service, run_id = started("after-step", "service-brief", "CASE-1042")
    stopped(service, "after_commit", "customer")
    kept("after-step", service, run_id, ends="completed")

    # A known no-effect failure was recorded; the process stopped before the next attempt.
    service, run_id = started("retry", "service-brief", "CASE-1042")
    original, persist = service.invoke, service.put
    failures: list[object] = []

    def transient_once(operation: Operation, values: dict[str, Any]) -> dict[str, Any]:
        if not failures:
            failures.append(operation)
            raise RetryableFixtureError()
        return original(operation, values)

    def stop_after_the_failure(kind: str, key: str, team: str, body: dict[str, Any]) -> None:
        persist(kind, key, team, body)
        execution = body.get("_execution", {}) if kind == "run" else {}
        if execution.get("phase") == "ready" and execution.get("node_attempts", {}).get("case"):
            raise Stop("retry_recorded")

    with (
        patch.object(service, "invoke", transient_once),
        patch.object(service, "put", stop_after_the_failure),
    ):
        try:
            service.work_next()
            raise AssertionError("the retry point was not reached")
        except Stop:
            pass
    assert failures
    kept("retry", service, run_id, ends="completed")

    # Paused for an independent reviewer.
    service, run_id = started("review", "service-review", "CASE-1042")
    awaiting(service, run_id)
    kept("review", service, run_id, ends="completed", decide="approve")

    # LangGraph has saved the interrupt. The worker has not recorded the wait yet.
    service, run_id = started("interrupt", "service-review", "CASE-1042")
    stopped(service, "review_interrupt_saved")
    kept("interrupt", service, run_id, ends="completed", decide="approve")

    # The same independent decision at four subsequent durability boundaries.
    for name, stage, node in (
        ("decided", "", ""),
        ("resume", "review_resume_saved", ""),
        ("pre-flush", "after_commit", "publish"),
        ("post-flush", "checkpoint_flush_complete", ""),
    ):
        service, run_id = started(name, "service-review", "CASE-1042")
        awaiting(service, run_id)
        (item,) = service.items("review", TEAM, limit=2)
        record = ReviewRecord.model_validate(item)
        assert record.packet.run_id == run_id
        reviews.decide(
            service,
            TEAM,
            "reviewer",
            record.packet.id,
            DecisionRequest(
                packet_digest=record.packet_digest,
                decision="approve",
                reason="Checked the synthetic brief for the checkpoint fixture.",
                idempotency_key=f"checkpoint-{name}",
            ),
        )
        if stage == "review_resume_saved":
            stop_after_resume(service)
        elif stage:
            stopped(service, stage, node)
        kept(name, service, run_id, ends="completed")
    return {
        "schema_version": 2,
        "build": server_version,
        "layout": LAYOUT,
        "executor": EXECUTOR,
        "written_at": written_at,
        "team": TEAM,
        "key": "sha256 of LABEL in scripts/write_checkpoint_fixtures.py",
        "libraries": LIBRARIES,
        "runs": runs,
    }


def dump(database: Path) -> str:
    with sqlite3.connect(database) as connection:
        return "\n".join(connection.iterdump()) + "\n"


def restore(dumped: Path, database: Path) -> None:
    """Rebuild a kept store from its dump."""
    with sqlite3.connect(database) as connection:
        connection.executescript(dumped.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    args = parser.parse_args()
    name = (
        f"{server_version}-layout{LAYOUT}-executor{EXECUTOR}-sdk{sdk_version}"
        f"-lg{LIBRARIES['langgraph']}-cp{LIBRARIES['langgraph-checkpoint']}"
        f"-core{LIBRARIES['langchain-core']}"
    )
    target = args.fixtures / name
    if target.exists():
        print(f"A set for {name} is kept already; a kept set is never rewritten.")
        return 1
    with tempfile.TemporaryDirectory(prefix="workflow-studio-checkpoints-") as scratch:
        staging = Path(scratch)
        manifest = write(staging)
        target.mkdir(parents=True)
        # Kept as text: the repository holds no database files, and a dump can be read.
        for item in sorted(staging.iterdir()):
            if item.name.endswith(".sqlite"):
                kept = item.name.removesuffix(".sqlite").replace(".sqlite", "")
                (target / f"{kept}.sql").write_text(dump(item), encoding="utf-8")
        (target / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    print(f"Wrote {target}: {len(manifest['runs'])} waiting runs")  # type: ignore[arg-type]
    return 0


if __name__ == "__main__":
    sys.exit(main())
