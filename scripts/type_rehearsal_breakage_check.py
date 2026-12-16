"""Check that the type rehearsal notices what a person would see go wrong.

Usage: python scripts/type_rehearsal_breakage_check.py --evidence .demo-tmp/<new directory> \
    --artifacts <output of scripts/build_sdk.py> --wheelhouse <folder of local wheels> \
    [--type <certified type ID>] [--port 8787] [--only NAME ...]

It runs the type rehearsal once as it is, which must pass, and then once for each listed
breakage. Each run starts its own Studio on a new synthetic workspace, one after another, in
the foreground. A breakage changes what the pages of one role show: a script put into the
page, or an answer rewritten on its way to the page. The Studio and the rehearsal's own
reads of it are never changed. The breakages are listed in
studio-ui/tests/type-rehearsal-breakage.browser.mjs, each with the step that must fail and
the exact difference the rehearsal must report: the region or control, the kind of
difference, and the row, cell and values. A breakage is caught only when all of this holds:
it reports that it changed something; the named step fails and no other; the rehearsal
reports the declared difference; and the run leaves no open port, no folder of its own and
no secret in a kept file.

The rehearsal itself, scripts/type_demo_rehearsal.py, has no argument and reads no
environment variable that turns a breakage on. This script is the only way to run one.
It is run at merge, not with the unit tests: the whole list takes about a quarter of an hour.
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


def declared(must: dict[str, Any], applied: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The difference a breakage must produce, with each "@name" taken from its own report.

    None when the report does not hold a name the declaration needs.
    """
    wanted = {}
    for key, value in must.items():
        if isinstance(value, str) and value.startswith("@"):
            held = next((entry[value[1:]] for entry in applied if value[1:] in entry), None)
            if held is None:
                return None
            value = held
        wanted[key] = value
    return wanted


def differs_as(wanted: dict[str, Any], difference: dict[str, Any] | None) -> bool:
    """True when the difference the rehearsal reported is the one that was declared.

    Every key the declaration gives must agree: `region` or `control`, `kind`, `part`, `row`,
    `cell`, `shown` and `held` exactly, `shown_starts` and `held_starts` as the start of the
    value, and `shown_has` as words inside it.
    """
    if not isinstance(difference, dict) or not ({"region", "control"} & set(wanted)):
        return False
    if "kind" not in wanted:
        return False
    for key, value in wanted.items():
        if key.endswith("_starts") or key.endswith("_has"):
            field, _, how = key.rpartition("_")
            seen = difference.get(field)
            if not isinstance(seen, str) or not isinstance(value, str) or not value:
                return False
            if how == "starts" and not seen.startswith(value):
                return False
            if how == "has" and value not in seen:
                return False
        elif key not in difference and value is not None:
            return False
        elif difference.get(key) != value:
            return False
    return True


def says_something(entry: Any) -> bool:
    """True when one line of a breakage's own report names something: an empty line, or one
    whose every value is empty, does not say that anything on the page was changed."""
    return isinstance(entry, dict) and any(
        value is not None and value != "" and value != [] and value != {}
        for value in entry.values()
    )


def judged(breakage: dict[str, Any], run: Any, summary: dict[str, Any] | None) -> dict[str, Any]:
    """One row of the table: where the rehearsal failed, what it reported, and what is wrong.

    A breakage is caught only if it applied, the named step failed and no other did, the
    rehearsal reported exactly the declared difference, and the run left nothing behind.
    """
    summary = summary or {}
    applied = [entry for entry in summary.get("applied") or [] if says_something(entry)]
    difference = summary.get("difference")
    failed_at = next((step for step in run.steps if step.get("status") == "failed"), None)
    number = step_number(breakage["step"])
    wanted = declared(breakage["must"], applied)
    wrong = []
    if not applied:
        wrong.append("did not apply")
    if failed_at is None:
        wrong.append("no step failed")
    elif (failed_at.get("number"), failed_at.get("key")) != (number, breakage["step"]):
        wrong.append(f"failed at step {failed_at.get('number')}")
    if any(
        step.get("status") not in ("passed", "not_applicable")
        for step in run.steps
        if step is not failed_at
    ):
        wrong.append("another step failed too")
    if applied and wanted is None:
        wrong.append("its report does not say what it changed")
    elif wanted is not None and not differs_as(wanted, difference):
        wrong.append("the rehearsal reported another difference")
    wrong += [f"left behind: {problem}" for problem in getattr(run, "unclean", [])]
    return {
        "breakage": breakage["name"],
        "what": breakage["what"],
        "must_fail_at_step": number,
        "must_differ": wanted if wanted is not None else breakage["must"],
        "failed_at_step": failed_at.get("number") if failed_at else None,
        "applied": applied[:3],
        "differed": difference,
        "wrong": wrong,
        "ok": not wrong,
    }


