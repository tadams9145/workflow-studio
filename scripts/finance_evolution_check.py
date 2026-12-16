"""Verify packaged Finance Desk evolution in fresh offline environments."""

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

ROOT = Path(__file__).resolve().parents[1]


def verify(project: Path, legacy_project: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="workflow-studio-finance-evolution-") as scratch:
        directory = Path(scratch).resolve()
        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": scratch,
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        def run(*arguments: str) -> str:
            return subprocess.run(
                arguments,
                cwd=directory,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                timeout=180,
                check=True,
            ).stdout

        def checkout(source: Path, name: str) -> tuple[Path, Path, str]:
            external = directory / name
            shutil.copytree(source.resolve(strict=True), external, symlinks=True)
            venv = directory / f"{name}-env"
            run(sys.executable, "-I", str(external / "bootstrap.py"), "--environment", str(venv))
            manifest = external / "project-manifest.json"
            return external, venv / "bin/python", hashlib.sha256(manifest.read_bytes()).hexdigest()

        candidate, python, candidate_digest = checkout(project, "candidate")
        legacy, legacy_python, legacy_digest = checkout(legacy_project, "legacy")
        checks = directory / "checks"
        checks.mkdir()
        for name in ("test_finance_evolution_journey.py", "test_finance_consumer_journey.py"):
            shutil.copyfile(ROOT / "tests" / name, checks / name)
        shutil.copyfile(candidate / "seed/studio.sqlite", directory / "studio.sqlite")

        # Permit only the two external verification modules alongside installed dependencies.
        launch = (
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module('test_finance_evolution_journey', run_name='__main__')"
        )
        report = {}
        for mode, interpreter in (("legacy", legacy_python), ("evolution", python)):
            report[mode] = json.loads(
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
                )
            )
            if not isinstance(report[mode], dict):
                raise ValueError(f"The {mode} journey returned an invalid report.")
        return {
            "project_manifest_sha256": candidate_digest,
            "legacy_project_manifest_sha256": legacy_digest,
            "transport": "in_process_asgi",
            "http_browser_qualification": "deferred",
            "human_rehearsal": "unmeasured",
            **report,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--legacy-project", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.project, args.legacy_project), indent=2))


if __name__ == "__main__":
    main()
