"""Lazy, bounded collection reads shared by the person SDK's sync and async clients.

Use iter_workflows, iter_history, iter_reviews or iter_releases on Client or AsyncClient.
The pricing lists have separate iter_pricing_* methods. Each request reads at most 50
items. A cursor is opaque and is never used as a URL, route or source of permissions.
"""

import re
from collections.abc import AsyncIterator, Callable, Iterator
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast
from urllib.parse import urlencode

from .errors import StudioRequestError
from .response_models import DraftResponse, HistoryResponse
from .reviews import ReviewRecord

if TYPE_CHECKING:
    from .client import Client

_PRICING = "/api/pricing-review/v2/"
_STATUSES = {
    "/api/workflows": (),
    "/api/releases": ("published", "active", "quarantined", "declined", "retired"),
    "/api/runs": (
        "queued",
        "running",
        "recovering",
        "awaiting_review",
        "completed",
        "blocked",
        "rejected",
    ),
    "/api/reviews": ("pending", "approved", "rejected", "expired"),
    _PRICING + "inbox": ("in_review",),
    _PRICING + "workflows": (),
    _PRICING + "runs": ("queued", "in_review", "held", "approved", "returned", "closed", "expired"),
    _PRICING + "requests": ("being_admitted", "admitted", "refused"),
}
_CURSOR = r"[A-Za-z0-9_-]{1,512}"
_WORKFLOW = r"[a-z][a-z0-9_.-]{0,63}"


def allowed_query(path: str, query: str) -> bool:
    """Only the GET collection queries emitted by this SDK may pass the loopback transport."""
    if path not in _STATUSES:
        return False
    pattern = "limit=50"
    if statuses := _STATUSES[path]:
        pattern += "(?:&status=(?:" + "|".join(statuses) + "))?"
    pattern += rf"(?:&workflow_id={_WORKFLOW})?"
    if path in ("/api/reviews", _PRICING + "inbox"):
        pattern += "(?:&needs_attention=true)?"
    return re.fullmatch(pattern + rf"(?:&cursor={_CURSOR})?", query) is not None


class ReleaseSummary(TypedDict):
    id: str
    workflow_id: str
    version: int
    digest: str
    created_at: str
    status: NotRequired[str]


def _invalid() -> StudioRequestError:
    return StudioRequestError("Invalid Studio collection response.", code="invalid_response")


def _release(value: Any) -> ReleaseSummary:
    from .client import _RELEASE, _record

    row = _record(value, {**_RELEASE, "created_at": str})
    if "status" in row and row["status"] not in _STATUSES["/api/releases"]:
        raise _invalid()
    return cast(ReleaseSummary, row)


class Collection[T](Iterator[T]):
    """Read only on demand. Validate a whole page before yielding its first item."""

    def __init__(
        self,
        call: Callable[[str, str], Any],
        path: str,
        parse: Callable[[Any], T],
        workflow_id: str | None = None,
        status: str | None = None,
        needs_attention: bool = False,
    ):
        query = {"limit": "50"}
        if status is not None:
            query["status"] = status
        if workflow_id is not None:
            query["workflow_id"] = workflow_id
        if needs_attention:
            query["needs_attention"] = "true"
        encoded = urlencode(query)
        if not allowed_query(path, encoded):
            raise ValueError("Invalid Studio collection filters.")
        self._call = call
        self._route = path + "?" + encoded
        self._parse = parse
        self._seen: set[str] = set()
        self._cursor = ""
        self._done = False
        self._items: Iterator[T] = iter(())

    def _page(self) -> list[T] | None:
        if self._done:
            return None
        url = self._route + ("&cursor=" + self._cursor if self._cursor else "")
        page = self._call("GET", url)
        if type(page) is not dict or set(page) != {"items", "next_cursor"}:
            raise _invalid()
        items, cursor = page["items"], page["next_cursor"]
        if type(items) is not list or len(items) > 50:
            raise _invalid()
        if cursor is not None and (
            type(cursor) is not str or not re.fullmatch(_CURSOR, cursor) or cursor in self._seen
        ):
            raise _invalid()
        rows = [self._parse(item) for item in items]
        if cursor is None:
            self._done = True
        else:
            self._seen.add(cursor)
            self._cursor = cursor
        return rows

    def __next__(self) -> T:
        while True:
            try:
                return next(self._items)
            except StopIteration:
                pass
            batch = self._page()
            if batch is None:
                raise StopIteration
            self._items = iter(batch)


