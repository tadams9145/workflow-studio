"""Run offline pilot acceptance in a permitted foreground terminal; own every test process."""

import argparse
import errno
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "provenance/chrome-acceptance/ui"
HISTORICAL_MANIFEST = ROOT / "provenance/chrome-acceptance/corrected-build-sha256.json"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
REDESIGN_CHECKS = {
    "navigation",
    "library",
    "inspector",
    "test_run",
    "narrow_builder",
    "review_reason_retention",
}
APPLE_POLISH_CHECKS = {
    "builder_viewports",
    "keyboard_focus",
    "appearance_preferences",
    "sdk_and_empty_states",
    "long_content",
    "review_evidence_layout",
    "history_evidence_layout",
}
APPLE_POLISH_AUDITS = 6
CODE_LINE = re.compile(
    r"Synthetic (author|reviewer|observer) access code \(this process only\): ([A-Za-z0-9_-]{32})"
)


class AcceptanceFailed(RuntimeError):
    """Bounded diagnostics; never fixture codes or anything a child prints.

    The one thing repeated from a child is the line the pack check reports.
    """


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def port_closed(port: int) -> None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            result = connection.connect_ex(("127.0.0.1", port))
    except OSError:
        raise AcceptanceFailed("loopback_check_blocked") from None
    if result == 0:
        raise AcceptanceFailed("port_occupied_no_process_changed")
    if result != errno.ECONNREFUSED:
        raise AcceptanceFailed("loopback_check_blocked")


def build_inventory(ui: Path) -> dict[str, str]:
    if not (ui / "index.html").is_file():
        raise AcceptanceFailed("ui_index_unavailable")
    inventory = {}
    for path in sorted(ui.rglob("*")):
        if path.is_symlink():
            raise AcceptanceFailed("ui_build_contains_symlink")
        if path.is_file():
            inventory[str(path.relative_to(ui))] = digest(path)
    return inventory


def alternate_build_fingerprints(
    ui: Path, manifest: Path | None, check_redesign: bool
) -> dict[str, str]:
    inventory = build_inventory(ui)
    try:
        prefix = ui.relative_to(ROOT)
    except ValueError:
        if manifest:
            raise AcceptanceFailed("manifest_ui_directory_must_be_inside_repository") from None
        prefix = ui
    actual = {str(prefix / relative): checksum for relative, checksum in inventory.items()}
    if manifest is None:
        if check_redesign:
            raise AcceptanceFailed("redesign_build_manifest_required")
        return actual

    expected = json.loads(manifest.read_text())
    if not isinstance(expected, dict) or not expected:
        raise AcceptanceFailed("invalid_ui_build_manifest")
    for relative, checksum in expected.items():
        path = ROOT / relative
        if (
            not isinstance(checksum, str)
            or not re.fullmatch(r"[0-9a-f]{64}", checksum)
            or Path(relative).is_absolute()
            or Path(relative).as_posix() != relative
            or path.resolve() != path
        ):
            raise AcceptanceFailed("invalid_ui_build_manifest")
    declared_build = {
        relative: checksum
        for relative, checksum in expected.items()
        if Path(relative).is_relative_to(prefix)
    }
    if actual != declared_build:
        raise AcceptanceFailed("ui_build_fingerprint_mismatch")
    if check_redesign:
        sources = {
            str(path.relative_to(ROOT))
            for path in (ROOT / "studio-ui/src").rglob("*")
            if path.is_file()
        }
        sources.update(
            {
                "DESIGN.md",
                "studio-ui/index.html",
                "studio-ui/package.json",
                "studio-ui/package-lock.json",
                "studio-ui/tsconfig.json",
                "studio-ui/vite.config.ts",
            }
        )
        if not sources.issubset(expected):
            raise AcceptanceFailed("redesign_source_fingerprints_missing")
    for relative, checksum in expected.items():
        if relative not in actual and (
            not (ROOT / relative).is_file() or digest(ROOT / relative) != checksum
        ):
            raise AcceptanceFailed("ui_source_fingerprint_mismatch")
    return expected


