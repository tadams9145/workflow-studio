"""Exercise the printed SDK guide with an isolated offline install and a fresh seeded Studio.

Run python -m scripts.qualify_seeded_guide --artifacts DIR --wheelhouse DIR.
This is a synthetic CLI and SDK exercise. It does not qualify a hosted sign-in or a human trial.
"""

import argparse
import hashlib
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scripts import check_sdk_packages as check
from scripts import release_packages as release
from scripts.sdk05_package_check import port_free

ROLES = ("analyst", "developer", "release-owner", "requester", "reviewer")
WORKFLOWS: tuple[tuple[str, int, str, str, list[str]], ...] = (
    ("pricing-review", 2, "pricing-desk", "Pricing desk", ["--optional", "extract"]),
    ("supplier-onboarding", 1, "supplier-check", "Supplier check", []),
)
CLI = ".venv/bin/workflow-studio"
PYTHON = ".venv/bin/python"


class Failure(RuntimeError):
    """Only static messages may leave the disposable workspace."""


def require(ok: bool, message: str) -> None:
    if not ok:
        raise Failure(message)


def archive_hashes(artifacts: Path, version: str) -> dict[str, str]:
    hashes = release.digests(artifacts, version)
    # Normal gate builds also produce all three Python source distributions.
    # Check those archives too, without changing the release-only file contract.
    expected = {
        name.removesuffix("-py3-none-any.whl") + ".tar.gz"
        for name in hashes
        if name.endswith(".whl")
    }
    actual = {
        path.name for path in artifacts.iterdir() if path.name.endswith((".whl", ".tgz", ".tar.gz"))
    }
    require(actual in (set(hashes), set(hashes) | expected), "Unexpected SDK archives.")
    for name in actual - set(hashes):
        path = artifacts / name
        require(path.is_file() and not path.is_symlink(), "Invalid source distribution.")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = json.loads((artifacts / "build-manifest.json").read_bytes())
    require(
        manifest["version"] == version
        and manifest["network"] == "offline"
        and manifest["artifacts"] == hashes
        and (artifacts / "SHA256SUMS").read_bytes() == release.checksums(hashes).encode(),
        "The supplied archives do not match the offline build.",
    )
    return hashes


