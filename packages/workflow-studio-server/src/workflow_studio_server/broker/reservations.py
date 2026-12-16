"""Studio's pre-dispatch model charges. All updates join the caller's store transaction."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..dispatch import MAX_ATTEMPTS, invalid
from ..interfaces.broker import Binding
from ..interfaces.limits import LIMITS

if TYPE_CHECKING:
    from ..runtime import WorkflowRuntime

_DEPLOYMENT = "_deployment"


@dataclass(frozen=True)
class Attempt:
    binding: Binding
    last: bool
    day: str | None = None
    tokens: int = 0
    refusal: str | None = None


def _usage(s: "WorkflowRuntime", binding: Binding, day: str) -> tuple[int, int, int]:
    daily = s.get("model_use_day", day, _DEPLOYMENT, required=False)
    run = (
        s.get("model_use", binding.run_id, binding.workspace, required=False)
        if binding.run_id
        else None
    )
    return (
        daily["tokens"] if daily else 0,
        run["calls"] if run else 0,
        run["tokens"] if run else 0,
    )


def _save(
    s: "WorkflowRuntime", binding: Binding, day: str, daily: int, calls: int, tokens: int
) -> None:
    s.put("model_use_day", day, _DEPLOYMENT, {"tokens": daily})
    if binding.run_id:
        s.put("model_use", binding.run_id, binding.workspace, {"calls": calls, "tokens": tokens})


def reserve(
    s: "WorkflowRuntime", limits: Mapping[str, int], binding: Binding, last: bool, day: str
) -> Attempt:
    daily, calls, used = _usage(s, binding, day)
    for name, value in (
        ("model_tokens_per_day", daily),
        ("model_calls_per_run", calls),
        ("model_tokens_per_run", used),
    ):
        if value >= limits[name]:
            return Attempt(binding, True, refusal=LIMITS[name].code)
    # Divide the run allowance among the permitted attempts. The broker gets this
    # ceiling. Unknown usage retains the entire reservation, even across a UTC rollover.
    share = max(
        1, limits["model_tokens_per_run"] // min(MAX_ATTEMPTS, limits["model_calls_per_run"])
    )
    tokens = min(
        share, limits["model_tokens_per_run"] - used, limits["model_tokens_per_day"] - daily
    )
    _save(s, binding, day, daily + tokens, calls + 1, used + tokens)
    return Attempt(binding, last, day, tokens)


def settle(s: "WorkflowRuntime", attempt: Attempt, actual: int) -> None:
    if attempt.day is None or actual == 0:
        return  # No metered call or no reliable token count.
    daily, calls, used = _usage(s, attempt.binding, attempt.day)
    if daily < attempt.tokens or (attempt.binding.run_id and (calls < 1 or used < attempt.tokens)):
        raise invalid()
    delta = actual - attempt.tokens
    _save(s, attempt.binding, attempt.day, daily + delta, calls, used + delta)


def legacy(
    s: "WorkflowRuntime", binding: Binding, limits: Mapping[str, int], count: int, day: str
) -> list[dict[str, object]]:
    # Pre-reservation attempts had the entire run ceiling. Their acknowledgements
    # cannot be attributed to particular charges, so keep the larger bound.
    if count > MAX_ATTEMPTS:
        raise invalid()
    daily, calls, used = _usage(s, binding, day)
    ceiling = max(limits["model_tokens_per_run"], LIMITS["model_tokens_per_run"].default)
    _save(s, binding, day, daily + ceiling * count, calls + count, used + ceiling * count)
    return [
        {"attempt": i + 1, "day": day, "reserved": ceiling, "status": "legacy_unknown"}
        for i in range(count)
    ]


def verify(s: "WorkflowRuntime", binding: Binding, ledger: dict[str, object]) -> None:
    """A damaged or missing counter cannot make an unanswered attempt free."""
    charges = ledger["charges"]
    if (
        not isinstance(charges, list)
        or len(charges) != ledger["attempts"]
        or len(charges) > MAX_ATTEMPTS
    ):
        raise invalid()
    by_day: dict[str, int] = {}
    for index, charge in enumerate(charges, 1):
        if not isinstance(charge, dict) or charge["attempt"] != index:
            raise invalid()
        if charge["day"] is None and charge["status"] == "limited":
            continue
        tokens = charge.get("reported") or charge["reserved"]
        day = charge["day"]
        if not isinstance(day, str) or type(tokens) is not int or tokens < 1:
            raise invalid()
        by_day[day] = by_day.get(day, 0) + tokens
    for day, debit in by_day.items():
        daily, calls, used = _usage(s, binding, day)
        if daily < debit or calls < len(charges) or used < sum(by_day.values()):
            raise invalid()
