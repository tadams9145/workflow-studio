"""Run the storage suite on a short-lived local PostgreSQL 16 cluster.

Requires an isolated non-root CI agent with PostgreSQL binaries, OpenSSL and pg8000.
No pre-existing cluster or connection settings are accepted.
"""

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
LOOPBACK = "127.0.0.1"
ROLE = "studio_synthetic_login"


def stop(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is not None:
        return
    child.send_signal(signal.SIGINT)
    try:
        child.wait(timeout=12)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=5)


def check_report(file: Path) -> int:
    cases = ElementTree.parse(file).findall(".//testcase")
    if len(cases) < 99 or any(
        c.find(k) is not None for c in cases for k in ("skipped", "failure", "error")
    ):
        raise RuntimeError("Incomplete PostgreSQL contract run")
    return len(cases)


def run(work: Path) -> int:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("STUDIO_", "BROKER_", "PG", "IDENTITY_", "DATABASE_"))
    }

    def tool(*cmd: str) -> bytes:
        return subprocess.run(
            cmd, env=env, cwd=work, check=True, timeout=60, capture_output=True
        ).stdout

    if not tool("postgres", "--version").startswith(b"postgres (PostgreSQL) 16."):
        raise RuntimeError("PostgreSQL 16 is required")
    data = work / "data"
    tool(
        "initdb",
        "-D",
        str(data),
        "-U",
        "postgres",
        "--locale=C",
        "--encoding=UTF8",
        "--auth-local=trust",
        "--auth-host=reject",
    )
    # Exercise the driver's TLS channel binding with the locked dependencies.
    # A plaintext-only fixture misses incompatible pg8000 and scramp versions.
    tool(
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "1",
        "-subj",
        "/CN=localhost",
        "-addext",
        f"subjectAltName=IP:{LOOPBACK}",
        "-keyout",
        str(data / "server.key"),
        "-out",
        str(data / "server.crt"),
    )
    (data / "server.key").chmod(0o600)
    # Only the disposable CI administrator, generated test roles and synthetic
    # identity fixture can connect. The server listens solely on the loopback port.
    (data / "pg_hba.conf").write_text(
        f"hostssl all {ROLE} {LOOPBACK}/32 scram-sha-256\n"
        f"hostssl all postgres,/^studio_app_[a-f0-9]+$ {LOOPBACK}/32 trust\n"
    )
    with socket.socket() as probe:
        probe.bind((LOOPBACK, 0))
        port = str(probe.getsockname()[1])
    with (work / "pg.log").open("wb") as output:
        child = subprocess.Popen(
            ["postgres", "-D", str(data), "-c", "ssl=on", "-h", LOOPBACK, "-p", port, "-k", ""],
            env=env,
            cwd=work,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            target = ["-h", LOOPBACK, "-U", "postgres", "-p", port, "-d", "postgres"]
            deadline = time.monotonic() + 40
            while child.poll() is None and time.monotonic() < deadline:
                try:
                    running = (
                        tool("psql", "-XAt", *target, "-c", "SHOW data_directory").decode().strip()
                    )
                except subprocess.CalledProcessError:
                    time.sleep(0.2)
                    continue
                if Path(running).resolve() != data.resolve():
                    raise RuntimeError("Unexpected database instance")
                break
            else:
                raise RuntimeError("Local storage fixture did not start")
            if (
                tool(
                    "psql",
                    "-XAt",
                    *target,
                    "-c",
                    "SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()",
                ).strip()
                != b"t"
            ):
                raise RuntimeError("Expected a TLS connection to the disposable fixture")
            tool("psql", "-X", *target, "-v", "ON_ERROR_STOP=1", "-c", f"CREATE ROLE {ROLE} LOGIN")
            env.update(
                STUDIO_TEST_DATABASE_URL=f"postgresql://postgres@{LOOPBACK}:{port}/postgres",
                STUDIO_TEST_TOKEN_ROLE=ROLE,
            )
            report = work / "checks.xml"
            test = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "--noconftest",
                    "-p",
                    "no:cacheprovider",
                    "-o",
                    "python_files=pg_*.py",
                    "-q",
                    "-rs",
                    "--tb=short",
                    "--junitxml",
                    str(report),
                    "storage_tests",
                ],
                env=env,
                cwd=ROOT,
            )
            try:
                if test.wait(timeout=1800):
                    return 1
                print("PostgreSQL storage contracts passed", check_report(report))
            finally:
                stop(test)
        finally:
            stop(child)
            with socket.socket() as socket_check:
                if socket_check.connect_ex((LOOPBACK, int(port))) == 0:
                    raise RuntimeError("Local storage fixture port is still busy")
    return 0


def interrupted(_sig: int, _frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    scratch = ROOT / ".demo-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pg-contract-", dir=scratch) as folder:
        sys.exit(run(Path(folder)))
