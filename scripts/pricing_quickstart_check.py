"""Verify the pricing quickstart with installed Studio wheels and a local dependency wheelhouse."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".demo-tmp"
QUICKSTART = """uv venv --offline --python 3.12 .venv
uv pip install --offline --no-index --find-links vendor --python .venv/bin/python vendor/workflow_studio_sdk-*.whl vendor/workflow_studio_server-*.whl
.venv/bin/workflow-studio init pricing-review --template pricing-review
cd pricing-review
../.venv/bin/workflow-studio test
"""
EXPECTED = [
    ("above-reference", "approve", "route", "approved", "completed"),
    ("below-reference", "reject", "return", "returned", "rejected"),
    ("in-flight-opa", "reject", "return", "returned", "rejected"),
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifacts", required=True, type=Path, help="Output of scripts/build_sdk.py"
    )
    parser.add_argument(
        "--wheelhouse",
        type=Path,
        default=SCRATCH / "wheelhouse",
        help="Directory of locked third-party wheels for the current platform",
    )
    args = parser.parse_args()
    wheels = []
    for package in ("workflow_studio_sdk", "workflow_studio_server"):
        matches = list(args.artifacts.glob(f"{package}-*-py3-none-any.whl"))
        if len(matches) != 1:
            parser.error(f"Expected exactly one built {package} wheel.")
        wheels.extend(matches)
    quickstart_page = ROOT / "docs/reference/quickstart-pricing-review.md"
    if f"```sh\n{QUICKSTART}```" not in quickstart_page.read_text(encoding="utf-8"):
        raise RuntimeError("The scripted commands differ from the pricing quickstart.")
    dependencies = sorted(args.wheelhouse.glob("*.whl"))
    if not dependencies:
        parser.error("Prepare the dependency wheelhouse as described in the pricing quickstart.")

    with TemporaryDirectory(prefix="pricing-quickstart-", dir=SCRATCH) as directory:
        workspace = Path(directory)
        vendor = workspace / "vendor"
        vendor.mkdir()
        for wheel in [*dependencies, *wheels]:
            shutil.copyfile(wheel, vendor / wheel.name)

        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": directory,
            "UV_CACHE_DIR": str(workspace / "uv-cache"),
            "UV_LINK_MODE": "copy",
            "UV_NO_CONFIG": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_PYTHON_INSTALL_DIR": os.environ.get(
                "UV_PYTHON_INSTALL_DIR", str(SCRATCH / "python")
            ),
            "LANGCHAIN_TRACING_V2": "false",
            "LANGSMITH_TRACING": "false",
        }
        result = subprocess.run(
            ["/bin/sh", "-ec", QUICKSTART],
            cwd=workspace,
            env=environment,
            text=True,
            capture_output=True,
            timeout=120,
        )
        if result.returncode:
            output = result.stdout + result.stderr
            raise RuntimeError(f"Pricing quickstart exited {result.returncode}: {output.strip()}")
        initialized, report = map(json.loads, result.stdout.splitlines())
        if not initialized["created"] or initialized["template"] != "pricing-review":
            raise RuntimeError("The installed CLI did not scaffold the pricing starter.")
        actual = [
            (row["name"], row["exercise"], row["route"], row["outcome"], row["status"])
            for row in report["review_cases"]
        ]
        raw = [(row["name"], row["status"]) for row in report["cases"]]
        if (
            not report["passed"]
            or report["forbidden_attempts"]
            or actual != EXPECTED
            or raw != [(name, "awaiting_review") for name, *_ in EXPECTED]
        ):
            raise RuntimeError(
                "The installed pricing rehearsal did not produce the expected decisions."
            )
        print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
