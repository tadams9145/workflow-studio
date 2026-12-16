"""Rehearse both branches, a blocked run and receipt lineage through the SDK, offline."""

import argparse
import json
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# Permit in-process ASGI and Unix event-loop sockets, but no IP transport/DNS/processes.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
socket.has_ipv6 = False
attempts: list[str] = []


def guard(event: str, arguments: tuple) -> None:
    if (
        event == "socket.__new__" and arguments[1] in (socket.AF_INET, socket.AF_INET6)
    ) or event in {
        "socket.connect",
        "socket.bind",
        "socket.sendto",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "socket.getnameinfo",
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.fork",
        "os.forkpty",
    }:
        attempts.append(event)
        raise RuntimeError("This rehearsal forbids network access and child processes.")


sys.addaudithook(guard)
# Resolve the experiment in a source checkout, including when called from another directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def demonstrate(database: Path) -> dict:
    from fastapi.testclient import TestClient
    from workflow_studio_server.api import create_app
    from workflow_studio_server.runtime import Studio
    from workflow_studio_server.sdk import Client

    if database.exists():
        raise FileExistsError("Choose a new database path for the rehearsal.")
    service = Studio(database)
    try:
        with TestClient(create_app(service)) as transport:
            client = Client(transport)
            draft = next(d for d in client.workflows() if d["spec"]["id"] == "service-brief")
            assert client.validate(draft["spec"])["valid"]
            release = client.publish("service-brief", draft["revision"])
            runs = [
                client.run(release["id"], {"case_id": case}, key=case)
                for case in ("CASE-1042", "CASE-1043", "CASE-STALE")
            ]
            assert [r["status"] for r in runs] == ["completed", "completed", "blocked"]
            assert "draft" not in runs[1]["receipts"]
            assert runs[2]["reason"]["code"] == "stale_source" and runs[2]["result"] is None
            saved = client.evidence(runs[0]["id"], runs[0]["result"]["receipt_id"])
            draft_receipt = client.evidence(
                runs[0]["id"], saved["lineage"]["summary"]["receipt_id"]
            )
            source = client.evidence(
                runs[0]["id"], draft_receipt["lineage"]["description"]["receipt_id"]
            )
            assert source["operation_id"] == "case.lookup.v1"
            assert (
                client.run(release["id"], {"case_id": "CASE-1042"}, key="CASE-1042")["id"]
                == runs[0]["id"]
            )
            assert len(client.history()) == 3
            assert not attempts
            return {
                "mode": "synthetic/offline",
                "release": {k: release[k] for k in ("id", "version", "digest")},
                "runs": runs,
                "trace": [
                    {
                        k: receipt[k]
                        for k in ("id", "run_id", "operation_id", "content_digest", "lineage")
                    }
                    for receipt in (saved, draft_receipt, source)
                ],
                "verification": {
                    "branches": "passed",
                    "blocked_run": "passed",
                    "receipt_trace": "passed",
                    "idempotency": "passed",
                    "network_or_process_attempts": len(attempts),
                },
            }
    finally:
        service.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", type=Path, help="Optional new path to retain synthetic history."
    )
    args = parser.parse_args()
    try:
        with TemporaryDirectory(prefix="workflow-studio-rehearsal-") as temporary:
            result = demonstrate(args.database or Path(temporary) / "studio.sqlite")
        print(json.dumps(result, indent=2))
    except FileExistsError:
        parser.error("That database already exists. Use a new path.")
    finally:
        if attempts:
            raise RuntimeError("A forbidden access attempt occurred, even if it was caught.")
