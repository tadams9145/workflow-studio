"""Review status reports when a request must be decided, and whether a decision would be accepted.

Every expectation is checked against what the decision route actually does at the same clock.
"""

from contextlib import ExitStack
from datetime import timedelta

import pytest
from workflow_studio_server import finance, freshness, pricing_demo
from workflow_studio_server.finance_models import CaseUpdate

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.test_release_suspension import (
    START,
    Clock,
    Workspace,
    decision,
    supplier_release,
    waiting_review,
    workspace,
)

# Refusal codes the decision route may return for each blocker.
REFUSALS = {
    "not_pending": {"review_conflict", "review_not_waiting"},
    "release_inactive": {"release_inactive"},
    "review_expired": {"review_expired"},
    "evidence_stale": {"review_evidence_stale", "stale_source", "future_source"},
}


def at(seconds: float) -> str:
    return (START + timedelta(seconds=seconds)).isoformat()


def status(space: Workspace, review_id: str, role: str = "reviewer") -> dict:
    response = space[role].get(f"/api/review-status/{review_id}")
    assert response.status_code == 200, response.text
    return response.json()


def agrees(
    space: Workspace,
    review_id: str,
    blocker: str | None,
    *,
    also: set[str] = frozenset(),
    choice: str = "approve",
) -> dict:
    """Read the status, then submit a decision at the same clock and compare the outcomes."""
    entry = status(space, review_id)
    assert entry["checked_at"] == space.clock()
    assert entry["blocker"] == blocker, entry
    assert entry["can_decide"] is (blocker is None)
    assert status(space, review_id, "requester") == entry
    response = space["reviewer"].post(
        f"/api/reviews/{review_id}/decisions",
        decision(space, review_id, choice, key=f"decide-{review_id[-12:]}-{choice}").model_dump(
            mode="json"
        ),
    )
    if entry["can_decide"]:
        assert response.status_code == 200, response.text
    else:
        assert response.status_code == 409, response.text
        assert response.json()["code"] in REFUSALS[blocker] | also
    return entry


def test_supplier_review_status_matches_decide_at_every_clock_value(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "supplier-status")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        # Source data was observed at 0 and may be 3,600 seconds old when approved.
        # Packets created at 600 expire at 4,200.
        space.clock.at(600)
        reviews = {
            name: waiting_review(space, release_id, inputs, f"supplier-{name}-01")[1]
            for name in ("fresh", "edge", "stale", "expired", "suspended")
        }
        first = status(space, reviews["fresh"])
        assert first["status"] == "pending" and first["release_status"] == "active"
        assert first["expires_at"] == at(4200)
        assert first["evidence_valid_until"] == at(3600)
        assert first["decide_by"] == at(3600)

        space.clock.at(1000)
        space["release-owner"].client.quarantine(release_id)
        entry = agrees(space, reviews["suspended"], "release_inactive")
        assert entry["release_status"] == "quarantined"
        assert entry["decide_by"] == at(3600)
        space["release-owner"].client.restore(release_id)
        assert status(space, reviews["suspended"])["release_status"] == "published"
        agrees(space, reviews["suspended"], "release_inactive")
        space["release-owner"].client.activate(release_id)

        agrees(space, reviews["fresh"], None)
        decided = agrees(space, reviews["fresh"], "not_pending", choice="reject")
        assert decided["status"] == "approved" and decided["decide_by"] is None

        space.clock.at(3600)
        agrees(space, reviews["edge"], None)

        space.clock.at(3601)
        stale = agrees(space, reviews["stale"], "evidence_stale")
        assert stale["status"] == "pending" and stale["decide_by"] == at(3600)

        space.clock.at(4200)
        agrees(space, reviews["expired"], "review_expired")
        agrees(space, reviews["suspended"], "review_expired")

        # Once the worker marks the reviews expired they are no longer pending.
        while space.studio.work_next():
            pass
        swept = agrees(space, reviews["expired"], "not_pending")
        assert swept["status"] == "expired" and swept["decide_by"] is None
        assert swept["evidence_valid_until"] == at(3600)


