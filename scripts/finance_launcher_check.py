"""Verify the Finance launcher against local foreground helpers that open no sockets."""

import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

LAUNCHER = Path(__file__).resolve().parents[1] / "apps/finance-review-desk/project/launch.py"


def load_launcher() -> ModuleType:
    spec = importlib.util.spec_from_file_location("finance_launcher", LAUNCHER)
    assert spec is not None and spec.loader is not None
    launch = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = launch
    spec.loader.exec_module(launch)
    return launch


def helper(
    launch: ModuleType,
    name: str,
    port: int,
    marker: Path,
    *,
    fail_startup: bool = False,
    ignore_interrupt: bool = False,
) -> object:
    banner = f"{name} helper started"
    source = f"""
import signal
from pathlib import Path

def stop(signum, _frame):
    Path({str(marker)!r}).write_text(signal.Signals(signum).name)
    raise SystemExit(0)

signal.signal(signal.SIGINT, signal.SIG_IGN if {ignore_interrupt!r} else stop)
signal.signal(signal.SIGTERM, stop)
if {fail_startup!r}:
    raise SystemExit(7)
print({banner!r})
signal.pause()
"""
    return launch.Server(name, port, (sys.executable, "-I", "-u", "-c", source), banner)


def assert_reaped(children: list[subprocess.Popen[bytes]]) -> None:
    assert len(children) == 2
    for child in children:
        assert child.returncode is not None
        assert child.stdout is not None and child.stdout.closed
        try:
            os.waitpid(child.pid, os.WNOHANG)
        except ChildProcessError:
            continue
        raise AssertionError("The launcher did not reap an owned helper.")


def main() -> None:
    launch = load_launcher()
    children: list[subprocess.Popen[bytes]] = []
    popen = subprocess.Popen

    def start(command: tuple[str, ...], *, stdin: int, stdout: int) -> subprocess.Popen[bytes]:
        child = popen(command, stdin=stdin, stdout=stdout)
        children.append(child)
        return child

    with tempfile.TemporaryDirectory(prefix="workflow-studio-finance-launcher-check-") as directory:
        root = Path(directory)
        studio_stop, desk_stop = root / "studio-stop", root / "desk-stop"
        studio = helper(launch, "Studio", 8843, studio_stop)
        desk = helper(launch, "Finance Desk", 8844, desk_stop, ignore_interrupt=True)
        checked_ports: list[int] = []
        output: list[str] = []

        def probe(port: int) -> bool:
            checked_ports.append(port)
            assert not output
            return True

        supervise = launch.supervise
        original_sigint = signal.getsignal(signal.SIGINT)

        def emit_and_interrupt(line: str) -> None:
            output.append(line)
            if line == "Press Ctrl-C to stop both processes.":
                signal.raise_signal(signal.SIGINT)

        def check_supervise(
            servers: tuple[object, object], interrupted: Callable[[], bool]
        ) -> None:
            supervise(servers, interrupted, probe=probe, emit=emit_and_interrupt, startup_timeout=5)

        with patch.object(launch.subprocess, "Popen", start):
            with (
                patch.object(launch, "preflight", return_value=(studio, desk)) as preflight,
                patch.object(launch, "supervise", check_supervise),
                patch.object(sys, "argv", [str(LAUNCHER), "--workspace", directory]),
            ):
                try:
                    launch.main()
                except SystemExit as error:
                    assert error.code == 128 + signal.SIGINT
                else:
                    raise AssertionError("The launcher did not report Ctrl-C.")
                assert preflight.call_args.args[0].workspace == root
            assert signal.getsignal(signal.SIGINT) == original_sigint
            assert checked_ports == [8843, 8844]
            assert output == [
                "Studio: http://127.0.0.1:8843/",
                "Finance Desk: http://127.0.0.1:8844/",
                "Press Ctrl-C to stop both processes.",
            ]
            assert studio_stop.read_text() == "SIGINT"
            assert desk_stop.read_text() == "SIGTERM"
            assert_reaped(children)

            children.clear()
            studio_stop.unlink()
            desk_stop.unlink()
            output.clear()
            failing_desk = helper(launch, "Finance Desk", 8844, desk_stop, fail_startup=True)
            try:
                launch.supervise(
                    (studio, failing_desk),
                    lambda: False,
                    probe=probe,
                    emit=output.append,
                    startup_timeout=5,
                )
            except launch.LaunchError as error:
                assert str(error) == "Finance Desk exited with status 7."
            else:
                raise AssertionError("The launcher did not report the failed startup.")
            assert output == [] and not desk_stop.exists()
            assert studio_stop.read_text() == "SIGINT"
            assert_reaped(children)
    print("Foreground helper checks passed for readiness, SIGINT, SIGTERM and partial startup.")


if __name__ == "__main__":
    main()
