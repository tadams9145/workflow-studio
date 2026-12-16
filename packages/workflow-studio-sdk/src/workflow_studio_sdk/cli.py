"""Author, inspect, and rehearse synthetic Workflow Studio workflows locally."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from . import __version__
from .bundles import V1_MAX_BYTES, BundleContent, Scenario, WorkflowBundle, compatibility
from .certified_authoring import CasePanel, ExampleCase
from .client import Client, _identifier
from .consumer_lock import check_consumer_lock, load_consumer_lock
from .contracts import (
    Binding,
    Denied,
    Edge,
    FieldSpec,
    Node,
    Operation,
    Position,
    Workflow,
    loads_document,
    safe_field,
)
from .diagnostics import format_inspection, inspect_diagnostics
from .doctor import live_readiness
from .errors import StudioRequestError
from .logic_contract import LOGIC_ARTIFACT_MAX_BYTES, LOGIC_MANIFEST_MAX_BYTES
from .person_sign_in import PersonSignIn
from .release_comparison import ReleaseComparison, compare_releases
from .release_contract import ReleaseContract, ReleaseManifest
from .starter import STARTER_BUNDLE, STARTER_REVIEW_CASES, TEMPLATES, init_project
from .testkit import ReviewSuite
from .transports import _check_request_timeout

_RUNTIME_INSTALL = "Install the matching workflow-studio-server wheel in this Python environment."
_RUNTIME_DEPENDENCIES = (
    "workflow_studio_server",
    "fastapi",
    "httpx",
    "langgraph",
    "langchain_core",
    "langsmith",
)


class _CommandError(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        self.code = code
        self.message = message
        self.details = details or {}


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
            "Use workflow-studio pack to recompute the digest after editing bundle content.",
        ) from None


def _write(path: Path, content: str) -> None:
    try:
        # Keep platform line endings when they fit. At the v1 wire limit a
        # translated CRLF would make a valid one-line bundle unreadable.
        boundary = content.endswith("\n") and len(content.encode("utf-8")) == V1_MAX_BYTES
        with path.open("x", encoding="utf-8", newline="\n" if boundary else None) as output:
            output.write(content)
    except FileExistsError:
        raise _CommandError("output_exists", "Choose a new output file.") from None


def _runtime_status() -> tuple[list[str], Path | None]:
    missing = [module for module in _RUNTIME_DEPENDENCIES if find_spec(module) is None]
    spec = find_spec("workflow_studio_server")
    if spec is None or spec.origin is None:
        return missing, None
    package = Path(spec.origin).resolve().parent
    # An installed runtime carries its interface; a checkout's server package sits at
    # packages/workflow-studio-server/src/workflow_studio_server, beside the checkout's build.
    for candidate in (package / "ui", package.parents[3] / "studio-ui" / "dist"):
        if (candidate / "index.html").is_file():
            return missing, candidate
    return missing, None


def _doctor(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.type_id is None and (args.type_version is not None or args.workflow_id is not None):
        raise _CommandError("type_required", "Pass --type with --type-version or --workflow-id.")
    if args.origin is None and (
        args.type_id is not None
        or args.release is not None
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
    if "workflow_studio_server" not in missing:
        runtime_version = getattr(import_module("workflow_studio_server"), "__version__", None)
        if runtime_version is None:
            try:
                runtime_version = version("workflow-studio-server")
            except PackageNotFoundError:
                pass
    runtime_compatibility = (
        "unavailable"
        if "workflow_studio_server" in missing
        else "unverified"
        if runtime_version is None
        else "compatible"
        if runtime_version == __version__
        else "incompatible"
    )
    runtime_ready = not missing and runtime_compatibility != "incompatible"
    assistance_ready = (
        runtime_ready and find_spec("workflow_studio_server.logic_assistance") is not None
    )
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
            "language": "workflow-studio.logic/1",
            "evaluator": "workflow-studio.eval/1",
            "profile": "bounded/1",
            "execution": "available" if runtime_ready else "unavailable",
            "source_formats": (
                ["csv_table", "json_table", "spreadsheet_formula"] if assistance_ready else []
            ),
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
    synthetic = find_spec("workflow_studio_synthetic") is not None
    report["local_pricing_source"] = "available" if synthetic and runtime_ready else "unavailable"
    if not synthetic:
        report["next_steps"].append(
            "For local pricing requests, install the matching workflow-studio-synthetic wheel."
        )
    if args.origin is None:
        return report, 0
    report["live"] = live_readiness(
        args.origin,
        sdk_version=__version__,
        timeout=args.timeout if args.timeout is not None else 5,
        release_id=args.release,
        release_digest=args.release_digest,
        access_code=_access_code(args),
        type_id=args.type_id,
        type_version=args.type_version,
        workflow_id=args.workflow_id,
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
        from workflow_studio_server.offline import offline_guard
        from workflow_studio_server.type_packs import PackFault, format_pack_fault

        with offline_guard() as attempts:
            from workflow_studio_server.developer_tools import run_rehearsal

            report = run_rehearsal(bundle, suite)
            report["forbidden_attempts"] = len(attempts)
            report["passed"] = report["passed"] and not attempts
    except ImportError:
        raise _CommandError("runtime_unavailable", _RUNTIME_INSTALL) from None
    except PackFault as fault:
        raise _CommandError("type_pack_invalid", format_pack_fault(fault)) from None
    except Exception as error:
        if isinstance(error, Denied) and error.code in {"case_time_limit", "case_set_too_large"}:
            raise _CommandError(error.code, error.message) from None
        raise _CommandError(
            "rehearsal_failed",
            "Check the bundle's operation IDs and fixtures against the local runtime.",
        ) from None
    return report, 0 if report["passed"] else 1


def _dev(args: argparse.Namespace) -> None:
    if not 1024 <= args.port <= 65535:
        raise _CommandError("invalid_port", "Choose a loopback port between 1024 and 65535.")
    if args.seeded:
        if args.bundle is not None:
            raise _CommandError(
                "seeded_bundle_conflict", "Choose --seeded or --bundle for a new workspace."
            )
        if (
            os.environ.get("STUDIO_PROFILE", "development") != "development"
            or os.environ.get("STUDIO_SIGN_IN_MODE", "local") != "local"
            or os.environ.get("STUDIO_DATABASE_URL")
        ):
            raise _CommandError(
                "seeded_local_only",
                "Use --seeded in local development with STUDIO_DATABASE_URL unset.",
            )
    default_ui = _require_runtime()
    ui = args.ui_directory or default_ui
    if ui is None or not (ui / "index.html").is_file():
        raise _CommandError(
            "ui_unavailable", "Pass --ui-directory with a compatible Studio UI build."
        )
    bundle_path = args.bundle
    if not args.seeded and bundle_path is None and Path(STARTER_BUNDLE).is_file():
        bundle_path = Path(STARTER_BUNDLE)
    bundle = _bundle(bundle_path) if bundle_path is not None else None
    try:
        from workflow_studio_server.server import DevServerError, run_server
    except ImportError:
        raise _CommandError("runtime_unavailable", _RUNTIME_INSTALL) from None
    try:
        run_server(
            args.port,
            ui,
            args.database,
            review_fixtures=not args.seeded,
            demo=args.seeded,
            new_database=True,
            bundle=bundle,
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


def _request_timeout(value: str) -> float:
    try:
        return _check_request_timeout(float(value))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _loopback(args: argparse.Namespace) -> Client:
    if args.timeout is None:
        return Client.loopback(args.origin)
    return Client.loopback(args.origin, timeout=args.timeout)


def _inspect(args: argparse.Namespace) -> None:
    _identifier(args.run_id, r"run_[a-f0-9]{24}")
    access_code = _access_code(args)
    assert access_code is not None
    with _loopback(args) as client:
        client.sign_in_fixture(access_code)
        report = inspect_diagnostics(client, args.run_id)
    document = json.dumps(report, sort_keys=True)
    if args.diagnostics is not None:
        _write(args.diagnostics, document + "\n")
    print(document if args.json else format_inspection(report))


_STUDIO_COMMANDS = frozenset(
    {
        "types",
        "create-from-type",
        "cases",
        "run-cases",
        "confirm-cases",
        "submit-for-activation",
        "release-evidence",
        "activate",
        "quarantine",
        "restore",
        "export-bundle",
        "import-bundle",
    }
)


def _studio_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser], *, local: bool
) -> None:
    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text)
        if local:
            parser.add_argument("--origin", required=True, help="Explicit HTTP loopback origin")
            parser.add_argument(
                "--timeout",
                type=_request_timeout,
                help="Studio HTTP timeout in seconds (default 60 for case runs, 5 otherwise)",
            )
            parser.add_argument("--access-code-stdin", action="store_true", required=True)
            parser.set_defaults(access_code=None)
        return parser

    command("types", "List offered certified types, versions and reserved workflow IDs")
    create = command("create-from-type", "Create a draft from a certified type")
    create.add_argument("type_id")
    create.add_argument("workflow_id")
    create.add_argument("name")
    create.add_argument(
        "--type-version", type=int, help="Certified type version (default: earliest offered)"
    )
    create.add_argument("--optional", action="append", default=[])

    for name, meaning in (
        ("cases", "Read a draft's cases and results"),
        ("run-cases", "Run the supplied synthetic case definitions"),
        ("submit-for-activation", "Freeze the confirmed draft for independent activation"),
    ):
        action = command(name, meaning)
        action.add_argument("workflow_id")
        action.add_argument("revision", type=int)
        if name == "run-cases":
            action.add_argument("input", type=Path)
        elif name == "cases":
            action.add_argument("--definitions", action="store_true")
    confirm = command("confirm-cases", "Confirm the previously read results and summary")
    confirm.add_argument("workflow_id")
    confirm.add_argument("panel", type=Path)

    evidence = command("release-evidence", "Read a submitted release's immutable case evidence")
    evidence.add_argument("release_id")
    for name, meaning in (
        ("activate", "Activate an independently submitted version"),
        ("quarantine", "Suspend a version"),
        ("restore", "Restore a suspended version to submitted"),
    ):
        command(name, meaning).add_argument("release_id")
    export = command("export-bundle", "Export a draft and its example case definitions")
    export.add_argument("workflow_id")
    export.add_argument("output", type=Path)
    import_bundle = command("import-bundle", "Import a draft whose cases must run here")
    import_bundle.add_argument("input", type=Path)


def _studio_command(client: Client, args: argparse.Namespace) -> None:
    action = args.command
    result: object
    if action == "types":
        result = [item.model_dump(mode="json") for item in client.types()]
    elif action == "create-from-type":
        result = client.create_from_type(
            args.type_id,
            args.workflow_id,
            args.name,
            optional=args.optional,
            version=args.type_version,
        )
    elif action == "cases":
        panel = client.read_cases(args.workflow_id, args.revision)
        result = panel.cases if args.definitions else panel.model_dump(mode="json")
    elif action == "run-cases":
        cases = json.loads(_read(args.input))
        result = client.run_cases(args.workflow_id, args.revision, cases).model_dump(mode="json")
    elif action == "confirm-cases":
        panel = CasePanel.model_validate_json(_read(args.panel))
        result = client.confirm_cases(args.workflow_id, panel).model_dump(mode="json")
    elif action == "submit-for-activation":
        result = client.submit_for_activation(args.workflow_id, args.revision)
    elif action == "release-evidence":
        result = client.read_release_evidence(args.release_id).model_dump(mode="json")
    elif action in {"activate", "quarantine", "restore"}:
        result = getattr(client, action)(args.release_id)
    elif action == "export-bundle":
        bundle = client.export_bundle(args.workflow_id)
        _write(args.output, bundle.dumps())
        result = {"workflow_id": bundle.content.workflow.id, "digest": bundle.digest}
    else:
        result = client.import_bundle(_bundle(args.input))
    print(json.dumps(result, sort_keys=True))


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
    inspect.add_argument("--timeout", type=_request_timeout, help="Studio HTTP timeout in seconds")
    identity = inspect.add_mutually_exclusive_group(required=True)
    identity.add_argument("--access-code", help="Explicit local fixture access code")
    identity.add_argument(
        "--access-code-stdin", action="store_true", help="Read the fixture access code from stdin"
    )
    inspect.add_argument(
        "--json", action="store_true", help="Emit a versioned redacted JSON report"
    )
    inspect.add_argument("--diagnostics", type=Path, help="Write a new redacted JSON file")
    for command, help_text in (
        ("request-status", "Read the status of your request key"),
        ("give-up", "Give up your request key if no run was accepted"),
    ):
        request = commands.add_parser(command, help=help_text)
        request.add_argument("key")
        request.add_argument("--origin", required=True)
        request.add_argument(
            "--timeout", type=_request_timeout, help="Studio HTTP timeout in seconds"
        )
        request.add_argument("--access-code-stdin", action="store_true", required=True)
        request.set_defaults(access_code=None)
    _studio_commands(commands, local=True)
    login = commands.add_parser(
        "login", help="Sign in to development and run a command in that session"
    )
    login.add_argument("--origin", required=True, help="HTTPS development Studio origin")
    login.add_argument(
        "--authority",
        required=True,
        help="Development OAuth authority before /authorize and /token",
    )
    login.add_argument("--client-id", required=True)
    login.add_argument("--scope", required=True)
    login.add_argument("--redirect-port", type=int, required=True)
    login.add_argument(
        "--timeout",
        type=_request_timeout,
        help="Studio HTTP timeout in seconds (default 60 for case runs, 15 otherwise)",
    )
    login.add_argument(
        "studio_command",
        nargs=argparse.REMAINDER,
        help="Optional Studio authoring command after --",
    )
    init = commands.add_parser("init", help="Create a synthetic starter in an empty directory")
    init.add_argument("path", type=Path)
    init.add_argument("--template", choices=TEMPLATES, default="human-review")
    doctor = commands.add_parser("doctor", help="Report offline readiness and optional live checks")
    doctor.add_argument("--origin", help="Explicit HTTP loopback origin and port")
    doctor.add_argument(
        "--type", dest="type_id", help="Check authoring readiness for a certified type"
    )
    doctor.add_argument("--type-version", type=int, help="Check an explicit certified type version")
    doctor.add_argument("--workflow-id", help="Check whether the proposed workflow ID is available")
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
    dev.add_argument(
        "--seeded",
        action="store_true",
        help="Install approved synthetic parts without importing a starter (local development only)",
    )
    dev.add_argument("--port", type=int, required=True)
    dev.add_argument("--ui-directory", type=Path)
    dev.add_argument("--database", type=Path, help="New database file; default is temporary")
    dev.add_argument("--bundle", type=Path, help="Bundle to import as a draft on startup")
    return parser


_DOCUMENT_FIELDS = frozenset().union(
    *(
        model.model_fields
        for model in (
            Binding,
            BundleContent,
            Edge,
            ExampleCase,
            FieldSpec,
            Node,
            Operation,
            Position,
            Scenario,
            Workflow,
            WorkflowBundle,
        )
    )
)


def _document_error(
    error: ValidationError,
    document: dict[str, Any],
    *,
    prefix: tuple[str, ...] = (),
) -> _CommandError:
    first = error.errors(include_input=False, include_url=False)[0]
    path = (*prefix, *first["loc"])
    details: dict[str, Any] = {"error_count": error.error_count()}
    if first["type"] == "bundle_digest_mismatch":
        details["field"] = "digest"
    elif first["type"] == "bundle_workflow_invalid":
        context = first.get("ctx", {})
        node_id, field = context.get("node_id"), context.get("field")
        details["field"] = "workflow"
        if isinstance(field, str) and safe_field(field):
            details["field"] = field
        if isinstance(node_id, str) and re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", node_id):
            details["node_id"] = node_id
    elif path:
        # Show schema fields and array offsets, without echoing arbitrary JSON keys or values.
        details["field"] = ".".join(
            str(part) if isinstance(part, int) or part in _DOCUMENT_FIELDS else "field"
            for part in path
        )[:240]
        if path[0] == "content":
            content = document.get("content")
            path = path[1:]
        else:
            content = document
        if len(path) >= 3 and path[:2] == ("workflow", "nodes") and isinstance(content, dict):
            workflow = content.get("workflow")
            nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
            index = path[2]
            if isinstance(nodes, list) and isinstance(index, int) and 0 <= index < len(nodes):
                node = nodes[index]
                node_id = node.get("id") if isinstance(node, dict) else None
                if isinstance(node_id, str) and re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", node_id):
                    details["node_id"] = node_id
    return _CommandError(
        "invalid_document",
        "Check the reported fields and block, then validate the workflow again.",
        details=details,
    )


def _authoring(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "validate":
        document = WorkflowBundle._decode(_read(args.bundle, LOGIC_ARTIFACT_MAX_BYTES))
        try:
            bundle = WorkflowBundle.model_validate(document)
        except ValidationError as error:
            if (
                error.errors(include_input=False, include_url=False)[0]["type"]
                == "bundle_digest_mismatch"
            ):
                # Format 2 verifies the raw digest first. Still locate a malformed block.
                try:
                    BundleContent.model_validate(document.get("content"))
                except ValidationError as malformed:
                    raise _document_error(malformed, document, prefix=("content",)) from None
            raise _document_error(error, document) from None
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
        try:
            content = BundleContent.model_validate(document)
        except ValidationError as error:
            raise _document_error(error, document) from None
        if content.workflow.schema_version < 4 and len(raw) > 65536:
            raise ValueError("Legacy bundle content is too large.")
        bundle = WorkflowBundle.build(
            content.workflow,
            content.operations,
            content.tests,
            certified_type=content.certified_type,
            cases=content.cases,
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


def _check_type_version(args: argparse.Namespace) -> None:
    version = getattr(args, "type_version", None)
    if version is not None and not 1 <= version < 2**31:
        raise _CommandError(
            "invalid_type_version", "Choose --type-version between 1 and 2147483647."
        )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    compatibility_check = args.command in {"compare-releases", "check-lock"}
    try:
        _check_type_version(args)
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
        if args.command in {"request-status", "give-up"}:
            access_code = _access_code(args)
            if not access_code:
                raise _CommandError("invalid_identity", "Supply a local fixture access code.")
            with _loopback(args) as client:
                client.sign_in_fixture(access_code)
                status = (
                    client.give_up_request(args.key)
                    if args.command == "give-up"
                    else client.get_request_status(args.key)
                )
                print(status.model_dump_json())
            return 0
        if args.command in _STUDIO_COMMANDS:
            access_code = _access_code(args)
            if not access_code:
                raise _CommandError("invalid_identity", "Supply a local fixture access code.")
            with _loopback(args) as client:
                client.sign_in_fixture(access_code)
                _studio_command(client, args)
            return 0
        if args.command == "login":
            nested = args.studio_command
            if nested and nested[0] == "--":
                nested = nested[1:]
            command = None
            if nested:
                commands = argparse.ArgumentParser(prog="workflow-studio login --")
                _studio_commands(
                    commands.add_subparsers(dest="command", required=True), local=False
                )
                command = commands.parse_args(nested)
                _check_type_version(command)
            config = PersonSignIn(args.authority, args.client_id, args.scope, args.redirect_port)
            try:
                client = (
                    Client.login(args.origin, config)
                    if args.timeout is None
                    else Client.login(args.origin, config, request_timeout=args.timeout)
                )
            except (OSError, ValueError):
                raise _CommandError(
                    "sign_in_failed",
                    "Check the development sign-in and registered loopback redirect.",
                ) from None
            with client as signed_in:
                if command is None:
                    print(json.dumps({"signed_in": True}))
                else:
                    _studio_command(signed_in, command)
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
        report = {"valid": False, "code": error.code, "message": error.message, **error.details}
    except StudioRequestError as error:
        report = {"valid": False, "code": error.code, "message": error.message}
        if error.outcome == "unknown":
            report["outcome"] = error.outcome
        if error.field is not None:
            report["field"] = error.field
        if error.node_id is not None:
            report["node_id"] = error.node_id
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
