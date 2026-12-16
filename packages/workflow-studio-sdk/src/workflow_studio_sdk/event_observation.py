"""Bounded page requests and per-iterator event continuity checks."""

import re

from .errors import StudioRequestError
from .event_models import EVENT_CURSOR_PATTERN, EventPage


def _event_query(cursor: str | None, limit: int) -> str:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Use an event page limit between 1 and 100.")
    if cursor is None:
        return f"limit={limit}"
    if type(cursor) is not str or re.fullmatch(EVENT_CURSOR_PATTERN, cursor) is None:
        raise ValueError("Invalid event cursor.")
    return f"limit={limit}&cursor={cursor}"


def _check_event_page(page: EventPage, run_id: str, cursor: str | None, limit: int) -> None:
    if page.run_id != run_id or len(page.events) > limit:
        raise StudioRequestError("The event page did not match the requested run or limit.")
    if cursor is not None and (page.next_cursor != cursor) != bool(page.events):
        raise StudioRequestError("The event cursor did not match the returned page.")


class _EventPages:
    def __init__(self, cursor: str | None, max_pages: int):
        if type(max_pages) is not int or not 1 <= max_pages <= 100:
            raise ValueError("Use an event iterator bound between 1 and 100 pages.")
        self.cursor = cursor
        self._seen_cursors = {cursor} if cursor is not None else set()
        self._seen_ids: set[str] = set()
        self._release: tuple[str, str] | None = None
        self._last_sequence: int | None = None

    def accept(self, page: EventPage) -> None:
        release = (page.release_id, page.release_digest)
        if self._release is not None and release != self._release:
            raise StudioRequestError("The event release changed during pagination.")
        if self._last_sequence is not None and (
            not page.events or page.events[0].sequence != self._last_sequence + 1
        ):
            raise StudioRequestError("The event sequence did not continue from the previous page.")
        ids = {event.event_id for event in page.events}
        if ids & self._seen_ids or (page.events and page.next_cursor in self._seen_cursors):
            raise StudioRequestError("The event iterator received a repeated event or cursor.")
        self._release = release
        if page.events:
            self._last_sequence = page.events[-1].sequence
        self._seen_ids.update(ids)
        self._seen_cursors.add(page.next_cursor)
        self.cursor = page.next_cursor