def preflight(
    chrome: Path,
    ui: Path = UI,
    manifest: Path | None = None,
    check_redesign: bool = False,
    check_apple_polish: bool = False,
) -> dict:
    if check_apple_polish and not check_redesign:
        raise AcceptanceFailed("apple_polish_requires_redesign_coverage")
    if sys.version_info[:2] != (3, 12):
        raise AcceptanceFailed("python_3_12_required")
    for executable in ("node", "uv"):
        if not shutil.which(executable):
            raise AcceptanceFailed(f"missing_{executable}")
    if not chrome.is_file() or not os.access(chrome, os.X_OK):
        raise AcceptanceFailed("chrome_executable_unavailable")
    for relative in (
        ".venv/bin/python",
        "studio-ui/node_modules/playwright/index.mjs",
        "studio-ui/node_modules/axe-core/axe.min.js",
    ):
        if not (ROOT / relative).is_file():
            raise AcceptanceFailed("cached_dependency_missing")
    if ui == UI:
        if manifest or check_redesign:
            raise AcceptanceFailed("historical_ui_requires_historical_manifest")
        expected = json.loads(HISTORICAL_MANIFEST.read_text())
        for relative, checksum in expected.items():
            if digest(ROOT / relative) != checksum:
                raise AcceptanceFailed("corrected_ui_fingerprint_mismatch")
    else:
        expected = alternate_build_fingerprints(ui, manifest, check_redesign)
    checksums = dict(
        (filename, checksum)
        for checksum, filename in (
            line.split() for line in (ROOT / "artifacts/sdk/SHA256SUMS").read_text().splitlines()
        )
    )
    sdk_version = tomllib.loads((ROOT / "packages/eva-workflow-sdk/pyproject.toml").read_text())[
        "project"
    ]["version"]
    for name in (
        f"eva_workflow_sdk-{sdk_version}-py3-none-any.whl",
        f"eva-workflow-client-{sdk_version}.tgz",
    ):
        path = ROOT / "artifacts/sdk" / name
        if digest(path) != checksums.get(name):
            raise AcceptanceFailed("sdk_archive_fingerprint_mismatch")
        expected[str(path.relative_to(ROOT))] = checksums[name]
    for relative in (
        "scripts/pilot_acceptance.py",
        "scripts/pilot_http_sdk_check.py",
        "scripts/offline_packages.py",
        "scripts/approval_browser_check.mjs",
        "examples/human_approval/python_consumer.py",
        "examples/human_approval/typescript-consumer.mjs",
        "examples/supplier_approval/consumer.py",
        "examples/supplier_approval/workflow.bundle.json",
        "scripts/supplier_approval_package_check.py",
    ):
        expected[relative] = digest(ROOT / relative)
    if check_redesign:
        for relative in (
            "scripts/redesign_browser_check.mjs",
            "scripts/canvas_drag_browser_check.mjs",
            "scripts/provider_browser_check.mjs",
        ):
            expected[relative] = digest(ROOT / relative)
    if check_apple_polish:
        relative = "scripts/apple_polish_browser_check.mjs"
        expected[relative] = digest(ROOT / relative)
    return expected


# The exit status of this script's pack check when a shipped type pack is faulty.
PACK_FAULT = 78
FAULT_LIMIT = 1000


def fault_report(message: str) -> bytes:
    """The one line the pack check writes to its report file for a faulty pack.

    The message is cut to plain text of a bounded length, so that every fault can be reported.
    """
    plain = "".join(mark if mark.isprintable() else "?" for mark in message)
    if len(plain) > FAULT_LIMIT:
        plain = plain[: FAULT_LIMIT - 1] + "…"
    return (json.dumps({"code": "type_pack_invalid", "message": plain}) + "\n").encode()


def reported_fault(returncode: int, report: Path) -> str | None:
    """The fault the pack check reported, or None.

    This is the one thing a child writes that is repeated, and only as the exact line
    fault_report() writes for it: nothing added, repeated or padded. Whatever a child prints
    stays withheld.
    """
    if returncode != PACK_FAULT:
        return None
    try:
        with report.open("rb") as kept:
            # Longer than any report, so a larger file is never read whole.
            written = kept.read(16 * FAULT_LIMIT)
        document = json.loads(written)
    except (OSError, ValueError, RecursionError):
        return None
    message = document.get("message") if isinstance(document, dict) else None
    if not isinstance(message, str) or not message:
        return None
    return message if written == fault_report(message) else None