class Collections:
    if TYPE_CHECKING:

        def _call(self, method: str, path: str, body: Any = None) -> Any: ...

    def get_workflow(self, workflow_id: str) -> DraftResponse:
        from .client import _DRAFT, _identifier, _record

        row = _record(self._call("GET", f"/api/workflows/{_identifier(workflow_id)}"), _DRAFT)
        if row["spec"].get("id") != workflow_id:
            raise _invalid()
        return cast(DraftResponse, row)

    def current_release(self, workflow_id: str) -> ReleaseSummary | None:
        from .client import _identifier

        value = self._call("GET", f"/api/workflows/{_identifier(workflow_id)}/current-release")
        if value is None:
            return None
        row = _release(value)
        if row["workflow_id"] != workflow_id or row.get("status") != "active":
            raise _invalid()
        return row

    def iter_workflows(self) -> Collection[DraftResponse]:
        from .client import _DRAFT, _record

        return Collection(
            self._call, "/api/workflows", lambda item: cast(DraftResponse, _record(item, _DRAFT))
        )

    def iter_history(
        self, *, status: str | None = None, workflow_id: str | None = None
    ) -> Collection[HistoryResponse]:
        from .client import _HISTORY, _record

        return Collection(
            self._call,
            "/api/runs",
            lambda item: cast(HistoryResponse, _record(item, _HISTORY)),
            workflow_id,
            status,
        )

    def iter_reviews(
        self,
        *,
        status: str | None = None,
        workflow_id: str | None = None,
        needs_attention: bool = False,
    ) -> Collection[ReviewRecord]:
        from .client import _read_model

        return Collection(
            self._call,
            "/api/reviews",
            lambda item: _read_model(ReviewRecord, item),
            workflow_id,
            status,
            needs_attention,
        )

    def iter_releases(
        self, *, status: str | None = None, workflow_id: str | None = None
    ) -> Collection[ReleaseSummary]:
        return Collection(self._call, "/api/releases", _release, workflow_id, status)

    def iter_pricing_inbox(
        self, *, workflow_id: str | None = None, needs_attention: bool = False
    ) -> Collection[dict[str, Any]]:
        from .client import _record

        shape = {
            "id": str,
            "request_id": str,
            "resubmission": int,
            "created_at": str,
            "route": dict,
            "overdue": bool,
        }
        return Collection(
            self._call,
            _PRICING + "inbox",
            lambda row: _record(row, shape),
            workflow_id,
            needs_attention=needs_attention,
        )

    def iter_pricing_runs(
        self, *, workflow_id: str | None = None, status: str | None = None
    ) -> Collection[dict[str, Any]]:
        from .client import _record

        shape = {"id": str, "workflow_id": str, "status": str, "release_id": str, "steps": list}
        return Collection(
            self._call, _PRICING + "runs", lambda row: _record(row, shape), workflow_id, status
        )

    def iter_pricing_requests(
        self, *, workflow_id: str | None = None, status: str | None = None
    ) -> Collection[dict[str, Any]]:
        from .client import _record

        shape = {"reference": str, "state": str, "request_id": str}
        return Collection(
            self._call, _PRICING + "requests", lambda row: _record(row, shape), workflow_id, status
        )

    def iter_pricing_workflows(self) -> Collection[dict[str, Any]]:
        from .client import _record

        shape = {"workflow_id": str, "name": str, "release_id": str, "guideline": dict}
        return Collection(self._call, _PRICING + "workflows", lambda row: _record(row, shape))


class AsyncCollections:
    if TYPE_CHECKING:
        _client: "Client"

        async def _execute[T](self, action: Callable[[], T]) -> T: ...

    async def _stream[T](self, collection: Collection[T]) -> AsyncIterator[T]:
        # One serialized off-thread read per page, no speculative request on early exit.
        while (batch := await self._execute(collection._page)) is not None:
            for row in batch:
                yield row

    async def get_workflow(self, workflow_id: str) -> DraftResponse:
        return await self._execute(lambda: self._client.get_workflow(workflow_id))

    async def current_release(self, workflow_id: str) -> ReleaseSummary | None:
        return await self._execute(lambda: self._client.current_release(workflow_id))

    def iter_workflows(self) -> AsyncIterator[DraftResponse]:
        return self._stream(self._client.iter_workflows())

    def iter_history(
        self, *, status: str | None = None, workflow_id: str | None = None
    ) -> AsyncIterator[HistoryResponse]:
        return self._stream(self._client.iter_history(status=status, workflow_id=workflow_id))

    def iter_reviews(
        self,
        *,
        status: str | None = None,
        workflow_id: str | None = None,
        needs_attention: bool = False,
    ) -> AsyncIterator[ReviewRecord]:
        return self._stream(
            self._client.iter_reviews(
                status=status, workflow_id=workflow_id, needs_attention=needs_attention
            )
        )

    def iter_releases(
        self, *, status: str | None = None, workflow_id: str | None = None
    ) -> AsyncIterator[ReleaseSummary]:
        return self._stream(self._client.iter_releases(status=status, workflow_id=workflow_id))

    def iter_pricing_inbox(
        self, *, workflow_id: str | None = None, needs_attention: bool = False
    ) -> AsyncIterator[dict[str, Any]]:
        return self._stream(
            self._client.iter_pricing_inbox(
                workflow_id=workflow_id, needs_attention=needs_attention
            )
        )

    def iter_pricing_runs(
        self, *, workflow_id: str | None = None, status: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        return self._stream(self._client.iter_pricing_runs(workflow_id=workflow_id, status=status))

    def iter_pricing_requests(
        self, *, workflow_id: str | None = None, status: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        return self._stream(
            self._client.iter_pricing_requests(workflow_id=workflow_id, status=status)
        )

    def iter_pricing_workflows(self) -> AsyncIterator[dict[str, Any]]:
        return self._stream(self._client.iter_pricing_workflows())
