"""Independent audit-anchor stream contract."""

from typing import Any, Protocol

from ..contracts import Denied

Entry = dict[str, Any]
JOURNAL_KINDS = ("security_audit", "audit_access")


class JournalReadError(Denied):
    """A failed row check in a batch, with its journal position for the verifier."""

    def __init__(self, key: str):
        super().__init__("integrity_failed", "Invalid audit journal record.", 409)
        suffix = key.removeprefix("seq_")
        self.sequence = (
            int(suffix) if len(suffix) == 19 and suffix.isdigit() and suffix.isascii() else 0
        )


class AnchorConflict(ValueError):
    """An external anchor disagrees with a committed audit entry."""


class AnchorStream(Protocol):
    def teams(self, store: str) -> list[str]: ...
    def after(self, store: str, team: str, sequence: int, limit: int = -1) -> list[Entry]: ...
    def head(self, store: str, team: str) -> Entry | None: ...
    def send(self, store: str, team: str, entry: Entry, sent_at: str) -> None: ...
    def close(self) -> None: ...
