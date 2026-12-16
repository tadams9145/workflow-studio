"""Foreground loopback-only static/API server. Stops normally on Ctrl-C."""

import argparse
import json
import mimetypes
import os
import re
import secrets
import tempfile
from contextlib import ExitStack
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

from fastapi.responses import Response
from fastapi.testclient import TestClient
from workflow_studio_sdk import WorkflowBundle

from .api import create_app
from .api_limits import ApiLimits
from .broker.attachments import AttachmentBroker, ScriptedAttachmentModel
from .broker.source_http import HttpContractSource
from .contracts import Denied
from .demo_identities import STUDIO_PERMISSIONS, seed_demo, seed_local_roles
from .health import WorkerWatch
from .interfaces.limits import LIMITS, LimitSettingError, read_limits
from .model_adapter import from_setting
from .model_adapter import setting as model_setting
from .profiles import ProfileError, read_profile
from .row_auth import as_ring, disposable_store_key, environment_key
from .runtime import DatabaseInUse, Studio
from .store import SQLiteStore, StoreError
from .store.postgres import StoreUnavailable
from .store.sqlite_anchors import anchor_files
from .strict_json import _body_limit
from .type_packs import PackFault, format_pack_fault, validate
from .worker import supervised_worker


class DevServerError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _BodyError(Exception):
    def __init__(self, status: int):
        self.status = status


class _Body(Protocol):
    """What the request reader uses of the handler's input stream."""

    def read(self, size: int = -1, /) -> bytes: ...

    def readline(self, size: int = -1, /) -> bytes: ...


# The interface build of the checkout this module is in, which a local Studio serves when no
# other is named: this file is packages/workflow-studio-server/src/workflow_studio_server/.
CHECKOUT_UI = Path(__file__).resolve().parents[4] / "studio-ui/dist"


def _read_exact(stream: _Body, body: bytearray, size: int) -> None:
    left = size
    while left:
        chunk = stream.read(min(left, 65536))
        if not chunk:
            raise _BodyError(400)
        body.extend(chunk)
        left -= len(chunk)


def _request_body(stream: _Body, lengths: list[str], transfer: list[str], limit: int) -> bytes:
    body = bytearray()
    if not transfer:
        if not lengths:
            return b""
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0].strip(" \t")):
            raise _BodyError(400)
        digits = lengths[0].strip(" \t").lstrip("0") or "0"
        if len(digits) > len(str(limit)) or int(digits) > limit:
            raise _BodyError(413)
        _read_exact(stream, body, int(digits))
        return bytes(body)

    if lengths or len(transfer) != 1 or transfer[0].strip(" \t").lower() != "chunked":
        raise _BodyError(400)
    while True:
        # Each frame declares only a hexadecimal length. Loopback clients
        # send JSON without chunk extensions or trailer fields.
        frame = stream.readline(1025)
        if len(frame) > 1024 or not re.fullmatch(rb"[0-9a-fA-F]+\r\n", frame):
            raise _BodyError(400)
        length = int(frame[:-2], 16)
        if length + len(body) > limit:
            raise _BodyError(413)
        _read_exact(stream, body, length)
        if stream.read(2) != b"\r\n":
            raise _BodyError(400)
        if not length:
            return bytes(body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--database", type=Path)
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Seed the local roles and approved synthetic operations.",
    )
    parser.add_argument(
        "--review-fixtures",
        action="store_true",
        help="Enable synthetic identity access codes and the separate review example.",
    )
    parser.add_argument(
        "--no-worker",
        action="store_true",
        help="Keep submissions queued for a later foreground worker session.",
    )
    parser.add_argument("--ui-directory", type=Path, help="Serve a separate local UI build.")
    parser.add_argument(
        "--pricing-source-endpoint",
        help="Use a synthetic pricing mock at a loopback HTTP address.",
    )
    args = parser.parse_args()
    try:
        attachment_broker = None
        if args.pricing_source_endpoint is not None:
            try:
                endpoint = urlsplit(args.pricing_source_endpoint)
                if endpoint.scheme != "http" or endpoint.hostname != "127.0.0.1":
                    raise ValueError("loopback required")
                source = HttpContractSource(args.pricing_source_endpoint, "synthetic")
            except ValueError:
                parser.error("Use a synthetic pricing mock at an http://127.0.0.1 address.")
            attachment_broker = AttachmentBroker(source, ScriptedAttachmentModel())
        run_server(
            args.port,
            args.ui_directory or CHECKOUT_UI,
            args.database,
            review_fixtures=args.review_fixtures,
            demo=args.demo,
            no_worker=args.no_worker,
            attachment_broker=attachment_broker,
        )
    except DevServerError as error:
        parser.error(error.message)


