"""Run the packaged Studio and Finance Desk together in one foreground terminal."""

import argparse
import fcntl
import http.client
import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

from workflow_studio_sdk import ReleaseContract, generate_client

HOST = "127.0.0.1"
FIXTURE_LINE = re.compile(
    r"Synthetic (author|reviewer|observer|supervisor) access code \(this process only\): [A-Za-z0-9_-]+"
)


class LaunchError(Exception):
    """The workspace or process lifecycle cannot be safely completed."""


@dataclass(frozen=True)
class Server:
    name: str
    port: int
    command: tuple[str, ...]
    banner: str

    @property
    def origin(self) -> str:
        return f"http://{HOST}:{self.port}"


@dataclass
class Child:
    server: Server
    process: subprocess.Popen[bytes]
    pending: bytes = b""
    listening: bool = False

    def read_output(self, emit: Callable[[str], None]) -> None:
        pipe = self.process.stdout
        assert pipe is not None
        # Read one bounded chunk per iteration so shutdown and deadlines cannot starve.
        try:
            chunk = os.read(pipe.fileno(), 4096)
        except BlockingIOError:
            return
        lines = (self.pending + chunk).split(b"\n")
        self.pending = lines.pop()
        if len(self.pending) > 8192:
            raise LaunchError(f"{self.server.name} produced an invalid startup response.")
        for raw in lines:
            line = raw.decode("utf-8", errors="replace").rstrip("\r")
            if line == self.server.banner:
                self.listening = True
            elif self.server.name == "Studio" and FIXTURE_LINE.fullmatch(line):
                emit(line)
            elif (
                line == "Local worker stopped after an integrity failure. Inspect the run history."
            ):
                raise LaunchError(line)


def verify_port(port: int) -> None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((HOST, port))
    except OSError as error:
        raise LaunchError(f"Loopback port {port} is unavailable: {error.strerror}.") from None


def verify_path(path: Path, *, optional: bool = False) -> bool:
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise LaunchError(f"Use a regular, unlinked workspace file for {path.name}.")
    if path.is_file():
        return True
    if optional:
        return False
    raise LaunchError(f"The workspace is missing {path.name}; use a bootstrapped workspace.")


def verify_workspace(workspace: Path, contract: ReleaseContract) -> None:
    if not workspace.is_dir() or not os.access(workspace, os.R_OK | os.W_OK | os.X_OK):
        raise LaunchError("Use a writable directory created by bootstrap.py for --workspace.")
    studio, desk = workspace / "studio.sqlite", workspace / "desk.sqlite"
    for database in (studio, desk):
        for suffix in (".lock", "-wal", "-shm", "-journal"):
            verify_path(database.with_name(database.name + suffix), optional=True)
    verify_path(studio)
    lock = studio.with_name("studio.sqlite.lock")
    if lock.is_file():
        with lock.open("rb") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LaunchError("The Studio workspace is already open.") from None
    for database in (studio, desk):
        if not verify_path(database, optional=database == desk):
            continue
        if not os.access(database, os.R_OK | os.W_OK):
            raise LaunchError(f"The workspace file {database.name} must be readable and writable.")
        if database.with_name(database.name + "-wal").is_file():
            # The packaged hosts use rollback journals. An immutable read would skip a WAL.
            raise LaunchError(f"Close and checkpoint {database.name} before launching.")
        try:
            # Inspect the closed database without creating SQLite sidecars during preflight.
            with closing(
                sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)
            ) as db:
                if database == studio:
                    entry = db.execute(
                        "SELECT body FROM documents WHERE kind = 'release' AND id = ? AND team = ?",
                        (contract.release.id, contract.release.material.team),
                    ).fetchone()
                    if (
                        entry is None
                        or ReleaseContract.load(
                            json.dumps({"schema_version": 1, "release": json.loads(entry[0])})
                        )
                        != contract
                    ):
                        raise LaunchError(
                            "The generated release does not match this Studio workspace."
                        )
                else:
                    tables = {
                        name
                        for (name,) in db.execute(
                            "SELECT name FROM sqlite_schema WHERE type='table'"
                        )
                    }
                    if (
                        not {"desk_release", "assessments", "decisions", "events", "handoffs"}
                        <= tables
                    ):
                        raise LaunchError("desk.sqlite is not an existing Finance Desk database.")
        except (sqlite3.Error, ValueError, TypeError) as error:
            raise LaunchError(f"Could not validate workspace file {database.name}.") from error


