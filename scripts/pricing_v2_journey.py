"""Run the synthetic pricing v2 rehearsal on a disposable loopback Studio.

Pass freshly built artifacts and a local wheelhouse to run the Studio and SDK from
installed wheels and verify the exported Python worker in a second empty environment.
Without artifacts, run the browser checks against the source checkout and built UI.
"""

import argparse
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages/workflow-studio-sdk/src"), str(ROOT)]

from pricing_demo_rehearsal import FixtureStartup, child_environment, run_command  # noqa: E402


def _open(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _run(command: list[str], work: Path, env: dict[str, str], codes: dict[str, str]) -> str:
    result = subprocess.run(
        command,
        cwd=work,
        env=env,
        text=True,
        capture_output=True,
        timeout=150,
        input=json.dumps(codes) + "\n" if codes else "",
    )
    if result.returncode:
        detail = result.stderr
        for code in codes.values():
            detail = detail.replace(code, "[redacted]")
        raise RuntimeError(f"{Path(command[0]).name} exited {result.returncode}: {detail}")
    return result.stdout


def _install(artifacts: Path, wheelhouse: Path, work: Path, env: dict[str, str]) -> tuple[str, str]:
    wheels = []
    # The fixture's mock source reads the synthetic corpus, a wheel of its own that the server
    # does not require and no production image holds (06-SPECS section 12). It comes from the
    # same fresh build, never from the checkout.
    for name in ("workflow_studio_sdk", "workflow_studio_server", "workflow_studio_synthetic"):
        matches = list(artifacts.glob(f"{name}-*-py3-none-any.whl"))
        if len(matches) != 1:
            raise RuntimeError(f"Expected one freshly built {name} wheel.")
        wheels.extend(matches)
    venv = work / "venv"
    python = str(venv / "bin/python")
    env.pop("PYTHONPATH", None)
    env.update(
        UV_NO_CONFIG="1",
        UV_OFFLINE="1",
        UV_PYTHON_DOWNLOADS="never",
        UV_CACHE_DIR=str(work / "uv-cache"),
        UV_LINK_MODE="copy",
    )
    _run(["uv", "venv", "--python", sys.executable, str(venv)], work, env, {})
    _run(
        [
            "uv",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            str(wheelhouse),
            "--python",
            python,
            *map(str, wheels),
        ],
        work,
        env,
        {},
    )
    return python, str(wheels[0])


def _drive(
    args: argparse.Namespace, work: Path, request_id: str, return_id: str, raiser_id: str
) -> int:
    env = child_environment()
    env["TMPDIR"] = str(work)
    sdk = None
    if args.artifacts:
        wheelhouse = args.wheelhouse.resolve()
        python, sdk = _install(args.artifacts.resolve(), wheelhouse, work, env)
    else:
        python = sys.executable
        env["PYTHONPATH"] = os.pathsep.join(sys.path[:2])
    studio_cwd = work if sdk else ROOT
    ui = str(ROOT / "studio-ui/dist")
    control = None
    command = [
        python,
        "-m",
        "workflow_studio_server.server",
        "--port",
        str(args.port),
        "--demo",
        "--review-fixtures",
        "--ui-directory",
        ui,
    ]
    if args.freshness:
        control = work / "synthetic-clock.json"
        start = "2026-12-01T12:00:00+00:00"
        control.write_text(json.dumps({"clock": start, "source": start}), encoding="utf-8")
        command = [
            python,
            str(ROOT / "scripts/pricing_v2_freshness_server.py"),
            str(args.port),
            ui,
            str(control),
        ]
    server = subprocess.Popen(
        command,
        cwd=studio_cwd,
        env={**env, "STUDIO_STORE_MAC_KEY": secrets.token_hex(32)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    startup = FixtureStartup()
    assert server.stdout is not None

    def read_startup() -> None:
        assert server.stdout is not None
        for line in server.stdout:
            startup.write(line)

    reader = threading.Thread(target=read_startup, daemon=True)
    reader.start()
    try:
        if not startup.ready.wait(30):
            raise RuntimeError("Studio fixture startup did not finish.")
        codes = startup.codes
        origin = f"http://127.0.0.1:{args.port}"
        if sdk:
            report = _run(
                [
                    python,
                    "-E",
                    "-s",
                    str(ROOT / "scripts/pricing_v2_sdk_check.py"),
                    origin,
                    str(work),
                    str(wheelhouse),
                    sdk,
                    *([str(control)] if control else []),
                ],
                work,
                env,
                {role: codes[role] for role in ("developer", "release-owner", "reviewer")},
            )
            (args.evidence / "sdk.json").write_text(report, encoding="utf-8")
            print(report, end="", flush=True)
        payload = {
            "origin": origin,
            "requestId": request_id,
            "returnId": return_id,
            "raiserId": raiser_id,
            "evidence": str(args.evidence),
            "compareSdk": bool(sdk),
            "freshnessControl": str(control) if control else None,
            "codes": {
                role: codes[role] for role in ("analyst", "release-owner", "requester", "reviewer")
            },
        }
        result = run_command(
            ["node", "studio-ui/tests/pricing-v2-journey.mjs"],
            json.dumps(payload),
            threading.Event(),
            timeout=600,
        )
        assert result is not None
        returncode, report = result
        for code in codes.values():
            report = report.replace(code, "[redacted]")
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
        closed = not _open(args.port)
        print(json.dumps({"server_stopped": server.returncode is not None, "port_closed": closed}))
        if not closed:
            raise RuntimeError("The owned pricing rehearsal port is still open.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8803)
    parser.add_argument("--evidence", type=Path, default=ROOT / ".demo-tmp/pricing-v2-journey")
    parser.add_argument("--case", type=int, default=28, help="Corpus case whose request is sent")
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument(
        "--freshness",
        action="store_true",
        help="Age the browser's pending packet on a synthetic clock",
    )
    args = parser.parse_args()
    if bool(args.artifacts) != bool(args.wheelhouse):
        parser.error("Supply both --artifacts and --wheelhouse for the installed SDK checks.")
    args.evidence = args.evidence.resolve()
    if ROOT / ".demo-tmp" not in args.evidence.parents:
        parser.error("Use an evidence directory under .demo-tmp.")
    if _open(args.port):
        parser.error(f"Port {args.port} is already in use.")
    from workflow_studio_synthetic.cases import build_corpus

    corpus = build_corpus().cases
    if not 1 <= args.case <= len(corpus) or args.case in (1, 4, 8):
        parser.error(
            "Choose a corpus case other than the dedicated SDK, return or source raiser examples."
        )
    args.evidence.mkdir(parents=True, exist_ok=False)

    def interrupt(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        with TemporaryDirectory(dir=args.evidence, prefix="workspace-") as work:
            return _drive(
                args,
                Path(work),
                corpus[args.case - 1].request.acr_id,
                corpus[3].request.acr_id,
                corpus[0].request.acr_id,
            )
    except KeyboardInterrupt:
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
