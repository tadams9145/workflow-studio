#!/usr/bin/env python3
"""Show, with a local HTTP client, the requests that Studio's probes would transmit.

Not a hosted check. A local stand-in server on 127.0.0.1:8819 answers by lane 7F's contract
(06-SPECS.md section 6; f4bcbc0): plain `/healthz` is liveness, `/healthz?probe=ready` is
readiness, GET and HEAD, empty body, no credential. The script reads the probe paths out of
deploy/platform/modules/studio-app.bicep, sends each as GET and HEAD with the template's Host
header, and compares the request line and headers the server received, byte for byte, with what
the template says. It proves that the path and query are what the template says and are not
altered by a standard client. It does NOT prove that the container platform sends the query
unchanged (POINTS-TO-CHECK.md, "Points this lane added"), nor that the real application answers
as the stand-in does. The server is stopped before the script ends.

Run by hand, outside pytest: the test suite's no-socket guard refuses every socket.
    python3 deploy/platform/verify_probe_requests.py
"""

from __future__ import annotations

import http.client
import http.server
import re
import sys
import threading
from pathlib import Path

HOST, PORT = "127.0.0.1", 8819
TEMPLATE = Path(__file__).resolve().parent / "modules" / "studio-app.bicep"
PUBLIC_HOST = "studio.example.invalid"  # the Host header value the application checks; synthetic


def _default(text: str, name: str) -> str:
    match = re.search(rf"^param {name} string = '([^']*)'$", text, re.MULTILINE)
    if not match:
        raise SystemExit(f"{name} has no string default in the template")
    return match.group(1)


def probe_paths(template: Path = TEMPLATE) -> dict[str, str]:
    text = template.read_text(encoding="utf-8")
    return {
        "liveness": _default(text, "livenessPath"),
        "readiness": _default(text, "readinessPath"),
    }


def host_header_name(template: Path = TEMPLATE) -> str:
    match = re.search(
        r"var hostHeader = \[\s*\{ name: '([^']+)', value: publicHost \}",
        template.read_text(encoding="utf-8"),
    )
    if not match:
        raise SystemExit("the template sets no Host header on its probes")
    return match.group(1)


class Stand_in(http.server.BaseHTTPRequestHandler):
    seen: list[tuple[str, str, str, dict[str, str]]] = []
    ready = True

    def _answer(self, method: str) -> None:
        headers = {key.lower(): value for key, value in self.headers.items()}
        type(self).seen.append((method, self.requestline, self.path, headers))
        target = self.path.split("?", 1)
        query = target[1] if len(target) == 2 else None
        if target[0] != "/healthz":
            status = 404
        elif query is None:
            status = 200
        elif query == "probe=ready":
            status = 200 if type(self).ready else 503
        else:
            status = 404
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        self._answer("GET")

    def do_HEAD(self) -> None:
        self._answer("HEAD")

    def log_message(self, *args: object) -> None:
        pass


def main() -> int:
    paths = probe_paths()
    host_name = host_header_name()
    expected = {"liveness": "/healthz", "readiness": "/healthz?probe=ready"}
    failures: list[str] = []
    server = http.server.ThreadingHTTPServer((HOST, PORT), Stand_in)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for kind, path in paths.items():
            for method in ("GET", "HEAD"):
                for ready in (True, False):
                    if kind == "liveness" and not ready:
                        continue
                    Stand_in.ready = ready
                    Stand_in.seen.clear()
                    connection = http.client.HTTPConnection(HOST, PORT, timeout=10)
                    connection.request(method, path, headers={host_name: PUBLIC_HOST})
                    response = connection.getresponse()
                    body = response.read()
                    connection.close()
                    ((seen_method, line, target, headers),) = Stand_in.seen
                    want_status = 200 if kind == "liveness" or ready else 503
                    checks = {
                        "request target unchanged": target == path == expected[kind],
                        "request line": line == f"{method} {path} HTTP/1.1",
                        "host header": headers.get("host") == PUBLIC_HOST,
                        "no credential sent": "authorization" not in headers
                        and "cookie" not in headers,
                        "status": response.status == want_status,
                        "empty body": body == b"",
                    }
                    bad = [name for name, ok in checks.items() if not ok]
                    state = "ready" if ready else "not ready"
                    print(
                        f"{'ok  ' if not bad else 'FAIL'} {method:4} {line.split(' ')[1]:22} stand-in {state:9} -> {response.status}"
                    )
                    failures += [f"{kind} {method} {state}: {name}" for name in bad]
        # A plain probe is never mistaken for readiness, and a stranger's query is refused.
        for path, want in (("/healthz?probe=other", 404), ("/healthz?probe=", 404)):
            connection = http.client.HTTPConnection(HOST, PORT, timeout=10)
            connection.request("GET", path, headers={host_name: PUBLIC_HOST})
            got = connection.getresponse().status
            connection.close()
            print(
                f"{'ok  ' if got == want else 'FAIL'} GET  {path:22} stand-in            -> {got}"
            )
            if got != want:
                failures.append(f"{path}: {got}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    print("stand-in stopped; port", PORT, "closed" if not _listening() else "STILL OPEN")
    for failure in failures:
        print("FAIL:", failure)
    return 1 if failures or _listening() else 0


def _listening() -> bool:
    import socket

    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex((HOST, PORT)) == 0


if __name__ == "__main__":
    sys.exit(main())
