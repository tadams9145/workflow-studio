"""One fail-closed origin policy for validation, execution and propagated results."""

from collections.abc import Iterable
from typing import Literal

DETERMINISTIC_CONNECTIONS = frozenset(
    {"snowflake-fixture", "azure-function-fixture", "synthetic-fixture"}
)
_TRUSTED_ORIGINS = frozenset({"caller", "synthetic_source", "derived", "human_decision"})


def classify_origin(
    connection: str | None = None, *, origins: Iterable[str] = ()
) -> Literal["synthetic_source", "derived", "ai_draft"]:
    """New producers and unknown provenance are untrusted without explicit admission."""
    if any(origin not in _TRUSTED_ORIGINS for origin in origins):
        return "ai_draft"
    if connection is None:
        return "derived"
    return "synthetic_source" if connection in DETERMINISTIC_CONNECTIONS else "ai_draft"
