"""Hosted entry point: `python -m workflow_studio_server.hosted`.

One process serves the UI and API at one origin, with one worker thread joined on shutdown.
Configuration comes only from environment variables; defaults match the local Studio.
`python -m workflow_studio_server.server` is unchanged and remains the local entry point.
"""

import html
import ipaddress
import json
import mimetypes
import os
import re
import signal
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import content_access, entra, entra_token, shipped_parts
from .api import create_app
from .broker import remote as broker_remote
from .broker.attachments import AttachmentBroker
from .contracts import Denied
from .health import Health, WorkerWatch
from .interfaces.limits import LimitSettingError, read_limits
from .model_adapter import AdapterSettingError, from_setting
from .model_adapter import setting as model_setting
from .profiles import Profile, ProfileError, load_studio_profile
from .route_rights import declare
from .row_auth import as_ring, disposable_store_key, environment_key
from .runtime import DatabaseInUse, Studio, WorkflowRuntime
from .standby import refuse_writes_on_standby
from .store import IDENTITY, SQLiteStore, StoreError
from .store.audit import AnchorConflict, AnchorStream
from .store.entra import database_tokens, platform_fetch
from .store.monitor_anchors import open_anchors as open_monitor_anchors
from .store.postgres import StoreUnavailable
from .telemetry import AccessLog, Telemetry
from .type_packs import PackFault, format_pack_fault, validate
from .worker import worker_lifespan

_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)
# In token mode the interface also talks to the sign-in service, and the policy goes on every
# response, not only on the interface's files (06-SPECS 3.2; SE-14).
SIGN_IN_SERVICE = "https://login.microsoftonline.com"
_TOKEN_CSP = _CSP.replace("connect-src 'self'", f"connect-src 'self' {SIGN_IN_SERVICE}")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_AUDIENCE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|api://[A-Za-z0-9._/-]{1,200}"
)
_SCOPE = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,63}")
MODES = ("local", "entra", "entra-token")

# Opens the independent audit anchor stream for one database: ``(settings, store ID)``. Before
# it returns, it validates its settings, proves it can write and read back, and binds to that
# store ID, raising ``AnchorConflict`` if the stream already holds another database's anchors.
# After start the audit chain's own checks against the stream apply as for any stream.
AnchorFactory = Callable[[Mapping[str, str], str], AnchorStream]


@dataclass(frozen=True)
class ProductionComponents:
    """The hosted components a build provides; ``None`` means this build has none.

    A production start needs each one to exist and initialize. Nothing synthetic stands in for
    a missing one, and other profiles opt in with explicit monitoring settings.
    """

    # The audit anchor stream in the monitoring service: anchors sent there and read back with
    # the service's managed identity, outside the database (06-SPECS 5 items 4 to 6; C-11,
    # C-21). A local journal is not independent of the container and never stands in for it.
    anchors: AnchorFactory | None = None


BUILT = ProductionComponents(anchors=open_monitor_anchors)


class HostedConfigError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TokenSettings:
    """`entra-token` mode's registration settings. Their values are never printed."""

    tenant_id: str
    api_audience: str
    api_scope: str
    spa_client_id: str
    allow_role_applications: bool

    def validation(self) -> entra_token.Settings:
        return entra_token.Settings(self.tenant_id, self.api_audience, self.api_scope)

    def page_settings(self) -> dict[str, str]:
        """What the interface needs to start the code flow. Identifiers only, never a secret."""
        audience = self.api_audience
        uri = audience if audience.startswith("api://") else f"api://{audience}"
        return {
            "mode": "entra-token",
            "authority": f"{SIGN_IN_SERVICE}/{self.tenant_id}",
            "clientId": self.spa_client_id,
            "scope": f"{uri}/{self.api_scope}",
        }


