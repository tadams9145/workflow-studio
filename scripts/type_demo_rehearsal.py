"""Rehearse the governed journey of one certified type against one foreground Studio.

Usage: python scripts/type_demo_rehearsal.py --evidence .demo-tmp/<new directory> \
    --artifacts <output of scripts/build_sdk.py> --wheelhouse <folder of local wheels> \
    [--type <certified type ID>] [--port 8787]

One foreground process. It runs the type's starter from a clean folder, starts the Studio on
a new synthetic workspace, drives the screens in a headless browser as each role, runs the
exported worker against the activated version, stops the Studio and confirms the port is
closed. Everything it knows about the type is read from the type's pack, starter and review
cases, so any offered type that has a starter of the same name can be rehearsed by its ID.
The access codes stay in memory.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

SCRATCH = ROOT / ".demo-tmp"
DEFAULT_TYPE = "supplier-onboarding"
# The roles the screens sign in as. The start-up helper waits for exactly these.
ROLES = ("developer", "analyst", "release-owner", "requester", "reviewer")
SCREENS = "studio-ui/tests/type-rehearsal.browser.mjs"
_LOOPBACK = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{3,4}")
_OFFLINE = {
    "UV_LINK_MODE": "copy",
    "UV_NO_CONFIG": "1",
    "UV_OFFLINE": "1",
    "UV_PYTHON_DOWNLOADS": "never",
    "LANGCHAIN_TRACING_V2": "false",
    "LANGSMITH_TRACING": "false",
    "NO_PROXY": "127.0.0.1",
}

from pricing_demo_rehearsal import FixtureStartup, run_command  # noqa: E402

# Steps ------------------------------------------------------------------------------------


def evidence_problem(evidence: Path, scratch: Path = SCRATCH) -> str | None:
    """Why this evidence folder cannot be used, or None."""
    if scratch not in evidence.parents:
        return "Use a new evidence directory under .demo-tmp."
    if evidence.exists() or evidence.is_symlink():
        return "Choose a new evidence directory. This one already exists."
    return None


def collect_steps(
    first: dict[str, Any], screens: dict[str, Any] | None, last: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Every step that was attempted, in the order it ran."""
    steps = [first, *((screens or {}).get("steps") or [])]
    if last is not None:
        steps.append(last)
    return [
        {
            "number": step["number"],
            "name": step["name"],
            "passed": step["passed"] is True,
            "files": list(step.get("files") or []),
        }
        for step in steps
    ]


def failed(steps: list[dict[str, Any]]) -> list[str]:
    """One line for each reason the rehearsal did not pass."""
    problems = []
    if [step["number"] for step in steps] != list(range(1, len(steps) + 1)):
        problems.append(f"The steps are not numbered 1 to {len(steps)} in order.")
    problems.extend(
        f"Step {step['number']} failed: {step['name']}" for step in steps if not step["passed"]
    )
    return problems


def step_lines(steps: list[dict[str, Any]]) -> list[str]:
    lines = []
    for step in steps:
        files = f" ({', '.join(step['files'])})" if step["files"] and step["passed"] else ""
        verdict = "passed" if step["passed"] else "FAILED"
        lines.append(f"Step {step['number']} {verdict}: {step['name']}{files}")
    return lines


def write_steps(evidence: Path, steps: list[dict[str, Any]]) -> None:
    (evidence / "steps.json").write_text(json.dumps(steps, indent=2) + "\n", encoding="utf-8")


# The starter ------------------------------------------------------------------------------


def starter_commands(type_id: str) -> list[str]:
    """What a developer types to scaffold, check and run a type's starter."""
    return [
        f"eva-workflow init {type_id} --template {type_id}",
        f"cd {type_id}",
        "eva-workflow validate workflow.bundle.json",
        "eva-workflow test",
    ]


def missing_from_quickstart(page: str, commands: list[str]) -> list[str]:
    """The commands a type's quickstart page does not show as written."""
    shown = {line.strip() for line in page.splitlines()}
    return [command for command in commands if command not in shown]


