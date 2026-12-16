"""Run `python scripts/qualify_studio_upgrade.py` from the candidate checkout.

The fixed UAT-3 commit creates a synthetic SQLite store in an empty temporary directory.
Only the current code opens copies, including the deliberately stale restore. This exercises
a roll-forward after a cutover stop, never a downgrade of an upgraded store. No input DB,
customer configuration, running service, external signing material or network is needed.
A passing receipt requires both the corrected pricing projection and the durable scheduler.
"""

import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[1]
if not TYPE_CHECKING and __package__:
    from .gate_sources import SOURCES, UAT, baseline, historical_files
else:
    # Isolated scenario subprocesses do not include the script directory on sys.path.
    sys.path.insert(0, str(ROOT / "scripts"))
    from gate_sources import SOURCES, UAT, baseline, historical_files

FROZEN = {
    "abandoned_request",
    "release",
    "release_governance",
    "type_release_evidence",
    "case_replay",
    "type_cases",
    "draft",
    "draft_governance",
    "pricing_v2_sent",
    "pricing_v2_record",
    "pricing_v2_result",
    "pricing_v2_run",
    "pricing_v2_admission",
    "security_audit",
    "audit_access",
}
type State = dict[str, Any]
type Rows = dict[tuple[str, str], tuple[bytes, bytes]]


