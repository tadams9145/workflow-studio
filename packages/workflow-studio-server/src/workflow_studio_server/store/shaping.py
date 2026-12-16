"""Record shapes on the way in and out of a store (AR-26; ``interfaces.storage``).

Both stores call these, so a body is shaped, refused and upgraded the same way on each.
The store's identity row is outside the registry and always shape 1.
"""

from collections.abc import Mapping
from typing import Any

from ..contracts import Denied
from .interface import (
    BODY_REFUSED,
    INTEGRITY_FAILED,
    SHAPE_KEY,
    SHAPE_UNSUPPORTED,
    Shapes,
    split_stored,
    stored_body,
)


def _integrity() -> Denied:
    return Denied(
        INTEGRITY_FAILED,
        "Stored evidence could not be verified. Start a fresh run after investigation.",
        409,
    )


def for_writing(shapes: Shapes, kind: str, body: Any, *, identity: bool) -> tuple[Any, int]:
    """(the body as stored, its shape). A product body may not carry the shape key."""
    if not isinstance(body, Mapping):
        return body, 1
    if SHAPE_KEY in body:
        raise Denied(BODY_REFUSED, "A record may not carry the reserved key $shape.", 422)
    shape = 1 if identity else shapes.of(kind).current
    return stored_body(body, shape), shape


def stored_shape(stored: dict[str, Any]) -> int:
    """The shape of a stored body whose check has verified; malformed is integrity_failed."""
    try:
        return split_stored(stored)[0]
    except ValueError:
        raise _integrity() from None


def for_reading(
    shapes: Shapes, kind: str, stored: dict[str, Any], *, identity: bool
) -> dict[str, Any]:
    """The product body of a verified stored body, at the kind's current shape.

    Older shapes are upgraded by the registry; a shape above what this build can read is
    refused, never returned raw.
    """
    try:
        shape, body = split_stored(stored)
    except ValueError:
        raise _integrity() from None
    if identity:
        if shape != 1:
            raise _integrity()
        return body
    known = shapes.of(kind)
    if shape > known.readable:
        raise Denied(
            SHAPE_UNSUPPORTED,
            "A newer build wrote this record. Read it with that build or a later one.",
            409,
        )
    if shape < known.current:
        try:
            body = shapes.upgrade(kind, shape, body)
        except (ValueError, KeyError, TypeError):
            raise _integrity() from None
    return body