def starter_problems(report: dict[str, Any], suite: dict[str, Any]) -> list[str]:
    """Judge the starter's test report against the review cases the starter itself ships."""
    cases = suite["cases"]
    if {case["exercise"] for case in cases} != {"approve", "reject"}:
        return ["The starter's cases must include an approval and a return."]
    problems = []
    if report.get("passed") is not True:
        problems.append("The starter's own test did not pass.")
    if report.get("forbidden_attempts") != 0:
        problems.append("The starter attempted a forbidden call.")
    names = [case["name"] for case in cases]
    requests = {row["name"]: row for row in report.get("cases", [])}
    reviews = {row["name"]: row for row in report.get("review_cases", [])}
    if (
        sorted(requests) != sorted(names)
        or sorted(reviews) != sorted(names)
        or len(report.get("review_cases", [])) != len(names)
    ):
        problems.append("The starter ran other cases than its own.")
    for case in cases:
        name, exercise = case["name"], case["exercise"]
        request, review = requests.get(name), reviews.get(name)
        if request is not None and request.get("status") != "awaiting_review":
            problems.append(f"Request {name} did not pause for review.")
        if review is None:
            continue
        if review.get("exercise") != exercise:
            problems.append(
                f"Case {name} was exercised as {review.get('exercise')}, not {exercise}."
            )
        wanted = "completed" if exercise == "approve" else "rejected"
        if review.get("status") != wanted:
            problems.append(f"Case {name} ended {review.get('status')}, not {wanted}.")
        if review.get("passed") is not True:
            problems.append(f"Case {name} did not pass.")
    return problems


