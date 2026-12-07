"""Check that the type rehearsal notices what a person would see go wrong.

Usage: python scripts/type_rehearsal_breakage_check.py --evidence .demo-tmp/<new directory> \
    --artifacts <output of scripts/build_sdk.py> --wheelhouse <folder of local wheels> \
    [--type <certified type ID>] [--port 8787] [--only NAME ...]

It runs the type rehearsal once as it is, which must pass, and then once for each listed
breakage, which must fail at the step named for it, for the reason named for it. Each run
starts its own Studio on a new synthetic workspace, one after another, in the foreground. A
breakage changes what the pages of one role show: a style or a script put into the page, or
an answer rewritten on its way to the page. The Studio and the rehearsal's own reads of it
are never changed. The breakages are listed in studio-ui/tests/type-rehearsal-breakage.browser.mjs.

The rehearsal itself, scripts/type_demo_rehearsal.py, has no argument and reads no
environment variable that turns a breakage on. This script is the only way to run one.
It is run at merge, not with the unit tests: the whole list takes about ten minutes.
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import type_demo_rehearsal as rehearsal  # noqa: E402
from pricing_demo_rehearsal import child_environment  # noqa: E402

BREAKAGE_SCREENS = "studio-ui/tests/type-rehearsal-breakage.browser.mjs"
# The run with nothing broken, which must pass whole.
UNBROKEN = "none"


def listed() -> list[dict[str, str]]:
    """Every breakage the browser entry point knows, with the step and reason it must give."""
    done = subprocess.run(
        ["node", BREAKAGE_SCREENS, "--list"],
        cwd=ROOT,
        env=child_environment(),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    found: list[dict[str, str]] = json.loads(done.stdout)
    return found


def step_number(key: str) -> int:
    return next(
        number for number, (other, _, _) in enumerate(rehearsal.JOURNEY, start=1) if other == key
    )


def judged(breakage: dict[str, str], run: Any, failure: str | None) -> dict[str, Any]:
    """One row of the table: where the rehearsal failed, why, and whether that is right."""
    failed_at = next((step for step in run.steps if step.get("status") == "failed"), None)
    wanted = step_number(breakage["step"])
    row = {
        "breakage": breakage["name"],
        "what": breakage["what"],
        "must_fail_at_step": wanted,
        "must_say": breakage["reason"],
        "failed_at_step": failed_at["number"] if failed_at else None,
        "said": failure,
    }
    row["ok"] = bool(
        failed_at
        and failed_at["number"] == wanted
        and failed_at["key"] == breakage["step"]
        and failure
        and breakage["reason"] in failure
        # Every step before it passed or did not apply: nothing else went wrong first.
        and all(
            step.get("status") in ("passed", "not_applicable")
            for step in run.steps
            if step is not failed_at
        )
    )
    return row


def unbroken_row(run: Any) -> dict[str, Any]:
    return {
        "breakage": UNBROKEN,
        "what": "Nothing is broken: the rehearsal as it is",
        "must_fail_at_step": None,
        "must_say": None,
        "failed_at_step": next(
            (step["number"] for step in run.steps if step.get("status") == "failed"), None
        ),
        "said": "; ".join(run.problems) or None,
        "ok": not run.problems and len(run.steps) == len(rehearsal.JOURNEY),
    }


def table(rows: list[dict[str, Any]]) -> list[str]:
    lines = ["breakage | must fail at | failed at | result"]
    for row in rows:
        must = "no step" if row["must_fail_at_step"] is None else f"step {row['must_fail_at_step']}"
        was = "no step" if row["failed_at_step"] is None else f"step {row['failed_at_step']}"
        verdict = "as it must" if row["ok"] else "NOT AS IT MUST"
        lines.append(f"{row['breakage']} | {must} | {was} | {verdict}")
    return lines


def browser_failure(evidence: Path) -> str | None:
    """Why the browser part says it stopped, from the summary it printed."""
    try:
        summary = rehearsal.read_summary((evidence / "screens.log").read_text(encoding="utf-8"))
    except (OSError, rehearsal.RehearsalError):
        return None
    failure = summary.get("failure")
    return failure if isinstance(failure, str) else None


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        epilog="\n".join((__doc__ or "").splitlines()[1:]),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--type", default=rehearsal.DEFAULT_TYPE)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--evidence", type=Path, help="A new directory under .demo-tmp")
    parser.add_argument("--artifacts", type=Path, help="Output of scripts/build_sdk.py")
    parser.add_argument("--wheelhouse", type=Path, help="Folder of locked third-party wheels")
    parser.add_argument(
        "--only",
        nargs="+",
        metavar="NAME",
        help=f"Run only these, by name; {UNBROKEN} is the run with nothing broken",
    )
    args = parser.parse_args()
    pack = rehearsal.checked_arguments(args, parser)
    known = listed()
    names = [UNBROKEN, *(item["name"] for item in known)]
    if len(set(names)) != len(names):
        parser.error("Two breakages have the same name.")
    chosen = args.only or names
    unknown = [name for name in chosen if name not in names]
    if unknown:
        parser.error(f"No such breakage: {', '.join(unknown)}. Choose from: {', '.join(names)}.")
    evidence: Path = args.evidence.resolve()
    artifacts, wheelhouse = args.artifacts.resolve(), args.wheelhouse.resolve()
    evidence.mkdir(parents=True)
    rows = []
    started = time.monotonic()
    for name in chosen:
        began = time.monotonic()
        if name == UNBROKEN:
            run = rehearsal.run_once(pack, args.port, evidence / name, artifacts, wheelhouse)
            row = unbroken_row(run)
        else:
            breakage = next(item for item in known if item["name"] == name)
            run = rehearsal.run_once(
                pack,
                args.port,
                evidence / name,
                artifacts,
                wheelhouse,
                screens=["node", BREAKAGE_SCREENS, "--breakage", name],
                # The starter opens no page, so no breakage can reach it.
                starter=False,
            )
            row = judged(breakage, run, browser_failure(evidence / name))
        row["seconds"] = round(time.monotonic() - began)
        rows.append(row)
        print(table([row])[1], f"({row['seconds']} s)", flush=True)
        if any("Interrupted by signal" in problem for problem in run.problems):
            break
    (evidence / "breakage-table.json").write_text(
        json.dumps(rows, indent=2) + "\n", encoding="utf-8"
    )
    print()
    print("\n".join(table(rows)))
    wrong = [row["breakage"] for row in rows if not row["ok"]]
    if wrong or len(rows) != len(chosen):
        raise SystemExit(f"Not as it must be: {', '.join(wrong) or 'the check was interrupted'}.")
    print(
        f"{len(rows)} runs were as they must be in {round(time.monotonic() - started)} seconds. "
        f"Loopback port {args.port} closed. Evidence in {evidence}."
    )


if __name__ == "__main__":
    main()
