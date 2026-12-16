"""Foreground loopback host for the synthetic Finance Desk; Ctrl-C closes it."""

import argparse
import importlib.util
import json
import os
import sys
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal

from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from finance_desk.app import create_app
from workflow_studio_sdk import Client, ReleaseContract, generate_client


def load_application(
    root: Path,
    generated: Path,
    database: Path,
    origin: str,
    *,
    client_factory: Callable[[], Client] | None = None,
    workspace_mode: Literal["legacy", "business"] = "legacy",
    adopt_release: bool = False,
    acknowledge_behavior_change: bool = False,
) -> Any:
    contract = ReleaseContract.load((generated / "release.contract.json").read_text())
    module_path = generated / "workflow.py"
    source = module_path.read_bytes()
    if source != generate_client(contract, "python").encode("utf-8"):
        raise ValueError("Generated client does not match its immutable release contract.")
    spec = importlib.util.spec_from_file_location("finance_generated_workflow", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    # Execute the exact validated bytes; an old timestamp-compatible .pyc is not trusted.
    exec(compile(source, str(module_path), "exec"), vars(module))
    app = create_app(
        client_factory=client_factory or (lambda: Client.loopback(origin)),
        bind_workflow=module.bind,
        release_contract=contract,
        queue_records=json.loads((root / "queue.json").read_text()),
        db_path=database,
        workspace_mode=workspace_mode,
        adopt_release=adopt_release,
        acknowledge_behavior_change=acknowledge_behavior_change,
    )
    app.mount("/", StaticFiles(directory=root / "frontend", html=True), name="frontend")
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--studio-origin", required=True)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--generated", type=Path)
    parser.add_argument("--port", type=int, default=8844)
    parser.add_argument("--workspace-mode", choices=["legacy", "business"], default="legacy")
    parser.add_argument("--adopt-release", action="store_true")
    parser.add_argument("--acknowledge-behavior-change", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Use a verified unused loopback port between 1024 and 65535.")
    root = Path(__file__).resolve().parent
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args: object) -> None:
            pass

        def handle_request(self) -> None:
            host = self.headers.get("Host", "")
            if host not in (f"127.0.0.1:{args.port}", f"localhost:{args.port}"):
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400)
                return
            if length < 0 or length > 65536 or self.headers.get("Transfer-Encoding"):
                self.send_error(413)
                return
            # Each request has its own HTTP cookie jar. The outer context owns lifespan.
            client = TestClient(app, base_url=f"http://{host}", raise_server_exceptions=False)
            try:
                response = client.request(
                    self.command,
                    self.path,
                    content=self.rfile.read(length),
                    headers=dict(self.headers),
                    follow_redirects=False,
                )
            finally:
                client.close()
            self.send_response(response.status_code)
            for key, value in response.headers.multi_items():
                if key.lower() not in {
                    "transfer-encoding",
                    "content-length",
                    "content-security-policy",
                }:
                    self.send_header(key, value)
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = handle_request
        do_POST = handle_request
        do_PUT = handle_request
        do_DELETE = handle_request

    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler, bind_and_activate=False) as server:
        # Reserve the port before any durable adoption; an occupied port must not mutate the Desk.
        server.server_bind()
        mode: dict[str, Any] = (
            {"workspace_mode": "business"} if args.workspace_mode == "business" else {}
        )
        app = load_application(
            root,
            args.generated or root / "generated",
            args.database,
            args.studio_origin,
            **mode,
            adopt_release=args.adopt_release,
            acknowledge_behavior_change=args.acknowledge_behavior_change,
        )
        with TestClient(app):
            server.server_activate()
            print(
                f"Synthetic Finance Desk: http://127.0.0.1:{args.port} — Ctrl-C to stop", flush=True
            )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
