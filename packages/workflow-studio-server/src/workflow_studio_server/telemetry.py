"""Metadata emitted as JSON for a platform collector, with no application credentials."""

import json
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

Sink = Callable[[dict[str, object]], None]
_REQUEST_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_FALLBACK_CODES = {
    400: "invalid_request",
    401: "sign_in_required",
    403: "permission_denied",
    404: "unavailable",
    405: "method_not_allowed",
    413: "request_too_large",
    422: "invalid_request",
    500: "service_unavailable",
    503: "unavailable",
}


def _stdout(record: dict[str, object]) -> None:
    print(json.dumps(record, separators=(",", ":")), flush=True)


@dataclass
class Observation:
    status: str = "completed"


class Telemetry:
    def __init__(self, sink: Sink | None = None) -> None:
        self._sink = sink

    @classmethod
    def for_setting(cls, mode: str) -> "Telemetry":
        return cls(_stdout if mode == "azure-monitor" else None)

    @property
    def enabled(self) -> bool:
        return self._sink is not None

    def _emit(self, event: str, **fields: object) -> None:
        if self._sink is not None:
            try:
                self._sink({"event": event, **fields})
            except Exception:
                # A collector failure must never change request or worker results.
                pass

    def request(
        self, request_id: str, route: str, status: int, duration_ms: float, roles: tuple[str, ...]
    ) -> None:
        self._emit(
            "request",
            request_id=request_id,
            route=route,
            status=status,
            duration_ms=duration_ms,
            roles=roles,
        )

    def refusal(self, code: str) -> None:
        self._emit("refusal", code=code, count=1)

    def worker_restart(self) -> None:
        self._emit("worker_restart", count=1)

    def worker_stop(self) -> None:
        self._emit("worker_stop", count=1)

    def writer(self, held: bool) -> None:
        self._emit("writer", writer=held)

    def queue(self, depth: int) -> None:
        self._emit("queue", depth=depth)

    @contextmanager
    def step(self, kind: str, operation_id: str | None, call_id: str) -> Iterator[Observation]:
        with self._observe("step", kind=kind, operation_id=operation_id, call_id=call_id) as step:
            yield step

    @contextmanager
    def broker_call(
        self, operation_id: str, call_id: str, attempt: int, adapter: str
    ) -> Iterator[Observation]:
        with self._observe(
            "broker_call",
            operation_id=operation_id,
            call_id=call_id,
            attempt=attempt,
            adapter=adapter,
        ) as call:
            yield call

    @contextmanager
    def _observe(self, event: str, **metadata: object) -> Iterator[Observation]:
        started = monotonic()
        observation = Observation()
        try:
            yield observation
        except BaseException:
            observation.status = "stopped"
            raise
        finally:
            self._emit(
                event,
                **metadata,
                status=observation.status,
                duration_ms=round((monotonic() - started) * 1000, 3),
            )


class AccessLog:
    """Observe the response envelope. The HTTP body and URL are never logged."""

    def __init__(self, app: ASGIApp, telemetry: Telemetry, routes: Sequence[BaseRoute]) -> None:
        self.app = app
        self.telemetry = telemetry
        self.routes = routes

    def _route_template(self, scope: Scope) -> str:
        path = getattr(scope.get("route"), "path", None)
        if isinstance(path, str):
            return path
        for route in self.routes:
            if route.matches(scope)[0] is Match.FULL:
                return str(getattr(route, "path", "unmatched"))
        return "unmatched"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied = Headers(scope=scope).getlist("x-request-id")
        request_id = (
            supplied[0]
            if len(supplied) == 1 and _REQUEST_ID.fullmatch(supplied[0])
            else str(uuid4())
        )
        state = scope.setdefault("state", {})
        started = monotonic()
        status = None

        async def record_start(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, record_start)
        except Exception:
            # Uvicorn's exception logger includes exception messages and raw input.
            # The app is non-streaming. Abort any response that had already started.
            if status is not None:
                raise RuntimeError("The response could not be delivered.") from None
            response = JSONResponse(
                {
                    "code": "service_unavailable",
                    "message": "The service could not complete this request.",
                },
                status_code=500,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
            await response(scope, receive, record_start)
        finally:
            duration = round((monotonic() - started) * 1000, 3)
            observed_status = status if status is not None else 499
            self.telemetry.request(
                request_id,
                self._route_template(scope),
                observed_status,
                duration,
                state.get("telemetry_roles", ()),
            )
            code = state.get("telemetry_refusal") or _FALLBACK_CODES.get(observed_status)
            if code is not None:
                self.telemetry.refusal(code)