def _single(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise SystemExit(f"Expected exactly one {pattern} in the build output.")
    return matches[0]


def _wheels(wheelhouse: Path) -> list[Path]:
    found = sorted(wheelhouse.glob("*.whl"))
    if not found:
        raise SystemExit("The wheelhouse holds no wheels.")
    return found


def _environment(directory: Path) -> dict[str, str]:
    """What an installed project is given: no credentials, no network settings, no tracing."""
    return {
        **_OFFLINE,
        "PATH": os.environ["PATH"],
        "TMPDIR": str(directory),
        "UV_CACHE_DIR": str(directory / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": os.environ.get("UV_PYTHON_INSTALL_DIR", str(SCRATCH / "python")),
    }


def run_starter(type_id: str, artifacts: Path, wheelhouse: Path, report_path: Path) -> None:
    """Scaffold the type's starter in a clean folder from local wheels only, and run it."""
    built = [
        _single(artifacts, f"{package}-*-py3-none-any.whl")
        for package in ("eva_workflow_sdk", "eva_workflow_dev")
    ]
    commands = starter_commands(type_id)
    page = ROOT / f"docs/quickstart-{type_id}.md"
    problems = []
    if page.is_file():
        problems += [
            f"The quickstart page does not show: {command}"
            for command in missing_from_quickstart(page.read_text(encoding="utf-8"), commands)
        ]
    SCRATCH.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="type-starter-", dir=SCRATCH) as directory:
        workspace = Path(directory)
        vendor = workspace / "vendor"
        vendor.mkdir()
        for wheel in [*_wheels(wheelhouse), *built]:
            shutil.copyfile(wheel, vendor / wheel.name)
        environment = _environment(workspace)
        tool = workspace / ".venv/bin/eva-workflow"

        def run(arguments: list[str], cwd: Path) -> str:
            done = subprocess.run(
                arguments, cwd=cwd, env=environment, text=True, capture_output=True, timeout=120
            )
            if done.returncode:
                detail = (done.stdout + done.stderr).strip()
                raise SystemExit(f"{' '.join(arguments[:3])} exited {done.returncode}: {detail}")
            return done.stdout

        run(["uv", "venv", "--offline", "--python", "3.12", ".venv"], workspace)
        install = ["uv", "pip", "install", "--offline", "--no-index", "--find-links", "vendor"]
        run(
            [*install, "--python", ".venv/bin/python", *(str(vendor / w.name) for w in built)],
            workspace,
        )
        # The commands are run as the quickstart writes them, with the installed tool.
        folder = workspace
        answers = []
        for command in commands:
            words = shlex.split(command)
            if words[0] == "cd":
                folder = folder / words[1]
            else:
                answers.append(json.loads(run([str(tool), *words[1:]], folder)))
        initialized, validated, tested = answers
        suite = json.loads((folder / "review-cases.json").read_text(encoding="utf-8"))
        if not initialized.get("created") or initialized.get("template") != type_id:
            problems.append("The installed tool did not scaffold this type's starter.")
        if validated.get("valid") is not True or validated.get("executed") is not False:
            problems.append("The scaffolded bundle did not validate offline.")
        problems += starter_problems(tested, suite)
        report = {
            "type": type_id,
            "commands": commands,
            "quickstart_page": str(page.relative_to(ROOT)) if page.is_file() else None,
            "wheels": [wheel.name for wheel in built],
            "initialized": initialized,
            "validated": validated,
            "review_cases": suite["cases"],
            "report": tested,
            "problems": problems,
            "passed": not problems,
        }
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if problems:
        raise SystemExit("; ".join(problems))


# The exported worker ----------------------------------------------------------------------

_WORKER_EXPECTED: dict[str, Any] = {
    "paused_for_review": True,
    "consumed_before_approval": False,
    "independent_reviewer": True,
    "state": "completed",
    "approved": True,
    "consumed_once": True,
    "repeat_consumed": [False, False, False],
    "same_run": True,
    "local_intents": 1,
    "runs_admitted": 1,
    "result_matches_studio": True,
    "ai_fields_saved": [],
    "files_holding_a_code": [],
    "addresses_not_local": [],
}


def worker_problems(report: dict[str, Any]) -> list[str]:
    """The checks of the exported worker that did not come out as they must."""
    return [key for key, wanted in _WORKER_EXPECTED.items() if report.get(key) != wanted]


def run_worker(
    origin: str,
    workflow_id: str,
    archive: Path,
    artifacts: Path,
    wheelhouse: Path,
    report_path: Path,
) -> None:
    """Install the downloaded project in a clean folder and let it receive one approved result."""
    from eva_workflow_sdk import Client, DecisionRequest
    from pricing_export_check import external_hosts, extract_archive

    if not _LOOPBACK.fullmatch(origin):
        raise SystemExit("Use an explicit http://127.0.0.1:PORT origin.")
    sdk = _single(artifacts, "eva_workflow_sdk-*-py3-none-any.whl")
    dependencies = _wheels(wheelhouse)
    try:
        codes = json.loads(sys.stdin.readline(4097))
        developer, reviewer = codes["developer"], codes["reviewer"]
        if not all(type(code) is str and 0 < len(code) <= 512 for code in (developer, reviewer)):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise SystemExit("Supply the access codes as one JSON line on standard input.") from None

    with Client.loopback(origin) as client:
        client.sign_in_fixture(developer)
        call = client._call
        versions = [v for v in call("GET", "/api/releases") if v["workflow_id"] == workflow_id]
        active = [
            version
            for version in sorted(versions, key=lambda item: -item["version"])
            if call("GET", f"/api/releases/{version['id']}/governance")["status"] == "active"
        ]
        if not active:
            raise SystemExit("No version of the rehearsed workflow is active.")
        release_id = str(active[0]["id"])
        served = call("GET", f"/api/releases/{release_id}/integration")
        runs_before = {run["id"] for run in client.history()}
    lock = json.loads(served["files"]["consumer-lock.json"])
    if lock != served["manifest"] or lock["release_id"] != release_id:
        raise SystemExit("The served project does not match the active release.")
    if f"-{lock['generator_version']}-" not in sdk.name:
        raise SystemExit("The built SDK wheel does not match the exported project.")

    SCRATCH.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="type-export-", dir=SCRATCH) as directory:
        scratch = Path(directory)
        project = scratch / "project"
        files = extract_archive(archive, project)
        if files != served["files"]:
            raise SystemExit("The downloaded archive differs from the active release's project.")
        vendor = project / "vendor"
        vendor.mkdir()
        for wheel in [*dependencies, sdk]:
            shutil.copyfile(wheel, vendor / wheel.name)
        environment = _environment(scratch)
        python = scratch / "env/bin/python"

        def run(label: str, arguments: list[str], stdin: str = "") -> str:
            # Child output can echo request content, so a failure reports its label only.
            done = subprocess.run(
                arguments,
                cwd=project,
                env=environment,
                input=stdin,
                text=True,
                capture_output=True,
                timeout=120,
            )
            if done.returncode:
                raise SystemExit(f"{label} failed with exit {done.returncode}; output withheld.")
            return done.stdout

        def worker(action: str, *arguments: str) -> dict[str, Any]:
            command = [str(python), "worker.py", "--origin", origin, "--database", "worker.sqlite"]
            answer = run(f"worker.py {action}", [*command, action, *arguments], developer + "\n")
            return dict(json.loads(answer))

        key = f"export-{uuid4().hex}"

        def settled(action: str, expected: str) -> dict[str, Any]:
            deadline = time.monotonic() + 30
            while True:
                result = worker(action, "--key", key)
                if result["state"] == expected or time.monotonic() > deadline:
                    return result
                time.sleep(0.5)

        run(
            "create environment", ["uv", "venv", "--python", sys.executable, str(python.parents[1])]
        )
        install = ["uv", "pip", "install", "--no-index", "--python", str(python)]
        run("install local wheels", [*install, "-r", "requirements.txt"])
        run("generated unit tests", [str(python), "-m", "unittest", "test_worker"])

        # The project's own example request, sent by the project's own worker.
        submitted = worker("submit", "--key", key, "--input", "example-input.json")
        if submitted["state"] == "waiting":
            submitted = {**submitted, **settled("inspect", "awaiting_review")}
        if submitted["state"] != "awaiting_review" or not submitted.get("review_id"):
            raise SystemExit(f"The request did not pause for review: {submitted['state']}.")
        early = worker("consume", "--key", key)["effect_recorded"]

        # The decision is made through the API: the browser has closed by this step.
        with Client.loopback(origin) as client:
            client.sign_in_fixture(reviewer)
            record = client.get_review(str(submitted["review_id"]))
            drafts = {
                name: record.packet.fields[name]
                for name, source in record.packet.origins.items()
                if source == "ai_draft"
            }
            decided = client.decide_review(
                record.packet.id,
                DecisionRequest(
                    packet_digest=record.packet_digest,
                    decision="approve",
                    reason="Checked the synthetic request.",
                    idempotency_key=f"decide-{key[7:]}",
                ),
            )
        assert decided.decision is not None
        independent = decided.decision.reviewer != decided.packet.submitter

        consumed = settled("consume", "completed")
        repeats = [
            worker("consume", "--key", key),
            worker("replay", "--key", key),
            worker("submit", "--key", key, "--input", "example-input.json"),
        ]
        with sqlite3.connect(project / "worker.sqlite") as database:
            effects = database.execute("SELECT COUNT(*) FROM effects").fetchone()[0]
            intents = database.execute("SELECT COUNT(*) FROM intents").fetchone()[0]
            row = database.execute("SELECT fields FROM effects").fetchone()
            saved = json.loads(row[0]) if row else {}
        with Client.loopback(origin) as client:
            client.sign_in_fixture(developer)
            admitted = {run["id"] for run in client.history()} - runs_before
            result = client.get_run(str(consumed["run_id"])).result
        text = json.dumps(saved)
        leaked = [
            path.name
            for path in project.iterdir()
            if path.is_file() and any(code.encode() in path.read_bytes() for code in codes.values())
        ]
        report: dict[str, Any] = {
            "workflow_id": workflow_id,
            "release_id": release_id,
            "version": lock["release_version"],
            "sdk_wheel": sdk.name,
            "source": "archive downloaded in the browser",
            "files": sorted(files),
            "example_input": json.loads(files["example-input.json"]),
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
            "result_matches_studio": result is not None and saved == result.fields,
            "saved_fields": saved,
            "ai_draft_shown_to_reviewer": sorted(drafts),
            "ai_fields_saved": sorted(
                name
                for name, value in drafts.items()
                if name in saved or (isinstance(value, str) and value and value in text)
            ),
            "files_holding_a_code": leaked,
            "addresses_not_local": sorted(external_hosts(files)),
        }
        problems = worker_problems(report)
        if admitted != {consumed["run_id"]} and "runs_admitted" not in problems:
            problems.append("runs_admitted")
        report.update(problems=problems, passed=not problems)
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if problems:
        raise SystemExit("The exported worker check failed: " + ", ".join(problems))


