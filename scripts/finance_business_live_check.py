"""Run the packaged Finance business hosts and check their real loopback HTTP journey."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

HOST = "127.0.0.1"
CODES = re.compile(
    r"^Synthetic (author|reviewer|observer|supervisor) access code \(this process only\): ([A-Za-z0-9_-]+)$"
)
ROOT = Path(__file__).resolve().parents[1]


def free_ports(ports: tuple[int, int]) -> None:
    assert ports[0] != ports[1] and all(1024 <= port <= 65535 for port in ports)
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((HOST, port))


@contextmanager
def foreground(project: Path, workspace: Path, ports: tuple[int, int]) -> Iterator[dict[str, str]]:
    free_ports(ports)
    command = [
        sys.executable,
        "-I",
        str(project / "launch.py"),
        "--workspace-mode",
        "business",
        "--workspace",
        str(workspace),
        "--studio-port",
        str(ports[0]),
        "--desk-port",
        str(ports[1]),
    ]
    process = subprocess.Popen(
        command,
        cwd=project,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    assert process.stdout is not None
    codes = {}
    try:
        deadline = time.monotonic() + 30
        output = b""
        ready = False
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline and not ready:
                if not selector.select(timeout=0.2):
                    continue
                chunk = os.read(process.stdout.fileno(), 4096)
                if not chunk:
                    break
                output += chunk
                while b"\n" in output:
                    raw, output = output.split(b"\n", maxsplit=1)
                    line = raw.decode("utf-8")
                    if match := CODES.fullmatch(line):
                        codes[match[1]] = match[2]
                    if line == "Press Ctrl-C to stop both processes.":
                        ready = True
        assert ready and set(codes) == {"author", "reviewer", "observer", "supervisor"}, (
            "The packaged launcher did not report both hosts ready.",
            process.poll(),
        )
        yield codes
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        try:
            result = process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)
            raise
        finally:
            process.stdout.close()
        if result not in (0, 130):
            raise RuntimeError(f"The packaged launcher exited with status {result}.")
        for port in ports:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(1)
                assert probe.connect_ex((HOST, port)) != 0, f"Port {port} remains open."
        free_ports(ports)


class DropReceipt:
    def __init__(self, transport: Any):
        self.transport = transport
        self.path: str | None = None

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool,
    ) -> Any:
        response = self.transport.request(
            method, path, json=json, headers=headers, follow_redirects=follow_redirects
        )
        if method == "POST" and path == self.path and 200 <= response.status_code < 300:
            self.path = None
            raise TimeoutError(
                "Synthetic loss after the localhost server acknowledged the request."
            )
        return response


def live(project: Path, workspace: Path, ports: tuple[int, int]) -> dict[str, Any]:
    import httpx
    import workflow_studio_server
    from test_finance_business_consumer import (
        CHANGE_REASON,
        REASON,
        authored_dossier,
        base_line,
        decision,
        generated_python,
        package_contract,
        save_case,
        sdk_denial,
    )
    from test_finance_consumer_journey import Desk, failure, success
    from workflow_studio_sdk import Client, FinanceClient

    contract = package_contract(project)
    generated = generated_python(project, contract)
    studio_url, desk_url = (f"http://{HOST}:{port}" for port in ports)
    now = datetime.now(UTC).replace(microsecond=0).isoformat()
    dossier = authored_dossier(9401, source_as_of=now)
    blocked = authored_dossier(9402, base_line(requested="105.00"), source_as_of=now)
    rejected = authored_dossier(9403, source_as_of=now)
    stale_review_dossier = authored_dossier(9404, source_as_of=now)
    changed = authored_dossier(9404, base_line(requested="109.00"), revision=2, source_as_of=now)

    def settle(desk: Any, path: str, status: str) -> dict[str, Any]:
        for _ in range(40):
            assessment = desk.get(path)
            if assessment["run"]["status"] == status:
                return cast(dict[str, Any], assessment)
            time.sleep(0.1)
        raise AssertionError(f"Assessment did not reach {status} over loopback HTTP.")

    with (
        foreground(project, workspace, ports) as codes,
        httpx.Client(base_url=desk_url, trust_env=False, timeout=5) as author_browser,
        httpx.Client(base_url=desk_url, trust_env=False, timeout=5) as reviewer_browser,
        Client.loopback(studio_url) as upstream,
        Client.loopback(studio_url) as reviewer_sdk,
        Client.loopback(studio_url) as supervisor_sdk,
    ):
        author = Desk(cast(Any, author_browser), tuple(codes.values()))
        reviewer = Desk(cast(Any, reviewer_browser), tuple(codes.values()))
        author.sign_in(codes["author"], "lab", "author")
        reviewer.sign_in(codes["reviewer"], "lab", "reviewer")
        reviewer_sdk.sign_in_fixture(codes["reviewer"])
        supervisor_sdk.sign_in_fixture(codes["supervisor"])
        instrument = DropReceipt(upstream.transport)
        sdk = Client(instrument)
        sdk.sign_in_fixture(codes["author"])
        finance = FinanceClient(sdk)
        bound = generated.bind(sdk)
        assert sdk.get_release_contract(contract.release.id).dumps() == contract.dumps()
        assert author.get("/session")["workspace_mode"] == "business"
        index = author_browser.get("/")
        assert index.is_success and index.content == (project / "frontend/index.html").read_bytes()
        assets = {}
        for asset in re.findall(r'(?:src|href)="(/assets/[^"]+)"', index.text):
            response = author_browser.get(asset)
            assert (
                response.is_success
                and response.content == (project / "frontend" / asset[1:]).read_bytes()
            )
            assets[asset] = hashlib.sha256(response.content).hexdigest()
        assert any(asset.endswith(".js") for asset in assets)
        assert any(asset.endswith(".css") for asset in assets)
        assert workflow_studio_server.__file__ is not None
        studio_ui = Path(workflow_studio_server.__file__).parent / "ui"
        studio_assets = {}
        with httpx.Client(base_url=studio_url, trust_env=False, timeout=5) as studio_browser:
            response = studio_browser.get("/")
            assert (
                response.is_success and response.content == (studio_ui / "index.html").read_bytes()
            )
            filenames = sorted(
                entry
                for subdirectory in ("assets", "api-docs")
                for entry in (studio_ui / subdirectory).rglob("*")
                if entry.is_file()
            )
            for asset_file in filenames:
                route = "/" + asset_file.relative_to(studio_ui).as_posix()
                response = studio_browser.get(route)
                assert response.is_success and response.content == asset_file.read_bytes()
                studio_assets[route] = hashlib.sha256(response.content).hexdigest()
        assert any(asset.endswith(".js") for asset in studio_assets)
        assert any(asset.endswith(".css") for asset in studio_assets)

        cases = {}
        for label, source, outcome, delta, choice in (
            ("route", dossier, "continue", "20.00", "approve"),
            ("return", blocked, "return", "5.00", "approve"),
            ("assessment_rejection", rejected, "continue", "20.00", "reject"),
        ):
            save_case(finance, source, f"live-{label}-source")
            submitted = success(
                author.post(
                    "/business/assessments",
                    {
                        "generation": 1,
                        "dossier": source,
                        "request_key": f"live-{label}-submit",
                    },
                )
            )
            path = f"/business/assessments/{submitted['id']}"
            review = settle(reviewer, path, "awaiting_review")["review"]
            fields = review["packet"]["fields"]
            assert fields["recommendation"] == outcome
            assert fields["findings"][0]["comparison"]["delta"] == delta
            success(
                reviewer.post(
                    f"{path}/decisions",
                    {
                        "decision": choice,
                        "reason": REASON,
                        "packet_digest": review["packet_digest"],
                        "request_key": f"live-{label}-review",
                    },
                )
            )
            finished = settle(author, path, "completed" if choice == "approve" else "rejected")
            if choice == "approve":
                handoff = success(
                    author.post(f"{path}/consume", {"request_key": f"live-{label}-claim"})
                )["handoff"]
                assert handoff["fields"] == fields == finished["run"]["result"]["fields"]
                cases[label] = handoff["claim_id"]
            else:
                assert finished["run"]["result"] is None and finished["handoff"] is None
                failure(author.post(f"{path}/consume", {"request_key": f"live-{label}-claim"}))
                cases[label] = "no_published_result_or_claim"

        routed_acr = dossier["acr_id"]
        assert (
            FinanceClient(supervisor_sdk).assign(
                routed_acr, "author", expected_generation=1, request_key="live-supervisor-assign"
            )["assignment"]["assigned_by"]
            == "supervisor"
        )
        for sequence, status in enumerate(("submitted", "approved", "posting_unknown"), start=1):
            reported = finance.append_event(
                routed_acr,
                {
                    "event_id": f"live-{status}",
                    "sequence": sequence,
                    "revision": 1,
                    "status": status,
                    "source_time": now,
                },
                request_key=f"live-event-{status}",
            )
            assert reported["status"] == status
        first = finance.events(routed_acr, limit=1)
        assert first["events"][0]["status"] == "submitted" and first["next_cursor"]
        resumed = finance.events(routed_acr, limit=2, cursor=first["next_cursor"])
        assert [event["status"] for event in resumed["events"]] == ["approved", "posting_unknown"]
        assert resumed["snapshot"]["status"] == "posting_unknown"

        save_case(finance, stale_review_dossier, "live-obsolete-source")
        old_handle = bound.submit(
            {"generation": 1, "dossier": stale_review_dossier}, request_key="live-obsolete-submit"
        )
        old = old_handle.observe(timeout=10, interval=0.1)
        assert old.state == "awaiting_review" and old.run.approval
        old_review = reviewer_sdk.get_review(old.run.approval.review_id)
        saved = finance.update_case(
            changed["acr_id"],
            changed,
            expected_generation=1,
            request_key="live-obsolete-update",
            reason=CHANGE_REASON,
        )
        assert saved["generation"] == 2 and saved["current_run"] is None
        sdk_denial(
            lambda: reviewer_sdk.decide_review(
                old_review.packet.id, decision(old_review, "live-obsolete-review")
            ),
            "finance_case_superseded",
        )

        recover_case = authored_dossier(9405, source_as_of=now)
        save_case(finance, recover_case, "live-recover-source")
        inputs = {"generation": 1, "dossier": recover_case}
        before = {item["id"] for item in sdk.history()}
        instrument.path = "/api/submissions"
        unresolved = sdk_denial(
            lambda: bound.submit(inputs, request_key="live-recover-submit"), "transport_error"
        )
        assert unresolved.outcome == "unknown" and instrument.path is None
        (run_id,) = {item["id"] for item in sdk.history()} - before

    with foreground(project, workspace, ports) as codes, Client.loopback(studio_url) as sdk:
        sdk.sign_in_fixture(codes["author"])
        bound = generated.bind(sdk)
        recovered = bound.submit(inputs, request_key="live-recover-submit")
        assert recovered.id == run_id
        assert recovered.observe(timeout=10, interval=0.1).state == "awaiting_review"
        assert {item["id"] for item in sdk.history()} - before == {run_id}

    return {
        "release_id": contract.release.id,
        "release_digest": contract.release.digest,
        "ports": ports,
        "launcher_command": f"python -I launch.py --workspace WORKSPACE --workspace-mode business --studio-port {ports[0]} --desk-port {ports[1]}",
        "launcher_working_directory": "disposable copy of packaged project",
        "project_manifest_sha256": hashlib.sha256(
            (project / "project-manifest.json").read_bytes()
        ).hexdigest(),
        "transport": "http_loopback",
        "packaged_compiled_desk_assets_sha256": assets,
        "packaged_compiled_studio_assets_sha256": studio_assets,
        "route_return_and_rejection": cases,
        "obsolete_direct_decision": "finance_case_superseded",
        "simulated_downstream_cursor": "resumed_to_posting_unknown",
        "assignment": "supervisor_assigned_author",
        "lost_submission_acknowledgement": {
            "original_key": "live-recover-submit",
            "recovered_run": run_id,
        },
        "owned_processes": "stopped_and_both_ports_closed",
        "browser_qualification": "blocked_managed_browser_unavailable",
        "finance_owner_approval_and_human_rehearsal": "unmeasured",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--studio-port", type=int, default=8853)
    parser.add_argument("--desk-port", type=int, default=8854)
    parser.add_argument("--installed-workspace", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    project = args.project.resolve(strict=True)
    ports = args.studio_port, args.desk_port
    if args.installed_workspace is not None:
        print(json.dumps(live(project, args.installed_workspace, ports), indent=2))
        return
    free_ports(ports)
    with tempfile.TemporaryDirectory(prefix="workflow-studio-acr-live-") as scratch:
        directory = Path(scratch).resolve()
        external = directory / "project"
        shutil.copytree(project, external)
        env = directory / "env"
        work = directory / "workspace"
        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": scratch,
            "PIP_NO_INDEX": "1",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
        }
        subprocess.run(
            [
                sys.executable,
                "-I",
                str(external / "bootstrap.py"),
                "--environment",
                str(env),
                "--workspace",
                str(work),
            ],
            cwd=directory,
            env=environment,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=120,
        )
        if (external / "source").is_dir():
            shutil.rmtree(external / "source")
        checks = directory / "checks"
        checks.mkdir()
        for name in ("test_finance_business_consumer.py", "test_finance_consumer_journey.py"):
            shutil.copyfile(ROOT / "tests" / name, checks / name)
        shutil.copyfile(Path(__file__), checks / "finance_business_live_check.py")
        run = (
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module('finance_business_live_check', run_name='__main__')"
        )
        subprocess.run(
            [
                str(env / "bin/python"),
                "-I",
                "-B",
                "-c",
                run,
                str(checks),
                "--project",
                str(external),
                "--installed-workspace",
                str(work),
                "--studio-port",
                str(ports[0]),
                "--desk-port",
                str(ports[1]),
            ],
            cwd=directory,
            env=environment,
            check=True,
            timeout=150,
        )


if __name__ == "__main__":
    main()
