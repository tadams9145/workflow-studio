"""Persisted run events and scoped, restart-stable event cursors."""

import base64
import binascii
import hmac
import re
from typing import Any
from uuid import uuid4

from workflow_studio_sdk.event_models import EVENT_CURSOR_PATTERN, EventPage, EventType

from .contracts import Denied, digest, encoded

MAX_RETAINED_EVENTS = 1000
_CURSOR_VERSION = 1
_CURSOR_BYTES = 41  # version + eight-byte sequence + 32-byte authentication tag


def _event(
    run: dict[str, Any], event_id: str, sequence: int, time: str, kind: EventType
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "run_id": run["id"],
        "release_id": run["release_id"],
        "release_digest": run["release_digest"],
        "sequence": sequence,
        "time": time,
        "type": kind,
        "status": run["status"],
        **({"code": "access_revoked"} if kind == "run_blocked" else {}),
    }


def _retained(run: dict[str, Any]) -> list[dict[str, Any]]:
    if "_event_feed" in run:
        feed = run["_event_feed"]
        if not isinstance(feed, list) or not feed:
            raise ValueError("The stored event feed is invalid.")
        return feed
    # Pre-feed runs can supply one current state. Legacy execution metadata is
    # used only to date that state; it cannot establish previous event statuses.
    legacy = run.get("_execution", {}).get("events", [])
    observed_at = run.get("finished_at") or (legacy[-1]["time"] if legacy else run["created_at"])
    stable = digest(["reconciled", run["team"], run["id"]])[:24]
    return [_event(run, "evt_" + stable, 1, observed_at, "reconciled")]


def append_event(
    run: dict[str, Any], kind: EventType, timestamp: str, prior: dict[str, Any] | None
) -> None:
    if "_event_feed" in run:
        retained = _retained(run)
    else:
        retained = _retained(prior) if prior is not None else []
    sequence = retained[-1]["sequence"] + 1 if retained else 1
    event = _event(run, "evt_" + uuid4().hex[:24], sequence, timestamp, kind)
    run["_event_feed"] = [*retained, event][-MAX_RETAINED_EVENTS:]


def scoped_cursor(key: bytes, scope: str, team: str, identity: str, sequence: int) -> str:
    position = bytes([_CURSOR_VERSION]) + sequence.to_bytes(8, "big")
    namespace = encoded([scope, team, identity]).encode()
    tag = hmac.digest(key, position + namespace, "sha256")
    return base64.urlsafe_b64encode(position + tag).decode("ascii").rstrip("=")


def scoped_position(
    key: bytes,
    scope: str,
    team: str,
    identity: str,
    cursor: str,
    *,
    prior_keys: tuple[bytes, ...] = (),
) -> int:
    if re.fullmatch(EVENT_CURSOR_PATTERN, cursor):
        try:
            raw = base64.b64decode(cursor + "=", altchars=b"-_", validate=True)
        except (ValueError, binascii.Error):
            raw = b""
        if len(raw) == _CURSOR_BYTES and raw[0] == _CURSOR_VERSION:
            sequence = int.from_bytes(raw[1:9], "big")
            if 1 <= sequence <= 2**53 - 1 and any(
                hmac.compare_digest(
                    cursor, scoped_cursor(candidate, scope, team, identity, sequence)
                )
                for candidate in (key, *prior_keys)
            ):
                return sequence
    raise Denied("invalid_cursor", "Use a cursor issued for this run.", 422)


def event_page(
    key: bytes,
    run: dict[str, Any],
    team: str,
    run_id: str,
    cursor: str | None,
    limit: int,
    *,
    prior_keys: tuple[bytes, ...] = (),
) -> EventPage:
    scope = "workflow-studio.run-events"
    position = (
        scoped_position(
            key,
            scope,
            team,
            run_id,
            cursor,
            prior_keys=prior_keys,
        )
        if cursor is not None
        else None
    )
    try:
        if run["id"] != run_id or run["team"] != team:
            raise ValueError("Stored run identity mismatch.")
        retained = _retained(run)
        first, last = retained[0]["sequence"], retained[-1]["sequence"]
        if type(first) is not int or type(last) is not int or first < 1 or last > 2**53 - 1:
            raise ValueError("Stored event sequence is invalid.")
        if last - first + 1 != len(retained):
            raise ValueError("Stored event retention has a gap.")
        if position is None:
            position = first - 1
        if position < first - 1:
            raise Denied(
                "cursor_expired", "Read the current run, then restart at the retained events.", 410
            )
        if position > last:
            raise Denied("invalid_cursor", "Use a cursor issued for this run.", 422)
        start = position - first + 1
        events = retained[start : start + limit]
        boundary = position + len(events)
        if events and events[0]["sequence"] != position + 1:
            raise ValueError("Stored event page starts at the wrong sequence.")
        return EventPage.model_validate(
            {
                "schema_version": 1,
                "run_id": run_id,
                "release_id": run["release_id"],
                "release_digest": run["release_digest"],
                "events": events,
                "next_cursor": scoped_cursor(key, scope, team, run_id, boundary),
                "has_more": boundary < last,
            }
        )
    except (TypeError, ValueError, KeyError, IndexError, OverflowError):
        raise Denied("event_integrity", "The stored run events failed verification.", 409) from None
