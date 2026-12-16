"""Bound HTTP request bodies and reject ambiguous JSON before parsing models."""

import json
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import HTTPException
from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .interfaces.limits import LIMITS


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_field")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> object:
    raise ValueError("invalid_constant")


def check_depth(text: str) -> None:
    depth = 0
    quoted = escaped = False
    for character in text:
        if quoted:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == '"':
            quoted = True
        elif character in "[{":
            depth += 1
            if depth > 64:
                raise ValueError("json_depth")
        elif character in "]}":
            depth -= 1


def _body_limit(path: str, method: str, configured: int) -> int:
    parts = path.rstrip("/").split("/")
    if (method == "POST" and parts == ["", "api", "validate"]) or (
        method == "PUT" and len(parts) == 4 and parts[:3] == ["", "api", "workflows"]
    ):
        # These two schema 1–3 designer endpoints retain their smaller legacy boundary.
        return min(configured, 64 * 1024)
    if parts[:3] != ["", "api", "logic"]:
        return configured
    if method == "POST" and parts[3:] == ["assistance", "compare"]:
        return min(configured, 2 * 1024 * 1024)
    if method == "POST" and parts[3:] in (
        ["assistance", "import"],
        ["assistance", "propose"],
        ["assistance", "test"],
    ):
        return min(configured, 512 * 1024)
    if method == "POST" and len(parts) == 6 and parts[3] == "workflows" and parts[5] == "qualify":
        return min(configured, 512 * 1024)
    if method == "PUT" and len(parts) == 5 and parts[3] == "definitions":
        return min(configured, 512 * 1024)
    if method == "POST" and len(parts) == 6 and parts[3] == "definitions" and parts[5] == "test":
        return min(configured, 2 * 1024 * 1024)
    if (
        method == "PUT"
        and len(parts) == 5
        and parts[3] == "workflows"
        or method == "POST"
        and (parts[3:] in (["import"], ["import", "preview"], ["validate"]))
    ):
        return min(configured, 16 * 1024 * 1024)
    return configured


class BoundedBody:
    def __init__(self, app: ASGIApp, *, limit: int):
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = _body_limit(scope["path"], scope["method"], self.limit)
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > limit:
                response = JSONResponse(
                    {
                        "code": LIMITS["request_body_bytes"].code,
                        "message": "The request is too large.",
                    },
                    status_code=413,
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
                await response(scope, receive, send)
                return
            body.extend(chunk)
            more = message.get("more_body", False)

        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


class StrictJSONRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handle(request: Request) -> Response:
            raw = await request.body()
            valid = True
            if raw:
                try:
                    if request.url.path.startswith("/api/logic/"):
                        text = raw.decode("utf-8")
                        check_depth(text)
                        contents: str | bytes = text
                    else:
                        contents = raw
                    json.loads(
                        contents, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
                    )
                except (ValueError, UnicodeError, RecursionError):
                    valid = False
            if not valid:
                raise HTTPException(422, "invalid_request")
            return await original(request)

        return handle
