"""Install a supplied SDK wheel offline and exercise the portable supplier application."""

import argparse
import json
import shutil
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def command(arguments: list[str], directory: Path, stdin: str | None = None) -> str:
    result = subprocess.run(
        arguments, cwd=directory, text=True, capture_output=True, input=stdin, timeout=90
    )
    if result.returncode:
        raise RuntimeError(
            "Offline supplier package verification failed; child diagnostics withheld."
        )
    return result.stdout


def copy_dependencies(environment: Path, names: list[str]) -> dict[str, str]:
    """Copy only declared installed dependencies; do not inherit the project environment."""
    destination = environment / "lib/python3.12/site-packages"
    versions = {}
    for name in names:
        installed = distribution(name)
        versions[name] = installed.version
        for relative in installed.files or []:
            if ".." in relative.parts or "__pycache__" in relative.parts:
                continue
            source = Path(str(installed.locate_file(relative)))
            if source.is_file():
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    return versions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument(
        "--loopback",
        help="Optional existing isolated Studio URL; reads two fixture codes from stdin",
    )
    args = parser.parse_args()
    wheel = args.wheel.resolve()
    if not wheel.is_file() or wheel.suffix != ".whl":
        raise ValueError("Supply an existing local SDK wheel.")
    codes = ""
    if args.loopback:
        codes = sys.stdin.readline().strip() + "\n" + sys.stdin.readline().strip() + "\n"
    with TemporaryDirectory(prefix="workflow-studio-supplier-installed-") as temporary:
        directory = Path(temporary)
        environment = directory / "python-env"
        uv = ["uv", "--cache-dir", str(directory / "uv-cache")]
        command(
            uv
            + [
                "venv",
                "--offline",
                "--python",
                str(ROOT / ".venv/bin/python"),
                str(environment),
            ],
            directory,
        )
        python = str(environment / "bin/python")
        command(
            uv + ["pip", "install", "--offline", "--no-deps", "--python", python, str(wheel)],
            directory,
        )
        versions = copy_dependencies(
            environment,
            [
                "pydantic",
                "pydantic_core",
                "annotated_types",
                "typing_extensions",
                "typing_inspection",
            ],
        )
        for name in ("build_bundle.py", "consumer.py", "workflow.bundle.json"):
            shutil.copyfile(ROOT / "examples/supplier_approval" / name, directory / name)
        command([python, "-I", "build_bundle.py", "generated.bundle.json"], directory)
        check = command(
            [
                python,
                "-I",
                "-c",
                """
import importlib.util, json, runpy
from pathlib import Path
import workflow_studio_sdk
from workflow_studio_sdk import WorkflowBundle
for name in ('workflow_studio_server', 'langgraph', 'fastapi'):
    assert importlib.util.find_spec(name) is None
assert '/python-env/' in workflow_studio_sdk.__file__
runpy.run_path('consumer.py')
expected = WorkflowBundle.load(Path('workflow.bundle.json').read_bytes())
generated = WorkflowBundle.load(Path('generated.bundle.json').read_bytes())
assert generated.digest == expected.digest
print(json.dumps({'version': workflow_studio_sdk.__version__, 'authoring_without_runtime': True,
                  'bundle_digest': generated.digest, 'cases': len(generated.content.tests)}))
""",
            ],
            directory,
        )
        report: dict[str, Any] = {
            "python": json.loads(check),
            "setup": "offline wheel install --no-deps; declared dependencies copied from existing local environment",
            "dependency_versions": versions,
        }
        if args.loopback:
            versions.update(
                copy_dependencies(
                    environment, ["httpx", "httpcore", "anyio", "idna", "certifi", "h11", "sniffio"]
                )
            )
            consumer = command(
                [python, "-I", "consumer.py", args.loopback, "workflow.bundle.json"],
                directory,
                codes,
            )
            report["application"] = json.loads(consumer)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
