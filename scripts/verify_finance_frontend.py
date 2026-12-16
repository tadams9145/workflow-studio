"""Check and build both offline frontends without replacing accepted output.

Uses installed dependencies only. These checks do not run a browser or axe.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def verify(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=False)
    studio = ROOT / "studio-ui"
    desk_source = ROOT / "apps/finance-review-desk/frontend"
    dependencies = studio / "node_modules"
    executables = dependencies / ".bin"
    commands: list[dict[str, object]] = []
    sources = {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for directory in (studio / "src", desk_source / "src")
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }
    environment = {**os.environ, "npm_config_offline": "true"}

    def run(name: str, arguments: list[str], cwd: Path) -> None:
        record: dict[str, object] = {
            "name": name,
            "command": arguments,
            "cwd": str(cwd),
            "log": f"{name}.txt",
        }
        commands.append(record)
        with (output / f"{name}.txt").open("w") as log:
            try:
                result = subprocess.run(
                    arguments,
                    cwd=cwd,
                    env=environment,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=180,
                    check=False,
                )
                record["exit_code"] = result.returncode
                result.check_returncode()
            except subprocess.TimeoutExpired:
                record["timed_out"] = True
                raise

    try:
        with tempfile.TemporaryDirectory(prefix="workflow-studio-finance-ui-") as temporary:
            desk = Path(temporary) / "desk"
            shutil.copytree(
                desk_source,
                desk,
                ignore=shutil.ignore_patterns("node_modules", "dist", "*.tsbuildinfo"),
            )
            (desk / "node_modules").symlink_to(dependencies, target_is_directory=True)
            run("studio-typecheck", [str(executables / "tsc"), "--noEmit"], studio)
            run("studio-authoring", ["node", "--test", "tests/workflow-authoring.test.mjs"], studio)
            run("studio-inspector", ["node", str(ROOT / "scripts/pilot_ui_check.mjs")], ROOT)
            run("desk-typecheck", [str(executables / "tsc"), "--noEmit"], desk)
            tests = sorted(desk.glob("src/*.test.ts")) + sorted(desk.glob("src/*.test.tsx"))
            if not tests:
                raise RuntimeError("No Finance Desk tests found.")
            bundles = Path(temporary) / "tests"
            run(
                "desk-test-build",
                [
                    str(executables / "esbuild"),
                    *map(str, tests),
                    "--bundle",
                    "--platform=node",
                    "--format=cjs",
                    "--jsx=automatic",
                    "--out-extension:.js=.cjs",
                    f"--outdir={bundles}",
                ],
                desk,
            )
            run("desk-tests", ["node", "--test", *map(str, sorted(bundles.glob("*.cjs")))], desk)
            run(
                "studio-build",
                [
                    str(executables / "vite"),
                    "build",
                    "--outDir",
                    str(output / "studio-ui"),
                ],
                studio,
            )
            run(
                "desk-build",
                [
                    str(executables / "vite"),
                    "build",
                    "--outDir",
                    str(output / "desk-ui"),
                ],
                desk,
            )
    finally:
        (output / "checks.json").write_text(
            json.dumps(
                {
                    "commands": commands,
                    "source_sha256": sources,
                    "browser_coverage": False,
                    "accessibility_scan": "not_run_browser_unavailable",
                },
                indent=2,
            )
            + "\n"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    args = parser.parse_args()
    output = args.output.absolute()
    if output.exists() or output.is_symlink():
        parser.error("Choose a new output directory; previous evidence is preserved.")
    verify(output)
    print(f"Offline frontend checks passed. Evidence: {output}")
    print("Browser, keyboard, viewport and axe qualification remain separate.")


if __name__ == "__main__":
    main()
