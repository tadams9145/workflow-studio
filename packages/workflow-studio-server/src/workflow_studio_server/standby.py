"""Refuse writes on a standby (06-SPECS section 2.2 item 6).

A process without the store's lease serves the interface and reads. Every write route is
answered with 503, the code ``not_writer`` and a retry time, before any handler runs. The
SDK, the TypeScript client and the interface wait and repeat; a request key or the version
a change was based on makes the repeat safe. Mounting it in the API goes through the lead.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .contracts import Denied
from .store.interface import NOT_WRITER

READS = frozenset({"GET", "HEAD", "OPTIONS"})


def refuse_writes_on_standby(
    lease: Any,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    async def middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method not in READS and not lease.held:
            return _refusal(lease)
        try:
            return await call_next(request)
        except Denied as error:
            # A read that turned out to need a change (a first sign-in) waits for the writer.
            if error.code != NOT_WRITER:
                raise
            return _refusal(lease)

    return middleware


def _refusal(lease: Any) -> Response:
    seconds = lease.retry_after_seconds()
    return JSONResponse(
        {
            "code": NOT_WRITER,
            "message": "This Studio is a standby. Try again shortly.",
            "retry_after_seconds": seconds,
        },
        status_code=503,
        headers={"Retry-After": str(seconds)},
    )
