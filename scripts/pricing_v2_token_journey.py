"""Run pricing review version 2 in the browser with entra-token sign-in (lane 9B).

Starts ``scripts/pricing_v2_token_server.py`` on a loopback port: the hosted Studio with token
sign-in, no fixture identity, and a configured synthetic broker. Then runs
``studio-ui/tests/pricing-v2-token-journey.mjs`` in headless Chromium. Each person signs in
through the real interface's code flow with a synthetic identity provider that Playwright
answers in-process, returning an access token signed here with the test suite's synthetic key.
No tenant, key service, source or model is reached, and no other origin is loaded.

The release owner approves the shipped parts and grants scope and an application's
registration explicitly; nothing is seeded. Tokens never reach the evidence folder.
"""

import argparse
import json
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages/workflow-studio-sdk/src"), str(ROOT), str(ROOT / "scripts")]

from pricing_demo_rehearsal import child_environment, run_command  # noqa: E402

from studio_tests import entra_fixtures as fx  # noqa: E402

PEOPLE = {
    "analyst": (fx.ANALYST, "Analyst"),
    "release-owner": (fx.OWNER, "ReleaseOwner"),
    "requester": (fx.REQUESTER, "Requester"),
    "reviewer": (fx.REVIEWER, "Reviewer"),
    # Reads the access record after the reviewer's scope is removed; never signs in on screen.
    "auditor": (fx.AUDITOR, "Auditor"),
}


def _open(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _drive(args: argparse.Namespace, request_id: str, other_division_id: str) -> int:
    env = child_environment()
    server = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "scripts/pricing_v2_token_server.py"),
            str(args.port),
            str(ROOT / "studio-ui/dist"),
        ],
        cwd=ROOT,
        env={**env, "STUDIO_STORE_MAC_KEY": secrets.token_hex(32)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert server.stdout is not None
    log: list[str] = []
    ready = threading.Event()

    def read() -> None:
        assert server.stdout is not None
        for line in server.stdout:
            log.append(line)
            if line.strip() == "ready":
                ready.set()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    tokens = {role: fx.person(oid, label, azp=fx.API) for role, (oid, label) in PEOPLE.items()}
    tokens["application"] = fx.application(fx.CALLER_APP, "WorkflowCaller")
    try:
        if not ready.wait(60):
            raise RuntimeError("The token Studio did not start: " + "".join(log)[-2000:])
        payload = {
            "backend": f"http://127.0.0.1:{args.port}",
            "public": "https://studio.example.test",
            "authority": f"https://login.microsoftonline.com/{fx.TENANT}",
            "tokens": tokens,
            "subjects": {role: oid for role, (oid, _) in PEOPLE.items()}
            | {"application": fx.CALLER_APP},
            "requestId": request_id,
            "otherDivisionId": other_division_id,
            "evidence": str(args.evidence),
        }
        result = run_command(
            ["node", "studio-ui/tests/pricing-v2-token-journey.mjs"],
            json.dumps(payload),
            threading.Event(),
            timeout=600,
        )
        assert result is not None
        returncode, report = result
        for token in tokens.values():
            report = report.replace(token, "[token]")
        (args.evidence / "browser.log").write_text(report, encoding="utf-8")
        print(report, end="", flush=True)
        return returncode
    finally:
        if server.poll() is None:
            server.send_signal(signal.SIGINT)
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=2)
        reader.join(timeout=2)
        server.stdout.close()
        deadline = time.monotonic() + 5
        while _open(args.port) and time.monotonic() < deadline:
            time.sleep(0.1)
        closed = not _open(args.port)
        print(json.dumps({"server_stopped": server.returncode is not None, "port_closed": closed}))
        if not closed:
            raise RuntimeError("The owned token journey port is still open.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8804)
    parser.add_argument(
        "--evidence", type=Path, default=ROOT / ".demo-tmp/pricing-v2-token-journey"
    )
    parser.add_argument("--case", type=int, default=28, help="Corpus case whose request is sent")
    args = parser.parse_args()
    args.evidence = args.evidence.resolve()
    if ROOT / ".demo-tmp" not in args.evidence.parents:
        parser.error("Use an evidence directory under .demo-tmp.")
    if _open(args.port):
        parser.error(f"Port {args.port} is already in use.")
    from workflow_studio_synthetic.cases import build_corpus

    corpus = build_corpus().cases
    if not 1 <= args.case <= len(corpus) or args.case == 37:
        parser.error("Choose a corpus case in SYN-MERCURY other than case 37.")
    args.evidence.mkdir(parents=True, exist_ok=False)

    def interrupt(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        # Case 37 is the corpus's SYN-NEPTUNE request, outside every grant made here.
        return _drive(args, corpus[args.case - 1].request.acr_id, corpus[36].request.acr_id)
    except KeyboardInterrupt:
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