def pack_check(report: Path) -> int:
    """Child mode: check the shipped type packs as every start of the Studio does.

    A fault goes to `report`, apart from anything a pack prints, with the status PACK_FAULT.
    """
    sys.path.insert(0, str(ROOT))
    from studio_lab.type_packs import PackFault, validate

    try:
        validate()
    except PackFault as fault:
        report.write_bytes(fault_report(str(fault)))
        return PACK_FAULT
    return 0


def pack_fault(directory: Path) -> str | None:
    """Run the pack check before anything is started; the fault it reports, or None.

    A faulty pack stops the owned Studio before it prints an access code, and the Studio's
    own message goes to an error stream this script does not read. The check runs with the
    project's interpreter and without the store key, so its report cannot repeat one. A
    check that reports no fault changes nothing: the acceptance goes on as before.
    """
    report = directory / "pack-fault.json"
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("EVA_STORE_MAC_KEY")
    }
    done = subprocess.run(
        [
            str(ROOT / ".venv/bin/python"),
            "-B",
            str(ROOT / "scripts/pilot_acceptance.py"),
            "--pack-check",
            str(report),
        ],
        cwd=ROOT,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )
    return reported_fault(done.returncode, report)


def stop_owned(process: subprocess.Popen | None) -> bool:
    """Return false after forced termination; never find or signal processes by port/name."""
    if process is None or process.poll() is not None:
        return True
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=60)
        return True
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)
        return False


def collect_codes(stream, received: queue.Queue) -> None:
    # Do not retain or forward arbitrary stdout. Readiness codes live only in memory.
    for line in stream:
        match = CODE_LINE.fullmatch(line.strip())
        if match:
            received.put((match[1], match[2]))


