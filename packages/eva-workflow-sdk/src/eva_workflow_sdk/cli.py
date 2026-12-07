"""Author, inspect, and rehearse synthetic EVA workflows locally."""

import argparse
import json
import re
import sys
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from shutil import which
from typing import Any

from pydantic import ValidationError

from . import __version__
from .bundles import BundleContent, WorkflowBundle, compatibility
from .client import Client, _identifier
from .consumer_lock import check_consumer_lock, load_consumer_lock
from .contracts import Operation, loads_document
from .diagnostics import format_inspection, inspect_diagnostics
from .doctor import live_readiness
from .errors import StudioRequestError
from .logic_contract import LOGIC_ARTIFACT_MAX_BYTES, LOGIC_MANIFEST_MAX_BYTES
from .release_comparison import ReleaseComparison, compare_releases
from .release_contract import ReleaseContract, ReleaseManifest
from .starter import STARTER_BUNDLE, STARTER_REVIEW_CASES, TEMPLATES, init_project
from .testkit import ReviewSuite

_RUNTIME_INSTALL = "Install the matching eva-workflow-dev wheel in this Python environment."
_RUNTIME_DEPENDENCIES = (
    "studio_lab",
    "fastapi",
    "httpx",
    "langgraph",
    "langchain_core",
    "langsmith",
)


class _CommandError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message


def _read(path: Path, max_bytes: int = 65536) -> bytes:
    try:
        with path.open("rb") as stream:
            return stream.read(max_bytes + 1)
    except OSError:
        raise _CommandError("input_unreadable", "Use an existing, readable input file.") from None


def _bundle(path: Path) -> WorkflowBundle:
    try:
        return WorkflowBundle.load(_read(path, LOGIC_ARTIFACT_MAX_BYTES))
    except ValueError:
        raise _CommandError(
            "invalid_bundle",
            "Check the bundle's workflow, operation contracts, tests and content digest. "
            "Use eva-workflow pack to recompute the digest after editing bundle content.",
        ) from None


def _write(path: Path, content: str) -> None:
    try:
        with path.open("x", encoding="utf-8") as output:
            output.write(content)
    except FileExistsError:
        raise _CommandError("output_exists", "Choose a new output file.") from None


def _runtime_status() -> tuple[list[str], Path | None]:
    missing = [module for module in _RUNTIME_DEPENDENCIES if find_spec(module) is None]
    spec = find_spec("studio_lab")
    if spec is None or spec.origin is None:
        return missing, None
    package = Path(spec.origin).parent
    for candidate in (package / "ui", package.parent / "studio-ui" / "dist"):
        if (candidate / "index.html").is_file():
            return missing, candidate
    return missing, None


