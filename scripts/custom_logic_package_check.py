"""Install local SDK packages into disposable environments and test real HTTP."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

from sdk05_package_check import (
    command,
    copy_dependencies,
    install_client,
    studio,
    wheel_requirements,
)

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.0"


def checked_artifacts(directory):
    checksums = {
        name: digest
        for digest, name in (
            item.split() for item in (directory / "SHA256SUMS").read_text().splitlines()
        )
    }
    files = [
        directory / f"workflow_studio_sdk-{VERSION}-py3-none-any.whl",
        directory / f"workflow_studio_server-{VERSION}-py3-none-any.whl",
        directory / f"workflow-studio-client-{VERSION}.tgz",
    ]
    verified = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    assert all(checksums.get(name) == digest for name, digest in verified.items())
    return (*files, verified)


def retain_projects(directory, destination, projects, packages):
    if destination.exists():
        raise ValueError("Choose a new directory for the exact generated projects.")
    destination.mkdir(parents=True)
    for project, report in projects.items():
        source = directory / project
        target = destination / project
        for name in report["project_sha256"]:
            output = target / name
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, output)
        shutil.copyfile(directory / f"{project}.zip", destination / f"{project}.zip")
    retained = {
        "packages": packages,
        "projects": {
            project: {
                "files": report["project_sha256"],
                "zip_sha256": hashlib.sha256(
                    (destination / f"{project}.zip").read_bytes()
                ).hexdigest(),
            }
            for project, report in projects.items()
        },
    }
    (destination / "SHA256.json").write_text(json.dumps(retained, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument(
        "--retain-projects", type=Path, help="New output directory for exact projects and ZIPs."
    )
    args = parser.parse_args()
    retain = args.retain_projects.resolve() if args.retain_projects else None
    if retain is not None and retain.exists():
        parser.error("Choose a new directory for exact projects and ZIPs.")
    if not 1024 <= args.port <= 65535:
        parser.error("Supply a free loopback port in the permitted range.")
    core, dev, client, hashes = checked_artifacts(args.artifacts.resolve())
    with tempfile.TemporaryDirectory(prefix="workflow-studio-custom-logic-") as temporary:
        directory = Path(temporary).resolve()
        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": temporary,
            "UV_NO_CONFIG": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
        }
        uv = ["uv", "--cache-dir", str(directory / "uv-cache")]

        def run(label, argv, **options):
            return command(label, argv, directory, environment, **options)

        for flavor, wheels in (("runtime", [core, dev]), ("consumer", [core])):
            venv = directory / flavor
            python = venv / "bin/python"
            run(
                f"Prepare {flavor}",
                [*uv, "venv", "--offline", "--python", sys.executable, str(venv)],
            )
            run(
                f"Install packaged {flavor}",
                [
                    *uv,
                    "pip",
                    "install",
                    "--offline",
                    "--no-deps",
                    "--python",
                    str(python),
                    *map(str, wheels),
                ],
            )
            requirements = [
                requirement for wheel in wheels for requirement in wheel_requirements(wheel)
            ]
            if flavor == "consumer":
                # The verification driver authors and downloads through HTTP; workers use the SDK transport.
                requirements.append("httpx")
            dependencies = copy_dependencies(
                venv,
                requirements,
                {"workflow-studio-sdk": VERSION, "workflow-studio-server": VERSION},
            )
            run(
                f"Verify packaged {flavor} import",
                [
                    str(python),
                    "-I",
                    "-c",
                    "from pathlib import Path; import sys, workflow_studio_sdk as sdk; "
                    "assert Path(sdk.__file__).is_relative_to(Path(sys.prefix)); "
                    "assert sdk.__version__ == " + repr(VERSION),
                ],
            )

        install_client(client, directory, VERSION)
        for script in ("journey.py", "fixtures.py"):
            shutil.copyfile(ROOT / "examples/custom_logic" / script, directory / script)
        cli = directory / "runtime/bin/workflow-studio"
        workspace = directory / "studio"
        run(
            "Scaffold packaged Studio",
            [str(cli), "init", str(workspace), "--template", "human-review"],
        )
        print(
            f"Owned loopback: {cli} dev --port {args.port} (working directory {workspace})",
            file=sys.stderr,
            flush=True,
        )
        with studio(cli, args.port, workspace, environment, version=VERSION) as (origin, codes):
            process = subprocess.run(
                [
                    str(directory / "consumer/bin/python"),
                    "-E",
                    "-s",
                    str(directory / "journey.py"),
                    origin,
                    str(directory),
                    str(ROOT / "studio-ui/node_modules/.bin/tsc"),
                    VERSION,
                ],
                cwd=directory,
                env=environment,
                input=json.dumps(codes),
                capture_output=True,
                text=True,
                timeout=180,
            )
            details = process.stdout + process.stderr
            if any(code in details for code in codes.values()):
                raise RuntimeError("The rehearsal emitted a fixture access code. Output withheld.")
            if process.returncode:
                raise RuntimeError(process.stderr)
            report = json.loads(process.stdout)
        evidence = directory / "project-evidence.json"
        evidence.write_text(json.dumps(report))
        verifier = directory / "workbench-check.mjs"
        run(
            "Bundle the Workbench source verifier",
            [
                str(ROOT / "studio-ui/node_modules/.bin/esbuild"),
                str(ROOT / "scripts/custom_logic_workbench_check.mjs"),
                "--bundle",
                "--platform=node",
                "--format=esm",
                f"--outfile={verifier}",
            ],
        )
        snippets = json.loads(
            run(
                "Verify Workbench source and ZIP",
                [
                    "node",
                    str(verifier),
                    str(directory),
                    str(evidence),
                ],
            )
        )
        for project, record in report.items():
            with ZipFile(directory / (project + ".zip")) as archive:
                assert {
                    name: hashlib.sha256(archive.read(name)).hexdigest()
                    for name in archive.namelist()
                } == record["project_sha256"]
            record["workbench_source_sha256"] = snippets[project]
        if retain is not None:
            retain_projects(directory, retain, report, hashes)
        print(
            json.dumps(
                {
                    "transport": "loopback_http",
                    "origin": origin,
                    "packages": hashes,
                    "consumer_dependencies": dependencies,
                    "consumer_runtime_import_absent": True,
                    "loopback_released": True,
                    "source_workbench_verifier_and_zip": "passed",
                    "browser_interaction": "not_run",
                    "exact_projects_retained": retain is not None,
                    "projects": report,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
