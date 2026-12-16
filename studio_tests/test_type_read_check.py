"""A certified type's own rule for reading its releases, runs and reviews."""

from contextlib import closing
from dataclasses import replace
from typing import Any

import pytest
from workflow_studio_server import type_packs
from workflow_studio_server.contracts import Denied

from studio_tests import sample_type
from studio_tests import test_certified_journey as journey
from studio_tests import test_pricing_runtime as pricing_runtime
from studio_tests.certified_support import offer
from studio_tests.test_certified_journey import (
    TEAM,
    Lab,
)
from studio_tests.test_model_operation_approval import _brief_workflow

# The journey's workspace, with every demo role signed in over HTTP.
open_lab = journey.open_lab
lab = journey.lab


def test_the_read_check_asks_the_governing_pack_and_nothing_else(lab, monkeypatch):
    asked: list[tuple[str, str]] = []

    def authorize(service, team, actor, permission):
        asked.append((actor, permission))
        if actor == "observer":
            raise Denied("ticket_read_denied", "This person cannot read tickets.", 403)

    offer(monkeypatch, replace(sample_type.PACK, authorize=authorize))
    ticket = lab.studio.release(TEAM, lab.released(sample_type.pinned_document())["id"])
    asked.clear()
    lab.studio.type_read_check(TEAM, "reviewer", ticket)
    assert asked == [("reviewer", "read")]
    with pytest.raises(Denied) as refused:
        lab.studio.type_read_check(TEAM, "observer", ticket)
    assert refused.value.code == "ticket_read_denied"

    asked.clear()
    uncertified = lab.studio.release(TEAM, _untyped_release(lab)["id"])
    lab.studio.type_read_check(TEAM, "reviewer", uncertified)
    assert asked == []

    offer(monkeypatch)
    lab.studio.type_read_check(TEAM, "reviewer", ticket)
    assert asked == []


def _untyped_release(lab: Lab) -> dict[str, Any]:
    document = _brief_workflow().model_dump(mode="json")
    saved = lab.save(document, role="developer")
    assert saved.status_code == 200, saved.text
    published = lab.publish(document["id"], saved.json()["revision"], role="developer")
    assert published.status_code == 200, published.text
    release: dict[str, Any] = published.json()
    return release


def test_the_read_check_is_skipped_for_the_pricing_review(tmp_path, monkeypatch):
    service, release = pricing_runtime._studio(tmp_path)
    with closing(service):
        pricing = type_packs.get("pricing-review")

        def refuse(*_):
            raise AssertionError("The Finance checks cover the pricing review.")

        offer(monkeypatch)
        monkeypatch.setattr(type_packs, "get", lambda *_args: replace(pricing, authorize=refuse))
        service.type_read_check("lab", "reviewer", service.release("lab", release["id"]))