# The rehearsal ----------------------------------------------------------------------------


def rehearse(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    import studio_lab

    if ROOT not in Path(studio_lab.__file__).resolve().parents:
        raise SystemExit(
            "studio_lab was imported from another checkout. Set PYTHONPATH to this checkout's "
            "packages/eva-workflow-sdk/src, packages/eva-workflow-dev/src and root."
        )
    from eva_workflow_sdk import starter

    from studio_lab import type_packs
    from studio_lab.server import run_server

    offered = {pack.descriptor.id: pack.descriptor for pack in type_packs.packs()}
    if args.type in offered and offered[args.type].workflow_id is not None:
        parser.error(
            "This type reserves one workflow ID, so no separately named workflow of it can be "
            "built. Rehearse it with its own script."
        )
    if args.type not in offered:
        parser.error(
            f"This Studio offers no such type. Choose one of: {', '.join(sorted(offered))}."
        )
    if args.type not in starter.TEMPLATES:
        parser.error("This type has no starter of the same name, so it cannot be rehearsed.")
    if args.evidence is None or args.artifacts is None or args.wheelhouse is None:
        parser.error("Give --evidence, --artifacts and --wheelhouse.")
    evidence: Path = args.evidence.resolve()
    problem = evidence_problem(evidence)
    if problem:
        parser.error(problem)
    if not (ROOT / "studio-ui/dist/index.html").is_file():
        parser.error("Build the screens first: (cd studio-ui && npm run build).")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", args.port))
    evidence.mkdir(exist_ok=False, parents=True)

    startup = FixtureStartup()
    stopped = threading.Event()
    finished = threading.Event()
    cancelled: int | None = None
    errors: list[str] = []
    steps: list[dict[str, Any]] = []
    origin = f"http://127.0.0.1:{args.port}"
    wheels = [
        "--artifacts",
        str(args.artifacts.resolve()),
        "--wheelhouse",
        str(args.wheelhouse.resolve()),
    ]
    part = [sys.executable, str(Path(__file__).resolve()), "--type", args.type, *wheels]

    def run_step(
        name: str, command: list[str], *, with_codes: bool = False, timeout: float = 240
    ) -> tuple[int, str] | None:
        """Run one part, keep its output without the access codes, and say how it ended."""
        try:
            result = run_command(
                command,
                json.dumps(startup.codes) if with_codes else "",
                stopped,
                timeout=timeout,
            )
        except RuntimeError as error:
            result = (1, str(error))
        except (OSError, subprocess.SubprocessError):
            result = (1, f"{name} could not run or stop its subprocess")
        if result is None or stopped.is_set():
            return None
        returncode, output = result
        for code in startup.codes.values():
            output = output.replace(code, "[redacted]")
        (evidence / f"{name}.log").write_text(output, encoding="utf-8")
        return returncode, output

    def exercise() -> None:
        try:
            if not startup.ready.wait(timeout=30):
                raise RuntimeError("Studio did not finish fixture startup")
            report = evidence / "step01-starter.json"
            first = run_step(
                "step01-starter", [*part, "--part", "starter", "--report", str(report)]
            )
            if first is None:
                return
            starter_step = {
                "number": 1,
                "name": "The type's starter runs from a clean folder with local wheels only",
                "passed": first[0] == 0,
                "files": [report.name] if report.is_file() else ["step01-starter.log"],
            }
            steps[:] = collect_steps(starter_step, None, None)
            if first[0]:
                return
            screens = run_step(
                "screens",
                [
                    "node",
                    SCREENS,
                    origin,
                    "--type",
                    args.type,
                    "--evidence",
                    str(evidence),
                    "--first-step",
                    "2",
                ],
                with_codes=True,
                timeout=900,
            )
            if screens is None:
                return
            try:
                summary = json.loads(screens[1].strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise RuntimeError("The browser part gave no summary") from None
            steps[:] = collect_steps(starter_step, summary, None)
            if screens[0] or summary.get("failedAt") or failed(steps):
                errors.append(
                    f"The browser part stopped at: {summary.get('failedAt')} "
                    f"({summary.get('failure')})"
                )
                return
            number = len(steps) + 1
            report = evidence / f"step{number:02d}-worker.json"
            last = run_step(
                f"step{number:02d}-worker",
                [
                    *part,
                    "--part",
                    "worker",
                    "--origin",
                    origin,
                    "--workflow",
                    str(summary["workflowId"]),
                    "--archive",
                    str(evidence / str(summary["archive"])),
                    "--report",
                    str(report),
                ],
                with_codes=True,
            )
            if last is None:
                return
            worker_step = {
                "number": number,
                "name": "The exported worker receives the approved result once",
                "passed": last[0] == 0,
                "files": [report.name] if report.is_file() else [f"step{number:02d}-worker.log"],
            }
            steps[:] = collect_steps(starter_step, summary, worker_step)
        except (OSError, RuntimeError, KeyError) as error:
            errors.append(str(error))
        finally:
            finished.set()
            if not stopped.is_set():
                os.kill(os.getpid(), signal.SIGINT)

    def interrupt(signum: int, _frame: object) -> None:
        nonlocal cancelled
        if stopped.is_set():
            return
        if not finished.is_set():
            cancelled = signum
        stopped.set()
        raise KeyboardInterrupt

    driver = threading.Thread(target=exercise, name="type-rehearsal-driver")
    previous = {s: signal.signal(s, interrupt) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        driver.start()
        # The access codes stay in memory: the Studio's start-up lines are not printed.
        with redirect_stdout(startup):
            run_server(args.port, ROOT / "studio-ui/dist", None, demo=True, new_database=True)
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        startup.ready.set()
        if driver.ident is not None:
            driver.join()
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", args.port)) == 0:
            errors.append("The rehearsal port is still open")
    write_steps(evidence, steps)
    print("\n".join(step_lines(steps)))
    errors = [*failed(steps), *errors]
    if errors:
        raise SystemExit(", ".join(errors))
    if cancelled is not None:
        raise SystemExit(128 + cancelled)
    if not steps or not finished.is_set():
        raise SystemExit("Studio stopped before completing the rehearsal.")
    print(
        f"{len(steps)} steps passed for the {args.type} type. "
        f"Loopback port {args.port} closed. Evidence in {evidence}."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--type", default=DEFAULT_TYPE, help="ID of the certified type to rehearse")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--evidence", type=Path, help="A new directory under .demo-tmp")
    parser.add_argument("--artifacts", type=Path, help="Output of scripts/build_sdk.py")
    parser.add_argument("--wheelhouse", type=Path, help="Folder of locked third-party wheels")
    # The rehearsal runs its two installed-project parts as steps of its own.
    for name in ("--part", "--origin", "--workflow"):
        parser.add_argument(name, help=argparse.SUPPRESS)
    for name in ("--archive", "--report"):
        parser.add_argument(name, type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.part == "starter":
        run_starter(args.type, args.artifacts.resolve(), args.wheelhouse.resolve(), args.report)
    elif args.part == "worker":
        run_worker(
            args.origin,
            args.workflow,
            args.archive,
            args.artifacts.resolve(),
            args.wheelhouse.resolve(),
            args.report,
        )
    else:
        rehearse(args, parser)


if __name__ == "__main__":
    main()
