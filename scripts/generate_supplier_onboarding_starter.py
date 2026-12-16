"""Generate or check the two supplier onboarding starter documents."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# This checkout's example, server and SDK, wherever the script is run from.
for source in (
    ROOT,
    ROOT / "packages/workflow-studio-server/src",
    ROOT / "packages/workflow-studio-sdk/src",
):
    sys.path.insert(0, str(source))

from examples.supplier_onboarding.build_bundle import starter_documents  # noqa: E402

TEMPLATE = (
    ROOT / "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/supplier-onboarding"
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check the generated files for drift")
    args = parser.parse_args()
    bundle, suite = starter_documents()
    documents = {
        "workflow.bundle.json": bundle.dumps().encode("utf-8"),
        "review-cases.json": (suite.model_dump_json(indent=2) + "\n").encode("utf-8"),
    }
    if args.check:
        drift = [
            name
            for name, expected in documents.items()
            if not (TEMPLATE / name).is_file() or (TEMPLATE / name).read_bytes() != expected
        ]
        for name in drift:
            print(f"{name} is missing or out of date.")
        return int(bool(drift))

    TEMPLATE.mkdir(exist_ok=True)
    for name, content in documents.items():
        (TEMPLATE / name).write_bytes(content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
