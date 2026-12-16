"""Rehearse installed SDK consumers against an owned, disposable loopback Studio."""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import FrameType

from offline_packages import install_typescript_tarball
from supplier_approval_package_check import copy_dependencies

ROOT = Path(__file__).resolve().parents[1]
PYTHON_DEPENDENCIES = [
    "pydantic",
    "pydantic_core",
    "annotated_types",
    "typing_extensions",
    "typing_inspection",
    "httpx",
    "httpcore",
    "anyio",
    "idna",
    "certifi",
    "h11",
    "sniffio",
]
IGNORED_ENV = {
    "all_proxy",
    "http_proxy",
    "https_proxy",
    "node_options",
    "node_path",
    "node_use_env_proxy",
}


class CheckFailed(RuntimeError):
    """A bounded error safe to show without child output or fixture identities."""


def interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def command(step: str, arguments: list[str], directory: Path, stdin: str | None = None) -> str:
    try:
        result = subprocess.run(
            arguments,
            cwd=directory,
            env={key: value for key, value in os.environ.items() if key.lower() not in IGNORED_ENV},
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            text=True,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CheckFailed(f"{step} could not complete ({type(error).__name__}).") from None
    if result.returncode:
        raise CheckFailed(f"{step} failed (exit {result.returncode}); child diagnostics withheld.")
    return result.stdout


def loopback(value: str) -> str:
    match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{4,5})/?", value)
    if not match or not 1024 <= int(match[1]) <= 65535:
        raise argparse.ArgumentTypeError("Use http://127.0.0.1:PORT with port 1024–65535.")
    return f"http://127.0.0.1:{int(match[1])}"


def fixture_input() -> tuple[str, str]:
    author, reviewer = (sys.stdin.readline(128).rstrip("\r\n") for _ in range(2))
    if not all(re.fullmatch(r"[A-Za-z0-9_-]{32}", code) for code in (author, reviewer)):
        raise CheckFailed("Provide current author and reviewer fixture codes on two stdin lines.")
    return author, reviewer


def local_archives() -> tuple[str, Path, Path]:
    sdk = ROOT / "packages/workflow-studio-sdk/pyproject.toml"
    version = tomllib.loads(sdk.read_text())["project"]["version"]
    directory = ROOT / "artifacts/sdk"
    wheel = directory / f"workflow_studio_sdk-{version}-py3-none-any.whl"
    tarball = directory / f"workflow-studio-client-{version}.tgz"
    checksums = {
        filename: checksum
        for checksum, filename in (
            line.split() for line in (directory / "SHA256SUMS").read_text().splitlines()
        )
    }
    for archive in (wheel, tarball):
        if not archive.is_file() or hashlib.sha256(
            archive.read_bytes()
        ).hexdigest() != checksums.get(archive.name):
            raise CheckFailed(f"The local {archive.suffix} archive does not match SHA256SUMS.")
    return version, wheel, tarball


def install(directory: Path) -> tuple[str, str, dict[str, str]]:
    version, wheel, tarball = local_archives()
    environment = directory / "python-env"
    uv = ["uv", "--cache-dir", str(directory / "uv-cache")]
    command(
        "Create isolated Python environment",
        uv + ["venv", "--offline", "--python", str(ROOT / ".venv/bin/python"), str(environment)],
        directory,
    )
    python = str(environment / "bin/python")
    command(
        "Install local Python wheel",
        uv + ["pip", "install", "--offline", "--no-deps", "--python", python, str(wheel)],
        directory,
    )
    try:
        dependencies = copy_dependencies(environment, PYTHON_DEPENDENCIES)
    except PackageNotFoundError:
        raise CheckFailed(
            "A declared Python dependency is missing from the prepared environment."
        ) from None
    (directory / "package.json").write_text('{"name":"pilot-http-consumer","private":true}\n')
    install_typescript_tarball(tarball, directory, version)
    for source, target in (
        ("human_approval/python_consumer.py", "service.py"),
        ("human_approval/typescript-consumer.mjs", "service.mjs"),
        ("supplier_approval/consumer.py", "supplier.py"),
        ("supplier_approval/workflow.bundle.json", "supplier.bundle.json"),
    ):
        shutil.copyfile(ROOT / "examples" / source, directory / target)
    python_version = command(
        "Check installed Python package and consumer entry points",
        [
            python,
            "-I",
            "-B",
            "-c",
            """
from importlib.util import find_spec
from pathlib import Path
import workflow_studio_sdk
import httpx
assert '/python-env/' in workflow_studio_sdk.__file__
assert '/python-env/' in httpx.__file__
assert all(find_spec(name) is None for name in ('workflow_studio_server', 'langgraph', 'fastapi'))
for name in ('service.py', 'supplier.py'):
    compile(Path(name).read_bytes(), name, 'exec')
print(workflow_studio_sdk.__version__)
""",
        ],
        directory,
    ).strip()
    command(
        "Check installed TypeScript package",
        [
            "node",
            "--input-type=module",
            "-e",
            "import { Client, StudioRequestError } from '@workflow-studio/client';"
            "if (typeof Client !== 'function' || typeof StudioRequestError !== 'function') process.exit(1);",
        ],
        directory,
    )
    command("Check TypeScript consumer entry point", ["node", "--check", "service.mjs"], directory)
    node_version = json.loads(
        (directory / "node_modules/@workflow-studio/client/package.json").read_text()
    )["version"]
    if python_version != version or node_version != version:
        raise CheckFailed("The installed SDK versions do not match the pilot package version.")
    return python, version, dependencies