def command(work: Path, args: list[str], *, stdin: str = "", expected: int = 0) -> str:
    """Keep identities on stdin and withhold all child diagnostics, even on timeout."""
    try:
        result = subprocess.run(
            args,
            cwd=work,
            env=check.offline_environment(work),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        raise Failure("A guide command failed to start or timed out.") from None
    if result.returncode != expected:
        # The command and verb are fixed by the driver, never taken from a Studio response.
        raise Failure(f"Unexpected exit from {Path(args[0]).name} {args[1]}.")
    return result.stdout


def install(work: Path, artifacts: Path, wheelhouse: Path, version: str) -> Path:
    check._check_wheelhouse(wheelhouse)
    sdk, server, synthetic, _ = release.archive_names(version)
    wheels = [artifacts / name for name in (sdk, server, synthetic)]
    python = str(work / PYTHON)
    command(work, ["uv", "venv", "--offline", "--python", sys.executable, ".venv"])
    command(
        work,
        [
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
            *map(str, wheels),
        ],
    )
    command(work, ["uv", "pip", "check", "--python", python])
    site = work / ".venv/lib/python3.12/site-packages"
    for wheel in wheels:
        check.check_installed_wheel(wheel, site, wheel.name.split("-")[0])
    check.check_ui(artifacts, site / "workflow_studio_server/ui")
    cli = str(work / CLI)
    require(command(work, [cli, "--version"]).strip() == version, "Wrong installed CLI version.")
    doctor = json.loads(command(work, [cli, "doctor"]))
    require(
        doctor["sdk_version"] == doctor["runtime_version"] == version
        and doctor["dev"] == "ready"
        and doctor["local_pricing_source"] == "available",
        "Installed Studio prerequisites are missing.",
    )
    return artifacts / server


def _startup(process: subprocess.Popen[bytes], port: int) -> dict[str, str]:
    # The port announcement and role codes can arrive in the same pipe read.
    if process.stdout is None:
        raise Failure("Missing startup channel.")
    deadline = time.monotonic() + 45
    marker = f"Workflow Studio: http://127.0.0.1:{port} ".encode()
    data = b""
    with selectors.DefaultSelector() as events:
        events.register(process.stdout, selectors.EVENT_READ)
        while len(data) < 16384 and process.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not events.select(remaining):
                break
            block = os.read(process.stdout.fileno(), 4096)
            if not block:
                break
            data += block
            lines = data.split(b"\n")[:-1]
            if not any(line.startswith(marker) for line in lines):
                continue
            codes = {}
            for line in lines:
                match = re.fullmatch(
                    rb"Synthetic ([a-z-]+) access code \(this process only\): ([\w-]{16,128})",
                    line,
                )
                if match and (role := match[1].decode()) in ROLES:
                    require(role not in codes, "Duplicate role in seeded startup.")
                    codes[role] = match[2].decode()
            if len(codes) == len(ROLES):
                require(len(set(codes.values())) == len(ROLES), "Duplicate code in seeded startup.")
                return codes
    raise Failure("Seeded startup did not supply the expected port and roles.")


@contextmanager
def seeded(work: Path, port: int) -> Iterator[dict[str, str]]:
    process = subprocess.Popen(
        [str(work / CLI), "dev", "--seeded", "--port", str(port)],
        cwd=work,
        env=check.offline_environment(work),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield _startup(process, port)
        require(process.poll() is None, "Seeded Studio stopped during the guide.")
    finally:
        try:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            try:
                require(process.wait(timeout=10) == 0, "Seeded Studio did not stop cleanly.")
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise Failure("Seeded Studio failed to stop within its deadline.") from None
        finally:
            if process.stdout is not None:
                process.stdout.close()
            require(check._port_released(port), "Seeded Studio did not release its port.")


def author(work: Path, origin: str, codes: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Use the CLI's stdin sign-in and saved case files exactly as in the guide."""

    def run(*args: str, role: str = "analyst", expected: int = 0) -> Any:
        return json.loads(
            command(
                work,
                [str(work / CLI), *args, "--origin", origin, "--access-code-stdin"],
                stdin=codes[role] + "\n",
                expected=expected,
            )
        )

    types = run("types")
    releases = {}
    for kind, version, workflow, name, optional in WORKFLOWS:
        pins = [t["pin"] for t in types if t["id"] == kind and t["version"] == version]
        require(len(pins) == 1, "Missing or ambiguous workflow type.")
        select = ("--type-version", str(version))
        live = run("doctor", "--type", kind, *select, "--workflow-id", workflow)["live"]
        detail = live["type"]
        require(
            live["ready"] is True
            and detail["id"] == kind
            and detail["version"] == version
            and not detail["blockers"]
            and all(detail[k] is True for k in ("offered", "installed", "approved", "usable")),
            "The guide's workflow ID or type is unavailable.",
        )
        draft = run("create-from-type", kind, workflow, name, *select, *optional)
        require(
            draft["spec"]["id"] == workflow
            and draft["revision"] == 1
            and draft["authoring_surface"] == "python"
            and draft["spec"]["certified_type"] == pins[0],
            "Wrong draft, authoring surface or selected type.",
        )
        cases = run("cases", workflow, "1", "--definitions")
        case_file, panel_file = f"{workflow}-cases.json", f"{workflow}-panel.json"
        (work / case_file).write_text(json.dumps(cases))
        panel = run("run-cases", workflow, "1", case_file)
        results = panel["run"]["results"]
        require(
            panel["can_confirm"] is True
            and panel["run"]["ran_by"] == "analyst"
            and panel["cases"] == cases
            and len(results) == len(cases) == 6
            and {c["expected_outcome"] for c in cases} == {"approved", "returned"}
            and all(
                result["passed"] is True
                and not result["failures"]
                and result["name"] == case["name"]
                and result["actual_outcome"]
                == result["expected_outcome"]
                == case["expected_outcome"]
                for case, result in zip(cases, results, strict=True)
            ),
            "The guide's rehearsed results differ from its submitted examples.",
        )
        (work / panel_file).write_text(json.dumps(panel))
        confirmed = run("confirm-cases", workflow, panel_file)
        require(confirmed["ready"] is True, "The checked revision is not ready.")
        submitted = run("submit-for-activation", workflow, "1")
        key, digest = submitted["id"], submitted["digest"]
        require(
            submitted["workflow_id"] == workflow
            and submitted["version"] == 1
            and run("activate", key, expected=2)["code"] == "permission_denied",
            "The release did not preserve independent activation.",
        )
        evidence = run("release-evidence", key, role="release-owner")
        require(
            evidence["release_id"] == key
            and evidence["release_digest"] == digest
            and evidence["workflow_id"] == workflow
            and evidence["version"] == 1
            and evidence["revision"] == 1
            and evidence["cases"] == cases
            and evidence["run"] == panel["run"]
            and evidence["summary"] == panel["summary"]
            and evidence["confirmation"] == confirmed["confirmation"]
            and evidence["confirmation"]["confirmed_by"] == "analyst",
            "The independent owner did not receive the exact frozen submission.",
        )
        activated = run("activate", key, role="release-owner")
        require(
            activated["status"] == "active" and activated["release_digest"] == digest,
            "Wrong activated release.",
        )
        releases[kind] = {"id": key, "digest": digest, "workflow_id": workflow, "pin": pins[0]}
    return releases


def qualify(artifacts: Path, wheelhouse: Path, port: int | None) -> dict[str, Any]:
    version = release.version()
    before = archive_hashes(artifacts, version)
    port = port if port is not None else check._unused_port()
    port_free(port)
    base = Path(tempfile.gettempdir()).resolve()
    if base.is_relative_to(release.ROOT):
        base = Path("/tmp").resolve()
    with tempfile.TemporaryDirectory(prefix="seeded-guide-", dir=base) as scratch:
        work = Path(scratch).resolve()
        require(not work.is_relative_to(release.ROOT), "Use an external temporary directory.")
        server = install(work, artifacts, wheelhouse, version)
        with seeded(work, port) as codes:
            check.check_served_ui(server, port)
            origin = f"http://127.0.0.1:{port}"
            releases = author(work, origin, codes)
            probe = work / "seeded_guide_consumer.py"
            shutil.copyfile(Path(__file__).with_name(probe.name), probe)
            identities = {name: codes[name] for name in ("developer", "requester", "reviewer")}
            result = command(
                work,
                [str(work / PYTHON), "-I", str(probe), origin],
                stdin=json.dumps({"codes": identities, "releases": releases}),
            )
            outcomes = {"pricing-review": "approved", "supplier-onboarding": "completed"}
            require(json.loads(result) == outcomes, "Installed request or review did not complete.")
    require(archive_hashes(artifacts, version) == before, "Release changed during qualification.")
    return {
        "format": "studio.seeded-guide/1",
        "version": version,
        "environment": "synthetic-offline-install-loopback",
        "loopback_released": True,
        "installed_wheels": {k: v for k, v in before.items() if k.endswith(".whl")},
        "roles": list(ROLES),
        "workflows": [
            {
                "type": kind,
                "type_version": v,
                "workflow_id": workflow,
                "cases_passed": 6,
                "release_version": 1,
                "request_outcome": outcomes[kind],
            }
            for kind, v, workflow, _, _ in WORKFLOWS
        ],
    }


def main() -> None:
    def stop(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--port", type=int, help="Free loopback port. Default uses a temporary port."
    )
    args = parser.parse_args()
    if args.port is not None and not 1024 <= args.port <= 65535:
        parser.error("Use a free loopback port between 1024 and 65535.")
    if args.output and args.output.exists():
        parser.error("Choose a new output file.")
    try:
        report = qualify(args.artifacts.resolve(), args.wheelhouse.resolve(), args.port)
        document = json.dumps(report, indent=2)
        if args.output:
            with args.output.open("x") as output:
                output.write(document + "\n")
        print(document)
    except Failure as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit("Seeded guide qualification failed. Child output withheld.") from None


if __name__ == "__main__":
    main()
