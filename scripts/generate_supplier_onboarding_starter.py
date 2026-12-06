"""Generate or check the two supplier onboarding starter documents."""

import argparse
from pathlib import Path

from examples.supplier_onboarding.build_bundle import starter_documents

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "packages/eva-workflow-sdk/src/eva_workflow_sdk/templates/supplier-onboarding"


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