def verify_consumer(name: str, report: object) -> None:
    failure = CheckFailed(f"Live HTTP {name} did not confirm the expected cases.")
    if not isinstance(report, dict) or report.get("mode") != "synthetic/loopback":
        raise failure
    trace = report.get("receipt_trace")
    if not isinstance(trace, list) or len(trace) != 4:
        raise failure
    if report.get("rejected_status") != "rejected" or report.get("decision_replay") is not True:
        raise failure
    if name == "python_supplier":
        if (
            report.get("approved_status") != "completed"
            or report.get("stale_reason") != "stale_source"
            or any(
                report.get(flag) is not True
                for flag in (
                    "passed",
                    "exact_reviewed_fields",
                    "exact_decimal_strings",
                    "submission_replay",
                )
            )
            or report.get("forbidden_attempts") != 0
        ):
            raise failure
        return
    transport_count = report.get(
        "loopback_connects" if name == "python_service" else "loopback_responses"
    )
    if (
        report.get("status") != "completed"
        or report.get("blocked_reason") != "stale_source"
        or report.get("author_decision_denied") is not True
        or report.get("lost_response_replayed") is not True
        or type(transport_count) is not int
        or transport_count < 1
    ):
        raise failure


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--loopback", type=loopback, help="Owned Studio URL; read author/reviewer on stdin"
    )
    mode.add_argument(
        "--install-only", action="store_true", help="Check local packages without HTTP"
    )
    args, extra = parser.parse_known_args()
    if extra:
        parser.error("Unexpected arguments; fixture codes are accepted only on stdin.")

    try:
        codes = fixture_input() if args.loopback else ()
        with tempfile.TemporaryDirectory(prefix="workflow-studio-pilot-http-sdk-") as temporary:
            directory = Path(temporary)
            python, version, dependencies = install(directory)
            consumers: dict[str, object] = {}
            if args.loopback:
                stdin = "\n".join(codes) + "\n"
                for name, arguments in (
                    (
                        "python_service",
                        [python, "-I", "-B", "service.py", args.loopback, "--acceptance"],
                    ),
                    ("typescript_service", ["node", "service.mjs", args.loopback, "--acceptance"]),
                    (
                        "python_supplier",
                        [python, "-I", "-B", "supplier.py", args.loopback, "supplier.bundle.json"],
                    ),
                ):
                    output = command(f"Live HTTP {name}", arguments, directory, stdin)
                    if any(code in output for code in codes):
                        raise CheckFailed(
                            f"Live HTTP {name} emitted a fixture code; output withheld."
                        )
                    try:
                        report = json.loads(output)
                    except json.JSONDecodeError:
                        raise CheckFailed(f"Live HTTP {name} returned invalid evidence.") from None
                    verify_consumer(name, report)
                    consumers[name] = report
            print(
                json.dumps(
                    {
                        "passed": True,
                        "live_http": "passed" if args.loopback else "not_run",
                        "sdk_version": version,
                        "setup": "offline wheel and tarball in disposable consumer environments",
                        "copied_python_dependencies": dependencies,
                        "consumers": consumers,
                    },
                    indent=2,
                )
            )
    except CheckFailed as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "SDK acceptance interrupted.\n")
    except (OSError, ValueError):
        parser.exit(1, "SDK acceptance could not prepare the local packages.\n")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    main()
