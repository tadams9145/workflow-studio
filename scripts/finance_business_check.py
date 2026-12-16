"""Verify an immutable offline Finance ACR project in disposable consumer environments."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from offline_packages import install_typescript_tarball

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ("test_finance_business_consumer.py", "test_finance_consumer_journey.py")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(project: Path, legacy_project: Path, compiler: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="workflow-studio-acr-business-consumer-") as scratch:
        directory = Path(scratch).resolve()
        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": scratch,
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
            "PIP_NO_INDEX": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        def run(*arguments: str) -> str:
            return subprocess.run(
                arguments,
                cwd=directory,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                check=True,
                timeout=180,
            ).stdout

        def checkout(source: Path, name: str) -> tuple[Path, Path, dict[str, Any]]:
            external = directory / name
            source = source.resolve(strict=True)
            if any(path.is_symlink() for path in source.rglob("*")):
                raise ValueError("The package-only rehearsal requires a project without symlinks.")
            shutil.copytree(source, external)
            venv = directory / f"{name}-env"
            run(sys.executable, "-I", str(external / "bootstrap.py"), "--environment", str(venv))
            manifest_path = external / "project-manifest.json"
            manifest = json.loads(manifest_path.read_bytes())
            assert all(
                sha256(external / name) == digest for name, digest in manifest["files"].items()
            )
            manifest["manifest_sha256"] = sha256(manifest_path)
            if (external / "source").is_dir():
                shutil.rmtree(external / "source")
            return external, venv / "bin/python", manifest

        candidate, python, candidate_manifest = checkout(project, "candidate")
        legacy, legacy_python, legacy_manifest = checkout(legacy_project, "legacy")

        ts_project = directory / "typescript-consumer"
        ts_project.mkdir()
        sdk_version = candidate_manifest["sdk_version"]
        install_typescript_tarball(
            candidate / f"workflow-studio-client-{sdk_version}.tgz", ts_project, sdk_version
        )
        (ts_project / "package.json").write_text('{"type":"module"}\n')
        shutil.copyfile(candidate / "generated/workflow.ts", ts_project / "workflow.ts")
        run(
            str(compiler.resolve(strict=True)),
            "--strict",
            "--exactOptionalPropertyTypes",
            "--skipLibCheck",
            "--target",
            "ES2022",
            "--module",
            "NodeNext",
            "--outDir",
            str(ts_project / "compiled"),
            str(ts_project / "workflow.ts"),
        )

        checks = directory / "checks"
        checks.mkdir()
        for name in CHECKS:
            shutil.copyfile(ROOT / "tests" / name, checks / name)
        launch = (
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module('test_finance_business_consumer', run_name='__main__')"
        )
        reports: dict[str, Any] = {}
        for mode, interpreter in (("legacy", legacy_python), ("business", python)):
            report = json.loads(
                run(
                    str(interpreter),
                    "-I",
                    "-B",
                    "-c",
                    launch,
                    str(checks),
                    mode,
                    str(candidate),
                    str(legacy),
                    str(directory),
                    str(ts_project),
                )
            )
            if not isinstance(report, dict):
                raise ValueError(f"The {mode} journey returned an invalid report.")
            reports[mode] = report
        return {
            "transport": {"python": "in_process_asgi", "typescript": "pipe_to_in_process_asgi"},
            "browser_qualification": "blocked_managed_browser_unavailable",
            "finance_owner_approval_and_human_rehearsal": "unmeasured",
            "artifacts": {
                label: {
                    "manifest_sha256": manifest["manifest_sha256"],
                    "release_id": manifest["release_id"],
                    "release_digest": manifest["release_digest"],
                    "executed_artifact_sha256": {
                        name: digest
                        for name, digest in manifest["files"].items()
                        if name.startswith(("wheelhouse/", "generated/", "frontend/", "seed/"))
                        or name.endswith(".tgz")
                    },
                }
                for label, manifest in (
                    ("business", candidate_manifest),
                    ("legacy", legacy_manifest),
                )
            },
            **reports,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--legacy-project", required=True, type=Path)
    parser.add_argument("--tsc", type=Path, default=ROOT / "studio-ui/node_modules/.bin/tsc")
    args = parser.parse_args()
    print(json.dumps(verify(args.project, args.legacy_project, args.tsc), indent=2))


if __name__ == "__main__":
    main()
