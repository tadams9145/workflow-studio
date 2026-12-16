"""Standalone installed-SDK consumer. Only a caller-owned loopback httpx transport."""

import json
import socket
import sys
from urllib.parse import urlsplit

address = sys.argv[1]
url = urlsplit(address)
if (
    url.scheme != "http"
    or url.hostname != "127.0.0.1"
    or not url.port
    or url.path not in ("", "/")
    or url.query
    or url.fragment
    or url.username
    or url.password
):
    raise ValueError("Use an explicit loopback address.")
socket.has_ipv6 = False
attempts = []
connects = []


def audit(event, arguments):
    if event == "socket.connect":
        destination = arguments[1]
        if destination == ("127.0.0.1", url.port):
            connects.append(destination)
            return
    elif event == "socket.getaddrinfo" and arguments[:2] == ("127.0.0.1", url.port):
        return
    elif event not in {
        "socket.connect",
        "socket.getaddrinfo",
        "socket.bind",
        "socket.sendto",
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
        return
    attempts.append(event)
    raise RuntimeError("This consumer permits only its explicit loopback server.")


sys.addaudithook(audit)
import httpx  # noqa: E402 - install the offline boundary before transport imports
from workflow_studio_sdk import Client  # noqa: E402

with httpx.Client(base_url=address, timeout=15, trust_env=False) as transport:
    client = Client(transport)
    draft = next(d for d in client.workflows() if d["spec"]["id"] == "service-brief")
    release = client.publish("service-brief", draft["revision"])
    accepted = client.submit_run(
        release["id"], {"case_id": "CASE-1042"}, "installed-python-durable"
    )
    run = client.wait_for_run(accepted.id)
    assert run.result is not None and run.status == "completed"
    saved = client.get_evidence(run.id, run.result.receipt_id)
    model = client.get_evidence(run.id, saved.lineage["summary"].receipt_id)
    source = client.get_evidence(run.id, model.lineage["description"].receipt_id)
    assert source.operation_id == "case.lookup.v1"
    assert client.submit_run(release["id"], run.inputs, "installed-python-durable").id == run.id
    stale = client.submit_run(release["id"], {"case_id": "CASE-STALE"}, "installed-python-stale")
    blocked = client.wait_for_run(stale.id)
    assert blocked.status == "blocked" and blocked.reason.code == "stale_source"
    assert blocked.result is None
assert not attempts
print(
    json.dumps(
        {
            "mode": "synthetic/loopback",
            "run_id": run.id,
            "run": run.status,
            "receipt_trace": [saved.id, model.id, source.id],
            "request_replay": True,
            "blocked_run_id": blocked.id,
            "blocked_reason": blocked.reason.code,
            "forbidden_attempts": len(attempts),
            "loopback_connects": len(connects),
        },
        indent=2,
    )
)