def pricing_release(space: Workspace) -> str:
    spec = pricing_demo.workflow()
    space["analyst"].client.save(spec, 0)
    qualify_pricing_draft(space.studio, 1)
    release = space["analyst"].client.publish(spec.id, 1)
    space["release-owner"].client.activate(release["id"])
    return release["id"]


def pricing_review(space: Workspace, release_id: str, acr_id: str) -> str:
    inputs = pricing_demo.fresh_input(space.clock(), acr_id=acr_id)
    finance.update_case(
        space.studio,
        "lab",
        "requester",
        acr_id,
        CaseUpdate(dossier=inputs["dossier"], expected_generation=0, request_key=f"src-{acr_id}"),
    )
    return waiting_review(space, release_id, inputs, f"run-{acr_id}")[1]


def test_pricing_review_status_matches_decide_at_every_clock_value(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "pricing-status")
        release_id = pricing_release(space)
        reviews = {
            name: pricing_review(space, release_id, f"ACR-{number:04d}")
            for number, name in enumerate(("fresh", "edge", "stale", "expired", "suspended"))
        }
        first = status(space, reviews["fresh"])
        assert first["expires_at"] == at(3600)
        assert first["evidence_valid_until"] == at(1800)
        assert first["decide_by"] == at(1800)

        space.clock.at(600)
        space["release-owner"].client.quarantine(release_id)
        agrees(space, reviews["suspended"], "release_inactive")
        space["release-owner"].client.restore(release_id)
        space["release-owner"].client.activate(release_id)

        agrees(space, reviews["fresh"], None)
        agrees(space, reviews["fresh"], "not_pending", choice="reject")

        space.clock.at(1800)
        agrees(space, reviews["edge"], None)

        space.clock.at(1801)
        agrees(space, reviews["stale"], "evidence_stale")

        # Past expiry the evidence is also stale; the pricing check reports that first.
        space.clock.at(3600)
        agrees(space, reviews["expired"], "review_expired", also={"stale_source"})


def test_single_status_uses_the_review_route_access(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "access")
        supplier_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(supplier_id)
        _, supplier_review = waiting_review(space, supplier_id, inputs, "access-supplier-01")
        pricing_id = pricing_release(space)
        priced = pricing_review(space, pricing_id, "ACR-0100")

        studio = space.studio
        studio.put("principal", "outsider", "lab", {"enabled": True, "permissions": ["read"]})
        studio.put("principal", "nobody", "lab", {"enabled": True, "permissions": []})
        app = space["reviewer"].http.app
        for subject in ("outsider", "nobody", "reviewer", "requester", "developer"):
            http = stack.enter_context(type(space["reviewer"].http)(app))
            token, _ = app.state.sessions.mint("lab", subject)
            http.cookies.set("studio_session", token)
            for review_id in (supplier_review, priced):
                packet = http.get(f"/api/reviews/{review_id}")
                entry = http.get(f"/api/review-status/{review_id}")
                assert entry.status_code == packet.status_code, (subject, entry.text)
                if packet.status_code != 200:
                    assert entry.json()["code"] == packet.json()["code"]
                else:
                    assert entry.json()["review_id"] == review_id
                    assert entry.json()["run_id"] == packet.json()["packet"]["run_id"]
            listed = http.get("/api/review-status")
            inbox = http.get("/api/reviews")
            assert listed.status_code == inbox.status_code
            if inbox.status_code == 200:
                assert [e["review_id"] for e in listed.json()] == [
                    r["packet"]["id"] for r in inbox.json()
                ]
        # Without the Finance grant the pricing review is refused and left out of the list.
        outsider = stack.enter_context(type(space["reviewer"].http)(app))
        token, _ = app.state.sessions.mint("lab", "outsider")
        outsider.cookies.set("studio_session", token)
        refused = outsider.get(f"/api/review-status/{priced}")
        assert refused.status_code == 403
        assert priced not in {e["review_id"] for e in outsider.get("/api/review-status").json()}
        # A read-only outsider may not read the supplier packet (ID-14), so its status goes
        # with it; the run itself still opens without its content.
        assert supplier_review not in {
            e["review_id"] for e in outsider.get("/api/review-status").json()
        }
        withheld = outsider.get(f"/api/review-status/{supplier_review}")
        assert (withheld.status_code, withheld.json()["code"]) == (403, "content_not_permitted")
        nobody = stack.enter_context(type(space["reviewer"].http)(app))
        token, _ = app.state.sessions.mint("lab", "nobody")
        nobody.cookies.set("studio_session", token)
        denied = nobody.get(f"/api/review-status/{supplier_review}")
        assert (denied.status_code, denied.json()["code"]) == (403, "permission_denied")


