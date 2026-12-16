"""Use the exported pricing project from a clean folder against a running local Studio.

Start the Studio in the foreground with --demo and activate the pricing review first.
Supply the synthetic access codes as one JSON line on standard input:
{"developer": "...", "reviewer": "..."}
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".demo-tmp"
WORKFLOW_ID = "finance-acr-demo-v1"
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_ENTRIES = 100
# The same names the Studio download accepts, limited to the flat generated project.
_SAFE_NAME = re.compile(r"(?!\.{1,2}$)(?!.*\.$)[a-zA-Z0-9._-]{1,200}")
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.IGNORECASE)
_LOOPBACK = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{3,4}")
_URL_HOST = re.compile(r"[a-z][a-z0-9+.-]*://([^\s/:'\"\\)>]+)", re.IGNORECASE)


def _invalid() -> ValueError:
    return ValueError("The project contains an invalid file entry.")


def _checked(files: dict[str, str]) -> dict[str, str]:
    seen: set[str] = set()
    if not files or len(files) > MAX_ENTRIES:
        raise _invalid()
    for name, text in files.items():
        if (
            type(name) is not str
            or type(text) is not str
            or not _SAFE_NAME.fullmatch(name)
            or _RESERVED.match(name)
            or name.lower() in seen
        ):
            raise _invalid()
        seen.add(name.lower())
    return files


def write_project(files: dict[str, str], destination: Path) -> dict[str, str]:
    """Write checked project files into a new or empty real folder."""
    _checked(files)
    try:
        destination.mkdir()
    except FileExistsError:
        if destination.is_symlink() or not destination.is_dir() or any(destination.iterdir()):
            raise
    for name, text in files.items():
        with (destination / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    return files


def extract_archive(archive: Path, destination: Path) -> dict[str, str]:
    """Unpack a downloaded project ZIP without following its paths, links or sizes."""
    files: dict[str, str] = {}
    try:
        if archive.stat().st_size > MAX_ARCHIVE_BYTES:
            raise _invalid()
        with ZipFile(archive) as bundle:
            entries = bundle.infolist()
            if len(entries) > MAX_ENTRIES or sum(e.file_size for e in entries) > MAX_ARCHIVE_BYTES:
                raise _invalid()
            for entry in entries:
                linked = (entry.external_attr >> 16) & 0o170000 not in (0, 0o100000)
                if entry.is_dir() or linked or entry.flag_bits & 0x1 or entry.filename in files:
                    raise _invalid()
                files[entry.filename] = bundle.read(entry).decode("utf-8")
    except (BadZipFile, UnicodeDecodeError, NotImplementedError, RuntimeError):
        raise _invalid() from None
    return write_project(files, destination)


def external_hosts(files: dict[str, str]) -> set[str]:
    """Every address the project text names other than the local loopback."""
    hosts = {host for text in files.values() for host in _URL_HOST.findall(text)}
    return hosts - {"127.0.0.1"}


def _single(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise SystemExit(f"Expected exactly one {pattern} in the build output.")
    return matches[0]


def _active_release(client: object) -> str:
    call = client._call  # type: ignore[attr-defined]
    versions = [item for item in call("GET", "/api/releases") if item["workflow_id"] == WORKFLOW_ID]
    for version in sorted(versions, key=lambda item: -item["version"]):
        if call("GET", f"/api/releases/{version['id']}/governance")["status"] == "active":
            return str(version["id"])
    raise SystemExit("Activate the pricing review before running this check.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--origin", required=True, help="Running Studio, http://127.0.0.1:PORT")
    parser.add_argument(
        "--artifacts", required=True, type=Path, help="Fresh output of scripts/build_sdk.py"
    )
    parser.add_argument(
        "--wheelhouse",
        required=True,
        type=Path,
        help="Folder of locked third-party wheels for this platform",
    )
    parser.add_argument(
        "--archive", type=Path, help="Project ZIP downloaded from the Studio (optional)"
    )
    args = parser.parse_args()
    if not _LOOPBACK.fullmatch(args.origin):
        parser.error("Use an explicit http://127.0.0.1:PORT origin.")
    sdk = _single(args.artifacts.resolve(), "workflow_studio_sdk-*-py3-none-any.whl")
    dependencies = sorted(args.wheelhouse.resolve().glob("*.whl"))
    if not dependencies:
        parser.error("The wheelhouse holds no wheels.")
    try:
        codes = json.loads(sys.stdin.readline(2049))
        developer, reviewer = codes["developer"], codes["reviewer"]
        if not all(type(code) is str and 0 < len(code) <= 512 for code in (developer, reviewer)):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        parser.error("Supply the developer and reviewer access codes as JSON on standard input.")

    from workflow_studio_sdk import Client, DecisionRequest

    with Client.loopback(args.origin) as client:
        client.sign_in_fixture(developer)
        release_id = _active_release(client)
        served = client._call("GET", f"/api/releases/{release_id}/integration")
        runs_before = {run["id"] for run in client.history()}
    files = _checked(served["files"])
    lock = json.loads(files["consumer-lock.json"])
    if lock != served["manifest"] or lock["release_id"] != release_id:
        raise RuntimeError("The served project does not match the active release.")
    if f"-{lock['generator_version']}-" not in sdk.name:
        raise RuntimeError("The built SDK wheel does not match the exported project.")
    if external_hosts(files):
        raise RuntimeError("The exported project names an address that is not local.")

    SCRATCH.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="pricing-export-", dir=SCRATCH) as directory:
        scratch = Path(directory)
        project = scratch / "project"
        if args.archive is None:
            write_project(files, project)
        elif extract_archive(args.archive, project) != files:
            raise RuntimeError("The downloaded archive differs from the active release's project.")
        vendor = project / "vendor"
        vendor.mkdir()
        for wheel in [*dependencies, sdk]:
            shutil.copyfile(wheel, vendor / wheel.name)

        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": directory,
            "UV_CACHE_DIR": str(scratch / "uv-cache"),
            "UV_LINK_MODE": "copy",
            "UV_NO_CONFIG": "1",
            "UV_OFFLINE": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "LANGCHAIN_TRACING_V2": "false",
            "LANGSMITH_TRACING": "false",
            "NO_PROXY": "127.0.0.1",
        }
        python = scratch / "env/bin/python"

        def run(label: str, arguments: list[str], stdin: str | None = None) -> str:
            # Child output can echo request content, so a failure reports its label only.
            done = subprocess.run(
                arguments,
                cwd=project,
                env=environment,
                input=stdin if stdin is not None else "",
                text=True,
                capture_output=True,
                timeout=120,
            )
            if done.returncode:
                raise RuntimeError(f"{label} failed with exit {done.returncode}; output withheld.")
            return done.stdout

        def worker(script: str, *arguments: str) -> dict[str, object]:
            command = [str(python), script, "--origin", args.origin, "--database", "worker.sqlite"]
            output = run(f"{script} {arguments[0]}", [*command, *arguments], developer + "\n")
            return dict(json.loads(output))

        def settled(action: str, expected: str) -> dict[str, object]:
            deadline = time.monotonic() + 30
            while True:
                result = worker("worker.py", action, "--key", key)
                if result["state"] == expected or time.monotonic() > deadline:
                    return result
                time.sleep(0.5)

        run(
            "create environment", ["uv", "venv", "--python", sys.executable, str(python.parents[1])]
        )
        install = ["uv", "pip", "install", "--no-index", "--python", str(python)]
        run("install local wheels", [*install, "-r", "requirements.txt"])
        run("generated unit tests", [str(python), "-m", "unittest", "test_worker"])

        key = f"export-{uuid4().hex}"
        submitted = worker("pricing_request.py", "--key", key)
        if submitted["state"] == "waiting":
            submitted = {**submitted, **settled("inspect", "awaiting_review")}
        if submitted["state"] != "awaiting_review" or not submitted["review_id"]:
            raise RuntimeError(f"The request did not pause for review: {submitted['state']}.")
        early = worker("worker.py", "consume", "--key", key)["effect_recorded"]

        with Client.loopback(args.origin) as client:
            client.sign_in_fixture(reviewer)
            record = client.get_review(str(submitted["review_id"]))
            decided = client.decide_review(
                record.packet.id,
                DecisionRequest(
                    packet_digest=record.packet_digest,
                    decision="approve",
                    reason="Checked the synthetic findings.",
                    idempotency_key=f"decide-{key[7:]}",
                ),
            )
        assert decided.decision is not None
        independent = decided.decision.reviewer != decided.packet.submitter

        consumed = settled("consume", "completed")
        repeats = [
            worker("worker.py", "consume", "--key", key),
            worker("worker.py", "replay", "--key", key),
            worker("pricing_request.py", "--key", key),
        ]
        with sqlite3.connect(project / "worker.sqlite") as database:
            effects = database.execute("SELECT COUNT(*) FROM effects").fetchone()[0]
            intents = database.execute("SELECT COUNT(*) FROM intents").fetchone()[0]
            saved = json.loads(database.execute("SELECT fields FROM effects").fetchone()[0])
        with Client.loopback(args.origin) as client:
            client.sign_in_fixture(developer)
            admitted = {run["id"] for run in client.history()} - runs_before
        leaked = [
            path.name
            for path in project.iterdir()
            if path.is_file()
            and any(code.encode() in path.read_bytes() for code in (developer, reviewer))
        ]
        report = {
            "release_id": release_id,
            "version": lock["release_version"],
            "sdk_wheel": sdk.name,
            "source": "archive" if args.archive else "served project",
            "files": sorted(files),
            "paused_for_review": True,
            "consumed_before_approval": early,
            "independent_reviewer": independent,
            "state": consumed["state"],
            "approved": consumed["approved"],
            "consumed_once": consumed["effect_recorded"] is True and effects == 1,
            "repeat_consumed": [item["effect_recorded"] for item in repeats],
            "same_run": all(item["run_id"] == consumed["run_id"] for item in repeats),
            "local_intents": intents,
            "runs_admitted": len(admitted),
            "ai_field_saved": "ai_summary" in saved,
            "files_holding_a_code": leaked,
        }
        passed = (
            not early
            and independent
            and consumed["state"] == "completed"
            and consumed["approved"] is True
            and report["consumed_once"]
            and not any(report["repeat_consumed"])
            and report["same_run"]
            and intents == 1
            and admitted == {consumed["run_id"]}
            and not report["ai_field_saved"]
            and not leaked
        )
        print(json.dumps({**report, "passed": passed}, indent=2, sort_keys=True))
        if not passed:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
