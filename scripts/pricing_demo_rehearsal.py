"""Run the seven-step local demo against one foreground Studio and retain its evidence."""

import argparse
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout, suppress
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workflow_studio_server.server import run_server  # noqa: E402
from workflow_studio_server.type_packs import check_or_exit  # noqa: E402


def process_table() -> dict[int, tuple[int, str, str]]:
    """Read parent relationships and start times without exposing command lines."""
    result = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,stat=,lstart="],
        capture_output=True,
        check=True,
        text=True,
        timeout=2,
        process_group=0,
    )
    processes = {}
    for row in result.stdout.splitlines():
        pid, parent, state, started = row.split(maxsplit=3)
        processes[int(pid)] = (int(parent), state, started)
    return processes


def stop_step(child: subprocess.Popen[str]) -> None:
    """Let the browser driver close Chromium, then stop any owned survivors."""
    try:
        try:
            table = process_table()
        finally:
            child.terminate()
            with suppress(subprocess.TimeoutExpired):
                child.communicate(timeout=0.75)

        owned = {child.pid}
        while (
            descendants := {pid for pid, (parent, _, _) in table.items() if parent in owned} - owned
        ):
            owned.update(descendants)
        owned.remove(child.pid)

        # Playwright and subprocesses can have descendants that outlive their
        # parent. Recheck the start time before signaling each captured PID.
        def survivors() -> set[int]:
            return {
                pid
                for pid, (_, state, started) in process_table().items()
                if pid in owned
                and pid in table
                and started == table[pid][2]
                and not state.startswith("Z")
            }

        for signum in (signal.SIGTERM, signal.SIGKILL):
            remaining = survivors()
            for pid in remaining:
                with suppress(ProcessLookupError):
                    os.kill(pid, signum)
            if remaining:
                time.sleep(0.25)
        if survivors():
            raise RuntimeError("An owned rehearsal subprocess did not exit.")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=2)


# Everything a rehearsal step is given from this process's environment. The store key, any
# other credential and every diagnostic switch (NODE_DEBUG, DEBUG, PWDEBUG, NODE_OPTIONS)
# stay behind, so a step cannot print them into the output that is kept. What is listed is
# what Node, Playwright, the browser and uv read to find themselves, an installed browser,
# its libraries and fonts, and their caches, on macOS and on Linux.
CHILD_ENVIRONMENT = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "PYTHONPATH",
    "PYTHONDONTWRITEBYTECODE",
    "STUDIO_BROWSER_EXECUTABLE",
    "PLAYWRIGHT_BROWSERS_PATH",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_RUNTIME_DIR",
    "LD_LIBRARY_PATH",
    "FONTCONFIG_PATH",
    "FONTCONFIG_FILE",
    "UV_PYTHON_INSTALL_DIR",
)


def child_environment() -> dict[str, str]:
    kept = {name: os.environ[name] for name in CHILD_ENVIRONMENT if name in os.environ}
    return {**kept, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}


def run_command(
    command: list[str], payload: str | None, stopped: threading.Event, *, timeout: float = 240
) -> tuple[int, str] | None:
    if stopped.is_set():
        return None
    child = subprocess.Popen(
        command,
        cwd=ROOT,
        env=child_environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        # Keep the step in this session, with the foreground controller solely
        # responsible for terminal Ctrl-C and orderly shutdown of the step.
        process_group=0,
    )
    deadline = time.monotonic() + timeout
    completed = False
    try:
        while not stopped.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("The rehearsal step timed out.")
            try:
                output, _ = child.communicate(payload, timeout=min(0.1, remaining))
            except subprocess.TimeoutExpired:
                # communicate retains its pipe buffers while we check cancellation.
                payload = None
            else:
                completed = True
                return None if stopped.is_set() else (child.returncode, output)
        return None
    finally:
        try:
            if not completed:
                stop_step(child)
        finally:
            for stream in (child.stdin, child.stdout):
                if stream is not None:
                    stream.close()


