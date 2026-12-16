"""The pricing source as version 2 reads it (``06-SPECS.md`` section 7).

The protocol, the answer and the error are lane 9A's (``workflow_studio_server.broker.pricing_source``),
so that its adapter, its mock and the local corpus source are interchangeable. The
pipeline and its durable journal share the read names, admission proof and freshness policy.
"""

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from workflow_studio_sdk.contracts import ReviewPolicy

from ..broker.pricing_source import Observation, PricingSource, SourceAnswer, SourceError
from ..contracts import digest
from ..freshness import source_is_fresh

# Lane 9A's names for the reads version 2 uses: 2, 3, 4, 5, 9, 10, 11, 12, 13 and 14.
REQUEST = "request"
LINES = "lines"
ATTACHMENTS = "attachments"
ATTACHMENT = "attachment"
AGREEMENT = "agreement"
PRICES = "agreement-prices"
MACHINE_RATES = "machine-rates"
OPEN_CHANGES = "open-changes"
APPROVAL_LEVELS = "approval-levels"
RAISER = "raiser"

USED_READS = frozenset(
    {
        REQUEST,
        LINES,
        ATTACHMENTS,
        ATTACHMENT,
        AGREEMENT,
        PRICES,
        MACHINE_RATES,
        OPEN_CHANGES,
        APPROVAL_LEVELS,
        RAISER,
    }
)


__all__ = ["Observation", "PricingSource", "SourceAnswer", "SourceError"]

# There is one slot for each of these reads in a snapshot. The attachment bytes stay
# behind the attachment broker and are never a snapshot output.
ADMISSION_READS = (REQUEST, RAISER, AGREEMENT)
SNAPSHOT_READS = {
    **dict.fromkeys(ADMISSION_READS, "admission"),
    **dict.fromkeys((LINES, ATTACHMENTS), "read-request"),
    **dict.fromkeys((PRICES, MACHINE_RATES, OPEN_CHANGES, APPROVAL_LEVELS), "read-context"),
}


def admission_proof(
    workspace: str,
    run_id: str,
    run_kind: str,
    request_id: str,
    data: dict[str, Any],
    receipts: list[dict[str, Any]],
) -> str:
    """Bind admission to its exact inputs, including during evidence renewal."""
    return digest(
        [
            workspace,
            run_id,
            run_kind,
            request_id,
            data[REQUEST],
            data[RAISER],
            data[AGREEMENT],
            data["as_of"],
            receipts,
        ]
    )


def review_limits(s: Any, release: dict[str, Any]) -> tuple[int, int]:
    """Dispatch, publication and decisions share the stricter review policy."""
    policy = ReviewPolicy.model_validate(release.get("review_policy") or {})
    return (
        min(policy.expires_after_seconds, s.review_policy.expires_after_seconds),
        min(policy.evidence_max_age_seconds, s.review_policy.evidence_max_age_seconds),
    )


def fresh(s: Any, release: dict[str, Any], watermarks: Iterable[str]) -> bool:
    _, age = review_limits(s, release)
    now = datetime.fromisoformat(s.clock())
    try:
        return all(source_is_fresh(now, datetime.fromisoformat(stamp), age) for stamp in watermarks)
    except (KeyError, TypeError, ValueError):
        return False