def listed(space: Workspace, role: str = "reviewer") -> dict[str, dict]:
    response = space[role].get("/api/review-status")
    assert response.status_code == 200, response.text
    inbox = space[role].get("/api/reviews")
    assert inbox.status_code == 200, inbox.text
    entries = {entry["review_id"]: entry for entry in response.json()}
    assert list(entries) == [review["packet"]["id"] for review in inbox.json()]
    return entries


def unverifiable(entry: dict) -> None:
    assert entry["can_decide"] is False and entry["blocker"] is None, entry
    assert entry["status"] == "pending"
    assert entry["checked_at"] and entry["expires_at"]


def refused(space: Workspace, review_id: str) -> str:
    response = space["reviewer"].post(
        f"/api/reviews/{review_id}/decisions",
        decision(space, review_id, key=f"refused-{review_id[-12:]}").model_dump(mode="json"),
    )
    assert response.status_code >= 400, response.text
    return response.json()["code"]


def test_a_damaged_receipt_leaves_the_rest_of_the_review_status_readable(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "damaged-receipt")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        damaged_run, damaged = waiting_review(space, release_id, inputs, "damaged-0001")
        _, intact = waiting_review(space, release_id, inputs, "intact-0001")
        receipt_id = next(iter(space.studio.get("run", damaged_run, "lab")["receipts"].values()))
        receipt = space.studio.get("receipt", receipt_id, "lab")
        receipt["payload"] = {**receipt["payload"], "overwritten": True}
        space.studio.put("receipt", receipt_id, "lab", receipt)

        entries = listed(space)
        assert set(entries) == {damaged, intact}
        unverifiable(entries[damaged])
        assert entries[damaged]["release_status"] == "active"
        assert entries[damaged]["evidence_valid_until"] is None
        assert entries[damaged]["decide_by"] is None
        assert entries[intact]["can_decide"] is True and entries[intact]["blocker"] is None
        assert entries[intact]["decide_by"] == at(3600)
        assert status(space, damaged) == entries[damaged]
        assert refused(space, damaged) in {"evidence_integrity", "review_integrity"}
        agrees(space, intact, None)


def test_a_missing_governance_record_leaves_the_rest_of_the_review_status_readable(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "missing-governance")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        _, supplier = waiting_review(space, release_id, inputs, "governed-0001")
        priced = pricing_review(space, pricing_release(space), "ACR-0200")
        with space.studio.lock, space.studio.db:
            space.studio.db.execute(
                "DELETE FROM documents WHERE kind='release_governance' AND id=? AND team='lab'",
                (release_id,),
            )

        entries = listed(space)
        assert set(entries) == {supplier, priced}
        unverifiable(entries[supplier])
        assert entries[supplier]["release_status"] is None
        assert entries[supplier]["evidence_valid_until"] is None
        assert entries[priced]["can_decide"] is True and entries[priced]["blocker"] is None
        assert entries[priced]["release_status"] == "active"
        assert status(space, supplier) == entries[supplier]
        assert refused(space, supplier) == "release_inactive"
        agrees(space, priced, None)