class FixtureStartup(io.TextIOBase):
    """Keep the process-local fixture codes in memory for the browser driver."""

    # The five roles this rehearsal and the walk-through sign in as.
    NEEDED = ("developer", "analyst", "release-owner", "requester", "reviewer")

    def __init__(self, needed: tuple[str, ...] = NEEDED) -> None:
        self.codes: dict[str, str] = {}
        self.ready = threading.Event()
        self.partial = ""
        self.needed = frozenset(needed)

    def write(self, text: str) -> int:
        self.partial += text
        while "\n" in self.partial:
            row, self.partial = self.partial.split("\n", 1)
            match = re.fullmatch(
                r"Synthetic ([a-z-]+) access code \(this process only\): ([\w-]+)", row
            )
            if match:
                self.codes[match[1]] = match[2]
                # The Studio may offer more roles than the ones a rehearsal signs in as.
                if set(self.codes) >= self.needed:
                    self.ready.set()
        return len(text)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    args = parser.parse_args()
    check_or_exit()
    evidence = args.evidence.resolve()
    if ROOT / ".demo-tmp" not in evidence.parents:
        parser.error("Use a new evidence directory under .demo-tmp.")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", args.port))
    evidence.mkdir(exist_ok=False, parents=True)
    startup = FixtureStartup()
    stopped = threading.Event()
    finished = threading.Event()
    cancelled: int | None = None
    completed = threading.Event()
    errors: list[str] = []
    archive = str(evidence / "pricing.zip")
    origin = f"http://127.0.0.1:{args.port}"
    wheels = [
        "--artifacts",
        str(args.artifacts.resolve()),
        "--wheelhouse",
        str(args.wheelhouse.resolve()),
    ]

    def run_step(name: str, command: list[str], *, roles: tuple[str, ...] = ()) -> bool:
        if stopped.is_set():
            return False
        # A step is sent the codes of the roles it signs in as and no others.
        codes = {role: startup.codes[role] for role in roles}
        try:
            result = run_command(command, json.dumps(codes) if roles else "", stopped)
        except RuntimeError as error:
            raise RuntimeError(f"{name}: {error}") from error
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(f"{name} could not run or stop its subprocess") from error
        if result is None or stopped.is_set():
            return False
        returncode, output = result
        for code in startup.codes.values():
            output = output.replace(code, "[redacted]")
        (evidence / f"{name}.log").write_text(output, encoding="utf-8")
        if returncode:
            raise RuntimeError(f"{name} exited {returncode}")
        return True

    def exercise() -> None:
        try:
            if not startup.ready.wait(timeout=30):
                raise RuntimeError("Studio did not finish fixture startup")
            if not run_step(
                "step1", [sys.executable, "scripts/pricing_quickstart_check.py", *wheels]
            ):
                return
            if not run_step(
                "screen",
                [
                    "node",
                    "studio-ui/tests/pricing-rehearsal.browser.mjs",
                    origin,
                    "--archive",
                    archive,
                ],
                roles=("analyst", "release-owner", "requester", "reviewer", "developer"),
            ):
                return
            if run_step(
                "step7",
                [
                    sys.executable,
                    "scripts/pricing_export_check.py",
                    "--origin",
                    origin,
                    "--archive",
                    archive,
                    *wheels,
                ],
                roles=("developer", "reviewer"),
            ):
                completed.set()
        except (OSError, RuntimeError) as error:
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

    driver = threading.Thread(target=exercise, name="pricing-demo-driver")
    previous_handlers = {
        signum: signal.signal(signum, interrupt) for signum in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        driver.start()
        with redirect_stdout(startup):
            run_server(args.port, ROOT / "studio-ui/dist", None, demo=True, new_database=True)
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        startup.ready.set()
        if driver.ident is not None:
            driver.join()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", args.port)) == 0:
            errors.append("The rehearsal port is still open")
    if errors:
        raise SystemExit(", ".join(errors))
    if cancelled is not None:
        raise SystemExit(128 + cancelled)
    if not completed.is_set():
        raise SystemExit("Studio stopped before completing the rehearsal.")
    print(f"Seven steps passed. Loopback port {args.port} closed. Evidence in {evidence}.")


if __name__ == "__main__":
    main()
