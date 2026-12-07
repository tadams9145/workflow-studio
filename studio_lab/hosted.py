"""Hosted entry point: `python -m studio_lab.hosted`.

One process serves the UI and API at one origin, with one worker thread joined on shutdown.
Configuration comes only from environment variables; defaults match the local Studio.
`python -m studio_lab.server` is unchanged and remains the local entry point.
"""

import ipaddress
import mimetypes
import os
import re
import sqlite3
import sys
import tempfile
import threading
from collections.abc import AsyncIterator, Mapping
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import entra
from .api import create_app
from .contracts import Denied
from .demo_identities import seed_demo
from .model_adapter import from_setting
from .row_auth import disposable_store_key
from .runtime import DatabaseInUse, Studio
from .type_packs import PackFault, validate

_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)


class HostedConfigError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class HostedConfig:
    sign_in_mode: Literal["local", "entra"]
    listen_host: str
    port: int
    allowed_hosts: tuple[str, ...]
    public_origin: str
    database: Path | None
    model_adapter: str

    @property
    def secure_cookies(self) -> bool:
        return self.public_origin.startswith("https://")

    def boundary(self) -> entra.Boundary:
        return entra.Boundary(
            sign_in_mode=self.sign_in_mode,
            public_origin=self.public_origin,
            allowed_hosts=self.allowed_hosts,
            secure_cookies=self.secure_cookies,
        )


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _public_origin(value: str, mode: str) -> tuple[str, str]:
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        port = -1
    if (
        parts.scheme not in (("https",) if mode == "entra" else ("http", "https"))
        or not parts.hostname
        or port == -1
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise HostedConfigError(
            "public_base_url_required",
            "Set STUDIO_PUBLIC_BASE_URL to the studio's https origin with no path.",
        )
    netloc = parts.hostname + (f":{port}" if port is not None else "")
    return f"{parts.scheme}://{netloc}", parts.hostname


def load_config(environ: Mapping[str, str]) -> HostedConfig:
    mode = environ.get("STUDIO_SIGN_IN_MODE") or "local"
    if mode not in ("local", "entra"):
        raise HostedConfigError(
            "invalid_sign_in_mode", "Set STUDIO_SIGN_IN_MODE to local or entra."
        )
    host = environ.get("STUDIO_LISTEN_HOST") or "127.0.0.1"
    raw_port = environ.get("STUDIO_PORT") or "8787"
    if not re.fullmatch(r"[0-9]{4,5}", raw_port) or not 1024 <= int(raw_port) <= 65535:
        raise HostedConfigError("invalid_port", "Choose a port between 1024 and 65535.")
    port = int(raw_port)
    if mode == "local" and not _loopback(host):
        raise HostedConfigError(
            "local_requires_loopback",
            "Local sign-in listens only on this machine. Use entra sign-in to listen elsewhere.",
        )
    if mode == "local" and "STUDIO_PUBLIC_BASE_URL" not in environ:
        public = f"http://127.0.0.1:{port}"
    else:
        public = environ.get("STUDIO_PUBLIC_BASE_URL", "")
    origin, public_host = _public_origin(public, mode)
    listed = environ.get("STUDIO_ALLOWED_HOSTS")
    allowed: tuple[str, ...]
    if listed is None:
        allowed = ("127.0.0.1", "localhost") if mode == "local" else (public_host,)
    else:
        allowed = tuple(dict.fromkeys(h.strip().lower() for h in listed.split(",") if h.strip()))
        if not allowed or not all(_HOST.fullmatch(h) for h in allowed):
            raise HostedConfigError(
                "invalid_allowed_hosts", "List exact host names in STUDIO_ALLOWED_HOSTS."
            )
    if public_host not in allowed:
        raise HostedConfigError(
            "public_host_not_allowed", "Include the public base URL's host in the allowed hosts."
        )
    adapter = environ.get("STUDIO_MODEL_ADAPTER") or "scripted"
    try:
        from_setting(adapter)
    except ValueError:
        raise HostedConfigError(
            "model_adapter_unavailable", "Set STUDIO_MODEL_ADAPTER to a configured adapter."
        ) from None
    database = environ.get("STUDIO_DATABASE")
    return HostedConfig(
        sign_in_mode=mode,  # type: ignore[arg-type]
        listen_host=host,
        port=port,
        allowed_hosts=allowed,
        public_origin=origin,
        database=Path(database) if database else None,
        model_adapter=adapter,
    )


def create_hosted_app(
    config: HostedConfig, service: Studio, *, ui_directory: Path, worker: bool = True
) -> FastAPI:
    """Seed the approved synthetic parts, then serve the API, UI and health route."""
    dist = ui_directory.resolve()
    if not (dist / "index.html").is_file():
        raise HostedConfigError("ui_unavailable", "Build the Studio UI before starting.")
    # Approved demo operations and role grants only; nothing is drafted or published.
    seed_demo(service, entra.TEAM)
    app = create_app(service, boundary=config.boundary())

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> Response:
        return Response(status_code=200)

    # Last route: unknown API paths, and any method but GET, are absent rather than 405.
    @app.api_route(
        "/{asset:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    def ui(asset: str, request: Request) -> Response:
        if request.method != "GET" or asset == "api" or asset.startswith("api/"):
            raise Denied("unavailable", "This route is not available.", 404)
        path = (dist / asset).resolve()
        if not path.is_relative_to(dist):
            raise Denied("unavailable", "This route is not available.", 403)
        if not path.is_file():
            path = dist / "index.html"
        return Response(
            path.read_bytes(),
            media_type=mimetypes.guess_type(path)[0] or "application/octet-stream",
            headers={"Content-Security-Policy": _CSP},
        )

    if worker:
        stopping = threading.Event()

        def work() -> None:
            while not stopping.is_set():
                try:
                    if not service.work_next():
                        stopping.wait(0.2)
                except Exception:
                    print(
                        "Worker stopped after an integrity failure. Inspect the run history.",
                        flush=True,
                    )
                    return

        @asynccontextmanager
        async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
            thread = threading.Thread(target=work, name="eva-hosted-worker")
            thread.start()
            try:
                yield
            finally:
                stopping.set()
                thread.join()

        app.router.lifespan_context = lifespan
    return app


def main() -> None:
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    try:
        # Before any workspace is opened, so a faulty pack is never reported as the store's.
        validate()
    except PackFault as fault:
        sys.exit(f"type_pack_invalid: {fault}")
    try:
        config = load_config(os.environ)
    except HostedConfigError as error:
        sys.exit(f"{error.code}: {error.message}")
    import uvicorn  # Optional hosted dependency; the local Studio does not need it.

    ui = Path(
        os.environ.get("STUDIO_UI_DIRECTORY")
        or Path(__file__).resolve().parents[1] / "studio-ui/dist"
    )
    with ExitStack() as stack:
        temporary = stack.enter_context(tempfile.TemporaryDirectory(prefix="eva-hosted-"))
        path = config.database or Path(temporary) / "studio.sqlite"
        try:
            service = Studio(
                path,
                key_provider=disposable_store_key() if config.database is None else None,
                model_adapter=from_setting(config.model_adapter),
            )
        except DatabaseInUse:
            sys.exit("database_in_use: Choose an unused database file.")
        except PackFault as fault:
            sys.exit(f"type_pack_invalid: {fault}")
        except (sqlite3.Error, ValueError):
            sys.exit("database_unavailable: Check STUDIO_DATABASE and the store integrity key.")
        stack.callback(service.close)
        try:
            app = create_hosted_app(config, service, ui_directory=ui)
        except HostedConfigError as error:
            sys.exit(f"{error.code}: {error.message}")
        print(
            f"Workflow Studio: {config.public_origin} · {config.sign_in_mode} sign-in · "
            "synthetic data only",
            flush=True,
        )
        uvicorn.run(
            app,
            host=config.listen_host,
            port=config.port,
            workers=1,
            proxy_headers=False,
            server_header=False,
            access_log=False,
        )


if __name__ == "__main__":
    main()
