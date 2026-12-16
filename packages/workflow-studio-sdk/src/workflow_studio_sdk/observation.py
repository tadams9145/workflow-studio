"""Bounded observation state shared by the synchronous and asynchronous clients."""

import time
from collections import deque
from dataclasses import dataclass, field

from .contracts import encoded
from .errors import StudioRequestError, StudioWaitTimeout
from .models import Evidence, RunView

_SETTLED = {"completed", "blocked", "rejected", "awaiting_review"}


class _Observation:
    def __init__(self, run_id: str, timeout: float, interval: float, max_polls: int):
        if (
            type(timeout) not in (float, int)
            or not 0 <= timeout <= 300
            or type(interval) not in (float, int)
            or not 0.01 <= interval <= 5
            or type(max_polls) is not int
            or not 1 <= max_polls <= 30_001
        ):
            raise ValueError("Use a bounded wait timeout, polling interval, and poll count.")
        self.deadline = time.monotonic() + timeout
        self.interval = interval
        self.run_id = run_id
        self.max_polls = max_polls
        self.polls = 0
        self.previous: str | None = None
        self.settled = False

    def accept(self, run: RunView) -> bool:
        self.polls += 1
        self.settled = run.status in _SETTLED
        key = encoded(run)
        changed = self.previous != key
        self.previous = key
        return changed

    def delay(self) -> float:
        remaining = self.remaining()
        if self.polls >= self.max_polls or remaining <= 0:
            raise StudioWaitTimeout(self.run_id)
        return min(self.interval, remaining)

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def check_deadline(self) -> None:
        if self.remaining() <= 0:
            raise StudioWaitTimeout(self.run_id)


@dataclass
class EvidenceTrace:
    """Verified receipts in breadth-first order, plus limits and cycle locations."""

    receipts: list[Evidence] = field(default_factory=list)
    truncated: bool = False
    cycles: list[str] = field(default_factory=list)


class _EvidenceWalk:
    def __init__(self, root: str, max_depth: int, max_receipts: int):
        if (
            type(max_depth) is not int
            or not 0 <= max_depth <= 32
            or type(max_receipts) is not int
            or not 1 <= max_receipts <= 256
        ):
            raise ValueError("Use a bounded evidence depth and receipt count.")
        self.max_depth = max_depth
        self.max_receipts = max_receipts
        self.pending = deque([(root, 0)])
        self._scheduled = {root}
        self._edges: dict[str, list[str]] = {}
        self._release_digest: str | None = None
        self.result = EvidenceTrace()

    def accept(self, receipt: Evidence, depth: int) -> None:
        if self._release_digest is None:
            self._release_digest = receipt.release_digest
        elif receipt.release_digest != self._release_digest:
            raise StudioRequestError("The Studio evidence release did not match the trace.")
        self.result.receipts.append(receipt)
        links: set[str] = set()
        for entry in receipt.lineage.values():
            if entry.receipt_id is None:
                continue
            source_id = entry.receipt_id
            if source_id not in self._scheduled:
                if depth == self.max_depth or len(self._scheduled) >= self.max_receipts:
                    self.result.truncated = True
                    continue
                self._scheduled.add(source_id)
                self.pending.append((source_id, depth + 1))
            links.add(source_id)
        self._edges[receipt.id] = sorted(links)

    def finish(self) -> EvidenceTrace:
        active: set[str] = set()
        finished: set[str] = set()
        cycles: set[str] = set()

        def visit(receipt_id: str) -> None:
            if receipt_id in active:
                cycles.add(receipt_id)
                return
            if receipt_id in finished:
                return
            active.add(receipt_id)
            for parent in self._edges[receipt_id]:
                visit(parent)
            active.remove(receipt_id)
            finished.add(receipt_id)

        for receipt_id in self._edges:
            visit(receipt_id)
        self.result.cycles = sorted(cycles)
        return self.result