def inapplicable(breakage: dict[str, Any], applies: dict[str, bool]) -> dict[str, Any] | None:
    """The row for a breakage aimed at a part this type does not have, such as an AI draft;
    None when the breakage applies and must be run. Such a row is never counted as caught."""
    needs = breakage.get("needs")
    if needs is None:
        return None
    if needs not in applies:
        raise ValueError(f"The breakage {breakage['name']} needs an unknown part: {needs}.")
    if applies[needs]:
        return None
    return {
        "breakage": breakage["name"],
        "what": breakage["what"],
        "must_fail_at_step": step_number(breakage["step"]),
        "must_differ": breakage["must"],
        "failed_at_step": None,
        "applied": [],
        "differed": None,
        "wrong": [],
        "ok": False,
        "applies": False,
        "not_applicable": f"the type has no {needs}",
    }


def wrong_rows(rows: list[dict[str, Any]]) -> list[str]:
    """Every breakage that was run and was not as it must be."""
    return [row["breakage"] for row in rows if row.get("applies", True) and not row["ok"]]


def unbroken_row(run: Any) -> dict[str, Any]:
    wrong = list(run.problems)
    if len(run.steps) != len(rehearsal.JOURNEY):
        wrong.append("not every step ran")
    return {
        "breakage": UNBROKEN,
        "what": "Nothing is broken: the rehearsal as it is",
        "must_fail_at_step": None,
        "must_differ": None,
        "failed_at_step": next(
            (step["number"] for step in run.steps if step.get("status") == "failed"), None
        ),
        "applied": [],
        "differed": None,
        "wrong": wrong,
        "ok": not wrong,
    }


def table(rows: list[dict[str, Any]]) -> list[str]:
    lines = ["breakage | must fail at | failed at | result"]
    for row in rows:
        must = "no step" if row["must_fail_at_step"] is None else f"step {row['must_fail_at_step']}"
        was = "no step" if row["failed_at_step"] is None else f"step {row['failed_at_step']}"
        if row.get("applies", True) is False:
            verdict = f"not applicable: {row['not_applicable']}"
        elif row["ok"]:
            verdict = "as it must"
        else:
            verdict = "NOT AS IT MUST: " + "; ".join(row["wrong"])
        lines.append(f"{row['breakage']} | {must} | {was} | {verdict}")
    return lines


def browser_summary(evidence: Path) -> dict[str, Any] | None:
    """What the browser part printed: where it stopped, the difference it reported and what
    the breakage says it changed."""
    try:
        return rehearsal.read_summary((evidence / "screens.log").read_text(encoding="utf-8"))
    except (OSError, rehearsal.RehearsalError):
        return None


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        epilog="\n".join((__doc__ or "").splitlines()[1:]),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--type", action="append", help="One certified type ID")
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
    if args.type and len(args.type) != 1:
        parser.error("Choose one type for the breakage check.")
    (pack,) = rehearsal.checked_arguments(args, parser)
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
    applies = rehearsal.applicable(pack)
    for name in chosen:
        began = time.monotonic()
        skipped = None
        if name != UNBROKEN:
            skipped = inapplicable(next(item for item in known if item["name"] == name), applies)
        if skipped is not None:
            skipped["seconds"] = 0
            rows.append(skipped)
            print(table([skipped])[1], flush=True)
            continue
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
            row = judged(breakage, run, browser_summary(evidence / name))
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
    wrong = wrong_rows(rows)
    if wrong or len(rows) != len(chosen):
        raise SystemExit(f"Not as it must be: {', '.join(wrong) or 'the check was interrupted'}.")
    skipped = sum(1 for row in rows if row.get("applies", True) is False)
    print(
        f"{len(rows) - skipped} runs were as they must be"
        + (f" and {skipped} breakages did not apply to this type" if skipped else "")
        + f" in {round(time.monotonic() - started)} seconds. "
        f"Loopback port {args.port} closed. Evidence in {evidence}."
    )


if __name__ == "__main__":
    main()
