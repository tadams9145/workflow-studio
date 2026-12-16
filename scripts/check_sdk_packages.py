"""Qualify the release archives in clean offline consumers before issuing a gate receipt."""

import argparse
import hashlib
import json
import os
import re
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from collections.abc import Callable
from http.client import HTTPConnection
from pathlib import Path

from scripts import gate_support
from scripts import release_packages as release
from scripts.build_sdk import ROOT, release_manifest
from scripts.offline_packages import install_typescript_tarball

CLIENT = ROOT / "packages/workflow-studio-client"


def offline_environment(work: Path) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(work),
        "TMPDIR": str(work),
        "UV_NO_CONFIG": "1",
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_LINK_MODE": "copy",
        "UV_CACHE_DIR": str(work / "uv-cache"),
        "NPM_CONFIG_CACHE": str(work / "npm-cache"),
        "NPM_CONFIG_USERCONFIG": os.devnull,
        "NPM_CONFIG_GLOBALCONFIG": str(work / "empty-global-config"),
        "NPM_CONFIG_OFFLINE": "true",
        "LANGSMITH_TRACING": "false",
        "LANGCHAIN_TRACING_V2": "false",
    }


def check_installed_wheel(wheel: Path, site: Path, module: str) -> None:
    """Check all package data and code byte for byte. Installers rewrite dist-info."""
    with zipfile.ZipFile(wheel) as archive:
        files = set()
        for item in archive.infolist():
            if item.is_dir():
                continue
            name = Path(item.filename)
            if name.parts[0] == wheel.name.removesuffix("-py3-none-any.whl") + ".dist-info":
                continue
            if name.parts[0] != module or ".." in name.parts or name in files:
                raise ValueError("Unexpected module or duplicate file in a Studio wheel.")
            files.add(name)
            target = site / name
            if target.is_symlink() or target.read_bytes() != archive.read(item):
                raise ValueError("An installed file differs from its wheel.")
        actual = {
            path.relative_to(site)
            for path in (site / module).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        if not files or actual != files:
            raise ValueError("The installed module's file set differs from its wheel.")


def check_ui(directory: Path, ui: Path) -> None:
    manifest = json.loads((directory / "build-manifest.json").read_bytes())
    prefix = manifest["ui_directory"] + "/"
    fingerprints = json.loads((directory / "ui-build-manifest.json").read_bytes())
    expected = {
        name.removeprefix(prefix): digest
        for name, digest in fingerprints.items()
        if name.startswith(prefix)
    }
    installed = {
        path.relative_to(ui).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in ui.rglob("*")
        if path.is_file()
    }
    if not installed or installed != expected:
        raise ValueError("The installed UI differs from the UI build.")
    if gate_support.ui_problems(ui) or not (ui / "guides/index.html").is_file():
        raise ValueError("The installed server lacks its UI, API reference or guides.")


def check_served_ui(wheel: Path, port: int) -> None:
    """Compare the real HTTP responses with the exact wheel, including a referenced script."""
    prefix = "workflow_studio_server/ui"
    with zipfile.ZipFile(wheel) as archive:
        page = archive.read(f"{prefix}/index.html")
        script = re.search(
            r"""<script\b[^>]*\bsrc=["']/?(assets/[A-Za-z0-9_.-]+\.js)["']""",
            page.decode("utf-8"),
        )
        if not script:
            raise ValueError("The packaged UI has no local entry script.")
        asset = archive.read(f"{prefix}/{script[1]}")
    for target, expected in (("/", page), ("/" + script[1], asset)):
        # No redirects or proxy settings. A fallback index cannot pass for a script.
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            client.request("GET", target)
            response = client.getresponse()
            if (
                response.status != 200
                or not expected
                or response.read(len(expected) + 1) != expected
            ):
                raise ValueError("The served UI differs from the installed server wheel.")
        finally:
            client.close()


def _unused_port() -> int:
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def _port_released(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) != 0


def _wait_until_listening(server: subprocess.Popen[bytes], port: int) -> None:
    # Only trust the process we started. Never probe another listener that won
    # a port race. The server's following fixture codes must stay off the console.
    assert server.stdout is not None
    marker = f"Workflow Studio: http://127.0.0.1:{port} ".encode()
    deadline = time.monotonic() + 45
    buffer = b""
    with selectors.DefaultSelector() as events:
        events.register(server.stdout, selectors.EVENT_READ)
        while len(buffer) < 4096 and server.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not events.select(remaining):
                break
            block = os.read(server.stdout.fileno(), 4096)
            if not block:
                break
            buffer += block
            if any(line.startswith(marker) for line in buffer.splitlines()):
                return
    raise RuntimeError("The installed development listener failed to start.")


def probe_server(python: str, probe: Path, wheel: Path, env: dict[str, str]) -> None:
    """Launch the installed development command on a disposable loopback port."""
    port = _unused_port()
    server = subprocess.Popen(
        [python, "-I", str(probe), "development", str(port)],
        cwd="/",
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_until_listening(server, port)
        check_served_ui(wheel, port)
        if server.poll() is not None:
            raise RuntimeError("The installed development listener stopped unexpectedly.")
    finally:
        try:
            if server.poll() is None:
                server.send_signal(signal.SIGINT)
            try:
                result = server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
                raise RuntimeError("The installed development listener did not stop.") from None
        finally:
            if server.stdout is not None:
                server.stdout.close()
            if not _port_released(port):
                raise RuntimeError("The installed development port is still in use.")
    if result:
        raise RuntimeError("The installed development command did not exit cleanly.")


def _check_wheelhouse(wheelhouse: Path) -> None:
    locked = {
        entry["url"].rsplit("/", 1)[1]: entry["hash"]
        for package in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
        for entry in package.get("wheels", [])
    }
    for path in wheelhouse.iterdir():
        if (
            path.is_symlink()
            or not path.is_file()
            or path.name not in locked
            or locked[path.name] != "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        ):
            raise ValueError("Use a wheelhouse containing only verified locked wheels.")


def _check_client(tarball: Path, v: str, work: Path, run: Callable[[list[str]], None]) -> None:
    # The checked-in dist was compared to this run's compiler output by client-drift.
    # Verify all the bundled files before asking npm to install the same tarball.
    package = install_typescript_tarball(tarball, work / "reference", v)
    manifest = release_manifest(json.loads((CLIENT / "package.json").read_text()))
    if json.loads((package / "package.json").read_text()) != manifest:
        raise ValueError("The staged manifest must be the restricted release client.")
    expected = {
        path.relative_to(CLIENT): path.read_bytes()
        for path in (CLIENT / "dist").rglob("*")
        if path.is_file()
    }
    expected[Path("README.md")] = (CLIENT / "README.md").read_bytes()
    expected[Path("package.json")] = (package / "package.json").read_bytes()

    def compare(directory: Path) -> None:
        if expected != {
            path.relative_to(directory): path.read_bytes()
            for path in directory.rglob("*")
            if path.is_file()
        }:
            raise ValueError("The client differs from its compiled JavaScript and declarations.")

    compare(package)
    consumer = work / "consumer"
    consumer.mkdir()
    (consumer / "package.json").write_text('{"private":true,"type":"module"}')
    run(
        [
            "npm",
            "--prefix",
            str(consumer),
            "install",
            "--offline",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "--no-save",
            "--package-lock=false",
            str(tarball),
        ]
    )
    installed = consumer / "node_modules/@workflow-studio/client"
    compare(installed)
    source = consumer / "check.mts"
    source.write_text(
        'import { Client, type Transport } from "@workflow-studio/client";\n'
        'const transport: Transport = async () => { throw Error("offline"); };\n'
        "new Client(transport).close();\n"
        'if (import.meta.resolve("@workflow-studio/client") !== '
        'new URL("./node_modules/@workflow-studio/client/dist/index.js", import.meta.url).href) '
        'throw Error("Client resolved outside the clean install");\n'
    )
    run(
        [
            str(ROOT / "studio-ui/node_modules/.bin/tsc"),
            "--strict",
            "--module",
            "NodeNext",
            "--target",
            "ES2022",
            "--noEmitOnError",
            "--ignoreConfig",
            str(source),
        ]
    )
    run(["node", str(consumer / "check.mjs")])


def install_and_check(directory: Path, wheelhouse: Path, v: str) -> None:
    _check_wheelhouse(wheelhouse)
    sdk, server, synthetic, client = [directory / name for name in release.archive_names(v)]
    with tempfile.TemporaryDirectory(prefix="studio-install-") as scratch:
        work = Path(scratch).resolve()
        env = offline_environment(work)

        # Import and run at the filesystem root, outside the repository even when
        # TMPDIR is inside it. -I excludes PYTHONPATH, cwd and the user's site.
        def run(command: list[str]) -> None:
            subprocess.run(command, cwd="/", env=env, check=True, timeout=120)

        venv = work / "env"
        python = str(venv / "bin/python")
        run(["uv", "venv", "--python", sys.executable, str(venv)])
        site = venv / "lib/python3.12/site-packages"
        install = [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-index",
            "--only-binary",
            ":all:",
            "--find-links",
            str(wheelhouse),
            "--python",
            python,
        ]
        probe = work / "probe.py"
        shutil.copyfile(ROOT / "scripts/installed_sdk_probe.py", probe)
        for role, wheel in (("sdk", sdk), ("server", server)):
            run([*install, str(wheel)])
            run([python, "-I", str(probe), role])
        run([*install, str(synthetic)])
        run(["uv", "pip", "check", "--python", python])
        check_ui(directory, site / "workflow_studio_server/ui")
        for wheel in (sdk, server, synthetic):
            check_installed_wheel(wheel, site, wheel.name.split("-")[0])
        probe_server(python, probe, server, env)
        _check_client(client, v, work, run)


def qualify(directory: Path, wheelhouse: Path) -> None:
    v = release.version()
    before = release.digests(directory, v)

    def check_build() -> None:
        manifest = json.loads((directory / "build-manifest.json").read_bytes())
        if (
            manifest["artifacts"] != before
            or (directory / "SHA256SUMS").read_bytes() != release.checksums(before).encode()
            or release.digests(directory, v) != before
        ):
            raise ValueError("The archive set changed from the build or during qualification.")

    check_build()
    install_and_check(directory, wheelhouse, v)
    check_build()
    with (directory / "qualification.json").open("x") as output:
        json.dump(release.qualification(before), output, indent=2)
        output.write("\n")


def main() -> None:
    def stop(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    args = parser.parse_args()
    qualify(args.artifacts.resolve(), args.wheelhouse.resolve())
    print("Offline Python, installed development UI, synthetic source and typed npm client passed.")


if __name__ == "__main__":
    main()
