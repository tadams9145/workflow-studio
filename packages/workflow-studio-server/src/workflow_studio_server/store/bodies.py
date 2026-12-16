"""Bodies every store can hold (06-SPECS section 2.2 item 1).

PostgreSQL's structured type cannot hold a zero character or an unpaired surrogate. Such a
body is refused with one named code, the same way on every store.
"""

from typing import Any

from ..contracts import Denied
from .interface import BODY_REFUSED


def _storable(text: str) -> bool:
    return "\x00" not in text and not any(0xD800 <= ord(c) <= 0xDFFF for c in text)


def refuse_unstorable(body: Any) -> None:
    stack = [body]
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            ok = _storable(value)
        elif isinstance(value, dict):
            ok = all(not isinstance(k, str) or _storable(k) for k in value)
            stack.extend(value.values())
        elif isinstance(value, (list, tuple)):
            ok = True
            stack.extend(value)
        else:
            ok = True
        if not ok:
            raise Denied(
                BODY_REFUSED,
                "Text with a zero character or an unpaired surrogate cannot be stored.",
                422,
            )