@dataclass(frozen=True)
class HostedConfig:
    sign_in_mode: Literal["local", "entra", "entra-token"]
    listen_host: str
    port: int
    allowed_hosts: tuple[str, ...]
    public_origin: str
    database: Path | None
    model_adapter: str
    token: TokenSettings | None = None
    telemetry: Literal["off", "azure-monitor"] = "off"
    # The periods of the daily retention task (DA-04). None set: nothing is deleted.
    retention: content_access.RetentionPolicy = field(
        default_factory=content_access.RetentionPolicy
    )
    # A PostgreSQL store's address; None keeps the SQLite store at ``database``.
    database_url: str | None = None
    # How the PostgreSQL store signs in: none, or the managed identity's Entra token.
    database_auth: Literal["none", "entra"] = "none"
    # The local audit anchor journal for a PostgreSQL store, in development and test only.
    # Production anchors go to the monitoring service (06-SPECS 5 item 4).
    audit_anchor_file: Path | None = None
    # ``STUDIO_PROFILE``: what the API, activation and the store are started for (06-SPECS 11).
    profile: Profile = "development"
    # Hosted PostgreSQL can use the monitoring service's anchor stream, opened when the store is.
    production_anchors: AnchorFactory | None = None
    # ``STUDIO_BROKER`` as loaded: ``inprocess`` or the broker service's address.
    broker: str = "inprocess"
    # The pricing source version 2 reads and extracts from with token sign-in. None: its
    # routes refuse (lane 9B); there is no fixture form of it in a hosted studio.
    pricing_source: "PricingSource | None" = None

    @property
    def secure_cookies(self) -> bool:
        return self.public_origin.startswith("https://")

    def boundary(self, keys: entra_token.KeySource | None = None) -> entra.Boundary:
        if self.token is None:
            return entra.Boundary(
                sign_in_mode=self.sign_in_mode,
                public_origin=self.public_origin,
                allowed_hosts=self.allowed_hosts,
                secure_cookies=self.secure_cookies,
            )
        settings = self.token.validation()
        validator = entra_token.Validator(
            settings, entra_token.SigningKeys(keys or entra_token.published_keys(settings))
        )
        return entra.Boundary(
            sign_in_mode=self.sign_in_mode,
            public_origin=self.public_origin,
            allowed_hosts=self.allowed_hosts,
            secure_cookies=self.secure_cookies,
            validator=validator,
            allow_role_applications=self.token.allow_role_applications,
            content_security_policy=_TOKEN_CSP,
            spa_client_id=self.token.spa_client_id,
        )


# The interface build of the checkout this module is in, used when STUDIO_UI_DIRECTORY is unset:
# this file is packages/workflow-studio-server/src/workflow_studio_server/. Images set the setting.
CHECKOUT_UI = Path(__file__).resolve().parents[4] / "studio-ui/dist"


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
        parts.scheme not in (("http", "https") if mode == "local" else ("https",))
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


def _setting(environ: Mapping[str, str], name: str, pattern: "re.Pattern[str]") -> str:
    value = environ.get(name, "")
    if not pattern.fullmatch(value):
        # Name the setting, never its value.
        raise HostedConfigError("token_setting_required", f"Set {name} for entra-token sign-in.")
    return value


def _token_settings(environ: Mapping[str, str]) -> TokenSettings:
    allow = environ.get("STUDIO_ALLOW_ROLE_APPLICATIONS") or "false"
    if allow not in ("false", "true"):
        raise HostedConfigError(
            "invalid_role_applications", "Set STUDIO_ALLOW_ROLE_APPLICATIONS to false or true."
        )
    return TokenSettings(
        tenant_id=_setting(environ, "STUDIO_ENTRA_TENANT_ID", _UUID),
        api_audience=_setting(environ, "STUDIO_ENTRA_API_AUDIENCE", _AUDIENCE),
        api_scope=_setting(environ, "STUDIO_ENTRA_API_SCOPE", _SCOPE),
        spa_client_id=_setting(environ, "STUDIO_ENTRA_SPA_CLIENT_ID", _UUID),
        allow_role_applications=allow == "true",
    )