def _doctor(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.origin is None and (
        args.release is not None
        or args.release_digest is not None
        or args.access_code is not None
        or args.access_code_stdin
        or args.timeout is not None
    ):
        raise _CommandError("origin_required", "Pass --origin for live Studio checks.")
    if args.release_digest is not None and args.release is None:
        raise _CommandError("release_required", "Pass --release when checking a release digest.")
    missing, ui = _runtime_status()
    runtime_version = None
    if "studio_lab" not in missing:
        runtime_version = getattr(import_module("studio_lab"), "__version__", None)
        if runtime_version is None:
            try:
                runtime_version = version("eva-workflow-dev")
            except PackageNotFoundError:
                pass
    runtime_compatibility = (
        "unavailable"
        if "studio_lab" in missing
        else "unverified"
        if runtime_version is None
        else "compatible"
        if runtime_version == __version__
        else "incompatible"
    )
    runtime_ready = not missing and runtime_compatibility != "incompatible"
    assistance_ready = runtime_ready and find_spec("studio_lab.logic_assistance") is not None
    extension_ready = runtime_ready and find_spec("studio_lab.logic_extensions") is not None
    wasm_ready = extension_ready and which("node") is not None
    child_calls_ready = runtime_ready and find_spec("studio_lab.child_calls") is not None
    report: dict[str, Any] = {
        "schema_version": 1,
        "runtime_version": runtime_version,
        "runtime_compatibility": runtime_compatibility,
        "live": {"ready": None, "status": "not_requested"},
        "sdk_version": __version__,
        "authoring": "ready",
        "custom_logic": {
            "workflow_schema_version": 4,
            "release_contract_version": 2,
            "bundle_version": 2,
            "manifest_version": 2,
            "language": "eva.logic/1",
            "evaluator": "eva.eval/1",
            "profile": "bounded/1",
            "execution": "available" if runtime_ready else "unavailable",
            "source_formats": (
                ["csv_table", "json_table", "spreadsheet_formula"] if assistance_ready else []
            ),
            "proposal_providers": ["offline-fixture/1"] if assistance_ready else [],
            "child_calls": "available" if child_calls_ready else "unavailable",
            "extensions": {
                "wasm_i32": "available" if wasm_ready else "unavailable",
                "synthetic_service": "available" if extension_ready else "unavailable",
            },
        },
        "test": "ready" if runtime_ready else "unavailable",
        "dev": "ready" if runtime_ready and ui else "unavailable",
        "missing_runtime_modules": missing,
        "ui_available": ui is not None,
        "next_steps": (
            [_RUNTIME_INSTALL]
            if not runtime_ready
            else ([] if ui else ["Pass --ui-directory with a compatible Studio UI build."])
        ),
    }
    if args.origin is None:
        return report, 0
    report["live"] = live_readiness(
        args.origin,
        sdk_version=__version__,
        timeout=args.timeout if args.timeout is not None else 5,
        release_id=args.release,
        release_digest=args.release_digest,
        access_code=_access_code(args),
    )
    return report, 0 if report["live"]["ready"] else 1


def _require_runtime() -> Path | None:
    missing, ui = _runtime_status()
    if missing:
        raise _CommandError("runtime_unavailable", _RUNTIME_INSTALL)
    return ui


def _test(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    bundle = _bundle(args.bundle)
    suite = None
    suite_path = args.review_cases
    if suite_path is None and args.bundle.name == STARTER_BUNDLE:
        companion = args.bundle.with_name(STARTER_REVIEW_CASES)
        if companion.is_file():
            suite_path = companion
    if suite_path:
        try:
            suite = ReviewSuite.load(_read(suite_path), bundle)
        except (ValueError, TypeError, RecursionError):
            raise _CommandError(
                "invalid_review_cases",
                "Check review case names, inputs and outcomes. Stale-evidence cases require "
                "an operation and an evidence age limit shorter than the review expiry.",
            ) from None
    _require_runtime()
    try:
        from studio_lab.offline import offline_guard

        with offline_guard() as attempts:
            from studio_lab.developer_tools import run_rehearsal

            report = run_rehearsal(bundle, suite)
            report["forbidden_attempts"] = len(attempts)
            report["passed"] = report["passed"] and not attempts
    except ImportError:
        raise _CommandError("runtime_unavailable", _RUNTIME_INSTALL) from None
    except Exception as error:
        # A faulty type pack in the local runtime; its message names the pack.
        if (type(error).__module__, type(error).__name__) == ("studio_lab.type_packs", "PackFault"):
            raise _CommandError("type_pack_invalid", str(error)) from None
        raise _CommandError(
            "rehearsal_failed",
            "Check the bundle's operation IDs and fixtures against the local runtime.",
        ) from None
    return report, 0 if report["passed"] else 1


def _dev(args: argparse.Namespace) -> None:
    if not 1024 <= args.port <= 65535:
        raise _CommandError("invalid_port", "Choose a loopback port between 1024 and 65535.")
    default_ui = _require_runtime()
    ui = args.ui_directory or default_ui
    if ui is None or not (ui / "index.html").is_file():
        raise _CommandError(
            "ui_unavailable", "Pass --ui-directory with a compatible Studio UI build."
        )
    bundle_path = args.bundle
    if bundle_path is None and Path(STARTER_BUNDLE).is_file():
        bundle_path = Path(STARTER_BUNDLE)
    bundle = _bundle(bundle_path) if bundle_path is not None else None
    try:
        from studio_lab.server import DevServerError, run_server
    except ImportError:
        raise _CommandError("runtime_unavailable", _RUNTIME_INSTALL) from None
    try:
        run_server(
            args.port, ui, args.database, review_fixtures=True, new_database=True, bundle=bundle
        )
    except DevServerError as error:
        raise _CommandError(error.code, error.message) from None


def _access_code(args: argparse.Namespace) -> str | None:
    access_code = (
        sys.stdin.readline(130).rstrip("\r\n") if args.access_code_stdin else args.access_code
    )
    if access_code is not None and re.fullmatch(r"[A-Za-z0-9_-]{16,128}", access_code) is None:
        raise _CommandError("invalid_identity", "Use a current local fixture access code.")
    return access_code


def _inspect(args: argparse.Namespace) -> None:
    _identifier(args.run_id, r"run_[a-f0-9]{24}")
    access_code = _access_code(args)
    assert access_code is not None
    with Client.loopback(args.origin) as client:
        client.sign_in_fixture(access_code)
        report = inspect_diagnostics(client, args.run_id)
    document = json.dumps(report, sort_keys=True)
    if args.diagnostics is not None:
        _write(args.diagnostics, document + "\n")
    print(document if args.json else format_inspection(report))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="Validate a bundle without executing it")
    validate.add_argument("bundle", type=Path)
    pack = commands.add_parser("pack", help="Validate bundle content and add its digest")
    pack.add_argument("content", type=Path)
    pack.add_argument("output", type=Path)
    compare = commands.add_parser("compare", help="Compare two operation contracts conservatively")
    compare.add_argument("before", type=Path)
    compare.add_argument("after", type=Path)
    diff = commands.add_parser("diff", help="Describe the differences between two workflow bundles")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--json", action="store_true", help="Emit structured changes")
    generate = commands.add_parser("generate-types", help="Generate Python or TypeScript SDK types")
    generate.add_argument("bundle", type=Path)
    generate.add_argument("--language", choices=("python", "typescript"), required=True)
    generate.add_argument("--output", type=Path, help="Write a new file instead of stdout")
    generate_client = commands.add_parser(
        "generate-client", help="Generate a client from an immutable release contract"
    )
    generate_client.add_argument("contract", type=Path)
    generate_client.add_argument("--language", choices=("python", "typescript"), required=True)
    generate_client.add_argument("--output", type=Path, required=True)
    inspect = commands.add_parser("inspect", help="Read an existing Studio run")
    inspect.add_argument("run_id")
    inspect.add_argument("--origin", required=True, help="Explicit HTTP loopback origin and port")
    identity = inspect.add_mutually_exclusive_group(required=True)
    identity.add_argument("--access-code", help="Explicit local fixture access code")
    identity.add_argument(
        "--access-code-stdin", action="store_true", help="Read the fixture access code from stdin"
    )
    inspect.add_argument(
        "--json", action="store_true", help="Emit a versioned redacted JSON report"
    )
    inspect.add_argument("--diagnostics", type=Path, help="Write a new redacted JSON file")
    init = commands.add_parser("init", help="Create a synthetic starter in an empty directory")
    init.add_argument("path", type=Path)
    init.add_argument("--template", choices=TEMPLATES, default="human-review")
    doctor = commands.add_parser("doctor", help="Report offline readiness and optional live checks")
    doctor.add_argument("--origin", help="Explicit HTTP loopback origin and port")
    doctor.add_argument("--release", help="Published release ID to verify")
    doctor.add_argument("--release-digest", help="Expected digest of the published release")
    doctor.add_argument("--timeout", type=float, help="Total live-check timeout in seconds")
    doctor_identity = doctor.add_mutually_exclusive_group()
    doctor_identity.add_argument("--access-code", help="Explicit local fixture access code")
    doctor_identity.add_argument("--access-code-stdin", action="store_true")
    releases = commands.add_parser("compare-releases", help="Compare pinned release wire contracts")
    releases.add_argument("before", type=Path)
    releases.add_argument("after", type=Path)
    releases.add_argument("--lock", type=Path, help="Verify the lock pins the baseline release")
    lock = commands.add_parser(
        "check-lock", help="Verify a consumer lock against its exact release"
    )
    lock.add_argument("lock", type=Path)
    lock.add_argument("contract", type=Path)
    lock.add_argument("--generator-version", help="Require an exact generator version")
    test = commands.add_parser(
        "test", help="Run deterministic synthetic rehearsals without a listener"
    )
    test.add_argument("bundle", type=Path, nargs="?", default=Path(STARTER_BUNDLE))
    test.add_argument("--review-cases", type=Path)
    dev = commands.add_parser("dev", help="Run a synthetic foreground Studio on 127.0.0.1")
    dev.add_argument("--port", type=int, required=True)
    dev.add_argument("--ui-directory", type=Path)
    dev.add_argument("--database", type=Path, help="New database file; default is temporary")
    dev.add_argument("--bundle", type=Path, help="Bundle to import as a draft on startup")
    return parser


def _authoring(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "validate":
        bundle = _bundle(args.bundle)
        return {
            "valid": True,
            "workflow": bundle.content.workflow.id,
            "digest": bundle.digest,
            "operations": len(bundle.content.operations),
            "tests": len(bundle.content.tests),
            "executed": False,
        }
    if args.command == "pack":
        raw = _read(args.content, LOGIC_ARTIFACT_MAX_BYTES)
        document = loads_document(raw, max_bytes=LOGIC_ARTIFACT_MAX_BYTES, max_depth=64)
        content = BundleContent.model_validate(document)
        if content.workflow.schema_version < 4 and len(raw) > 65536:
            raise ValueError("Legacy bundle content is too large.")
        bundle = WorkflowBundle.build(
            content.workflow,
            content.operations,
            content.tests,
            certified_type=content.certified_type,
        )
        _write(args.output, bundle.dumps())
        return {"valid": True, "digest": bundle.digest, "executed": False}
    if args.command == "compare":
        before = Operation.model_validate(loads_document(_read(args.before)))
        after = Operation.model_validate(loads_document(_read(args.after)))
        return compatibility(before, after)
    if args.command == "init":
        try:
            bundle = init_project(args.path, args.template)
        except FileExistsError:
            raise _CommandError(
                "destination_exists", "Choose a new or empty starter directory."
            ) from None
        return {"created": True, "template": args.template, "workflow": bundle.content.workflow.id}
    raise AssertionError("Unknown authoring command.")


def _release(path: Path) -> ReleaseContract:
    return ReleaseContract.load(_read(path, LOGIC_ARTIFACT_MAX_BYTES))


def _lock(path: Path) -> ReleaseManifest:
    return load_consumer_lock(_read(path, LOGIC_MANIFEST_MAX_BYTES))


def _compare_release_command(args: argparse.Namespace) -> tuple[ReleaseComparison, int]:
    if args.command == "check-lock":
        check_consumer_lock(
            _lock(args.lock), _release(args.contract), generator_version=args.generator_version
        )
        return ReleaseComparison(status="compatible", changes=[]), 0
    before, after = _release(args.before), _release(args.after)
    if args.lock is not None:
        check_consumer_lock(_lock(args.lock), before)
    report = compare_releases(before, after)
    return report, {"compatible": 0, "breaking": 2, "review_required": 3}[report.status]


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    compatibility_check = args.command in {"compare-releases", "check-lock"}
    try:
        if compatibility_check:
            comparison, code = _compare_release_command(args)
            print(comparison.model_dump_json())
            return code
        if args.command == "doctor":
            report, code = _doctor(args)
            print(json.dumps(report, sort_keys=True))
            return code
        if args.command == "diff":
            from .workflow_diff import compare_workflows, format_workflow_diff

            diff = compare_workflows(_bundle(args.before), _bundle(args.after))
            if args.json:
                print(diff.model_dump_json())
            else:
                print(format_workflow_diff(diff))
            return 0
        if args.command == "generate-types":
            from .codegen import generate_types

            generated = generate_types(_bundle(args.bundle), args.language)
            if args.output is None:
                print(generated, end="")
            else:
                _write(args.output, generated)
            return 0
        if args.command == "generate-client":
            from .codegen import generate_client

            contract = _release(args.contract)
            _write(args.output, generate_client(contract, args.language))
            return 0
        if args.command == "inspect":
            _inspect(args)
            return 0
        if args.command == "dev":
            _dev(args)
            return 0
        if args.command == "test":
            report, code = _test(args)
            print(json.dumps(report, sort_keys=True))
            return code
        result = _authoring(args)
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get("compatible", True) else 2
    except _CommandError as error:
        report = {"valid": False, "code": error.code, "message": error.message}
    except StudioRequestError as error:
        report = {"valid": False, "code": error.code, "message": error.message}
    except ValidationError as error:
        report = {
            "valid": False,
            "code": "invalid_document",
            "message": "Check the required fields, field types and graph in the input JSON.",
            "error_count": error.error_count(),
        }
    except OSError:
        report = {
            "valid": False,
            "code": "local_io_failed",
            "message": "Check local file permissions, parent directories and port availability.",
        }
    except (ValueError, TypeError, RecursionError):
        report = {
            "valid": False,
            "code": "invalid_document",
            "message": "Check JSON size, contracts and digest.",
        }
    if compatibility_check:
        report = {"schema_version": 1, "status": "invalid", **report}
    print(json.dumps(report, sort_keys=True))
    return 1 if compatibility_check or args.command == "doctor" else 2


if __name__ == "__main__":
    raise SystemExit(main())