def run_server(
    port: int,
    ui_directory: Path,
    database: Path | None,
    *,
    review_fixtures: bool = False,
    demo: bool = False,
    no_worker: bool = False,
    new_database: bool = False,
    bundle: WorkflowBundle | None = None,
    attachment_broker: AttachmentBroker | None = None,
) -> None:
    try:
        profile = read_profile(os.environ, "STUDIO_PROFILE")
    except ProfileError as error:
        raise DevServerError("invalid_profile_setting", str(error)) from None
    if profile == "production":
        raise DevServerError(
            "local_server_disabled", "STUDIO_PROFILE must be development to start the local server."
        )
    if not 1024 <= port <= 65535:
        raise DevServerError("invalid_port", "Choose a port between 1024 and 65535.")
    try:
        # Before the port is bound or any workspace file is created or opened.
        validate()
    except PackFault as fault:
        raise DevServerError("type_pack_invalid", format_pack_fault(fault)) from None
    try:
        adapter = from_setting(model_setting(os.environ), os.environ)
    except ValueError as error:
        raise DevServerError("model_adapter_unavailable", str(error)) from None
    try:
        # The broker's and its client's configured ceilings, checked before anything opens.
        read_limits(os.environ, "broker")
        read_limits(os.environ, "broker_client")
    except LimitSettingError as error:
        raise DevServerError("invalid_limit", str(error)) from None
    dist = ui_directory.resolve()
    if not (dist / "index.html").is_file():
        raise DevServerError("ui_unavailable", "Pass a local Studio UI build.")
    if new_database and database is not None:
        related = tuple(
            database.with_name(database.name + suffix)
            for suffix in ("", ".lock", "-wal", "-shm", "-journal")
        ) + anchor_files(database)
        if any(path.exists() or path.is_symlink() for path in related):
            raise DevServerError(
                "database_exists", "Choose a new database file or omit --database."
            )

    try:
        limits = ApiLimits(os.environ)
    except LimitSettingError as error:
        raise DevServerError("invalid_limits", str(error)) from None
    body_limit = limits.values["request_body_bytes"]

    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args: object) -> None:
            pass

        def handle_request(self) -> None:
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.send_error(403)
                return
            route_path = unquote(urlsplit(self.path).path)
            try:
                raw = _request_body(
                    self.rfile,
                    self.headers.get_all("Content-Length", []),
                    self.headers.get_all("Transfer-Encoding", []),
                    _body_limit(route_path, self.command, body_limit),
                )
            except _BodyError as error:
                if error.status == 413:
                    body = json.dumps(
                        {
                            "code": LIMITS["request_body_bytes"].code,
                            "message": "The request is too large.",
                        }
                    ).encode()
                    self.send_response(413)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(error.status)
                return
            if self.path.startswith("/api/"):
                # A transport per request avoids cross-browser cookie sharing.
                with TestClient(
                    app, base_url=f"http://{self.headers['Host']}", raise_server_exceptions=False
                ) as client:
                    response = client.request(
                        self.command,
                        self.path,
                        content=raw,
                        headers={
                            key: value
                            for key, value in self.headers.items()
                            if key.lower() not in {"content-length", "transfer-encoding"}
                        },
                        follow_redirects=False,
                    )
                self.send_response(response.status_code)
                for key, value in response.headers.multi_items():
                    if key.lower() not in ("content-length", "transfer-encoding"):
                        self.send_header(key, value)
                body = response.content
            elif self.command == "GET":
                path = (dist / unquote(urlsplit(self.path).path).lstrip("/")).resolve()
                if not path.is_relative_to(dist):
                    self.send_error(403)
                    return
                if not path.is_file():
                    path = dist / "index.html"
                body = path.read_bytes()
                self.send_response(200)
                if path == dist / "index.html":
                    cookies = SimpleCookie()
                    try:
                        cookies.load(self.headers.get("Cookie", ""))
                    except CookieError:
                        cookies.clear()
                    current = cookies.get("studio_session")
                    page = Response()
                    app.state.sessions.open_canvas(page, current.value if current else None)
                    if cookie := page.headers.get("set-cookie"):
                        self.send_header("Set-Cookie", cookie)
                self.send_header(
                    "Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream"
                )
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                )
            else:
                self.send_error(405)
                return
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = handle_request
        do_POST = handle_request
        do_PUT = handle_request
        do_DELETE = handle_request

    with ExitStack() as stack:
        temporary = stack.enter_context(tempfile.TemporaryDirectory(prefix="workflow-studio-"))
        service: Studio | None = None
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler, bind_and_activate=False)
            # A page reads several records at once, each on its own connection. The default
            # backlog of five refuses the rest of such a burst while handlers are busy.
            server.request_queue_size = 128
        except OSError:
            raise DevServerError("port_unavailable", "Choose an unused loopback port.") from None

        def close_workspace() -> None:
            server.server_close()
            if service is not None:
                service.close()

        stack.callback(close_workspace)
        try:
            server.server_bind()
        except OSError:
            raise DevServerError("port_unavailable", "Choose an unused loopback port.") from None

        path = database or Path(temporary) / "studio.sqlite"
        if new_database and database is not None:
            try:
                with path.open("xb"):
                    pass
            except FileExistsError:
                raise DevServerError(
                    "database_exists", "Choose a new database file or omit --database."
                ) from None
        try:
            validate()
            key_provider = disposable_store_key() if new_database and database is None else None
            key = (key_provider or environment_key)()
            # A local rehearsal may name a PostgreSQL database; without --database the
            # setting chooses the store, and SQLite stays the default. Its audit anchors
            # are a local journal in this server's temporary folder.
            url = os.environ.get("STUDIO_DATABASE_URL", "")
            store: Any
            if database is None and url.startswith(("postgresql://", "postgres://")):
                from .store.postgres import PostgresStore

                store = PostgresStore(
                    url, key=as_ring(key), anchor_file=Path(temporary) / "anchors.sqlite"
                )
            else:
                store = SQLiteStore(path, key=as_ring(key))
            active_service = Studio(store, key_provider=lambda: key, model_adapter=adapter)
        except DatabaseInUse:
            raise DevServerError("database_in_use", "Choose an unused database file.") from None
        except StoreUnavailable as error:
            raise DevServerError("database_unavailable", str(error)) from None
        except StoreError:
            raise DevServerError(
                "database_unavailable", "Choose a writable path for a new Studio database."
            ) from None
        service = active_service

        access = None
        if demo or review_fixtures:
            healthy = service.audit_chain.status("lab") == "ok"
            if healthy and demo:
                from . import scope_grants

                seed_demo(service, "lab")
                scope_grants.seed_local_records(
                    service, "lab", "release-owner", ("requester", "reviewer", "developer")
                )
            elif healthy:
                seed_local_roles(service, "lab")
            if review_fixtures and bundle is None:
                from .fixtures import review_template

                spec = review_template()
                if service.get("draft", spec.id, "lab", required=False) is None:
                    service.save("lab", spec, 0, surface="canvas")
            access = {
                secrets.token_urlsafe(24): ("lab", subject)
                for subject in (
                    STUDIO_PERMISSIONS
                    if demo
                    else ("author", "observer", "supervisor", *STUDIO_PERMISSIONS)
                )
            }
        if bundle is not None:
            try:
                service.import_workflow("lab", bundle.dumps(), logic=bundle.version == 2)
            except Denied:
                raise DevServerError(
                    "bundle_import_failed",
                    "Check for a bundle workflow or operation ID that conflicts with the local fixtures.",
                ) from None
        app = create_app(
            service, fixture_access=access, attachment_broker=attachment_broker, limits=limits
        )

        stack.enter_context(service.audit_chain.maintenance())
        server.server_activate()
        server.daemon_threads = True
        if not no_worker:
            stack.enter_context(supervised_worker(service, WorkerWatch(service.telemetry)))
        # The product's name as people read it. The Finance desk launcher waits for this line.
        print(
            f"Workflow Studio: http://127.0.0.1:{port} · synthetic data only · Ctrl-C to stop",
            flush=True,
        )
        if access:
            for code, (_, subject) in access.items():
                print(f"Synthetic {subject} access code (this process only): {code}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