def start_server(port: int, database: Path, ui: Path = UI) -> subprocess.Popen:
    return subprocess.Popen(
        [
            str(ROOT / ".venv/bin/python"),
            "-B",
            "-m",
            "studio_lab.server",
            "--port",
            str(port),
            "--database",
            str(database),
            "--ui-directory",
            str(ui),
            "--review-fixtures",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )


def await_codes(server: subprocess.Popen) -> dict[str, str]:
    received: queue.Queue = queue.Queue()
    threading.Thread(target=collect_codes, args=(server.stdout, received), daemon=True).start()
    deadline = time.monotonic() + 20
    codes = {}
    while len(codes) < 3:
        if server.poll() is not None:
            raise AcceptanceFailed("owned_server_start_failed")
        if time.monotonic() >= deadline:
            raise AcceptanceFailed("owned_server_start_timeout")
        try:
            role, code = received.get(timeout=0.1)
            codes[role] = code
        except queue.Empty:
            continue
    return codes


def safe_json(output: str, codes: dict[str, str]) -> dict:
    if any(code in output for code in codes.values()):
        raise AcceptanceFailed("fixture_code_output_withheld")
    try:
        value = json.loads(output)
    except ValueError:
        raise AcceptanceFailed("invalid_child_evidence") from None
    if not isinstance(value, dict):
        raise AcceptanceFailed("invalid_child_evidence")
    return value


def accepted(report: dict) -> bool:
    sdk, browser = report.get("sdk", {}), report.get("browser", {})
    ui = report.get("ui")
    redesign_checks = browser.get("redesignChecks")
    apple_checks = browser.get("applePolishChecks")
    apple_viewports = browser.get("applePolishViewports")
    apple_polish = report.get("check_apple_polish", False)
    return (
        sdk.get("passed") is True
        and sdk.get("live_http") == "passed"
        and set(sdk.get("consumers", {}))
        == {"python_service", "typescript_service", "python_supplier"}
        and browser.get("passed") is True
        and browser.get("portClosed") is True
        and report.get("cleanup") == "passed"
        and report.get("sdk_exit") == 0
        and report.get("browser_exit") == 0
        and "failure" not in report
        and (ui is None or browser.get("ui") == ui)
        and (
            not report.get("check_redesign")
            or (
                isinstance(redesign_checks, list)
                and len(redesign_checks) == len(REDESIGN_CHECKS)
                and all(check in redesign_checks for check in REDESIGN_CHECKS)
                and len(browser.get("checks", [])) == 9
                and len(browser.get("accessibility", []))
                == 12 + (APPLE_POLISH_AUDITS if apple_polish else 0)
            )
        )
        and (
            not apple_polish
            or (
                report.get("check_redesign") is True
                and isinstance(apple_checks, list)
                and len(apple_checks) == len(APPLE_POLISH_CHECKS)
                and all(check in apple_checks for check in APPLE_POLISH_CHECKS)
                and browser.get("applePolishAuditCount") == APPLE_POLISH_AUDITS
                and isinstance(apple_viewports, list)
                and all(
                    isinstance(item, dict) and isinstance(item.get("width"), int)
                    for item in apple_viewports
                )
                and {item["width"] for item in apple_viewports} >= {390, 1280, 1440}
            )
        )
    )


def execute(
    report: dict,
    output: Path,
    port: int,
    chrome: Path,
    ui: Path = UI,
    check_redesign: bool = False,
    check_apple_polish: bool = False,
) -> None:
    server = child = None
    codes: dict[str, str] = {}
    owned_started = False
    orderly = True
    with tempfile.TemporaryDirectory(prefix="eva-pilot-acceptance-") as temporary:
        try:
            # Before the port is checked or anything is started, as every start checks.
            fault = pack_fault(Path(temporary))
            if fault is not None:
                raise AcceptanceFailed(f"type_pack_invalid: {fault}")
            port_closed(port)
            print(
                f"Running installed SDK consumers on disposable loopback port {port}…", flush=True
            )
            server = start_server(port, Path(temporary) / "workspace.sqlite", ui)
            owned_started = True
            report["cleanup"] = "failed"
            codes = await_codes(server)
            child = subprocess.Popen(
                [
                    str(ROOT / ".venv/bin/python"),
                    "-B",
                    str(ROOT / "scripts/pilot_http_sdk_check.py"),
                    "--loopback",
                    f"http://127.0.0.1:{port}",
                ],
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            stdout, _ = child.communicate(
                codes["author"] + "\n" + codes["reviewer"] + "\n", timeout=300
            )
            report["sdk_exit"] = child.returncode
            if child.returncode != 0:
                raise AcceptanceFailed("installed_sdk_http_failed")
            report["sdk"] = safe_json(stdout, codes)
            orderly = stop_owned(server)
            port_closed(port)
            if not orderly:
                raise AcceptanceFailed("sdk_server_forced_cleanup")
            print("Running Chrome approval, accessibility and recovery checks…", flush=True)
            child = subprocess.Popen(
                ["node", str(ROOT / "scripts/approval_browser_check.mjs")],
                cwd=ROOT,
                env={
                    **os.environ,
                    "STUDIO_BROWSER_PORT": str(port),
                    "STUDIO_BROWSER_UI_DIR": str(ui),
                    "STUDIO_BROWSER_OUTPUT_DIR": str(output / "chrome"),
                    "STUDIO_BROWSER_EXECUTABLE": str(chrome),
                    "STUDIO_BROWSER_CHECK_REDESIGN": "1" if check_redesign else "0",
                    "STUDIO_BROWSER_CHECK_APPLE_POLISH": "1" if check_apple_polish else "0",
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            report["browser_exit"] = child.wait(timeout=300)
            browser_report = output / "chrome/report.json"
            if browser_report.is_file():
                report["browser"] = safe_json(browser_report.read_text(), codes)
            if report["browser_exit"] != 0 or not report.get("browser", {}).get("passed"):
                raise AcceptanceFailed("browser_acceptance_failed")
        finally:
            # A second Ctrl-C must not skip the bounded cleanup. No detached workers.
            previous = {
                sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM)
            }
            try:
                stopped = []
                for owned in (child, server):
                    try:
                        stopped.append(stop_owned(owned))
                    except (OSError, subprocess.TimeoutExpired):
                        stopped.append(False)
                if owned_started:
                    port_closed(port)
                    report["cleanup"] = "passed" if orderly and all(stopped) else "failed"
                else:
                    report["cleanup"] = "no_process_started"
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    if "--pack-check" in sys.argv[1:]:
        # The acceptance's own first child; this mode takes its report file and nothing else.
        if len(sys.argv) != 3 or sys.argv[1] != "--pack-check":
            parser.error("--pack-check takes its report file and nothing else.")
        return pack_check(Path(sys.argv[2]))
    parser.add_argument("--port", type=int, default=8810)
    parser.add_argument("--chrome", type=Path, default=CHROME)
    parser.add_argument("--ui-directory", type=Path, help="Use a separate built UI directory")
    parser.add_argument(
        "--build-manifest", type=Path, help="Verify repo-relative SHA-256 fingerprints for that UI"
    )
    parser.add_argument(
        "--check-redesign", action="store_true", help="Also exercise the redesigned builder"
    )
    parser.add_argument(
        "--check-apple-polish",
        action="store_true",
        help="Add the precision UI layout, keyboard and appearance checks",
    )
    parser.add_argument(
        "--preflight-only", action="store_true", help="No sockets, browsers or servers"
    )
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or args.port in {8808, 8812}:
        parser.error("Choose port 1024–65535 other than the user-owned demo ports 8808 and 8812.")
    if args.build_manifest and not args.ui_directory:
        parser.error("--build-manifest requires --ui-directory.")
    if args.check_redesign and not (args.ui_directory and args.build_manifest):
        parser.error("--check-redesign requires --ui-directory and --build-manifest.")
    if args.check_apple_polish and not args.check_redesign:
        parser.error("--check-apple-polish requires --check-redesign.")
    ui = args.ui_directory.resolve() if args.ui_directory else UI
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    output = ROOT / "provenance/automated-acceptance" / stamp
    output.mkdir(parents=True, exist_ok=False)
    report: dict = {
        "passed": False,
        "mode": "preflight" if args.preflight_only else "full",
        "started_at": datetime.now(UTC).isoformat(),
        "port": args.port,
        "working_directory": str(ROOT),
        "sdk": {"live_http": "not_run"},
        "browser": {"passed": False, "status": "not_run"},
        "cleanup": "no_process_started",
    }

    def interrupted(_signal, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        report["fingerprints"] = preflight(
            args.chrome, ui, args.build_manifest, args.check_redesign, args.check_apple_polish
        )
        index = ui / "index.html"
        index_key = str(index.relative_to(ROOT)) if index.is_relative_to(ROOT) else str(index)
        report["ui"] = {"directory": str(ui), "indexSha256": report["fingerprints"][index_key]}
        report["check_redesign"] = args.check_redesign
        report["check_apple_polish"] = args.check_apple_polish
        report["preflight"] = "passed"
        if not args.preflight_only:
            execute(
                report,
                output,
                args.port,
                args.chrome,
                ui,
                args.check_redesign,
                args.check_apple_polish,
            )
            if ui != UI:
                current = preflight(
                    args.chrome,
                    ui,
                    args.build_manifest,
                    args.check_redesign,
                    args.check_apple_polish,
                )
                if current != report["fingerprints"]:
                    raise AcceptanceFailed("ui_fingerprints_changed_during_acceptance")
            report["passed"] = accepted(report)
            if not report["passed"]:
                raise AcceptanceFailed("acceptance_evidence_incomplete")
    except KeyboardInterrupt:
        report["failure"] = "interrupted"
    except AcceptanceFailed as error:
        report["failure"] = str(error)
    except subprocess.TimeoutExpired:
        report["failure"] = "owned_child_timeout"
    except (OSError, ValueError):
        report["failure"] = "local_prerequisite_or_evidence_unavailable"
    finally:
        signal.signal(signal.SIGTERM, previous)
        report["finished_at"] = datetime.now(UTC).isoformat()
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    status = (
        "PASSED"
        if report["passed"]
        else (
            "PREFLIGHT ONLY — live acceptance NOT RUN"
            if args.preflight_only and "failure" not in report
            else "NOT PASSED: " + report.get("failure", "incomplete")
        )
    )
    print(status)
    print(f"Evidence: {output / 'report.json'}")
    return 0 if report["passed"] or (args.preflight_only and "failure" not in report) else 1


if __name__ == "__main__":
    sys.exit(main())