def load_config(
    environ: Mapping[str, str], components: ProductionComponents | None = None
) -> HostedConfig:
    # Read at each call, so the components this build registers are the ones in force.
    if components is None:
        components = BUILT
    # Lane 7C's own refusal names this setting more precisely than the profile check does.
    if (
        environ.get("STUDIO_ALLOW_ROLE_APPLICATIONS") == "true"
        and environ.get("STUDIO_PROFILE") == "production"
    ):
        raise HostedConfigError(
            "role_applications_refused",
            "The production profile refuses STUDIO_ALLOW_ROLE_APPLICATIONS.",
        )
    try:
        profile = load_studio_profile(environ)
    except ProfileError as error:
        raise HostedConfigError("invalid_profile_setting", str(error)) from None
    if profile == "production":
        _require_production_components(environ, components)
    telemetry = environ.get("STUDIO_TELEMETRY", "off")
    if telemetry not in ("off", "azure-monitor"):
        raise HostedConfigError(
            "invalid_telemetry", "Set STUDIO_TELEMETRY to off or azure-monitor."
        )
    mode = environ.get("STUDIO_SIGN_IN_MODE") or "local"
    if mode not in MODES:
        raise HostedConfigError(
            "invalid_sign_in_mode", "Set STUDIO_SIGN_IN_MODE to local, entra or entra-token."
        )
    if mode != "entra-token" and find_spec(".demo_identities", __package__) is None:
        raise HostedConfigError(
            "fixtures_unavailable", "This image requires STUDIO_SIGN_IN_MODE=entra-token."
        )
    host = environ.get("STUDIO_LISTEN_HOST") or "127.0.0.1"
    raw_port = environ.get("STUDIO_PORT") or "8787"
    if not re.fullmatch(r"[0-9]{4,5}", raw_port) or not 1024 <= int(raw_port) <= 65535:
        raise HostedConfigError("invalid_port", "Choose a port between 1024 and 65535.")
    port = int(raw_port)
    if mode == "local" and not _loopback(host):
        raise HostedConfigError(
            "local_requires_loopback",
            "Local sign-in listens only on this machine. Use Entra sign-in to listen elsewhere.",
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
    try:
        adapter = model_setting(environ)
        from_setting(adapter, environ)
    except AdapterSettingError as error:
        raise HostedConfigError("model_adapter_unavailable", str(error)) from None
    try:
        broker_remote.from_environment(environ)
    except ValueError as error:
        raise HostedConfigError("broker_unavailable", str(error)) from None
    _check_ceilings(environ)
    database, database_url = _database(environ)
    # The platform supplies the same independent anchor stream in hosted development
    # and test. Ordinary local runs keep their existing file-backed journal.
    monitor_fields = (
        "STUDIO_AUDIT_WORKSPACE_ID",
        "STUDIO_AUDIT_INGESTION_ENDPOINT",
        "STUDIO_AUDIT_DCR_ID",
    )
    monitor = any(name in environ for name in monitor_fields)
    if (
        profile != "production"
        and monitor
        and (
            not all(environ.get(name) for name in (*monitor_fields, "AZURE_CLIENT_ID"))
            or environ.get("STUDIO_AUDIT_ANCHOR_FILE")
            or not database_url
            or environ.get("STUDIO_DATABASE_AUTH") != "entra"
            or components.anchors is None
        )
    ):
        raise HostedConfigError(
            "invalid_anchor_settings",
            "Hosted audit anchors require all monitoring settings, a managed identity, "
            "Entra PostgreSQL and no local anchor file.",
        )
    try:
        retention = content_access.retention_policy(environ)
    except ValueError as error:
        raise HostedConfigError("invalid_retention", str(error)) from None
    if retention.any() and not content_access.writer_available():
        # Fail closed: without the audited writer nothing may be deleted (06-SPECS.md 14).
        raise HostedConfigError(
            "retention_unavailable",
            "This build cannot apply STUDIO_RETENTION_* settings. Unset them.",
        )
    return HostedConfig(
        sign_in_mode=mode,  # type: ignore[arg-type]
        listen_host=host,
        port=port,
        allowed_hosts=allowed,
        public_origin=origin,
        database=database,
        model_adapter=adapter,
        token=_token_settings(environ) if mode == "entra-token" else None,
        telemetry=telemetry,  # type: ignore[arg-type]
        retention=retention,
        database_url=database_url,
        database_auth=environ.get("STUDIO_DATABASE_AUTH", "none"),  # type: ignore[arg-type]
        audit_anchor_file=(
            Path(environ["STUDIO_AUDIT_ANCHOR_FILE"])
            if environ.get("STUDIO_AUDIT_ANCHOR_FILE")
            else None
        ),
        pricing_source=_pricing_source(environ, adapter),
        profile=profile,
        production_anchors=components.anchors if profile == "production" or monitor else None,
        broker=environ.get("STUDIO_BROKER") or "inprocess",
    )


def _require_production_components(
    environ: Mapping[str, str], components: ProductionComponents
) -> None:
    """Refuse a production start unless every production-only dependency can initialize.

    The settings were checked by ``load_studio_profile``. This checks what those settings
    depend on, before anything is opened, and names each missing part but never a value.
    """
    if environ.get("STUDIO_AUDIT_ANCHOR_FILE"):
        raise HostedConfigError(
            "invalid_profile_setting",
            "Unset STUDIO_AUDIT_ANCHOR_FILE in production: its anchors go to the monitoring "
            "service.",
        )
    missing = []
    if platform_fetch(environ) is None:
        # The database and the broker each sign in with the managed identity (C-05, C-06).
        missing.append(
            "the platform's managed identity endpoint (IDENTITY_ENDPOINT, IDENTITY_HEADER)"
        )
    audience = environ.get("STUDIO_BROKER_AUDIENCE", "")
    if not audience or not audience.isascii() or not audience.isprintable():
        missing.append("STUDIO_BROKER_AUDIENCE for the broker service")
    if components.anchors is None:
        missing.append("the audit anchor stream in the monitoring service, not in this build")
    if missing:
        raise HostedConfigError(
            "production_dependencies_unavailable",
            "This build cannot start production without " + "; ".join(missing) + ".",
        )


@dataclass(frozen=True)
class PricingSource:
    """``BROKER_SOURCE_PRICING_*``: the contract adapter's explicit address and the data the
    environment expects that source to hold (06-SPECS.md 1 and 7). Values are never printed."""

    url: str
    data: Literal["synthetic", "live"]


_PRICING = "BROKER_SOURCE_PRICING_"


def _pricing_source(environ: Mapping[str, str], model_adapter: str) -> PricingSource | None:
    """Read the pricing source's settings. Unset, there is none: version 2 refuses, closed."""
    adapter = environ.get(_PRICING + "ADAPTER")
    if adapter is None:
        stray = [name for name in ("URL", "DATA") if environ.get(_PRICING + name)]
        if stray:
            raise HostedConfigError(
                "pricing_source_invalid",
                f"Set {_PRICING}ADAPTER to http-contract, or unset {_PRICING}{stray[0]}.",
            )
        return None
    if adapter != "http-contract":
        # A hosted studio has no fixture pricing source to fall back on.
        raise HostedConfigError(
            "pricing_source_invalid", f"Set {_PRICING}ADAPTER to http-contract."
        )
    url, data = environ.get(_PRICING + "URL", ""), environ.get(_PRICING + "DATA", "")
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname == "127.0.0.1"
    if not (parts.scheme == "https" or local) or not parts.hostname or parts.username:
        raise HostedConfigError(
            "pricing_source_invalid",
            f"Set {_PRICING}URL to the source's https address, or a 127.0.0.1 one locally.",
        )
    if data not in ("synthetic", "live"):
        raise HostedConfigError(
            "pricing_source_invalid", f"Set {_PRICING}DATA to synthetic or live."
        )
    if (environ.get("STUDIO_BROKER") or "inprocess") != "inprocess":
        raise HostedConfigError(
            "pricing_source_invalid",
            "With STUDIO_BROKER set the pricing source is the broker service's, and its settings "
            f"and credential stay there: unset {_PRICING}ADAPTER here.",
        )
    if model_adapter == "gateway":
        raise HostedConfigError(
            "pricing_source_invalid",
            "Extraction through the model gateway is not built: use the none or scripted "
            "model adapter with a pricing source.",
        )
    return PricingSource(url, data)  # type: ignore[arg-type]


def _check_ceilings(environ: Mapping[str, str]) -> None:
    """Every configured broker ceiling is a whole number, and the attachment ones within
    06-SPECS.md 4.7's maxima. A setting is named; its value never is."""
    from .broker.attachments import AttachmentLimits

    try:
        read_limits(environ, "broker_client")
        ceilings = read_limits(environ, "broker")
    except LimitSettingError as error:
        raise HostedConfigError("invalid_limit", str(error)) from None
    try:
        AttachmentLimits(
            files=ceilings["attachments_per_request"],
            bytes_per_file=ceilings["attachment_bytes"],
        )
    except ValueError:
        raise HostedConfigError(
            "invalid_limit",
            "BROKER_LIMIT_ATTACHMENTS_PER_REQUEST and BROKER_LIMIT_ATTACHMENT_BYTES may lower "
            "the attachment limits, not raise them.",
        ) from None


def attachment_broker_for(
    config: HostedConfig, *, transport: Any = None, environ: Mapping[str, str] = os.environ
) -> AttachmentBroker | None:
    """Lane 9A's contract adapter at the configured address, checked for the data it expects,
    and lane 9I's attachment broker with the configured model: the scripted extraction model,
    or none (nothing is extracted). ``transport`` is for tests, which serve the source
    in-process."""
    if config.pricing_source is None:
        return None
    from .broker.attachments import AttachmentLimits, ScriptedAttachmentModel
    from .broker.core import RateWindow
    from .broker.rates import RateLimitedModel, RateLimitedSource
    from .broker.source_http import HttpContractSource

    # The broker's configured ceilings hold here too (06-SPECS.md 4.5): its per-minute rates,
    # and the attachment limits, which a setting may lower but never raise past 4.7's.
    ceilings = read_limits(environ, "broker")
    window = RateWindow(time.monotonic)
    source = RateLimitedSource(
        HttpContractSource(
            config.pricing_source.url,
            config.pricing_source.data,
            source="pricing",
            transport=transport,
        ),
        window,
        ceilings["source_reads_per_minute"],
    )
    model = (
        RateLimitedModel(ScriptedAttachmentModel(), window, ceilings["model_calls_per_minute"])
        if config.model_adapter == "scripted"
        else None
    )
    limits = AttachmentLimits(
        files=ceilings["attachments_per_request"],
        bytes_per_file=ceilings["attachment_bytes"],
    )
    return AttachmentBroker(source, model, limits=limits)


def serve(
    config: HostedConfig,
    service: Studio,
    *,
    ui_directory: Path,
    worker: bool = True,
    signing_keys: entra_token.KeySource | None = None,
    source_transport: Any = None,
    environ: Mapping[str, str] = os.environ,
    pricing_service: Any = None,
) -> FastAPI:
    """The app the hosted start-up serves: the Studio with its configured pricing source, or,
    with token sign-in and a broker service, pricing through that service.
    ``main`` calls it with the deployment's settings; tests hand it synthetic keys, an
    in-process source or an in-process broker service."""
    service_for_pricing = pricing_service or pricing_service_for(config, environ)
    return create_hosted_app(
        config,
        service,
        ui_directory=ui_directory,
        worker=worker,
        signing_keys=signing_keys,
        attachment_broker=(
            None
            if service_for_pricing is not None
            else attachment_broker_for(config, transport=source_transport)
        ),
        pricing_service=service_for_pricing,
    )


def _broker_environment(config: HostedConfig, environ: Mapping[str, str]) -> Mapping[str, str]:
    """The settings the broker client is built from: these, for the broker this configuration
    loaded and under its profile. A process environment that names another broker is refused,
    and the profile always comes from the configuration, never from the process."""
    if (environ.get("STUDIO_BROKER") or "inprocess") != config.broker:
        raise HostedConfigError(
            "broker_setting_changed",
            "STUDIO_BROKER changed after the settings were loaded. Restart the studio.",
        )
    return {**environ, "STUDIO_PROFILE": config.profile}


def pricing_service_for(config: HostedConfig, environ: Mapping[str, str]) -> Any:
    """The broker service pricing review version 2 runs through: with token sign-in and
    ``STUDIO_BROKER`` an address, ``broker.remote.RemoteBroker`` there; otherwise ``None``.
    Studio holds no pricing source then: ``load_config`` refuses ``BROKER_SOURCE_PRICING_*``."""
    if config.sign_in_mode != "entra-token" or config.broker == "inprocess":
        return None
    if config.pricing_source is not None:
        raise HostedConfigError(
            "pricing_source_invalid", "The broker service holds the pricing source."
        )
    try:
        return broker_remote.from_environment(_broker_environment(config, environ))
    except ValueError as error:
        raise HostedConfigError("broker_unavailable", str(error)) from None


def _database(environ: Mapping[str, str]) -> tuple[Path | None, str | None]:
    """SQLite by default. ``STUDIO_DATABASE_URL`` names ``sqlite:///<path>`` or a PostgreSQL
    database; ``STUDIO_DATABASE`` (a SQLite path) is the older name for the first."""
    url = environ.get("STUDIO_DATABASE_URL")
    legacy = environ.get("STUDIO_DATABASE")
    auth = environ.get("STUDIO_DATABASE_AUTH", "none")
    if url and legacy:
        raise HostedConfigError(
            "database_setting_conflict", "Set STUDIO_DATABASE_URL or STUDIO_DATABASE, not both."
        )
    if auth not in ("none", "entra"):
        raise HostedConfigError(
            "invalid_database_auth", "Set STUDIO_DATABASE_AUTH to none or entra."
        )
    if not url:
        if auth != "none":
            raise HostedConfigError(
                "invalid_database_auth", "SQLite takes STUDIO_DATABASE_AUTH=none."
            )
        return (Path(legacy) if legacy else None), None
    if url.startswith("sqlite:///") and len(url) > len("sqlite:///"):
        if auth != "none":
            raise HostedConfigError(
                "invalid_database_auth", "SQLite takes STUDIO_DATABASE_AUTH=none."
            )
        return Path(url.removeprefix("sqlite:///")), None
    from .store.postgres import parse_url

    try:
        parse_url(url)
    except ValueError:
        raise HostedConfigError(
            "invalid_database_url",
            "Set STUDIO_DATABASE_URL to sqlite:///<path> or postgresql://<host>/<database>, "
            "without a password.",
        ) from None
    if auth == "entra" and platform_fetch(environ) is None:
        # The token comes from the platform's identity endpoint; without one, never start.
        raise HostedConfigError(
            "database_auth_unavailable",
            "STUDIO_DATABASE_AUTH=entra needs the platform's managed identity endpoint.",
        )
    return None, url


def _remote_broker(environ: Mapping[str, str]) -> Callable[[Any], Any] | None:
    """How studio reaches the broker service at ``STUDIO_BROKER``; ``None`` in-process."""
    if (environ.get("STUDIO_BROKER") or "inprocess") == "inprocess":
        return None

    def connect(state: Any) -> Any:
        built = broker_remote.from_environment(environ)
        assert built is not None
        return built

    return connect


def stop_after_lease_loss() -> None:
    """The writer's database connection, and with it the lease, is gone: stop the worker and
    exit (06-SPECS 2.2 item 6). SIGTERM is the platform's own stop, so the server finishes
    its responses, the lifespan stops the worker, and the process exits; the platform
    starts a replacement, which joins as a standby."""
    print("lease_lost: The database lease was lost. Stopping this process.", flush=True)
    os.kill(os.getpid(), signal.SIGTERM)


def open_service(
    config: HostedConfig,
    temporary: Path,
    environ: Mapping[str, str] = os.environ,
    *,
    on_lease_lost: Callable[[], None] = stop_after_lease_loss,
) -> Studio:
    """The Studio the hosted start-up serves, handed the store its settings name.

    Raises ``DatabaseInUse``, ``PackFault``, ``StoreError``, ``StoreUnavailable`` or
    ``ValueError``; ``main`` turns each into a named exit. A PostgreSQL store calls
    ``on_lease_lost`` when the writer's connection is lost.
    """
    # A faulty shipped type pack stops the start before any file is opened.
    validate()
    # With the broker as a service, studio builds no model adapter at all (06-SPECS.md 4.3).
    remote = _remote_broker(_broker_environment(config, environ))
    adapter = None if remote is not None else from_setting(config.model_adapter, environ)
    # Token sign-in starts with no fixture identity (06-SPECS 3.4).
    fixtures = config.sign_in_mode != "entra-token"
    production = config.profile == "production"
    if production and (
        config.database_url is None
        or config.database_auth != "entra"
        or remote is None
        or fixtures
        or config.production_anchors is None
    ):
        # ``load_config`` refuses all of these first; never start production without them.
        raise StoreUnavailable("The production profile's services are not configured.")
    if config.database_url is not None:
        from .store.postgres import PostgresStore

        key = environment_key()
        password = None
        if config.database_auth == "entra":
            password = database_tokens(environ)
            if password is None:
                raise StoreUnavailable("The platform's managed identity endpoint is not set.")
        store = PostgresStore(
            config.database_url,
            key=as_ring(key),
            password=password,
            # In production the anchors go to the monitoring service, never a local journal.
            anchor_file=None if production else config.audit_anchor_file,
            on_lease_lost=on_lease_lost,
        )
        anchors = None
        if config.production_anchors is not None:
            try:
                anchors = config.production_anchors(environ, store.get(*IDENTITY)["id"])
            except AnchorConflict:
                store.close()
                # As a local journal bound to another database is refused (store/postgres.py).
                raise Denied(
                    "integrity_failed", "The database does not match its audit anchors.", 409
                ) from None
            except BaseException:
                store.close()
                raise
        try:
            return Studio(
                store,
                key_provider=lambda: key,
                anchors=anchors,
                model_adapter=adapter,
                broker_factory=remote,
                fixtures=fixtures,
            )
        except BaseException:
            # The Studio closes the store; a stream it never took over is closed here.
            if anchors is not None:
                try:
                    anchors.close()
                except Exception:
                    pass
            raise
    path = config.database or temporary / "studio.sqlite"
    key = (disposable_store_key() if config.database is None else environment_key)()
    return Studio(
        SQLiteStore(path, key=as_ring(key)),
        key_provider=lambda: key,
        model_adapter=adapter,
        broker_factory=remote,
        fixtures=fixtures,
    )


def create_hosted_app(
    config: HostedConfig,
    service: WorkflowRuntime,
    *,
    ui_directory: Path,
    worker: bool = True,
    signing_keys: entra_token.KeySource | None = None,
    attachment_broker: AttachmentBroker | None = None,
    pricing_service: Any = None,
) -> FastAPI:
    """Install the shipped parts, then serve the API, UI and health route.

    With header sign-in the sandbox's synthetic parts are approved by its fixture roles, as
    before. With token sign-in there is no fixture identity and no automatic approval: each
    shipped part is registered under the deployment's identity and waits for a release owner.
    `signing_keys` replaces the tenant's published key set; the tests serve one in-process.
    `attachment_broker` is the pricing source and extraction that pricing review version 2
    runs on with token sign-in; without one its routes refuse (lane 9B).
    """
    dist = ui_directory.resolve()
    if not (dist / "index.html").is_file():
        raise HostedConfigError("ui_unavailable", "Build the Studio UI before starting.")
    # A standby writes nothing; the writer installs, and only on a verified audit chain.
    writes = service.store.lease.held and service.audit_chain.status(entra.TEAM) == "ok"
    if config.sign_in_mode == "entra-token":
        if service.fixtures:
            raise HostedConfigError(
                "fixtures_refused", "Token sign-in starts a Studio with no fixture identity."
            )
        # A chain that does not verify refuses every authority write, so nothing is written
        # at start either; the Studio still comes up, and says so (06-SPECS section 5).
        if writes:
            shipped_parts.register_pending(service, entra.TEAM)
    elif writes:
        # Approved demo operations and role grants only; nothing is drafted or published.
        from .demo_identities import seed_demo

        seed_demo(service, entra.TEAM)
    telemetry = Telemetry.for_setting(config.telemetry)
    service.telemetry = telemetry
    watch = WorkerWatch(telemetry)
    health = Health(lambda: service.store_health(), watch, telemetry)
    # The running profile, from this configuration, for every check that asks for it.
    service.profile = config.profile
    app = create_app(
        service,
        boundary=config.boundary(signing_keys),
        health=health,
        attachment_broker=attachment_broker,
        profile=config.profile,
        pricing_service=pricing_service,
    )
    # A standby answers every write with 503 and a retry time (06-SPECS 2.2 item 6).
    app.middleware("http")(refuse_writes_on_standby(service.store.lease))
    if telemetry.enabled:
        app.add_middleware(AccessLog, telemetry=telemetry, routes=app.routes)
    token_mode = config.sign_in_mode == "entra-token"

    def sign_in_page(page: bytes) -> bytes:
        """The interface's page, carrying its sign-in settings in a meta tag."""
        assert config.token is not None
        content = html.escape(json.dumps(config.token.page_settings()), quote=True)
        tag = f'<meta name="studio-sign-in" content="{content}">'.encode()
        # At the end of the head, after the character set, or else after the doctype, so the
        # page never drops into quirks mode.
        end = page.find(b"</head>")
        if end != -1:
            return page[:end] + tag + page[end:]
        for marker in (b"<!doctype html>", b"<!DOCTYPE html>"):
            at = page.find(marker)
            if at != -1:
                return page[: at + len(marker)] + tag + page[at + len(marker) :]
        return tag + page

    @app.api_route(
        "/healthz",
        methods=["GET", "HEAD"],
        include_in_schema=False,
        openapi_extra=declare("public"),
    )
    def healthz(probe: str | None = None) -> Response:
        # One public path for both of the platform's probes, so the shared rule that only the
        # health check is public holds in every sign-in mode. Liveness by default; readiness
        # with ?probe=ready (06-SPECS 6). Each answers with a status and no data.
        if probe is None:
            return Response(status_code=200 if health.live() else 503)
        if probe == "ready":
            return Response(status_code=200 if health.details().ready else 503)
        return Response(status_code=404)

    # Last route: unknown API paths, and any method but GET, are absent rather than 405.
    @app.api_route(
        "/{asset:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
        # A page carries no token, so in token mode the interface's files load before sign-in.
        openapi_extra=declare("public_asset" if token_mode else "signed_in"),
    )
    def ui(asset: str, request: Request) -> Response:
        if request.method not in ("GET", "HEAD") or asset == "api" or asset.startswith("api/"):
            raise Denied("unavailable", "This route is not available.", 404)
        path = (dist / asset).resolve()
        if not path.is_relative_to(dist):
            raise Denied("unavailable", "This route is not available.", 403)
        if not path.is_file():
            path = dist / "index.html"
        body = path.read_bytes()
        if token_mode and path == dist / "index.html":
            body = sign_in_page(body)
        return Response(
            body,
            media_type=mimetypes.guess_type(path)[0] or "application/octet-stream",
            headers={"Content-Security-Policy": _TOKEN_CSP if token_mode else _CSP},
        )

    def housekeeping() -> bool:
        # Yield after each bounded page so claims and deadline sweeps get a turn.
        # Only a completed sweep or a failure waits for the next minute tick.
        try:
            report = content_access.retention_due(service, entra.TEAM, config.retention)
            return bool(report and report.more)
        except Exception:
            print("Retention did not run. It is tried again later.", flush=True)
            return False

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with service.audit_chain.maintenance():
            if worker:
                async with worker_lifespan(service, watch, housekeeping)(app):
                    yield
            else:
                yield

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    try:
        # Before any workspace is opened, so a faulty pack is never reported as the store's.
        validate()
    except PackFault as fault:
        sys.exit(f"type_pack_invalid: {format_pack_fault(fault)}")
    try:
        config = load_config(os.environ)
    except HostedConfigError as error:
        sys.exit(f"{error.code}: {error.message}")
    import uvicorn  # Optional hosted dependency; the local Studio does not need it.

    ui = Path(os.environ.get("STUDIO_UI_DIRECTORY") or CHECKOUT_UI)

    with ExitStack() as stack:
        temporary = stack.enter_context(
            tempfile.TemporaryDirectory(prefix="workflow-studio-hosted-")
        )
        try:
            service = open_service(config, Path(temporary))
        except DatabaseInUse:
            sys.exit("database_in_use: Choose an unused database file.")
        except PackFault as fault:
            sys.exit(f"type_pack_invalid: {format_pack_fault(fault)}")
        except StoreUnavailable as error:
            sys.exit(f"database_unavailable: {error}")
        except Denied as error:
            sys.exit(f"{error.code}: {error.message}")
        except (StoreError, ValueError):
            sys.exit("database_unavailable: Check STUDIO_DATABASE and the store integrity key.")
        stack.callback(service.close)
        try:
            app = serve(config, service, ui_directory=ui, environ=os.environ)
        except HostedConfigError as error:
            sys.exit(f"{error.code}: {error.message}")
        if config.profile == "development":
            print("Workflow Studio · synthetic data only", flush=True)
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