@pytest.mark.parametrize("damage", ["removed", "overwritten"])
def test_an_unreadable_finance_run_leaves_only_its_review_out_of_the_list(tmp_path, damage):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, f"finance-run-{damage}")
        supplier_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(supplier_id)
        _, supplier = waiting_review(space, supplier_id, inputs, "kept-supplier-01")
        pricing_id = pricing_release(space)
        broken = pricing_review(space, pricing_id, "ACR-0300")
        kept = pricing_review(space, pricing_id, "ACR-0301")
        run_id = space.studio.get("review", broken, "lab")["packet"]["run_id"]
        with space.studio.lock, space.studio.db:
            if damage == "removed":
                space.studio.db.execute(
                    "DELETE FROM documents WHERE kind='run' AND id=? AND team='lab'", (run_id,)
                )
            else:
                space.studio.db.execute(
                    "UPDATE documents SET body=json_set(body, '$.status', 'completed') "
                    "WHERE kind='run' AND id=? AND team='lab'",
                    (run_id,),
                )

        for role in ("reviewer", "requester"):
            response = space[role].get("/api/review-status")
            assert response.status_code == 200, response.text
            entries = {entry["review_id"]: entry for entry in response.json()}
            assert set(entries) == {supplier, kept}
            assert entries[kept]["can_decide"] is True
            assert status(space, kept, role) == entries[kept]
            assert status(space, supplier, role) == entries[supplier]
        assert space["reviewer"].get(f"/api/review-status/{broken}").status_code in {404, 409}


@pytest.mark.parametrize("damage", ["removed", "mismatched"])
def test_no_deadline_is_reported_without_verified_source_bindings(tmp_path, damage):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, f"source-{damage}")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        run_id, unbound = waiting_review(space, release_id, inputs, "unbound-0001")
        _, intact = waiting_review(space, release_id, inputs, "bound-0001")
        studio = space.studio
        bindings = [
            receipt_id
            for receipt_id in studio.get("run", run_id, "lab")["receipts"].values()
            if studio.get("receipt_source", receipt_id, "lab", required=False) is not None
        ]
        assert bindings
        if damage == "removed":
            with studio.lock, studio.db:
                studio.db.execute(
                    "DELETE FROM documents WHERE kind='receipt_source' AND id=? AND team='lab'",
                    (bindings[0],),
                )
        else:
            pinned = studio.get("receipt_source", bindings[0], "lab")
            studio.put("receipt_source", bindings[0], "lab", {**pinned, "receipt_digest": "0" * 64})

        entries = listed(space)
        unverifiable(entries[unbound])
        assert entries[unbound]["release_status"] == "active"
        assert entries[unbound]["evidence_valid_until"] is None
        assert entries[unbound]["decide_by"] is None
        assert status(space, unbound) == entries[unbound]
        assert refused(space, unbound) == "review_source_unverified"
        assert entries[intact]["decide_by"] == at(3600)
        agrees(space, intact, None)


def test_evidence_dated_after_the_clock_is_reported_as_stale(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "future-evidence")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        _, supplier = waiting_review(space, release_id, inputs, "future-0001")
        priced = pricing_review(space, pricing_release(space), "ACR-0300")

        # Source data for both reviews was observed at 0.
        space.clock.at(-1)
        entry = agrees(space, supplier, "evidence_stale")
        assert entry["decide_by"] == at(3600)
        agrees(space, priced, "evidence_stale")
        space.clock.at(0)
        agrees(space, supplier, None)
        agrees(space, priced, None)


