"""The broker as a service (``06-SPECS.md`` 4.2, rules 7 and 9, and 4.3; ID-06).

One route performs the call and one answers the health check. A call is accepted only with a
token that is for ``BROKER_AUDIENCE``, from ``BROKER_ENTRA_TENANT_ID``, was issued to
``BROKER_ALLOWED_CALLER``, is an application's token, and carries ``BrokerCaller``. Everything
else is refused with one code. The token's signature, issuer, tenant, audience and validity are
checked by lane 7C's validator (``entra_token``), against the tenant's published signing keys,
fetched when the first token arrives and not before.

    python -m workflow_studio_server.broker.service --host 0.0.0.0 --port 8080

It is built from the same repository and image as ``studio`` and started with this command.
It holds no records and opens no database.
"""

import argparse
import importlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from ..interfaces.access import TOKEN_INVALID
from ..interfaces.limits import LimitSettingError, read_limits
from ..model_adapter import AdapterSettingError, from_setting
from ..model_adapter import setting as model_setting
from .core import Broker
from .table import shipped_table
from .wire import WireError, answer_to_json, call_from_json


class Verified(Protocol):
    """What a verifier says of a token it has checked: whose it is, what kind, and its roles."""

    @property
    def object_id(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def roles(self) -> tuple[str, ...]: ...


# A verifier checks a token's signature, issuer, tenant, audience and validity, and returns the
# caller it names, or raises.
Verifier = Callable[[str], Verified]
# No person is ever served, so no delegated scope is accepted: this one is never granted.
NO_DELEGATED_SCOPE = "BrokerCaller.never-delegated"
BROKER_CALLER = "BrokerCaller"
PORT = 8080
HEALTH_PATH = "/healthz"
INVOKE_PATH = "/invoke"
# The most a call's body may hold: the input limit and room for the binding and limits.
_ENVELOPE = 64 * 1024


class SettingError(ValueError):
    """A setting the service needs is missing or malformed. Only its name is given."""


@dataclass(frozen=True)
class CallerRule:
    tenant: str
    audience: str
    allowed_caller: str


class Refused(Exception):
    pass


class CallerGuard:
    """The four checks of ID-06. The verifier was built for ``BROKER_AUDIENCE`` and the tenant,
    so a token it accepts is for this broker; here the caller must be the one application."""

    def __init__(self, rule: CallerRule, verifier: Verifier) -> None:
        self._rule = rule
        self._verifier = verifier

    def check(self, authorization: str | None) -> None:
        if not authorization or not authorization.startswith("Bearer "):
            raise Refused()
        try:
            caller = self._verifier(authorization.removeprefix("Bearer ").strip())
        except Exception:
            raise Refused() from None
        if not (
            caller.kind == "application"
            and caller.object_id == self._rule.allowed_caller
            and BROKER_CALLER in caller.roles
        ):
            raise Refused()


def create_broker_app(
    broker: Broker, guard: CallerGuard, ready: Callable[[], bool] = lambda: True
) -> Any:
    """The invoke route and the one health check. The health check is liveness by default and
    readiness with ``?probe=ready``, as ``studio``'s is; readiness answers with a status and
    no data (06-SPECS.md section 6)."""
    from fastapi import FastAPI, Request, Response
    from fastapi.concurrency import run_in_threadpool
    from fastapi.responses import JSONResponse

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    most = broker.limits["input_bytes"] + _ENVELOPE

    @app.get(HEALTH_PATH, response_model=None)
    def health(probe: str | None = None) -> dict[str, str] | Response:
        # Liveness: the process is up and serving. It says nothing of any source or model.
        if probe is None:
            return {"status": "ok"}
        # Readiness: every setting this broker serves with was checked at start and the
        # adapters built, and the broker can take calls. No source or model is called to
        # answer it (4.2, rule 7): their state shows on each call, in its status and the log.
        if probe == "ready":
            return Response(status_code=200 if ready() else 503)
        return Response(status_code=404)

    @app.post(INVOKE_PATH)
    async def invoke(request: Request) -> JSONResponse:
        try:
            guard.check(request.headers.get("authorization"))
        except Refused:
            return JSONResponse({"code": TOKEN_INVALID}, status_code=401)
        declared = request.headers.get("content-length")
        if declared is None or not declared.isdigit() or int(declared) > most:
            return JSONResponse({"code": "call_too_large"}, status_code=413)
        body = await request.body()
        if len(body) > most:
            return JSONResponse({"code": "call_too_large"}, status_code=413)
        try:
            call = call_from_json(json.loads(body))
        except (WireError, ValueError):
            return JSONResponse({"code": "call_malformed"}, status_code=422)
        # The service takes no workspace approvals, so it answers shipped operations only.
        answer = await run_in_threadpool(broker.invoke, call)
        return JSONResponse(answer_to_json(answer))

    return app


def _required(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "")
    if not value or not value.isascii() or not value.isprintable():
        raise SettingError(f"Set {name} for the broker service.")
    return value


def verifier_from(rule: CallerRule, keys: Any = None) -> Verifier:
    """Lane 7C's validator, for the broker's own audience and tenant. ``keys`` is a key source;
    by default the tenant's published key set, fetched only when a token arrives."""
    from .. import entra_token

    settings = entra_token.Settings(rule.tenant, rule.audience, NO_DELEGATED_SCOPE)
    source = keys if keys is not None else entra_token.published_keys(settings)
    validator = entra_token.Validator(settings, entra_token.SigningKeys(source))
    return validator.validate


def build(
    environ: Mapping[str, str],
    verifier: Verifier | None = None,
    *,
    source_transport: Any = None,
) -> tuple[Broker, Any]:
    """The broker and its app from the environment. ``source_transport`` is for tests, which
    serve the source in-process."""
    # Lane 7H's checks of the broker's settings: the profile, a model adapter named outright
    # and never the scripted one in production, and no fixture source in production.
    from ..profiles import ProfileError, load_broker_profile

    try:
        profile = load_broker_profile(environ)
    except ProfileError as error:
        raise SettingError(str(error)) from None
    rule = CallerRule(
        _required(environ, "BROKER_ENTRA_TENANT_ID"),
        _required(environ, "BROKER_AUDIENCE"),
        _required(environ, "BROKER_ALLOWED_CALLER"),
    )
    model = from_setting(model_setting(environ), environ)
    broker = Broker(
        model=model,
        table=shipped_table(workspace_operations=False),
        limits=read_limits(environ, "broker"),
        profile=profile,
        contract_source=contract_source(environ, source_transport, profile=profile),
    )
    guard = CallerGuard(rule, verifier or verifier_from(rule))
    return broker, create_broker_app(broker, guard)


# The sources this build registers (06-SPECS.md 1 and 7): one, the pricing source contract.
REGISTERED_SOURCES = ("PRICING",)
_SOURCE_SETTING = re.compile(r"BROKER_SOURCE_([A-Z0-9_]+?)_(ADAPTER|URL|DATA)")


def contract_source(
    environ: Mapping[str, str], transport: Any = None, *, profile: str = "development"
) -> Any:
    """The pricing source as ``BROKER_SOURCE_PRICING_*`` names it, built with lane 9A's
    adapters, or ``None`` when none is configured. A setting is named; its value never is.

    - ``http-contract``: the contract adapter at ``..._URL``, an https address (or a
      127.0.0.1 one locally), refusing any answer whose data mark is not ``..._DATA``. Only
      ``synthetic`` starts today: development reads no live source, and a live source needs a
      credential provider this build does not have (live operator work, still open).
    - ``fixture``: the synthetic mock source, in process, for development only. The profile
      refuses it in production, and an image without the synthetic package refuses it here.

    Nothing is called to build either. Any other source name is refused: this build registers
    no other source, so a setting for one would be read by nothing."""
    names = {m.group(1) for name in environ if (m := _SOURCE_SETTING.fullmatch(name))}
    unknown = sorted(names - set(REGISTERED_SOURCES))
    if unknown:
        raise SettingError(
            f"BROKER_SOURCE_{unknown[0]}_* names a source this broker does not register."
        )
    prefix = "BROKER_SOURCE_PRICING_"
    adapter = environ.get(prefix + "ADAPTER")
    if adapter is None:
        stray = [part for part in ("URL", "DATA") if environ.get(prefix + part)]
        if stray:
            raise SettingError(f"Set {prefix}ADAPTER, or unset {prefix}{stray[0]}.")
        return None
    if adapter == "fixture":
        if environ.get(prefix + "URL"):
            raise SettingError(f"Unset {prefix}URL: the fixture source has no address.")
        if environ.get(prefix + "DATA", "synthetic") != "synthetic":
            raise SettingError(f"Set {prefix}DATA to synthetic: the fixture source is synthetic.")
        from ..pricing_v2.real import mock_source

        try:
            return mock_source()
        except ModuleNotFoundError:
            # The production image holds no synthetic generator; only development uses it.
            raise SettingError(
                f"Set {prefix}ADAPTER to http-contract: this image holds no fixture source."
            ) from None
    if adapter != "http-contract":
        raise SettingError(f"Set {prefix}ADAPTER to http-contract or fixture.")
    from .source_http import HttpContractSource

    url, data = environ.get(prefix + "URL", ""), environ.get(prefix + "DATA", "")
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname == "127.0.0.1"
    if not (parts.scheme == "https" or local) or not parts.hostname:
        raise SettingError(f"Set {prefix}URL to the source's https address.")
    if data not in ("synthetic", "live"):
        raise SettingError(f"Set {prefix}DATA to synthetic or live.")
    if profile != "production" and data != "synthetic":
        # Development never reads a live source (AR-10); a rehearsal there reads synthetic data.
        raise SettingError(f"Set {prefix}DATA to synthetic: development reads no live source.")
    if data == "live":
        # A live source is read with the broker's identity or the integration layer's client
        # credentials (06-SPECS 4.6). This build has no provider for either, so it never sends
        # a live read without one.
        raise SettingError(
            f"{prefix}DATA is live, and reading a live source needs its credential: the "
            "broker's identity or the integration layer's client credentials. This build has no "
            "provider for either, so it sends no live read until one is in place. Keep the "
            "setting true to what the source holds."
        )
    try:
        return HttpContractSource(url, data, source="pricing", transport=transport)
    except ValueError:
        raise SettingError(f"Set {prefix}URL to the source's https address.") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workflow_studio_server.broker.service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)
    try:
        _, app = build(os.environ)
    except (SettingError, AdapterSettingError, LimitSettingError) as error:
        print(f"broker_setting_invalid: {error}", file=sys.stderr)
        return 2
    # The hosted extra provides the server, as for studio's own hosted start.
    uvicorn = importlib.import_module("uvicorn")
    # On a stop signal, calls in flight finish within the platform's grace period.
    uvicorn.run(app, host=args.host, port=args.port, timeout_graceful_shutdown=25)
    return 0


if __name__ == "__main__":
    sys.exit(main())
