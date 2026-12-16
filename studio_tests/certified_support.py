"""Shared steps for the tests of certified types offered, withdrawn and installed."""

from typing import Any

from workflow_studio_server import type_packs
from workflow_studio_server.runtime import Studio

INPUTS: dict[str, Any] = {"age_minutes": 10, "severity": "normal", "contract_tier": "standard"}


def documents(studio: Studio) -> set[tuple[str, ...]]:
    """Every stored row by kind, ID, workspace and digest, to show nothing was written."""
    with studio.lock:
        rows = studio.db.execute("SELECT kind, id, team, digest FROM documents").fetchall()
    return {tuple(row) for row in rows}


def offer(monkeypatch: Any, *packs: type_packs.TypePack) -> None:
    """Have the Studio offer the pricing review and exactly these other packs from now on."""
    found = [type_packs.get("pricing-review"), *packs]
    registry = (tuple(found), {pack.descriptor.pin(): pack for pack in found})
    monkeypatch.setattr(type_packs, "_registry", lambda: registry)
