"""Fast local merge check.

Setup (once per lock change, package downloads allowed here):
  UV_NO_CONFIG=1 uv sync --frozen --group dev
  NPM_CONFIG_USERCONFIG=/dev/null NPM_CONFIG_GLOBALCONFIG=/dev/null-global \
    npm --prefix studio-ui ci --ignore-scripts --no-audit --no-fund
  mkdir -p .demo-tmp
  uv export --offline --frozen --package workflow-studio-server --no-dev --no-emit-workspace \
      --output-file .demo-tmp/fast-requirements.txt
  .venv/bin/python scripts/fast_merge_check.py --prepare-wheels

Run from a clean macOS candidate checkout with Node 24, uv, gitleaks and local Chromium:
  STUDIO_BROWSER_EXECUTABLE=/path/to/chromium \
    .venv/bin/python scripts/fast_merge_check.py --base <last-checked-first-parent>

The loopback rehearsal ports default to 8801 and 8802. Use --pricing-port and
--type-port to choose a distinct pair for a concurrent checkout. For
deadline-sensitive runs, use --workers 4 --rehearse-after-pytest.

Use the first parent of the first candidate merge as --base for a batch. The
default 14 Python shards share neither basetemps nor pytest caches. The output
keeps timings, logs, TAP, JUnit and the collected and executed file manifests.
The exact 6B comparator and gitleaks check each first-parent candidate tree.
The comparison receipt keeps only status and match classes. The candidate
subprocesses inherit a sandbox that excludes the reference and Git object store.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event, Lock
from typing import BinaryIO

if __package__:
    from .fast_merge_reference import gate_module
    from .fast_merge_scan import GIT_ENV, TRUSTED_6B, candidate_sandbox, git, scan, trusted_source
else:
    from fast_merge_reference import gate_module
    from fast_merge_scan import GIT_ENV, TRUSTED_6B, candidate_sandbox, git, scan, trusted_source

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".demo-tmp"
PY = str(ROOT / ".venv/bin/python")
UI = ROOT / "studio-ui"
BATCH = SCRATCH / "fast-merge-check"
PORTS = (8801, 8802)
STARTUP_LOG_BYTES = 16_384
STARTUP_LOG_HEADER = b"[earlier output omitted]\n"
ACCESS_CODE = re.compile(r"(?im)(\baccess[ _-]code\b[^\r\n:=]*[:=])[^\r\n]*")
BEARER_TOKEN = re.compile(r"(?i)(\bbearer[ \t]+)[^\s\"']+")
COLLECTION_ENV = "FAST_MERGE_PYTEST_MANIFEST"
COLLECTION_SKIPS: list[str] = []


def pytest_collectreport(report) -> None:
    if report.skipped:
        COLLECTION_SKIPS.append(report.nodeid)


def pytest_collection_finish(session) -> None:
    destination = os.environ[COLLECTION_ENV]
    manifest = {"items": [item.nodeid for item in session.items], "skipped": COLLECTION_SKIPS}
    Path(destination).write_text(json.dumps(manifest, indent=2) + "\n")


def plan_shards(collection: dict[str, list[str]], workers: int) -> list[list[str]]:
    """Assign whole files to the least loaded shard, using item counts as weights."""
    counts = Counter(item.partition("::")[0] for item in collection["items"])
    counts.update(collection["skipped"])
    slots = [[] for _ in range(min(workers, len(counts)))]
    loads = [0] * len(slots)
    for path, size in sorted(counts.items(), key=lambda entry: (-entry[1], entry[0])):
        index = min(range(len(slots)), key=loads.__getitem__)
        slots[index].append(path)
        loads[index] += size
    return slots


@dataclass(frozen=True)
class JunitCounts:
    tests: int
    skipped: int
    failures: int
    errors: int


def read_junit(path: Path) -> JunitCounts:
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    return JunitCounts(
        len(cases),
        sum(case.find("skipped") is not None for case in cases),
        sum(case.find("failure") is not None for case in cases),
        sum(case.find("error") is not None for case in cases),
    )


def save_startup_log(source: BinaryIO, destination: Path, key: str) -> None:
    end = source.seek(0, os.SEEK_END)
    start = max(0, end - STARTUP_LOG_BYTES)
    source.seek(max(0, start - 1))
    if start and source.read(1) != b"\n":
        # A partial line could start inside an access code or token.
        source.readline(STARTUP_LOG_BYTES)
    text = source.read(STARTUP_LOG_BYTES).decode("utf-8", errors="replace")
    if key:
        text = text.replace(key, "[redacted]")
    text = ACCESS_CODE.sub(r"\1 [redacted]", text)
    redacted = BEARER_TOKEN.sub(r"\1[redacted]", text).encode()
    if start or len(redacted) > STARTUP_LOG_BYTES:
        keep = STARTUP_LOG_BYTES - len(STARTUP_LOG_HEADER)
        tail = redacted[-keep:].decode("utf-8", errors="ignore").encode()
        redacted = STARTUP_LOG_HEADER + tail
    destination.write_bytes(redacted)


class Run:
    def __init__(self, out: Path, env: dict[str, str], summary: dict, sandbox: list[str]):
        self.out = out
        self.env = env
        self.summary = summary
        self.sandbox = sandbox
        self.summary["steps"] = {}
        self.stop = Event()
        self.lock = Lock()
        self.started = time.monotonic()
        self.save()

    def save(self) -> None:
        target = self.out / "summary.json"
        staged = target.with_suffix(".tmp")
        staged.write_text(json.dumps(self.summary, indent=2) + "\n")
        staged.replace(target)

    def record(self, name: str, code: int, elapsed: float) -> int:
        with self.lock:
            self.summary["steps"][name] = {"exit": code, "seconds": round(elapsed, 2)}
            self.save()
            print(f"{name:<32} exit={code:<3} {elapsed:7.2f}s", flush=True)
        return code

    def step(
        self,
        name: str,
        command: list[str],
        *,
        cwd: Path = ROOT,
        env: dict[str, str] | None = None,
        quiet: bool = False,
        timeout: int = 600,
        startup_log: bool = False,
    ) -> int:
        start = time.monotonic()
        path = self.out / f"{name}.log"
        environment = env if env is not None else self.env
        capture = startup_log and not quiet
        with TemporaryFile(dir=self.env.get("TMPDIR")) if capture else path.open("wb") as logfile:
            stream = subprocess.DEVNULL if quiet else logfile
            try:
                code = (
                    130
                    if self.stop.is_set()
                    else self.execute(
                        [*self.sandbox, *command],
                        cwd,
                        environment,
                        stream,
                        timeout,
                    )
                )
            except OSError as error:
                if not quiet:
                    message = (
                        f"{type(error).__name__} (errno {error.errno})" if capture else str(error)
                    )
                    logfile.write(f"{message}\n".encode())
                code = 127
            finally:
                if capture:
                    save_startup_log(logfile, path, environment.get("STUDIO_STORE_MAC_KEY", ""))
        return self.record(name, code, time.monotonic() - start)

    def execute(self, command, cwd, env, logfile, timeout: int) -> int:
        deadline = time.monotonic() + timeout
        child = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=logfile,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            while not self.stop.is_set() and time.monotonic() < deadline:
                try:
                    return child.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    pass
            return 130 if self.stop.is_set() else 124
        finally:
            # Each command has its own group. Allow the rehearsal driver's signal handlers
            # time to close its children before terminating any remaining group members.
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                child.wait(timeout=6)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait(timeout=6)


def wheelhouse(gate, destination: Path, *, fetch: bool) -> None:
    from packaging.markers import default_environment
    from packaging.tags import sys_tags

    requirements = SCRATCH / "fast-requirements.txt"
    if not requirements.is_file() or requirements.is_symlink():
        raise ValueError("Export locked requirements to .demo-tmp/fast-requirements.txt first.")
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    plan = gate.plan_wheelhouse(
        requirements.read_text(), lock, list(sys_tags()), default_environment()
    )

    def download(url: str) -> bytes:
        if not fetch:
            raise ValueError("A locked wheel is missing. Prepare the wheel cache before running.")
        return gate._fetch(url)

    gate.build_wheelhouse(plan, destination, BATCH / "wheel-cache", download)
    print(f"{len(plan)} locked wheels for this platform", flush=True)


def collect_and_test(run: Run, workers: int, work: Path, restricted: tuple[str, ...]) -> None:
    out = run.out
    collect = out / "pytest-collected.json"
    command = [
        PY,
        "-m",
        "pytest",
        "-p",
        "scripts.fast_merge_check",
        "-p",
        "no:cacheprovider",
        # Omit protected non-test files before pytest tries to stat them.
        *(f"--ignore={path}" for path in restricted),
    ]
    if run.step(
        "pytest-collect",
        [*command, "--collect-only", "-q", f"--basetemp={work / 'collect'}"],
        env={**run.env, COLLECTION_ENV: str(collect)},
        timeout=180,
    ):
        return
    manifest = json.loads(collect.read_text())
    shards = plan_shards(manifest, workers)
    (out / "pytest-shards.json").write_text(json.dumps(shards, indent=2) + "\n")
    tracked = {name.decode() for name in git("ls-files", "-z", cwd=ROOT).split(b"\0") if name}

    def shard(number: int, files: list[str]) -> None:
        name = f"pytest-{number:02d}"
        run.step(
            name,
            [
                *command,
                "-q",
                "-rs",
                f"--basetemp={work / name}",
                f"--junitxml={out / (name + '.xml')}",
                "--",
                *files,
            ],
            env={**run.env, COLLECTION_ENV: str(out / f"{name}.json")},
        )

    started = time.monotonic()
    if shards and all(path in tracked for files in shards for path in files):
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            results = [pool.submit(shard, i, paths) for i, paths in enumerate(shards, 1)]
            for result in results:
                result.result()

    actual = {"items": [], "skipped": []}
    totals: Counter[str] = Counter()
    for index in range(1, len(shards) + 1):
        name = f"pytest-{index:02d}"
        try:
            data = json.loads((out / f"{name}.json").read_text())
            for key in actual:
                actual[key].extend(data[key])
            totals.update(vars(read_junit(out / f"{name}.xml")))
        except (OSError, ET.ParseError, ValueError):
            continue
    exact = all(Counter(actual[key]) == Counter(manifest[key]) for key in manifest)
    expected = len(manifest["items"]) + len(manifest["skipped"])
    with run.lock:
        run.summary["pytest"] = {
            "files": sum(map(len, shards)),
            "shards": len(shards),
            "collected": len(manifest["items"]),
            "collection_skips": len(manifest["skipped"]),
            "matched_collection": exact,
            "junit": dict(totals),
        }
    run.record(
        "pytest-coverage",
        int(not (bool(shards) and exact and totals["tests"] == expected)),
        time.monotonic() - started,
    )


def check_rehearsal_ports(run: Run, ports: tuple[int, int]) -> int:
    start = time.monotonic()
    problems = []
    for port in ports:
        try:
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", port))
        except OSError as error:
            problems.append(f"Loopback port {port} could not be bound (errno {error.errno}).")
    lines = problems or [f"Loopback ports {ports[0]} and {ports[1]} are available."]
    (run.out / "rehearsal-ports.log").write_text("\n".join(lines) + "\n")
    return run.record("rehearsal-ports", int(bool(problems)), time.monotonic() - start)


def ui_and_rehearsals(
    run: Run,
    work: Path,
    wheels_ready: Future[int],
    *,
    ports: tuple[int, int] = PORTS,
    after_pytest: Future[None] | None = None,
) -> None:
    def checkout_step(name, arguments):
        return run.step(name, [PY, "scripts/fast_merge_check.py", "_6b", *arguments])

    with ThreadPoolExecutor(max_workers=5) as pool:
        parallel = [
            pool.submit(run.step, "ui-build", ["npm", "run", "build"], cwd=UI, startup_log=True),
            pool.submit(
                run.step,
                "client-compile",
                [
                    str(UI / "node_modules/.bin/tsc"),
                    "-p",
                    "packages/workflow-studio-client",
                    "--noEmitOnError",
                    "--outDir",
                    str(work / "client-dist"),
                ],
            ),
        ]
        built, compiled = (future.result() for future in parallel)
        if not compiled:
            pool.submit(
                run.step,
                "client-drift",
                ["diff", "-rq", "packages/workflow-studio-client/dist", str(work / "client-dist")],
            ).result()
        if built:
            return
        docs = str(UI / "dist/api-docs")
        if run.step(
            "api-docs-build", [PY, "scripts/build_api_docs.py", "--output", docs], startup_log=True
        ):
            return
        futures = [
            pool.submit(
                run.step,
                "api-docs-check",
                [PY, "scripts/build_api_docs.py", "--output", docs, "--check"],
            ),
            pool.submit(checkout_step, "rehearsal-types", ["rehearsal-types"]),
            pool.submit(
                run.step,
                "sdk-build",
                [
                    PY,
                    "scripts/build_sdk.py",
                    "--ui-directory",
                    str(UI / "dist"),
                    "--output",
                    str(work / "sdk"),
                ],
                startup_log=True,
            ),
        ]
        _, types_status, sdk_status = (future.result() for future in futures)
        if sdk_status or wheels_ready.result():
            return
        if after_pytest is not None:
            after_pytest.result()
        common = ["--artifacts", str(work / "sdk"), "--wheelhouse", str(work / "wheels")]
        pricing = pool.submit(
            run.step,
            "pricing-rehearsal",
            [
                PY,
                "scripts/pricing_demo_rehearsal.py",
                *common,
                "--port",
                str(ports[0]),
                "--evidence",
                str(run.out / "pricing"),
            ],
            startup_log=True,
        )
        if not types_status:
            types = (run.out / "rehearsal-types.log").read_text().splitlines()
            for pack in types:
                run.step(
                    f"type-rehearsal-{pack}",
                    [
                        PY,
                        "scripts/type_demo_rehearsal.py",
                        "--type",
                        pack,
                        *common,
                        "--port",
                        str(ports[1]),
                        "--evidence",
                        str(run.out / f"type-{pack}"),
                    ],
                    startup_log=True,
                )
        pricing.result()
        run.step(
            "pricing-v2-cases",
            [PY, "scripts/pricing_v2_cases.py"],
            timeout=900,
            startup_log=True,
        )
        run.step(
            "pricing-v2-journey",
            [
                PY,
                "scripts/pricing_v2_journey.py",
                "--freshness",
                *common,
                "--port",
                str(ports[0]),
                "--evidence",
                str(run.out / "pricing-v2"),
            ],
            timeout=900,
            startup_log=True,
        )
        run.step(
            "pricing-v2-token-journey",
            [
                PY,
                "scripts/pricing_v2_token_journey.py",
                "--port",
                str(ports[0]),
                "--evidence",
                str(run.out / "pricing-v2-token"),
            ],
            timeout=900,
            startup_log=True,
        )


def run_checks(
    gate,
    run: Run,
    base: str,
    head: str,
    workers: int,
    work: Path,
    scans_only: bool,
    ports: tuple[int, int],
    rehearse_after_pytest: bool,
) -> int:
    start = time.monotonic()
    try:
        scans = scan(ROOT, base, head, run.out, run.env, run.step)
    except (OSError, ValueError, subprocess.SubprocessError):
        scans = 2
    receipt = run.out / "scans.json"
    if scans != 2 and receipt.is_file():
        statuses = {row["identifier"]["result"] for row in json.loads(receipt.read_text())}
        run.summary["protected_reference_clearance"] = (
            "error" if "error" in statuses else "match" if "match" in statuses else "clear"
        )
    if run.record("merge-scans", scans, time.monotonic() - start):
        return 1
    if scans_only:
        return 0
    # Vite and npm consult these names even when the files are ignored by Git.
    build_dirs = (ROOT, UI, ROOT / "packages/workflow-studio-client")
    protected = any(
        gate.credential_name(path.name) for directory in build_dirs for path in directory.iterdir()
    )
    if protected or not clean_checkout(gate, head):
        print("Use a clean candidate checkout without protected build inputs.", file=sys.stderr)
        return run.record("candidate-clean-checkout", 1, 0)
    if check_rehearsal_ports(run, ports):
        return 1

    with ThreadPoolExecutor(max_workers=9) as pool:
        pytest_run = pool.submit(collect_and_test, run, workers, work, gate.RESTRICTED_PATHS)
        jobs = [pytest_run]
        for name, pattern in [
            ("ui-tests", "studio-ui/tests/*.test.mjs"),
            ("client-tests", "packages/workflow-studio-client/*.test.mjs"),
        ]:
            files = sorted(str(path) for path in ROOT.glob(pattern))
            if files:
                jobs.append(
                    pool.submit(
                        run.step,
                        name,
                        ["node", "--test", "--test-reporter=tap", *files],
                    )
                )
            else:
                run.record(name, 2, 0)
        for name, command in [
            ("type-list", ["scripts/build_certified_types.py", "--check"]),
            ("type-parity", ["scripts/build_type_parity.py", "--check"]),
            ("generated-files", ["scripts/fast_merge_check.py", "_6b", "generated"]),
        ]:
            jobs.append(pool.submit(run.step, name, [PY, *command]))
        wheels_ready = pool.submit(
            run.step,
            "wheelhouse",
            [PY, "scripts/fast_merge_check.py", "_wheels", str(work / "wheels")],
            startup_log=True,
        )
        rehearsals = pool.submit(
            ui_and_rehearsals,
            run,
            work,
            wheels_ready,
            ports=ports,
            after_pytest=pytest_run if rehearse_after_pytest else None,
        )
        jobs.extend([wheels_ready, rehearsals])
        for job in jobs:
            job.result()

    for name in ("ui-tests", "client-tests"):
        log = run.out / f"{name}.log"
        if log.is_file():
            try:
                run.summary[name] = gate.tap_counts(log.read_text())
            except ValueError:
                run.record(f"{name}-counts", 2, 0)
    current_head = git("rev-parse", "HEAD", cwd=ROOT).decode().strip()
    unchanged = current_head == head and clean_checkout(gate, head)
    run.record("candidate-unchanged", int(not unchanged), 0)
    return int(any(step["exit"] for step in run.summary["steps"].values()))


def clean_checkout(gate, head: str) -> bool:
    excluded = ["--", ".", *gate.restricted_pathspecs()]
    diff = ["git", "diff", "--quiet", "--no-ext-diff", "--no-textconv"]
    for args in ([*diff, "--cached", head, *excluded], [*diff, *excluded]):
        if subprocess.run(args, cwd=ROOT, env=GIT_ENV, timeout=60).returncode:
            return False
    return not git("ls-files", "--others", "--exclude-standard", "-z", cwd=ROOT)


def private_environment(work: Path, browser: Path | None) -> dict[str, str]:
    home = work / "home"
    home.mkdir()
    return {
        "PATH": f"{ROOT / '.venv/bin'}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(home),
        "TMPDIR": str(work),
        "UV_PYTHON_INSTALL_DIR": os.environ.get(
            "UV_PYTHON_INSTALL_DIR",
            str(Path.home() / ".local/share/uv/python"),
        ),
        "UV_NO_CONFIG": "1",
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_CACHE_DIR": str(work / "uv-cache"),
        "NPM_CONFIG_OFFLINE": "true",
        "NPM_CONFIG_USERCONFIG": "/dev/null",
        "NPM_CONFIG_GLOBALCONFIG": str(home / "npm-global"),
        "LANGSMITH_TRACING": "false",
        "LANGCHAIN_TRACING_V2": "false",
        "PYTHONUNBUFFERED": "1",
        "NO_COLOR": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "STUDIO_BROWSER_EXECUTABLE": str(browser) if browser else "",
        "STUDIO_FIXTURE_PYTHON": PY,
        "STUDIO_STORE_MAC_KEY": secrets.token_hex(32),
    }


def main() -> int:
    os.environ["GIT_NO_LAZY_FETCH"] = "1"
    os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
    args = sys.argv[1:]
    if args in (["_6b", "generated"], ["_6b", "rehearsal-types"]) or args[:1] == ["_wheels"]:
        # These internal subcommands are launched inside the candidate sandbox.
        if __package__:
            from . import gate_support as gate
        else:
            import gate_support as gate
        if args == ["_6b", "generated"]:
            return gate.main(["generated"])
        if args[0] == "_wheels":
            wheelhouse(gate, Path(args[1]), fetch=False)
            return 0
        types = gate.rehearsal_types()
        if not types:
            print("No certified type is eligible for rehearsal.", file=sys.stderr)
            return 1
        print(*types, sep="\n")
        return 0

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base", help="Last checked first parent before the candidate batch")
    parser.add_argument("--workers", type=int, default=14, help="Number of Python test shards")
    parser.add_argument(
        "--pricing-port",
        type=int,
        default=PORTS[0],
        help=f"Pricing loopback port (default {PORTS[0]})",
    )
    parser.add_argument(
        "--type-port",
        type=int,
        default=PORTS[1],
        help=f"Type rehearsal loopback port (default {PORTS[1]})",
    )
    parser.add_argument(
        "--rehearse-after-pytest",
        action="store_true",
        help="Start both rehearsals after Python tests finish",
    )
    parser.add_argument("--out", type=Path, help="New evidence folder below .demo-tmp")
    parser.add_argument("--prepare-wheels", action="store_true")
    parser.add_argument("--scans-only", action="store_true", help="Only check candidate trees")
    options = parser.parse_args()
    if SCRATCH.is_symlink() or BATCH.is_symlink():
        parser.error("Use local evidence and cache directories.")
    gate = gate_module(trusted_source(ROOT), ROOT)
    if options.prepare_wheels:
        BATCH.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=BATCH) as temp:
            wheelhouse(gate, Path(temp) / "wheels", fetch=True)
        return 0

    if not options.base or options.workers < 1:
        parser.error("Give --base and a positive --workers count.")
    ports = (options.pricing_port, options.type_port)
    if ports[0] == ports[1] or not all(1 <= port <= 65535 for port in ports):
        parser.error("Give distinct rehearsal ports from 1 through 65535.")
    browser = None
    tools = ("gitleaks",)
    startup_errors = []
    if not options.scans_only:
        browser = Path(os.environ.get("STUDIO_BROWSER_EXECUTABLE", "")).resolve()
        if not browser.is_file() or not os.access(browser, os.X_OK):
            startup_errors.append(
                "Set STUDIO_BROWSER_EXECUTABLE to an installed Chromium executable."
            )
        tools += ("uv", "node", "npm")
    missing_tools = [tool for tool in tools if shutil.which(tool) is None]
    if missing_tools:
        startup_errors.append(f"Install the required tools: {', '.join(missing_tools)}.")
    sandbox = []
    try:
        sandbox = candidate_sandbox(ROOT, gate.RESTRICTED_PATHS)
    except (OSError, ValueError, subprocess.SubprocessError):
        startup_errors.append("The candidate reference-read sandbox could not be established.")
    head = git("rev-parse", "HEAD^{commit}", cwd=ROOT).decode().strip()
    base = (
        git("rev-parse", "--verify", "--end-of-options", f"{options.base}^{{commit}}", cwd=ROOT)
        .decode()
        .strip()
    )

    SCRATCH.mkdir(exist_ok=True)
    with (SCRATCH / "fast-merge-check.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Another fast check owns this worktree.")
        out = (options.out or BATCH / f"{head[:12]}-{time.time_ns()}").resolve()
        if SCRATCH not in out.parents:
            parser.error("Choose a new --out folder below .demo-tmp.")
        out.mkdir(parents=True, mode=0o700, exist_ok=False)
        print(f"Evidence: {out}", flush=True)
        with TemporaryDirectory(prefix="fast-merge-work-", dir=SCRATCH) as temporary:
            work = Path(temporary)
            run = Run(
                out,
                private_environment(work, browser),
                {
                    "base": base,
                    "head": head,
                    "ports": list(ports),
                    "pytest_workers": options.workers,
                    "rehearse_after_pytest": options.rehearse_after_pytest,
                    "python": sys.version.split()[0],
                    "scope": "scans-only" if options.scans_only else "full",
                    "exit": None,
                    "synthetic_exit": None,
                    "identifier_scanner": TRUSTED_6B,
                    "protected_reference_clearance": "error",
                },
                sandbox,
            )
            previous_handlers = {
                sig: signal.signal(sig, lambda *_: run.stop.set())
                for sig in (signal.SIGINT, signal.SIGTERM)
            }
            code = 2
            try:
                if startup_errors:
                    (out / "startup.log").write_text("\n".join(startup_errors) + "\n")
                    code = run.record("startup", 2, 0)
                else:
                    code = run_checks(
                        gate,
                        run,
                        base,
                        head,
                        options.workers,
                        work,
                        options.scans_only,
                        ports,
                        options.rehearse_after_pytest,
                    )
                return 130 if run.stop.is_set() else code
            finally:
                run.summary["exit"] = 130 if run.stop.is_set() else code
                scans = run.summary["steps"].get("merge-scans", {})
                if not options.scans_only and scans.get("exit") == 0:
                    run.summary["synthetic_exit"] = run.summary["exit"]
                run.summary["seconds"] = round(time.monotonic() - run.started, 2)
                run.save()
                for sig, handler in previous_handlers.items():
                    signal.signal(sig, handler)
                print(f"Wall time: {run.summary['seconds']:.2f}s", flush=True)
                print(
                    f"Protected-reference clearance: {run.summary['protected_reference_clearance']}",
                    flush=True,
                )


if __name__ == "__main__":
    raise SystemExit(main())
