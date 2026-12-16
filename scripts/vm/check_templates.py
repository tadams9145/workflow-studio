"""Compile both platform plans offline with the standalone Bicep CLI."""

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pipelines.scripts import platform_plan as plan  # noqa: E402


def main() -> None:
    templates = sorted(Path("deploy").rglob("*.bicep"))
    if len(templates) != 23:
        raise SystemExit("Unexpected template inventory")
    for f in templates:
        result = subprocess.run(
            ["bicep", "build", str(f), "--no-restore", "--stdout"],
            capture_output=True,
            timeout=90,
        )
        if result.returncode or result.stderr.strip():
            raise SystemExit("Bicep needs attention in " + str(f))
        if f.parent == Path("deploy/platform") and f.stem in (
            "foundation",
            "access",
            "applications",
        ):
            compiled = json.loads(result.stdout)
            phases = plan.PHASES[2:] if f.stem == "applications" else [f.stem]
            for target in plan.TARGETS:
                for phase in phases:
                    plan.match_compiled(compiled, plan.build(target, phase, plan.example(target)))
    print("23 templates compiled without diagnostics. Both plans match the compiled parameters.")


if __name__ == "__main__":
    main()