def preflight(
    args: argparse.Namespace,
    root: Path,
    *,
    check_port: Callable[[int], None] = verify_port,
) -> tuple[Server, Server]:
    ports = args.studio_port, args.desk_port
    if any(not 1024 <= port <= 65535 for port in ports) or ports[0] == ports[1]:
        raise LaunchError("Choose two distinct loopback ports between 1024 and 65535.")
    if args.acknowledge_behavior_change and not args.adopt_release:
        raise LaunchError("--acknowledge-behavior-change requires --adopt-release.")

    finance_app = import_module("finance_desk.app")
    studio = import_module("workflow_studio_server.server")
    if studio.__file__ is None:
        raise LaunchError("Install the packaged Studio runtime using bootstrap.py.")

    for path in (
        root / "studio.py",
        root / "serve.py",
        root / "frontend" / "index.html",
        root / "queue.json",
        Path(studio.__file__).resolve().parent / "ui" / "index.html",
    ):
        if not path.is_file():
            raise LaunchError(f"A packaged prerequisite is missing: {path}.")
    queue = json.loads((root / "queue.json").read_text())
    if not isinstance(queue, list):
        raise LaunchError("The packaged Finance queue must contain a list of records.")
    for record in queue:
        finance_app.ACRRecord.model_validate(record)
    generated = (args.generated or (root / "generated")).resolve()
    contract = ReleaseContract.load((generated / "release.contract.json").read_bytes())
    if (generated / "workflow.py").read_bytes() != generate_client(contract, "python").encode():
        raise LaunchError("Generated client does not match its immutable release contract.")
    mode = getattr(args, "workspace_mode", "legacy")
    expected_workflow = "finance-acr-business-v1" if mode == "business" else "finance-acr-review"
    if contract.release.workflow_id != expected_workflow:
        raise LaunchError("Choose the workspace mode matching the generated workflow contract.")
    workspace = args.workspace.resolve()
    verify_workspace(workspace, contract)
    for port in ports:
        check_port(port)

    studio_port, desk_port = ports
    python = (sys.executable, "-I", "-u")
    studio_origin, desk_origin = (f"http://{HOST}:{port}" for port in ports)
    adoption = tuple(
        flag
        for enabled, flag in (
            (args.adopt_release, "--adopt-release"),
            (args.acknowledge_behavior_change, "--acknowledge-behavior-change"),
        )
        if enabled
    )
    return (
        Server(
            "Studio",
            studio_port,
            (
                *python,
                str(root / "studio.py"),
                "--database",
                str(workspace / "studio.sqlite"),
                "--port",
                str(studio_port),
            ),
            f"Workflow Studio: {studio_origin} · synthetic data only · Ctrl-C to stop",
        ),
        Server(
            "Finance Desk",
            desk_port,
            (
                *python,
                str(root / "serve.py"),
                "--studio-origin",
                studio_origin,
                "--database",
                str(workspace / "desk.sqlite"),
                "--generated",
                str(generated),
                "--port",
                str(desk_port),
                *(
                    ("--workspace-mode", "business")
                    if getattr(args, "workspace_mode", "legacy") == "business"
                    else ()
                ),
                *adoption,
            ),
            f"Synthetic Finance Desk: {desk_origin} — Ctrl-C to stop",
        ),
    )


def http_ready(port: int) -> bool:
    with closing(http.client.HTTPConnection(HOST, port, timeout=0.25)) as connection:
        try:
            connection.request("GET", "/")
            with connection.getresponse() as response:
                return response.status == 200
        except (OSError, http.client.HTTPException):
            return False


def stop_children(children: list[Child]) -> None:
    for sig, grace in ((signal.SIGINT, 2.0), (signal.SIGTERM, 1.0), (signal.SIGKILL, 1.0)):
        running = [child.process for child in children if child.process.poll() is None]
        if not running:
            return
        for process in running:
            process.send_signal(sig)
        deadline = time.monotonic() + grace
        for process in running:
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
    if any(child.process.poll() is None for child in children):
        raise LaunchError("An owned process did not stop within the shutdown deadline.")


def supervise(
    servers: tuple[Server, Server],
    interrupted: Callable[[], bool],
    *,
    probe: Callable[[int], bool] = http_ready,
    emit: Callable[[str], None] = lambda line: print(line, flush=True),
    startup_timeout: float = 15,
) -> None:
    children: list[Child] = []
    try:
        for server in servers:
            if interrupted():
                return
            process = subprocess.Popen(
                server.command, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL
            )
            child = Child(server, process)
            children.append(child)
            assert process.stdout is not None
            os.set_blocking(process.stdout.fileno(), False)
            deadline = time.monotonic() + startup_timeout
            while not interrupted():
                check_children(children, emit)
                if child.listening and probe(server.port):
                    check_children(children, emit)
                    break
                if time.monotonic() >= deadline:
                    raise LaunchError(
                        f"{server.name} did not become ready before the startup deadline."
                    )
                time.sleep(0.05)
            else:
                return
        if interrupted():
            return
        for server in servers:
            emit(f"{server.name}: {server.origin}/")
        emit("Press Ctrl-C to stop both processes.")
        while not interrupted():
            check_children(children, emit)
            time.sleep(0.05)
    finally:
        try:
            stop_children(children)
        finally:
            for child in children:
                if child.process.stdout is not None:
                    child.process.stdout.close()


def check_children(children: list[Child], emit: Callable[[str], None]) -> None:
    for child in children:
        child.read_output(emit)
        code = child.process.poll()
        if code is not None:
            raise LaunchError(f"{child.server.name} exited with status {code}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--studio-port", type=int, default=8843)
    parser.add_argument("--desk-port", type=int, default=8844)
    parser.add_argument("--generated", type=Path)
    parser.add_argument("--workspace-mode", choices=["legacy", "business"], default="legacy")
    parser.add_argument("--adopt-release", action="store_true")
    parser.add_argument("--acknowledge-behavior-change", action="store_true")
    args = parser.parse_args()
    stop_signal = None

    def request_stop(signum: int, _frame: object) -> None:
        nonlocal stop_signal
        stop_signal = signum

    previous_handlers = {
        sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        servers = preflight(args, Path(__file__).resolve().parent)
        supervise(servers, lambda: stop_signal is not None)
    except (LaunchError, OSError, ValueError, ImportError) as error:
        parser.exit(128 + stop_signal if stop_signal else 1, f"{parser.prog}: {error}\n")
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
    if stop_signal is not None:
        raise SystemExit(128 + stop_signal)


if __name__ == "__main__":
    main()
