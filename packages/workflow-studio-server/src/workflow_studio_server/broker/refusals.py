"""The words a person reads when a source refuses a read, chosen by ``studio`` from the code.

The broker's answer carries a listed code and nothing else (``interfaces.broker.REASON_CODES``),
so nothing a source says reaches a person. ``studio`` picks the sentence from the code and from
the operation it asked for, which is its own pinned, approved definition: the same code can
mean something more precise for one operation than for another, and those distinctions are
kept here.
"""

from collections.abc import Mapping
from typing import Any

from workflow_studio_sdk.contracts import comparison_key

from ..contracts import Operation
from ..interfaces.broker import SOURCE_REFUSED

_PUBLISHED = "No result was published."
_BUSINESS_CHECK = "The synthetic source or assessment failed a business check."

# The Finance desk's checks: every business refusal has the same sentence (finance.py).
_FINANCE_CODES = frozenset(
    {
        "stale_source",
        "conflicting_source",
        "future_source",
        "incomplete_source",
        "invalid_dossier",
        "invalid_source_time",
        "missing_facts",
        "unsupported_amount",
        "unsupported_change",
        "unsupported_currency",
        "unsupported_document",
        "unsupported_opa",
        "unsupported_policy",
        "unsupported_unit",
    }
)

# Sentences that only one built-in operation's fixture gives.
_BY_OPERATION: dict[tuple[str, str], tuple[str, int]] = {
    ("case.lookup.v1", "stale_source"): (
        f"The service case is 26 hours old; this workflow allows 24 hours. {_PUBLISHED}",
        409,
    ),
    ("case.lookup.v1", "case_unavailable"): (
        "Use CASE-1042, CASE-1043, or CASE-STALE in this synthetic demo.",
        409,
    ),
    ("customer.lookup.v1", "customer_unavailable"): (
        "This customer is not available in the synthetic fixture.",
        409,
    ),
}

_BY_CODE: dict[str, tuple[str, int]] = {
    "stale_source": (f"The synthetic source is stale. {_PUBLISHED}", 409),
    "fixture_unavailable": ("No approved synthetic case matches these inputs.", 409),
    "finance_release_untrusted": (
        "Use the pinned business workflow, operation definitions and demonstration evaluator.",
        409,
    ),
    "finance_case_unregistered": ("The case is unavailable in this workspace.", 404),
}

_DECLINED = (f"The source declined this read. {_PUBLISHED}", 409)


def text(operation: Operation, code: str | None, inputs: Mapping[str, Any]) -> tuple[str, str, int]:
    """The code, the sentence and the HTTP status for a source's refusal of ``operation``.

    For a synthetic fixture, ``studio`` reads its own pinned definition: a recorded case that
    matches the inputs and fails is told apart from inputs that match no recorded case.
    """
    from ..finance import OPERATION_IDS

    named = code or SOURCE_REFUSED
    if operation.id in OPERATION_IDS and named in _FINANCE_CODES:
        return named, _BUSINESS_CHECK, 409
    if operation.connection == "synthetic-fixture" and named == "stale_source":
        return named, _BY_CODE["stale_source"][0], 409
    if operation.connection == "synthetic-fixture" and named == "fixture_unavailable":
        key = comparison_key(dict(inputs))
        if any(comparison_key(c.inputs) == key and c.error for c in operation.fixture_cases):
            return named, f"This synthetic fixture is unavailable. {_PUBLISHED}", 409
    sentence, status = _BY_OPERATION.get((operation.id, named), _BY_CODE.get(named, _DECLINED))
    return named, sentence, status
