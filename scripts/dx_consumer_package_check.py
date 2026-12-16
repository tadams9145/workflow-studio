"""Rehearse exact generated projects from local release artifacts in disposable consumers."""

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from sdk05_package_check import (
    command,
    copy_dependencies,
    install_client,
    studio,
    wheel_requirements,
)

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--version", required=True)
    backend = parser.add_mutually_exclusive_group(required=True)
    backend.add_argument("--port", type=int)
    backend.add_argument(
        "--asgi", action="store_true", help="Run installed consumers without sockets."
    )
    args = parser.parse_args()
    version = args.version
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        parser.error("Supply an explicit release version.")
    if args.port is not None and not 1024 <= args.port <= 65535:
        parser.error("Supply an unused loopback port from 1024 through 65535.")

    artifacts = args.artifacts.resolve()
    core = artifacts / f"workflow_studio_sdk-{version}-py3-none-any.whl"
    dev = artifacts / f"workflow_studio_server-{version}-py3-none-any.whl"
    ts = artifacts / f"workflow-studio-client-{version}.tgz"
    if not all(path.is_file() for path in (core, dev, ts)):
        parser.error("The SDK wheel, runtime wheel and TypeScript tarball must be present.")

    with tempfile.TemporaryDirectory(prefix="workflow-studio-dx-installed-") as scratch:
        directory = Path(scratch)
        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": scratch,
            "UV_NO_CONFIG": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
        }
        venv = directory / "env"
        python = venv / "bin/python"
        cli = venv / "bin/workflow-studio"
        uv = ["uv", "--cache-dir", str(directory / "uv-cache")]

        def run(label: str, arguments: list[str], stdin: str | None = None) -> str:
            return command(label, arguments, directory, environment, stdin=stdin)

        run(
            "create isolated installed environment",
            uv + ["venv", "--offline", "--python", sys.executable, str(venv)],
        )
        run(
            "install local wheels",
            uv
            + [
                "pip",
                "install",
                "--offline",
                "--no-deps",
                "--python",
                str(python),
                str(core),
                str(dev),
            ],
        )
        provided = {"workflow-studio-sdk": version, "workflow-studio-server": version}
        dependencies = copy_dependencies(
            venv, wheel_requirements(core) + wheel_requirements(dev), provided
        )
        package = install_client(ts, directory, version)
        workspace = directory / "studio"
        run(
            "scaffold installed runtime",
            [str(cli), "init", str(workspace), "--template", "human-review"],
        )

        def verify(origin: str, codes: dict[str, str]) -> dict[str, object]:
            return json.loads(
                run(
                    "verify packaged generated projects",
                    [
                        str(python),
                        "-I",
                        str(ROOT / "scripts/dx_consumer_journey.py"),
                        origin,
                        str(workspace),
                        str(package),
                        str(ROOT / "studio-ui/node_modules/.bin/tsc"),
                        version,
                    ],
                    json.dumps(codes),
                )
            )

        if args.asgi:
            report = verify("asgi", {})
        else:
            with studio(cli, args.port, workspace, environment, version=version) as (origin, codes):
                report = verify(origin, codes)
        print(
            json.dumps(
                {
                    "version": version,
                    "offline_dependencies": len(dependencies),
                    "transport": "asgi_stdio" if args.asgi else "loopback_http",
                    "loopback_released": None if args.asgi else True,
                    **report,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
