#!/usr/bin/env python3
"""Prove the synthetic invoice pack through four offline installed generated workers.

Run with --artifacts DIR --wheelhouse DIR --output NEW.json after build_sdk.py.
The package inputs and checkout must remain unchanged throughout. Dirty checkouts
can produce diagnostic output only. No server listens on a port.
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import q01_acceptance as q01
    from .q01.invoice_checks import cells, complete
else:
    import q01_acceptance as q01
    from q01.invoice_checks import cells, complete


def inputs(artifacts):
    evidence = q01.inputs(artifacts)
    for name in ("scripts/qualify_invoice_workers.py", "scripts/q01/invoice_projection.mts"):
        evidence["input_sha256"][name] = q01.sha(q01.ROOT / name)
    return evidence


def exercise(work, env):
    # Q01 installs the no-network guard before importing the ASGI app. The worker
    # subprocesses share only the disposable package tree and request/response pipes.
    launch = [
        str(work / "runtime/bin/python"),
        "-I",
        "-c",
        "import sys;sys.path.insert(0,'testkit');from q01.journey import no_network;"
        "from q01.invoice import run;run()",
    ]
    with subprocess.Popen(
        launch,
        cwd=work,
        env=env,
        start_new_session=True,
        stderr=subprocess.DEVNULL,
    ) as process:
        try:
            if process.wait(timeout=600):
                raise RuntimeError("The installed invoice rehearsal ended without results")
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)


def diagnostics(rows):
    """Keep only known stage names and line numbers if any installed cell failed."""
    if [row.get("cell") for row in rows] != [cell.label for cell in cells()]:
        raise ValueError("Incomplete invoice evidence")
    summary = []
    for row in rows:
        result = {"cell": row["cell"], "passed": row.get("passed") is True}
        if not result["passed"]:
            failure = row.get("failed_at", "")
            if not re.fullmatch(
                r"installed-runtime|(?:invoice|bridge|studio|checks|decisions)-[0-9]+", failure
            ):
                raise ValueError("Unexpected invoice failure evidence")
            result["failed_at"] = failure
        summary.append(result)
    return summary


def run(work, env, args):
    evidence = inputs(args.artifacts)
    archives = q01.install(work, env, args.artifacts, args.wheelhouse, evidence)
    exercise(work, env)
    if any(q01.sha(path) != evidence["package_sha256"][name] for name, path in archives.items()):
        raise ValueError("An installed archive changed during the invoice rehearsal")
    if any(evidence[name] != value for name, value in inputs(args.artifacts).items()):
        raise ValueError("The invoice qualification inputs changed during the rehearsal")
    rows = json.loads((work / "invoice-results.json").read_bytes())
    if any(row.get("passed") is not True for row in rows):
        return {"inputs": evidence, "rows": diagnostics(rows), "passed": False}
    if not complete(rows):
        raise ValueError("Inconsistent invoice worker evidence")
    return {"inputs": evidence, "rows": rows, "passed": evidence["source_tree"] is not None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--wheelhouse", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Qualification requires assertions")
    if args.output.exists() or args.output.is_symlink():
        parser.error("Choose a new result file")
    if __package__:
        sys.path.insert(0, str(q01.SCRIPTS))
    scratch = q01.ROOT / ".demo-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="invoice-workers-") as directory:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": directory,
            "Q01_TSC": str(q01.ROOT / "studio-ui/node_modules/.bin/tsc"),
            "TMPDIR": directory,
            "UV_OFFLINE": "1",
            "UV_NO_CONFIG": "1",
            "UV_CACHE_DIR": f"{directory}/uv",
            "UV_LINK_MODE": "copy",
            "UV_PYTHON_DOWNLOADS": "never",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
            "STUDIO_CERTIFICATION": "required",
        }
        report = run(Path(directory), env, args)
    with args.output.open("x") as output:
        json.dump(report, output, indent=2, sort_keys=True)
        output.write("\n")
    count = sum(row["passed"] for row in report["rows"])
    print(f"Invoice workers {count}/4 cells passed. Qualification passed {report['passed']}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, q01.interrupt)
    raise SystemExit(main())
