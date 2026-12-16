"""A stand-in for an active pricing review version 2 release, for tests only.

Version 2 cannot be released until its pack is offered (the SDK's per-line guideline block).
Until then the tests that exercise admission, review and download replace the release lookup
with this stand-in through pytest's monkeypatch. Nothing in the product can do this; the
gate itself is tested against the real lookup in `test_pricing_v2_release_gate.py`.
"""

from dataclasses import dataclass, field
from typing import Any

from workflow_studio_server.pricing_v2 import releases

WORKFLOW = "synthetic-pricing-v2"
ALL_NODES = ("check", "extract", "read-context", "read-request", "review", "save", "summarise")


@dataclass
class StandIn:
    release: dict[str, Any]
    active: bool = True
    resolved: list[str] = field(default_factory=list)

    def suspend(self) -> None:
        self.active = False


def active_release(
    monkeypatch: Any, guideline: dict[str, Any] | None = None, nodes: tuple[str, ...] = ALL_NODES
) -> StandIn:
    stand_in = StandIn(
        {
            "release_id": "rel_" + "0" * 24,
            "release_digest": "0" * 64,
            "workflow_id": WORKFLOW,
            "type_pin": {"id": "pricing-review", "version": 2, "digest": "0" * 64},
            "guideline": guideline
            or {"id": "pricing-v2-guidelines", "version": 1, "digest": "0" * 64},
            "nodes": sorted(nodes),
        }
    )

    def resolve(s: Any, team: str, workflow_id: str) -> dict[str, Any]:
        stand_in.resolved.append(workflow_id)
        if workflow_id != WORKFLOW or not stand_in.active:
            raise releases._inactive(workflow_id, None if workflow_id != WORKFLOW else "suspended")
        return dict(stand_in.release)

    monkeypatch.setattr(releases, "resolve", resolve)
    monkeypatch.setattr(releases, "still_active", lambda s, team, release_id: stand_in.active)
    monkeypatch.setattr(releases, "runnable", lambda s, team, release_id: stand_in.active)
    return stand_in


def pin_of(logic_pin: Any) -> dict[str, Any]:
    return {"id": logic_pin.id, "version": logic_pin.version, "digest": logic_pin.digest}


def installed_table() -> Any:
    """The pack's shipped guideline table: installed and approved by two people at seeding."""
    from workflow_studio_sdk.logic_contract import LogicPin
    from workflow_studio_server.packs.pricing_review_v2 import TABLE

    return LogicPin(id=TABLE.id, version=TABLE.version, digest=TABLE.digest)


def publish_unapproved(service: Any, team: str, owner: str = "developer") -> Any:
    """A new version of the table, published by its owner and not approved."""
    from workflow_studio_server.pricing_v2 import real

    source = real.GUIDELINE_CSV.replace(
        "Requested price is zero.", "Requested price is zero and needs a senior reviewer."
    )
    return real.publish_table(service, team, owner, source)
