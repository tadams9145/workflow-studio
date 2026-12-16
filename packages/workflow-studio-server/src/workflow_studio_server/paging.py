"""Paged lists (06-SPECS section 2.2 item 5).

Every list is newest first by the store's sequence number. A caller that sends ``limit``
(1 to 50) or ``cursor`` gets one page, ``{"items": [...], "next_cursor": ...}``, with
``next_cursor`` null on the last page. A caller that sends neither gets the whole list as an
array, as before, and nothing is cut off. ``status`` selects in the database.

A cursor is opaque: the store's position, bound to the route and the status it was made for
and signed with the store's cursor key. A cursor that was altered, or that is sent to
another route or with another status, is refused as ``invalid_cursor``. A position stays
valid as rows are added: new rows appear on a fresh first page, never inside a continuation.
"""

import base64
import hashlib
import hmac
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Query
from pydantic import RootModel

from .contracts import Denied, Wire, encoded
from .store.list_queries import Selection, selected_keys

PAGE_LIMIT = 50
PageLimit = Annotated[int | None, Query(ge=1, le=PAGE_LIMIT)]
PageCursor = Annotated[str | None, Query(min_length=1, max_length=512)]
# Some checks (e.g. access to a private rule) require verified document bodies. Bound
# these reads even on a sparse page. The continuation always advances past checked rows.
_SCAN_LIMIT = 5 * PAGE_LIMIT


class ListPage[T](Wire):
    items: list[T]
    next_cursor: str | None


class ListResponse[T](RootModel[list[T] | ListPage[T]]):
    """An array for existing callers or a page when limit or cursor is supplied."""


@dataclass(frozen=True)
class Window:
    """What the caller asked for: one page, or (``limit`` None) the whole list."""

    limit: int | None
    position: str | None


def _mac(key: bytes, text: bytes) -> str:
    return hmac.new(key, b"studio.list.cursor.v1\x00" + text, hashlib.sha256).hexdigest()[:32]


def encode(key: bytes, route: str, status: str | None, position: str) -> str:
    body = json.dumps([route, status or "", position], separators=(",", ":")).encode()
    token = body + b"." + _mac(key, body).encode()
    return base64.urlsafe_b64encode(token).decode().rstrip("=")


def decode(key: bytes, route: str, status: str | None, cursor: str) -> str:
    refused = Denied("invalid_cursor", "Start the list again from its first page.", 422)
    try:
        token = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        if base64.urlsafe_b64encode(token).decode().rstrip("=") != cursor:
            raise refused
        body, mark = token.rsplit(b".", 1)
        if not hmac.compare_digest(_mac(key, body).encode(), mark):
            raise refused
        made_for, made_status, position = json.loads(body)
    except (ValueError, TypeError, UnicodeDecodeError):
        raise refused from None
    if (
        made_for != route
        or made_status != (status or "")
        or not isinstance(position, str)
        or not position.isdigit()
    ):
        raise refused
    return position


def window(
    key: bytes, route: str, status: str | None, limit: int | None, cursor: str | None
) -> Window:
    if cursor is not None:
        return Window(limit or PAGE_LIMIT, decode(key, route, status, cursor))
    return Window(limit, None)


def collect[T](
    page: Callable[..., Any],
    wanted: Window,
    keep: Callable[[str], T | None],
    *,
    byte_budget: int | None = None,
) -> tuple[list[T], str | None]:
    """Read keys page by page and keep what ``keep`` returns, until the window is full.

    Each read asks for no more keys than still fit, so the position after the last key read
    is exactly where the next page starts, whatever ``keep`` hides.
    """
    items: list[T] = []
    position = wanted.position
    scanned = 0
    while True:
        need = (
            PAGE_LIMIT
            if wanted.limit is None
            else min(wanted.limit - len(items), _SCAN_LIMIT - scanned)
        )
        found = page(cursor=position, limit=need)
        for index, key in enumerate(found.keys):
            item = keep(key)
            if item is None:
                continue
            if byte_budget is not None:
                byte_budget -= len(encoded(item).encode("utf-8")) + int(bool(items))
                if byte_budget < 0:
                    if not items or wanted.limit is None:
                        raise Denied(
                            "request_too_large", "The canonical JSON exceeds its size limit.", 413
                        )
                    # The lock is still held. Retrieve just the position after the examined
                    # prefix, including hidden rows. The current item starts the next page.
                    if index:
                        position = page(cursor=position, limit=index).cursor
                    return items, position
            items.append(item)
        scanned += len(found.keys)
        position = found.cursor
        if position is None or (
            wanted.limit is not None and (len(items) >= wanted.limit or scanned >= _SCAN_LIMIT)
        ):
            return items, position


def answer(
    key: bytes,
    route: str,
    status: str | None,
    wanted: Window,
    items: list[Any],
    position: str | None,
) -> Any:
    if wanted.limit is None:
        return items
    return {
        "items": items,
        "next_cursor": None if position is None else encode(key, route, status, position),
    }


def listed(
    service: Any,
    team: str,
    actor: str,
    route: str,
    kind: str,
    limit: int | None,
    cursor: str | None,
    keep: Callable[[str], Any],
    *,
    status: str | None = None,
    selection: Selection,
    needs_attention: bool = False,
    scope: tuple[str, ...] = (),
    store_status: bool = True,
    response_limit: int | None = None,
) -> Any:
    """Scope the signature without putting identity or grant data in a client-visible cursor.

    Callers authorize anew and build the selection from live grants on *every* request.
    A cursor is never an authorization credential. User and team are separate JSON values.
    """
    context = json.dumps(
        [team, actor, selection.workflow_id, needs_attention, scope],
        separators=(",", ":"),
    ).encode()
    key = hmac.digest(service._event_key, b"studio.list.scope.v1\x00" + context, "sha256")
    wanted = window(key, route, status, limit, cursor)

    def page(*, cursor: str | None, limit: int) -> Any:
        return selected_keys(
            service.store,
            kind,
            team,
            selection=selection,
            cursor=cursor,
            limit=limit,
            status=status if store_status else None,
        )

    budget = None
    if response_limit is not None:
        # A stored sequence fits in a signed 64-bit integer. Reserve the largest
        # continuation up front so an otherwise valid page always fits its envelope.
        empty = answer(key, route, status, wanted, [], str(2**63 - 1))
        budget = response_limit - len(encoded(empty).encode("utf-8"))
    items, position = collect(page, wanted, keep, byte_budget=budget)
    return answer(key, route, status, wanted, items, position)
