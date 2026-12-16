"""Drive the Access keyboard check against a fresh synthetic loopback Studio."""

import argparse
import json
import secrets
import signal
import subprocess
import sys
import threading

from pricing_demo_rehearsal import ROOT, FixtureStartup, child_environment, run_command

ROLES = ("release-owner", "requester", "auditor")


def check(port: int) -> int:
    startup = FixtureStartup(ROLES)
    # The local server uses a temporary SQLite workspace when no database is supplied.
    # Both the store key and the fixture codes stay in process memory.
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "workflow_studio_server.server",
            "--demo",
            "--no-worker",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env={**child_environment(), "STUDIO_STORE_MAC_KEY": secrets.token_hex(32)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as server:
        output = server.stdout
        assert output is not None

        def capture() -> None:
            for line in output:
                startup.write(line)
            startup.ready.set()

        reader = threading.Thread(target=capture, name="access-fixture-startup")
        reader.start()
        try:
            if (
                not startup.ready.wait(30)
                or server.poll() is not None
                or not all(role in startup.codes for role in ROLES)
            ):
                raise RuntimeError(
                    "The Access keyboard fixture did not start with the required roles."
                )
            codes = {role: startup.codes[role] for role in ROLES}
            result = run_command(
                ["node", "studio-ui/tests/access-keyboard.browser.mjs", f"http://127.0.0.1:{port}"],
                json.dumps(codes),
                threading.Event(),
            )
            assert result is not None
            code, summary = result
            for value in codes.values():
                summary = summary.replace(value, "[redacted]")
            print(summary, end="", flush=True)
            return code
        finally:
            if server.poll() is None:
                server.send_signal(signal.SIGINT)
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=2)
            reader.join(timeout=2)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()

    def interrupt(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        return check(args.port)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
