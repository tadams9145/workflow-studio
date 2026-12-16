"""Exercise process ownership and package preflight without opening a socket."""

import argparse
import fcntl
import importlib.util
import json
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import workflow_studio_server.server
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, generate_client
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from examples.finance_review.catalog import install, queue_records
from studio_tests.security_fixtures import install_fixture

PROJECT = Path(__file__).resolve().parents[1] / "apps/finance-review-desk/project"
FIXTURE_LINE = "Synthetic author access code (this process only): local_code"


@pytest.fixture
def launch(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("finance_launcher", PROJECT / "launch.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, argparse.Namespace]:
    root = tmp_path / "package"
    studio_package = tmp_path / "installed-studio"
    for directory in (root / "frontend", root / "generated", studio_package / "ui"):
        directory.mkdir(parents=True)
    for path in (
        root / "studio.py",
        root / "serve.py",
        root / "frontend" / "index.html",
        studio_package / "ui" / "index.html",
    ):
        path.touch()
    (root / "queue.json").write_text(json.dumps(queue_records()))
    monkeypatch.setattr(
        workflow_studio_server.server, "__file__", str(studio_package / "server.py")
    )

    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    service = Studio(workspace / "studio.sqlite")
    try:
        with TestClient(
            create_app(service, fixture_access={"launcher-test-author-code": ("lab", "author")})
        ) as transport:
            client = Client(transport)
            client.sign_in_fixture("launcher-test-author-code")
            release = install_fixture(install, client)
            contract = client.get_release_contract(release["id"])
            client.close()
    finally:
        service.close()
    (root / "generated/release.contract.json").write_text(contract.dumps())
    (root / "generated/workflow.py").write_text(generate_client(contract, "python"))
    return root, argparse.Namespace(
        workspace=workspace,
        studio_port=8843,
        desk_port=8844,
        generated=None,
        adopt_release=False,
        acknowledge_behavior_change=False,
    )


def test_preflight_routes_adoption_and_preserves_workspace(
    launch: ModuleType, package: tuple[Path, argparse.Namespace]
) -> None:
    root, args = package
    studio_db = args.workspace / "studio.sqlite"
    snapshot = studio_db.read_bytes()
    args.generated = root / "candidate"
    (root / "generated").rename(args.generated)
    args.adopt_release = args.acknowledge_behavior_change = True
    checked: list[int] = []
    studio, desk = launch.preflight(args, root, check_port=checked.append)
    assert checked == [8843, 8844]
    assert studio.command == (
        sys.executable,
        "-I",
        "-u",
        str(root / "studio.py"),
        "--database",
        str(studio_db),
        "--port",
        "8843",
    )
    assert desk.command == (
        sys.executable,
        "-I",
        "-u",
        str(root / "serve.py"),
        "--studio-origin",
        "http://127.0.0.1:8843",
        "--database",
        str(args.workspace / "desk.sqlite"),
        "--generated",
        str(args.generated),
        "--port",
        "8844",
        "--adopt-release",
        "--acknowledge-behavior-change",
    )
    assert studio_db.read_bytes() == snapshot
    assert not (args.workspace / "desk.sqlite").exists()


@pytest.mark.parametrize("ports", [(8843, 8843), (80, 8844), (8843, 65536)])
def test_preflight_rejects_invalid_ports_before_probing(
    launch: ModuleType, ports: tuple[int, int], tmp_path: Path
) -> None:
    args = argparse.Namespace(studio_port=ports[0], desk_port=ports[1])
    with pytest.raises(launch.LaunchError, match="distinct loopback ports"):
        launch.preflight(args, tmp_path, check_port=lambda _: pytest.fail("unexpected port probe"))


def test_occupied_port_does_not_touch_workspace(
    launch: ModuleType, package: tuple[Path, argparse.Namespace]
) -> None:
    root, args = package
    before = {path.name: path.read_bytes() for path in args.workspace.iterdir()}
    checked: list[int] = []

    def probe(port: int) -> None:
        checked.append(port)
        if port == args.desk_port:
            raise launch.LaunchError("occupied port")

    with pytest.raises(launch.LaunchError, match="occupied port"):
        launch.preflight(args, root, check_port=probe)
    assert checked == [8843, 8844]
    assert {path.name: path.read_bytes() for path in args.workspace.iterdir()} == before


def test_preflight_rejects_modified_client_and_contract_before_probing(
    launch: ModuleType, package: tuple[Path, argparse.Namespace]
) -> None:
    root, args = package
    client, contract = root / "generated/workflow.py", root / "generated/release.contract.json"
    client.write_text("raise RuntimeError('tampered module must not run')\n")
    with pytest.raises(launch.LaunchError, match="does not match its immutable release contract"):
        launch.preflight(args, root, check_port=lambda _: pytest.fail("unexpected port probe"))
    document = json.loads(contract.read_text())
    document["release"]["digest"] = "x" * 64
    contract.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Invalid release contract"):
        launch.preflight(args, root, check_port=lambda _: pytest.fail("unexpected port probe"))


def test_preflight_refuses_open_studio_and_unrelated_desk_database(
    launch: ModuleType, package: tuple[Path, argparse.Namespace]
) -> None:
    root, args = package
    lock = args.workspace / "studio.sqlite.lock"
    with lock.open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(launch.LaunchError, match="already open"):
            launch.preflight(args, root, check_port=lambda _: pytest.fail("unexpected port probe"))
    unrelated = args.workspace / "desk.sqlite"
    with closing(sqlite3.connect(unrelated)) as db:
        db.execute("CREATE TABLE existing_demo (id INTEGER)")
        db.commit()
    snapshot = unrelated.read_bytes()
    with pytest.raises(launch.LaunchError, match="not an existing Finance Desk database"):
        launch.preflight(args, root, check_port=lambda _: pytest.fail("unexpected port probe"))
    assert unrelated.read_bytes() == snapshot


class SimulatedProcess:
    def __init__(self, output: str, exit_status: int | None) -> None:
        read, write = os.pipe()
        self.stdout = os.fdopen(read, "rb")
        with os.fdopen(write, "wb") as stream:
            stream.write(output.encode())
        self.returncode = exit_status
        self.signals: list[signal.Signals] = []
        self.waited = 0

    def poll(self) -> int | None:
        return self.returncode

    def send_signal(self, sig: signal.Signals) -> None:
        self.signals.append(sig)
        self.returncode = -sig

    def wait(self, *, timeout: float) -> int:
        self.waited += 1
        if self.returncode is None:
            raise subprocess.TimeoutExpired("test server", timeout)
        return self.returncode


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch, launch: ModuleType) -> list[SimulatedProcess]:
    owned: list[SimulatedProcess] = []

    def start(command: tuple[str, ...], *, stdout: int, stdin: int) -> SimulatedProcess:
        assert stdout == subprocess.PIPE and stdin == subprocess.DEVNULL
        output, status = command
        process = SimulatedProcess(output, int(status) if status else None)
        owned.append(process)
        return process

    monkeypatch.setattr(
        launch,
        "subprocess",
        SimpleNamespace(
            Popen=start,
            PIPE=subprocess.PIPE,
            DEVNULL=subprocess.DEVNULL,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    return owned


def server(
    launch: ModuleType,
    *,
    studio: bool = False,
    announce: bool = True,
    exit_status: str = "",
) -> object:
    name, port = ("Studio", 8843) if studio else ("Finance Desk", 8844)
    banner = f"{name} started"
    stdout = (banner + "\n" if announce else "") + (FIXTURE_LINE + "\n" if studio else "")
    return launch.Server(name, port, (stdout, exit_status), banner)


def test_reports_both_urls_after_readiness_and_reaps_on_interruption(
    launch: ModuleType,
    children: list[SimulatedProcess],
) -> None:
    lines: list[str] = []
    desk_checks = 0

    def probe(port: int) -> bool:
        nonlocal desk_checks
        assert not any("http://" in line for line in lines)
        if port == 8843:
            return True
        desk_checks += 1
        return desk_checks >= 2

    launch.supervise(
        (server(launch, studio=True), server(launch)),
        lambda: len(lines) == 4,
        probe=probe,
        emit=lines.append,
        startup_timeout=3,
    )
    assert desk_checks == 2
    assert len(children) == 2
    for child in children:
        assert child.signals == [signal.SIGINT]
        assert child.waited == 1 and child.stdout.closed
    assert lines == [
        FIXTURE_LINE,
        "Studio: http://127.0.0.1:8843/",
        "Finance Desk: http://127.0.0.1:8844/",
        "Press Ctrl-C to stop both processes.",
    ]


def test_does_not_probe_a_listener_without_the_owned_child_banner(
    launch: ModuleType,
    children: list[SimulatedProcess],
) -> None:
    studio = server(launch, studio=True, announce=False)
    desk = server(launch)
    lines: list[str] = []

    def probe(_: int) -> bool:
        pytest.fail("unrelated service could claim readiness")

    with pytest.raises(launch.LaunchError, match="Studio did not become ready"):
        launch.supervise(
            (studio, desk), lambda: False, probe=probe, emit=lines.append, startup_timeout=0
        )
    assert len(children) == 1
    assert children[0].signals == [signal.SIGINT]
    assert children[0].waited == 1 and children[0].stdout.closed
    assert lines == [FIXTURE_LINE]


@pytest.mark.parametrize("announce", [False, True])
def test_failed_second_child_reaps_first_without_false_readiness(
    launch: ModuleType, children: list[SimulatedProcess], announce: bool
) -> None:
    studio = server(launch, studio=True)
    desk = server(launch, announce=announce, exit_status="7")
    lines: list[str] = []
    with pytest.raises(launch.LaunchError, match="Finance Desk exited with status 7"):
        launch.supervise((studio, desk), lambda: False, probe=lambda _: True, emit=lines.append)
    assert lines == [FIXTURE_LINE]
    assert len(children) == 2
    assert children[0].signals == [signal.SIGINT] and children[0].waited == 1
    assert children[1].signals == [] and children[1].returncode == 7
    assert all(child.stdout.closed for child in children)


def test_child_exit_after_readiness_stops_surviving_child(
    launch: ModuleType,
    children: list[SimulatedProcess],
) -> None:
    def emit(line: str) -> None:
        if line == "Press Ctrl-C to stop both processes.":
            children[0].returncode = 9

    with pytest.raises(launch.LaunchError, match="Studio exited with status 9"):
        launch.supervise(
            (server(launch, studio=True), server(launch)),
            lambda: False,
            probe=lambda _: True,
            emit=emit,
        )
    assert children[0].signals == []
    assert children[1].signals == [signal.SIGINT] and children[1].waited == 1
    assert all(child.stdout.closed for child in children)
