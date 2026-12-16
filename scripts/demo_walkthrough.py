"""Walk every screen of a seeded demo workspace as each role and keep screenshots.

Usage: STUDIO_STORE_MAC_KEY=<the seeding key> python scripts/demo_walkthrough.py \
    --database <seeded file> --evidence .demo-tmp/<new directory> [--port 8795]

One foreground process: it starts the Studio on the seeded database, runs the headless
browser script in isolated contexts, stops the Studio and confirms the port is closed.
"""

import argparse
import json
import os
import signal
import socket
import sys
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import workflow_studio_server  # noqa: E402

if ROOT not in Path(workflow_studio_server.__file__).resolve().parents:
    raise SystemExit(
        "workflow_studio_server was imported from another checkout. Set PYTHONPATH to this checkout's "
        "packages/workflow-studio-sdk/src, packages/workflow-studio-server/src and root."
    )

from pricing_demo_rehearsal import FixtureStartup, run_command  # noqa: E402
from workflow_studio_server.demo_identities import PERMISSIONS  # noqa: E402
from workflow_studio_server.server import run_server  # noqa: E402
from workflow_studio_server.type_packs import check_or_exit  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8795)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    check_or_exit()
    evidence = args.evidence.resolve()
    if ROOT / ".demo-tmp" not in evidence.parents:
        parser.error("Use a new evidence directory under .demo-tmp.")
    if not args.database.is_file():
        parser.error("Seed the database first with scripts/seed_demo_workspace.py.")
    if not (ROOT / "studio-ui/dist/index.html").is_file():
        parser.error("Build the screens first: (cd studio-ui && npm run build).")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", args.port))
    evidence.mkdir(exist_ok=False, parents=True)

    startup = FixtureStartup()
    stopped = threading.Event()
    finished = threading.Event()
    errors: list[str] = []
    summary: dict[str, Any] = {}

    def exercise() -> None:
        try:
            if not startup.ready.wait(timeout=30):
                raise RuntimeError("Studio did not finish fixture startup")
            # The start-up signal waits for the rehearsal's roles; this walk needs every demo
            # role. The Studio may offer more, such as the auditor, which this walk does not
            # sign in as and whose code it is not given.
            deadline = time.monotonic() + 10
            while not set(PERMISSIONS) <= set(startup.codes) and time.monotonic() < deadline:
                time.sleep(0.05)
            if not set(PERMISSIONS) <= set(startup.codes):
                raise RuntimeError("Studio did not issue a code for every role")
            walked = {role: startup.codes[role] for role in PERMISSIONS}
            result = run_command(
                [
                    "node",
                    "studio-ui/tests/demo-walkthrough.browser.mjs",
                    f"http://127.0.0.1:{args.port}",
                    str(evidence),
                ],
                json.dumps(walked),
                stopped,
                timeout=540,
            )
            if result is None:
                return
            returncode, output = result
            for code in startup.codes.values():
                output = output.replace(code, "[redacted]")
            (evidence / "walkthrough.log").write_text(output, encoding="utf-8")
            if returncode:
                raise RuntimeError(f"the browser script exited {returncode}")
            summary.update(json.loads(output.strip().splitlines()[-1]))
        except (OSError, RuntimeError, ValueError) as error:
            errors.append(str(error))
        finally:
            finished.set()
            if not stopped.is_set():
                os.kill(os.getpid(), signal.SIGINT)

    def interrupt(_signum: int, _frame: object) -> None:
        if stopped.is_set():
            return
        if not finished.is_set():
            errors.append("Interrupted before the walk-through finished")
        stopped.set()
        raise KeyboardInterrupt

    driver = threading.Thread(target=exercise, name="demo-walkthrough-driver")
    previous = {s: signal.signal(s, interrupt) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        driver.start()
        # The access codes stay in memory: the Studio's start-up lines are not printed.
        with redirect_stdout(startup):
            run_server(args.port, ROOT / "studio-ui/dist", args.database, demo=True)
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        startup.ready.set()
        if driver.ident is not None:
            driver.join()
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", args.port)) == 0:
            errors.append("The walk-through port is still open")
    if errors:
        raise SystemExit(", ".join(errors))
    print(json.dumps(summary.get("totals", {})))
    print(f"Walk-through finished. Loopback port {args.port} closed. Evidence in {evidence}.")


if __name__ == "__main__":
    main()
