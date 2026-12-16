"""Evidence binding and origin admission (lane 7I, BU-11).

Every receipt names the evidence it was computed from in its lineage: for each input
field, the receipt it was read from, that receipt's origin and the digest of the value.
A packet stands only while every receipt in it was computed from the packet's own
evidence. An origin the Studio does not know is refused where it is consumed, never
silently relabelled.
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from workflow_studio_sdk.contracts import bound_value

from .contracts import Binding, Denied, digest

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

# The origins a step or a review may consume. "saved_result" labels a final result and
# is never an input; anything else is unknown provenance.
CONSUMABLE = frozenset({"caller", "synthetic_source", "derived", "human_decision", "ai_draft"})


def consumed(origin: Any) -> str:
    if type(origin) is not str or origin not in CONSUMABLE:
        raise Denied("origin_unknown", "A value of unknown origin cannot be used here.", 409)
    return origin


def consumed_all(origins: Iterable[Any]) -> list[str]:
    return [consumed(origin) for origin in origins]


def _mismatch() -> Denied:
    return Denied(
        "review_evidence_mismatch",
        "A receipt in this packet was computed from other evidence. Prepare a new proposal.",
        409,
    )


def check(s: "WorkflowRuntime", team: str, run: dict[str, Any], receipt_ids: list[str]) -> None:
    """Refuse unless every receipt was computed from evidence inside this set."""
    allowed = set(receipt_ids)
    for receipt_id in receipt_ids:
        receipt = s.receipt(team, run["id"], receipt_id)
        if receipt["operation_id"] == "review" and receipt["origin"] == "human_decision":
            # A decision receipt is bound to its packet's digest, not to field lineage.
            continue
        values: dict[str, Any] = {}
        try:
            for field, entry in receipt["lineage"].items():
                ref = entry["receipt_id"]
                if ref is None:
                    if entry["source"] != "input":
                        raise ValueError
                    payload, origin = run["inputs"], "caller"
                else:
                    if ref not in allowed:
                        raise ValueError
                    upstream = s.receipt(team, run["id"], ref)
                    if upstream["node_id"] != entry["source"]:
                        raise ValueError
                    payload, origin = upstream["payload"], consumed(upstream["origin"])
                binding = Binding(
                    source=entry["source"], field=entry["field"], path=entry.get("path", [])
                )
                exists, value = bound_value(payload, binding)
                if (
                    not exists
                    or entry["origin"] != origin
                    or digest(value) != entry["value_digest"]
                ):
                    raise ValueError
                values[field] = value
        except (KeyError, TypeError, ValueError):
            raise _mismatch() from None
        if digest(values) != receipt["request_digest"]:
            raise _mismatch()
