"""Which audit sequence a write binds into a row's check (lane 7E on both stores).

An authority row is signed with the sequence of the audit record that changed it. A run's
row is rewritten many times while it executes; while its result is unchanged it keeps the
sequence it was bound to, so the audit binding of a settled result never drifts.
"""

from collections.abc import Callable, Mapping
from typing import Any

Signed = Callable[[str, str, str], tuple[dict[str, Any], str, int] | None]


def bound_sequence(
    signed: Signed, kind: str, key: str, team: str, body: Any, sequence: int, *, replace: bool
) -> int:
    if sequence or not replace or kind != "run" or not isinstance(body, Mapping):
        return sequence
    if body.get("result") is None:
        return sequence
    old = signed(kind, key, team)
    if old is not None and old[0].get("result") == body["result"]:
        return old[2]
    return sequence