def frozen_rows(path: Path) -> Rows:
    """Compare the bytes in SQLite, including the original keyed check, without re-encoding."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT kind, id, CAST(body AS BLOB), CAST(digest AS BLOB) "
            "FROM documents WHERE team='lab'"
        )
        frozen = {}
        for kind, identity, body, check in rows:
            if kind not in FROZEN:
                continue
            if kind == "pricing_v2_run" and json.loads(body)["status"] == "in_review":
                continue
            if kind == "pricing_v2_admission" and json.loads(body)["state"] == "being_admitted":
                continue
            frozen[kind, identity] = body, check
        return frozen


def require_preserved(before: Rows, path: Path) -> None:
    after = frozen_rows(path)
    for row, original in before.items():
        if after.get(row) != original:
            raise AssertionError(f"Lost or modified historical {row[0]} document")


def exercise(directory: Path, seed: State, step: Callable[[str, State], State]) -> State:
    historical = directory / "seed.sqlite"
    current = directory / "current.sqlite"
    before = frozen_rows(historical)
    # A dedicated case runner needs no generic case_replay document. Preserve any present.
    missing = FROZEN - {"case_replay"} - {kind for kind, _ in before}
    if missing:
        raise AssertionError(f"Absent historical records: {sorted(missing)}")
    # Each copy follows a complete process exit. A database rollback must leave the
    # independent anchor stream and the consumer's effects at their NEWER positions.
    # Ownership is a one-time decision. Exercise each origin on its own historical
    # database and anchor copy so neither branch can bias the main cutover.
    editable = {("draft", "service-brief"), ("draft_governance", "service-brief")}
    protected = {row: record for row, record in before.items() if row not in editable}
    for target in ("resolve_canvas", "resolve_python", "current"):
        shutil.copyfile(historical, directory / f"{target}.sqlite")
        shutil.copyfile(
            directory / "seed.sqlite.anchors.sqlite", directory / f"{target}.sqlite.anchors.sqlite"
        )
        if target != "current":
            seed = step(target, seed)
            require_preserved(protected, directory / f"{target}.sqlite")
            require_preserved(before, historical)
    state = step("upgrade", seed)
    require_preserved(before, current)
    # Resume the new acknowledgement first. The backup then holds both original
    # packets in review, before the independent decisions and the second effect.
    state = step("drain", state)
    shutil.copyfile(current, directory / "restore.sqlite")
    # This is a launcher guard. The separate SQLite check exercises the real file lock.
    try:
        source_for("seed", directory)
    except FileExistsError:
        state["report"]["historical_seed_guard"] = "nonempty_directory_refused"
    else:
        raise AssertionError("Historical seeding was selectable in a nonempty drill")
    state = step("resume", state)
    require_preserved(before, current)
    shutil.copyfile(
        directory / "current.sqlite.anchors.sqlite", directory / "restore.sqlite.anchors.sqlite"
    )
    state = step("restore", state)
    require_preserved(before, directory / "restore.sqlite")
    state = step("replay", state)
    require_preserved(before, directory / "restore.sqlite")
    state = step("verify", state)
    require_preserved(before, current)
    return {**state["report"], "unchanged_rows": len(before), "rollback": "roll_forward"}


def source_for(phase: str, directory: Path) -> Path:
    if phase == "seed":
        if any(directory.glob("*.sqlite*")):
            raise FileExistsError("The historical reader requires a new empty drill.")
        return directory / "source"
    if phase not in {
        "resolve_canvas",
        "resolve_python",
        "upgrade",
        "drain",
        "resume",
        "restore",
        "replay",
        "verify",
    }:
        raise ValueError("Unknown upgrade drill phase")
    return ROOT


def _archive(target: Path) -> None:
    if not os.path.lexists(ROOT / ".git") and os.environ.get("GATE_INPUTS"):
        path = Path(os.environ["GATE_INPUTS"]) / "uat-3.tar"
        files = (
            historical_files(path.read_bytes())
            if path.is_file() and not path.is_symlink()
            else None
        )
    else:
        files = baseline(ROOT, Path(os.environ.get("GATE_CACHE", ROOT / ".demo-tmp/cache")))
    if files is None:
        raise RuntimeError("The upgrade requires local UAT-3 history or its pinned uat-3.tar")
    for name, contents in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)


def _offline(event: str, args: tuple[Any, ...]) -> None:
    if (event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6)) or event in {
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "subprocess.Popen",
        "os.system",
    }:
        raise RuntimeError("The upgrade scenario must run entirely in process")


def _child() -> None:
    request = json.load(sys.stdin)
    directory = Path.cwd()
    if directory.parent != (ROOT / ".demo-tmp").resolve() or not directory.name.startswith(
        "upgrade-"
    ):
        raise RuntimeError("Run the upgrade drill from its launcher")
    phase = request["phase"]
    root = source_for(phase, directory)
    socket.has_ipv6 = False
    sys.addaudithook(_offline)
    sys.path[:0] = [str(root / p) for p in SOURCES] + [str(ROOT / "scripts")]
    import studio_upgrade_scenario as scenario

    state = scenario.run(phase, directory, request["state"], bytes.fromhex(request["key"]))
    for name, module in sys.modules.items():
        if name.startswith("workflow_studio_") and (origin := getattr(module, "__file__", None)):
            if not any(Path(origin).resolve().is_relative_to(root / path) for path in SOURCES):
                raise RuntimeError(f"{name} loaded from the wrong build")
    print(json.dumps(state))


def _candidate() -> str:
    # Include uncommitted Python sources when qualifying a local integration checkout.
    checksum = hashlib.sha256()
    for source in SOURCES:
        for path in sorted((ROOT / source).rglob("*.py")):
            checksum.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
            checksum.update(hashlib.sha256(path.read_bytes()).digest())
    return checksum.hexdigest()


def require_upgrade(result: State) -> None:
    """The same-build unit exercise alone is insufficient for a qualification receipt."""
    if result["historical_projection"] != "export_blocked":
        raise RuntimeError("A pre-correction release must never export a new caller")
    if result["scheduler"] != "legacy_backfilled":
        raise RuntimeError("The scheduler must recognize and migrate the historical admission")
    if (
        result.get("restored_effect") != "suppressed"
        or result.get("restored_conflict") != "rejected"
        or result.get("second_decision") != "not_in_review"
    ):
        raise RuntimeError("The restored consumer must refuse duplicate and conflicting effects")
    if (
        result.get("historical_seed_guard") != "nonempty_directory_refused"
        or result.get("sqlite_second_open") != "store_in_use"
    ):
        raise RuntimeError("The historical seed guard and SQLite lock need separate evidence")
    for owner, other in (("canvas", "python"), ("python", "canvas")):
        proof = result.get("legacy_resolution", {}).get(owner, {})
        if (
            proof.get("recorded_author") != "author"
            or proof.get("other_surface") != other
            or proof.get("unrecorded_author") != "permission_denied"
            or proof.get("second_resolution") != "draft_conflict"
            or proof.get("other_save") != "authoring_surface_mismatch"
            or proof.get("revision") != 1
            or proof.get("saved_revision") != 2
        ):
            raise RuntimeError(f"Missing historical draft resolution evidence for {owner}")


def qualify() -> State:
    scratch = ROOT / ".demo-tmp"
    scratch.mkdir(exist_ok=True)
    key = secrets.token_hex(32)
    candidate = _candidate()
    with tempfile.TemporaryDirectory(prefix="upgrade-", dir=scratch) as work:
        directory = Path(work)
        _archive(directory / "source")

        def step(phase: str, state: State) -> State:
            # subprocess.run terminates and reaps the one child on any interruption.
            completed = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "_child"],
                input=json.dumps({"phase": phase, "state": state, "key": key}),
                env={
                    "HOME": work,
                    "TMPDIR": work,
                    "LANGSMITH_TRACING": "false",
                    "LANGCHAIN_TRACING_V2": "false",
                },
                text=True,
                cwd=work,
                stdout=subprocess.PIPE,
                check=True,
                timeout=120,
            )
            answer = json.loads(completed.stdout)
            if not isinstance(answer, dict):
                raise RuntimeError(f"Invalid result from {phase}")
            return answer

        result = exercise(directory, step("seed", {}), step)
        require_upgrade(result)
        if candidate != _candidate():
            raise RuntimeError(
                "Candidate source changed during the drill. Repeat on a stable build."
            )
    return {
        "baseline": UAT,
        "candidate_python_sha256": candidate,
        "profile": "synthetic-sqlite",
        **result,
    }


def _interrupted(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("The upgrade drill requires assertions enabled")
    if sys.argv[1:] == ["_child"]:
        _child()
    elif sys.argv[1:]:
        raise SystemExit("Usage: python scripts/qualify_studio_upgrade.py")
    else:
        signal.signal(signal.SIGTERM, _interrupted)
        signal.signal(signal.SIGHUP, _interrupted)
        print(json.dumps(qualify(), indent=2))