def test_a_tighter_server_policy_sets_the_deadline_but_not_the_packet_expiry(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "tight-policy")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        space.clock.at(600)
        early, late = (
            waiting_review(space, release_id, inputs, f"tight-{n}-0001")[1] for n in (1, 2)
        )
        space.studio.review_policy = freshness.Policy(expires_after_seconds=60)

        space.clock.at(659)
        entry = agrees(space, early, None)
        assert entry["expires_at"] == at(4200)
        assert entry["decide_by"] == at(660)
        space.clock.at(660)
        entry = agrees(space, late, "review_expired")
        assert entry["expires_at"] == at(4200)
        assert entry["decide_by"] == at(660)


def test_a_refusal_the_status_does_not_name_reports_no_blocker(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "unnamed-refusal")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        run_id, review_id = waiting_review(space, release_id, inputs, "unnamed-0001")
        receipt_id = next(iter(space.studio.get("run", run_id, "lab")["receipts"].values()))
        operation_id = space.studio.get("receipt", receipt_id, "lab")["operation_id"]
        operation = space.studio.get("operation", operation_id, "lab")
        space.studio.put("operation", operation_id, "lab", {**operation, "status": "revoked"})

        entry = status(space, review_id)
        assert entry["can_decide"] is False and entry["blocker"] is None
        assert entry["release_status"] == "active"
        assert entry["decide_by"] is None and entry["evidence_valid_until"] is None
        before = space.studio.get("review", review_id, "lab")
        assert refused(space, review_id) == "operation_revoked"
        assert space.studio.get("review", review_id, "lab") == before


class Ticking(Clock):
    """A clock that moves forward one second every time it is read."""

    def __call__(self) -> str:
        value = super().__call__()
        self.now += timedelta(seconds=1)
        return value


def test_every_check_in_an_entry_uses_the_moment_it_reports(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "one-moment")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        space.clock.at(600)
        _, review_id = waiting_review(space, release_id, inputs, "moment-0001")
        ticking = Ticking()
        ticking.at(3600)
        space.studio.clock = ticking
        entry = status(space, review_id)
        # The source limit is 3,600 seconds: later reads would find the evidence stale.
        assert entry["checked_at"] == at(3600)
        assert entry["blocker"] is None
        assert entry["can_decide"] is True
        assert space.studio.clock is ticking


@pytest.mark.parametrize("field", ["status", "inputs"])
def test_a_run_record_that_lacks_a_needed_field_never_fails_the_status_list(tmp_path, field):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, f"run-without-{field}")
        supplier_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(supplier_id)
        _, supplier = waiting_review(space, supplier_id, inputs, "kept-supplier-02")
        pricing_id = pricing_release(space)
        broken = pricing_review(space, pricing_id, "ACR-0310")
        kept = pricing_review(space, pricing_id, "ACR-0311")
        run_id = space.studio.get("review", broken, "lab")["packet"]["run_id"]
        run = space.studio.get("run", run_id, "lab")
        # Stored with a valid signature, so only its shape is wrong.
        space.studio.put("run", run_id, "lab", {k: v for k, v in run.items() if k != field})

        for role in ("reviewer", "requester"):
            response = space[role].get("/api/review-status")
            assert response.status_code == 200, response.text
            entries = {entry["review_id"]: entry for entry in response.json()}
            assert {supplier, kept} <= set(entries)
            assert entries[kept]["can_decide"] is True
            if broken in entries:
                unverifiable(entries[broken])
                assert entries[broken]["decide_by"] is None
        single = space["reviewer"].get(f"/api/review-status/{broken}")
        assert single.status_code in {200, 409}, single.text
        if single.status_code == 200:
            unverifiable(single.json())


def test_no_deadline_is_reported_when_the_current_source_cannot_be_verified(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "current-source")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        _, review_id = waiting_review(space, release_id, inputs, "current-source-01")
        assert listed(space)[review_id]["decide_by"] == at(3600)
        space.studio.put("fixture_source", "supplier.lookup.v1", "lab", {})

        entry = listed(space)[review_id]
        unverifiable(entry)
        assert entry["evidence_valid_until"] is None and entry["decide_by"] is None
        assert status(space, review_id) == entry
        assert refused(space, review_id) == "review_source_unverified"
