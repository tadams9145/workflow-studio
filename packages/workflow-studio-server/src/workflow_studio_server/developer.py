"""Local native-LangGraph bundle rehearsal using the private case runner."""

import argparse
import json
from pathlib import Path

from workflow_studio_sdk import WorkflowBundle

from .case_execution import run_bundle_tests as run_bundle_tests


def main(argv: list[str] | None = None) -> int:
    from .offline import install_guard
    from .type_packs import PackFault, format_pack_fault

    attempts = install_guard()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args(argv)
    try:
        report = run_bundle_tests(WorkflowBundle.load(args.bundle.read_bytes()))
        report["forbidden_attempts"] = len(attempts)
        print(json.dumps(report, indent=2))
        return 0 if report["passed"] and not attempts else 1
    except PackFault as fault:
        print(
            json.dumps(
                {
                    "passed": False,
                    "code": "type_pack_invalid",
                    "message": format_pack_fault(fault),
                    "forbidden_attempts": len(attempts),
                }
            )
        )
        return 1
    except Exception:
        print(
            json.dumps(
                {"passed": False, "code": "rehearsal_failed", "forbidden_attempts": len(attempts)}
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
