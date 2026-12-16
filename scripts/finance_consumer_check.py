"""Rehearse an already built Finance Desk project in an isolated offline environment."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def verify(project: Path) -> dict[str, object]:
    project = project.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="workflow-studio-finance-installed-") as scratch:
        directory = Path(scratch).resolve()
        external = directory / "project"
        shutil.copytree(project, external)
        env = directory / "env"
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
                timeout=90,
                check=True,
            ).stdout

        run(sys.executable, "-I", str(external / "bootstrap.py"), "--environment", str(env))
        journey = directory / "test_finance_consumer_journey.py"
        shutil.copyfile(ROOT / "tests" / journey.name, journey)
        result = json.loads(
            run(str(env / "bin/python"), "-I", "-B", str(journey), str(external), str(directory))
        )

        if not isinstance(result, dict):
            raise ValueError("The installed journey returned an invalid report.")
        manifest = external / "project-manifest.json"
        return {
            "project_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            **result,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.project), indent=2))


if __name__ == "__main__":
    main()
