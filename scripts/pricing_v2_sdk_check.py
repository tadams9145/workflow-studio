"""Exercise the installed pricing v2 SDK and the Studio's generated Python project."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path

from pricing_export_check import external_hosts, write_project
from workflow_studio_sdk import Client, StudioRequestError

TYPE = "pricing-review"
WORKFLOW = "pricing-v2-quickstart"
API = "/api/pricing-review/v2"


def refused(call, status: int) -> None:
    try:
        call()
    except StudioRequestError as error:
        if error.status_code == status:
            return
        raise
    raise RuntimeError(f"Expected the Studio to refuse with {status}.")


def wait_for_retry(control: Path, run_id: str, due: datetime, deadline: float) -> None:
    marker = Path(f"{control}.retry")
    while time.monotonic() < deadline:
        if marker.exists():
            retry = json.loads(marker.read_text(encoding="utf-8"))
            if retry["run_id"] == run_id:
                assert datetime.fromisoformat(retry["not_before"]) == due
                return
        time.sleep(0.1)
    raise TimeoutError("The stale pricing reread did not schedule its retry.")


def main() -> None:
    origin, evidence, wheelhouse, sdk, *clock_file = sys.argv[1:]
    codes = json.loads(sys.stdin.readline(4096))
    evidence = Path(evidence)
    with ExitStack() as stack:

        def person(role: str) -> Client:
            client = stack.enter_context(Client.loopback(origin))
            client.sign_in_fixture(codes[role])
            return client

        developer = person("developer")
        owner = person("release-owner")
        reviewer = person("reviewer")
        draft = developer.create_from_type(
            TYPE, WORKFLOW, "Pricing SDK quickstart", version=2, optional=["extract", "summarise"]
        )
        revision = draft["revision"]
        assert developer.validate(draft["spec"])["issues"] == []
        cases = developer.read_cases(WORKFLOW, revision)
        checked = developer.run_cases(WORKFLOW, revision, cases.cases)
        assert checked.run is not None and len(checked.run.results) >= 3
        assert all(case["passed"] for case in checked.run.results)
        developer.confirm_cases(WORKFLOW, checked)
        release = developer.publish(WORKFLOW, revision)
        project_path = f"/api/releases/{release['id']}/integration"
        refused(lambda: developer._call("GET", project_path), 409)
        refused(lambda: developer.activate(release["id"]), 403)
        owner.activate(release["id"])
        contract = developer.get_release_contract(release["id"])
        assert contract.release.digest == release["digest"]
        project_data = developer._call("GET", project_path)
        files = project_data["files"]
        manifest = json.loads(files["consumer-lock.json"])
        assert manifest == project_data["manifest"]
        assert (
            manifest["release_id"] == release["id"]
            and manifest["release_digest"] == release["digest"]
        )
        assert not external_hosts(files)
        assert all(code not in value for code in codes.values() for value in files.values())
        project = evidence / "project"
        write_project(files, project)

        worker_env = evidence / "worker-env"
        python = worker_env / "bin/python"
        environment = {**os.environ, "UV_NO_CONFIG": "1", "UV_OFFLINE": "1"}
        subprocess.run(
            ["uv", "venv", "--python", sys.executable, str(worker_env)],
            check=True,
            env=environment,
            cwd=project,
            capture_output=True,
            timeout=90,
        )
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--no-index",
                "--find-links",
                wheelhouse,
                "--python",
                str(python),
                sdk,
            ],
            check=True,
            env=environment,
            cwd=project,
            capture_output=True,
            timeout=90,
        )
        subprocess.run(
            [str(python), "-m", "unittest", "test_worker"],
            check=True,
            env=environment,
            cwd=project,
            stdout=subprocess.DEVNULL,
            timeout=90,
        )

        def worker(action: str, *arguments: str) -> dict:
            return json.loads(
                subprocess.run(
                    [
                        str(python),
                        "worker.py",
                        "--origin",
                        origin,
                        "--database",
                        "worker.sqlite",
                        action,
                        "--key",
                        "synthetic-pricing-01",
                        *arguments,
                    ],
                    cwd=project,
                    env=environment,
                    input=codes["developer"] + "\n",
                    text=True,
                    capture_output=True,
                    check=True,
                    timeout=30,
                ).stdout
            )

        worker("submit", "--input", "example-input.json")
        deadline = time.monotonic() + 20
        while True:
            waiting = worker("inspect")
            if waiting["state"] == "in_review" or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        assert waiting["state"] == "in_review", waiting
        assert not worker("consume")["effect_recorded"]
        path = f"{API}/runs/{waiting['run_id']}"
        refused(lambda: developer._call("POST", f"{path}/decision", {"action": "approve"}), 403)
        packet = reviewer._call("GET", f"{path}/packet")
        body = {"action": "approve", "packet_digest": packet["digest"]}
        if clock_file:
            control = Path(clock_file[0])
            clocks = json.loads(control.read_text(encoding="utf-8"))
            clocks["clock"] = (
                datetime.fromisoformat(clocks["clock"]) + timedelta(seconds=61)
            ).isoformat()
            next_clock = control.with_suffix(".next")

            def set_clock() -> None:
                next_clock.write_text(json.dumps(clocks), encoding="utf-8")
                next_clock.replace(control)

            set_clock()
            refused(lambda: reviewer._call("POST", f"{path}/decision", body), 409)
            stale = reviewer._call("GET", f"{path}/packet")["freshness"]
            assert stale["state"] == "reading_again" and stale["as_of"] == clocks["source"]
            assert not worker("consume")["effect_recorded"]
            with sqlite3.connect(project / "worker.sqlite") as database:
                assert database.execute("SELECT count(*) FROM effects").fetchone() == (0,)
            # A packet can be reading_again before the worker has even started.
            deadline = time.monotonic() + 20
            due = datetime.fromisoformat(clocks["clock"]) + timedelta(minutes=1)
            wait_for_retry(control, waiting["run_id"], due, deadline)
            clocks["clock"] = clocks["source"] = due.isoformat()
            set_clock()
            while True:
                fresh = reviewer._call("GET", f"{path}/packet")
                if fresh["freshness"]["state"] == "current":
                    break
                assert fresh["freshness"]["state"] == "reading_again"
                if time.monotonic() >= deadline:
                    raise TimeoutError("Pricing evidence did not refresh after the retry.")
                time.sleep(0.2)
            assert fresh["freshness"]["as_of"] == clocks["source"]
            assert fresh["digest"] == packet["digest"]
        decision = reviewer._call("POST", f"{path}/decision", body)
        assert (
            decision["status"] == "approved"
            and decision["result"]["packet_digest"] == packet["digest"]
        )
        assert worker("consume")["effect_recorded"]
        assert not worker("consume")["effect_recorded"]
        assert worker("replay")["run_id"] == waiting["run_id"]
        assert worker("submit", "--input", "example-input.json")["run_id"] == waiting["run_id"]
        with sqlite3.connect(project / "worker.sqlite") as database:
            saved = database.execute("SELECT fields FROM effects").fetchall()
            assert len(saved) == 1 and json.loads(saved[0][0]) == decision["result"]
            assert database.execute("SELECT count(*) FROM intents").fetchone() == (1,)
        print(
            json.dumps(
                {
                    "S1": "passed",
                    "S7": "passed",
                    "type": "pricing-review@2",
                    "cases": len(checked.run.results),
                    "effects": len(saved),
                    **({"stale_effects": 0} if clock_file else {}),
                    "release_id": release["id"],
                    "release_digest": release["digest"],
                }
            )
        )


if __name__ == "__main__":
    main()
