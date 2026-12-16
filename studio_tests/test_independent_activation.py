"""Who may activate a version: never a person who edited, submitted or confirmed it (D7)."""

from typing import Any

import pytest
from workflow_studio_server.contracts import Denied
from workflow_studio_server.runtime import Studio

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests import sample_type
from studio_tests.test_certified_journey import TEAM, Lab, _refused
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab

WORKFLOW = "independent-ticket"
BARRED = "independent_activator_required"


def _document() -> dict[str, Any]:
    return sample_type.pinned_document(workflow_id=WORKFLOW)


def _save(lab: Lab, role: str, revision: int = 0, **changes: Any) -> int:
    saved = lab.save({**_document(), **changes}, revision, role=role)
    assert saved.status_code == 200, saved.text
    number: int = saved.json()["revision"]
    return number


def _confirm(lab: Lab, role: str, revision: int) -> None:
    path = f"/api/workflows/{WORKFLOW}/cases"
    current = lab[role].get(path, params={"revision": revision})
    assert current.status_code == 200, current.text
    tested = lab[role].post(
        f"{path}/test", json={"revision": revision, "cases": current.json()["cases"]}
    )
    assert tested.status_code == 200, tested.text
    state = tested.json()
    confirmed = lab[role].post(
        f"{path}/confirm",
        json={
            "revision": revision,
            "results_digest": state["run"]["results_digest"],
            "summary_digest": state["summary"]["digest"],
        },
    )
    assert confirmed.status_code == 200 and confirmed.json()["ready"], confirmed.text


def _publish(lab: Lab, role: str, revision: int) -> dict[str, Any]:
    published = lab.publish(WORKFLOW, revision, role=role)
    assert published.status_code == 200, published.text
    release: dict[str, Any] = published.json()
    return release


def _may_activate(lab: Lab, *roles: str) -> None:
    for role in roles:
        lab.studio.grant(TEAM, role, "activate", actor="grant_admin")
        lab.studio.grant(TEAM, role, "manage_releases", actor="grant_admin")


def _activate(lab: Lab, role: str, release_id: str) -> Any:
    return lab[role].post(f"/api/releases/{release_id}/activate", json={})


def _barred(lab: Lab, role: str, release_id: str) -> None:
    before = lab.studio.get("release_governance", release_id, TEAM)
    response = _activate(lab, role, release_id)
    assert response.status_code == 403, f"{role} was not refused: {response.text}"
    body = _refused(response, 403, BARRED)
    assert body["message"] == "Another person must activate this release."
    assert lab.studio.get("release_governance", release_id, TEAM) == before


def _active(lab: Lab, role: str, release_id: str) -> None:
    activated = _activate(lab, role, release_id)
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"


def test_the_person_who_submitted_a_certified_version_may_not_activate_it(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "developer", revision)
    release = _publish(lab, "analyst", revision)
    _may_activate(lab, "analyst")
    governance = lab.studio.get("release_governance", release["id"], TEAM)
    assert governance["publisher"] == "analyst" and "analyst" not in governance["authors"]

    _barred(lab, "analyst", release["id"])
    _active(lab, "release-owner", release["id"])


def test_the_person_who_confirmed_the_cases_and_summary_may_not_activate_it(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "analyst", revision)
    release = _publish(lab, "developer", revision)
    _may_activate(lab, "analyst")
    governance = lab.studio.get("release_governance", release["id"], TEAM)
    assert "analyst" not in governance["authors"] and governance["publisher"] == "developer"
    evidence = lab.studio.get("type_release_evidence", release["id"], TEAM)
    assert evidence["confirmation"]["confirmed_by"] == "analyst"

    _barred(lab, "analyst", release["id"])
    _active(lab, "release-owner", release["id"])


def test_an_editor_is_still_barred(lab):
    revision = _save(lab, "analyst")
    _confirm(lab, "developer", revision)
    release = _publish(lab, "developer", revision)
    _may_activate(lab, "analyst")

    _barred(lab, "analyst", release["id"])
    _active(lab, "release-owner", release["id"])


def test_the_bar_holds_again_after_a_suspension_and_restore(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "analyst", revision)
    release = _publish(lab, "developer", revision)
    _may_activate(lab, "analyst")
    _active(lab, "release-owner", release["id"])
    for step in ("quarantine", "restore"):
        moved = lab["release-owner"].post(f"/api/releases/{release['id']}/{step}", json={})
        assert moved.status_code == 200, moved.text
    assert lab.studio.get("release_governance", release["id"], TEAM)["status"] == "published"

    _barred(lab, "analyst", release["id"])
    _active(lab, "release-owner", release["id"])
    # Activating an already active version is refused to a barred person too.
    _barred(lab, "analyst", release["id"])


def test_a_restore_does_not_unbar_the_submitter(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "developer", revision)
    release = _publish(lab, "analyst", revision)
    _may_activate(lab, "analyst")
    _active(lab, "release-owner", release["id"])
    for step in ("quarantine", "restore"):
        moved = lab["release-owner"].post(f"/api/releases/{release['id']}/{step}", json={})
        assert moved.status_code == 200, moved.text

    _barred(lab, "analyst", release["id"])


def test_a_second_person_who_only_repeats_a_submission_is_not_barred(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "developer", revision)
    release = _publish(lab, "developer", revision)
    again = _publish(lab, "analyst", revision)
    assert again["id"] == release["id"]
    governance = lab.studio.get("release_governance", release["id"], TEAM)
    assert governance["publisher"] == "developer"
    _may_activate(lab, "analyst")

    _active(lab, "analyst", release["id"])


def test_only_the_confirmation_frozen_with_the_release_bars(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "analyst", revision)
    first = _publish(lab, "developer", revision)
    # A later revision is confirmed by someone else; it does not move the bar on version 1.
    lab.studio.grant(TEAM, "release-owner", "author", actor="grant_admin")
    later = _save(lab, "developer", revision, name="Revised ticket intake")
    _confirm(lab, "release-owner", later)
    _may_activate(lab, "analyst")

    _barred(lab, "analyst", first["id"])
    _active(lab, "release-owner", first["id"])


def test_an_uncertified_version_bars_its_editor_and_submitter_and_no_one_else(tmp_path):
    studio = Studio(tmp_path / "uncertified.sqlite")
    try:
        bundle = make_bundle()
        draft = studio.import_workflow(TEAM, bundle.dumps(), actor="author")
        for operation in bundle.content.operations:
            studio.approve(TEAM, operation.id, actor="approver")
        release = studio.publish(
            TEAM, bundle.content.workflow.id, draft["revision"], actor="publisher"
        )
        assert studio.release_type(release) is None

        for barred in ("author", "publisher"):
            studio.grant(TEAM, barred, "activate", actor="grant_admin")
            try:
                studio.activate(TEAM, release["id"], actor=barred)
            except Denied as error:
                assert (error.code, error.status) == (BARRED, 403)
            else:
                raise AssertionError(f"{barred} activated a version they may not")
        studio.grant(TEAM, "approver", "activate", actor="grant_admin")
        assert studio.activate(TEAM, release["id"], actor="approver")["status"] == "active"
    finally:
        studio.close()


def test_the_pricing_confirmer_is_barred_by_the_pricing_evidence(tmp_path):
    from workflow_studio_server import pricing_demo
    from workflow_studio_server.demo_identities import seed_demo
    from workflow_studio_server.row_auth import disposable_store_key

    from studio_tests.pricing_fixtures import qualify_pricing_draft

    studio = Studio(tmp_path / "pricing.sqlite", key_provider=disposable_store_key())
    try:
        seed_demo(studio, TEAM)
        spec = pricing_demo.workflow()
        draft = studio.save(TEAM, spec, 0, actor="developer")
        qualify_pricing_draft(studio, draft["revision"])  # confirmed by the analyst
        release = studio.publish(TEAM, spec.id, draft["revision"], actor="developer")
        evidence = studio.get("pricing_release_evidence", release["id"], TEAM)
        assert evidence["confirmation"]["confirmed_by"] == "analyst"
        studio.grant(TEAM, "analyst", "activate", actor="grant_admin")

        try:
            studio.activate(TEAM, release["id"], actor="analyst")
        except Denied as error:
            assert (error.code, error.status) == (BARRED, 403)
        else:
            raise AssertionError("The confirmer activated the pricing version.")
        assert studio.activate(TEAM, release["id"], actor="release-owner")["status"] == "active"
    finally:
        studio.close()


def test_a_governance_record_without_its_publisher_is_refused_not_guessed(tmp_path):
    from workflow_studio_server import finance

    studio = Studio(tmp_path / "legacy-record.sqlite")
    try:
        bundle = make_bundle()
        draft = studio.import_workflow(TEAM, bundle.dumps(), actor="author")
        for operation in bundle.content.operations:
            studio.approve(TEAM, operation.id, actor="approver")
        release = studio.publish(TEAM, bundle.content.workflow.id, draft["revision"])
        record = studio.get("release_governance", release["id"], TEAM)
        del record["publisher"]
        with finance.transaction(studio):
            finance.write(studio, TEAM, "release_governance", release["id"], record)
        studio.grant(TEAM, "approver", "activate", actor="grant_admin")

        try:
            studio.activate(TEAM, release["id"], actor="approver")
        except Denied as error:
            assert (error.code, error.status) == ("release_inactive", 409)
        else:
            raise AssertionError("A record without its publisher was activated.")
    finally:
        studio.close()


# The bar is decided first and does not depend on the kind of workspace ---------------------


def _pricing_release(path: Any, key: Any) -> str:
    from workflow_studio_server import pricing_demo
    from workflow_studio_server.demo_identities import seed_demo

    from studio_tests.pricing_fixtures import qualify_pricing_draft

    studio = Studio(path, key_provider=key)
    try:
        seed_demo(studio, TEAM)
        spec = pricing_demo.workflow()
        draft = studio.save(TEAM, spec, 0, actor="developer")
        qualify_pricing_draft(studio, draft["revision"])  # confirmed by the analyst
        release = studio.publish(TEAM, spec.id, draft["revision"], actor="developer")
        for person in ("analyst", "developer"):
            studio.grant(TEAM, person, "activate", actor="grant_admin")
        release_id: str = release["id"]
        return release_id
    finally:
        studio.close()


def _refused_to(studio: Studio, actor: str, release_id: str) -> None:
    try:
        studio.activate(TEAM, release_id, actor=actor)
    except Denied as error:
        assert (error.code, error.status) == (BARRED, 403), error.code
    else:
        raise AssertionError(f"{actor} activated a version they may not.")


def test_the_frozen_confirmer_is_barred_in_a_rehearsal_workspace_too(tmp_path):
    from workflow_studio_server.row_auth import disposable_store_key

    path, key = tmp_path / "flagged.sqlite", disposable_store_key()
    release_id = _pricing_release(path, key)
    studio = Studio(path, key_provider=key, _case_rehearsal=True)
    try:
        _refused_to(studio, "analyst", release_id)
        assert studio.activate(TEAM, release_id, actor="release-owner")["status"] == "active"
        studio.quarantine(TEAM, release_id, actor="release-owner")
        studio.restore(TEAM, release_id, actor="release-owner")
        _refused_to(studio, "analyst", release_id)
        _refused_to(studio, "developer", release_id)
    finally:
        studio.close()


def test_a_barred_confirmer_is_told_only_that_another_person_must_activate(lab):
    from studio_tests.test_certified_journey import _withdraw_rule_approval

    revision = _save(lab, "developer")
    _confirm(lab, "analyst", revision)
    release = _publish(lab, "developer", revision)
    _may_activate(lab, "analyst")
    _active(lab, "release-owner", release["id"])
    moved = lab["release-owner"].post(f"/api/releases/{release['id']}/quarantine", json={})
    assert moved.status_code == 200, moved.text
    # Suspended: anyone else would be told release_state.
    _refused(_activate(lab, "release-owner", release["id"]), 409, "release_state")
    _barred(lab, "analyst", release["id"])

    restored = lab["release-owner"].post(f"/api/releases/{release['id']}/restore", json={})
    assert restored.status_code == 200, restored.text
    _withdraw_rule_approval(lab)
    # Rule no longer approved: anyone else would be told rule_unapproved.
    _refused(_activate(lab, "release-owner", release["id"]), 409, "rule_unapproved")
    _barred(lab, "analyst", release["id"])


def test_a_certified_release_without_stored_evidence_still_needs_it(lab):
    revision = _save(lab, "developer")
    lab.studio._case_rehearsal = True
    release = _publish(lab, "developer", revision)
    lab.studio._case_rehearsal = False
    assert lab.studio.get("type_release_evidence", release["id"], TEAM, required=False) is None
    _may_activate(lab, "developer")

    _barred(lab, "developer", release["id"])
    _refused(_activate(lab, "release-owner", release["id"]), 404, "type_evidence_unavailable")


# Damaged evidence: editors and the submitter first, then the one table, fail closed ---------

UNAVAILABLE = "This release has no case evidence. Submit it again from the case panel."
UNVERIFIED = "Stored evidence could not be verified. Start a fresh run after investigation."


def _refusal(studio: Studio, actor: str, release_id: str) -> tuple[str, int, str] | str:
    try:
        return str(studio.activate(TEAM, release_id, actor=actor)["status"])
    except Denied as error:
        return (error.code, error.status, error.message)


def _damaged_pricing(tmp_path: Any, damage: Any, flagged: bool) -> tuple[Studio, str]:
    from workflow_studio_server.row_auth import disposable_store_key

    path, key = tmp_path / "damaged.sqlite", disposable_store_key()
    release_id = _pricing_release(path, key)
    studio = Studio(path, key_provider=key)
    try:
        damage(studio, release_id)
    finally:
        studio.close()
    return Studio(path, key_provider=key, _case_rehearsal=flagged), release_id


@pytest.mark.parametrize("flagged", [False, True], ids=["workspace", "rehearsal"])
def test_evidence_without_a_confirmation_stops_everyone(tmp_path, flagged):
    def damage(studio: Studio, release_id: str) -> None:
        evidence = studio.get("pricing_release_evidence", release_id, TEAM)
        studio.put("pricing_release_evidence", release_id, TEAM, {**evidence, "confirmation": None})

    studio, release_id = _damaged_pricing(tmp_path, damage, flagged)
    try:
        refused = ("pricing_evidence_unavailable", 404, UNAVAILABLE)
        assert _refusal(studio, "analyst", release_id) == refused  # the original confirmer
        assert _refusal(studio, "release-owner", release_id) == refused
        assert _refusal(studio, "developer", release_id)[0] == BARRED  # edited and submitted
        assert studio.get("release_governance", release_id, TEAM)["status"] == "published"
    finally:
        studio.close()


@pytest.mark.parametrize("flagged", [False, True], ids=["workspace", "rehearsal"])
def test_unreadable_evidence_still_bars_the_editor_and_submitter_first(tmp_path, flagged):
    def damage(studio: Studio, release_id: str) -> None:
        studio.put("pricing_release_evidence", release_id, TEAM, ["unreadable"])

    studio, release_id = _damaged_pricing(tmp_path, damage, flagged)
    try:
        assert _refusal(studio, "developer", release_id) == (
            BARRED,
            403,
            "Another person must activate this release.",
        )
        for person in ("analyst", "release-owner"):
            assert _refusal(studio, person, release_id) == ("integrity_failed", 409, UNVERIFIED)
    finally:
        studio.close()


@pytest.mark.parametrize("flagged", [False, True], ids=["workspace", "rehearsal"])
def test_a_row_in_the_other_evidence_table_is_never_read(tmp_path, flagged):
    def damage(studio: Studio, release_id: str) -> None:
        evidence = studio.get("pricing_release_evidence", release_id, TEAM)
        confirmation = {**evidence["confirmation"], "confirmed_by": "release-owner"}
        studio.put(
            "type_release_evidence", release_id, TEAM, {**evidence, "confirmation": confirmation}
        )

    studio, release_id = _damaged_pricing(tmp_path, damage, flagged)
    try:
        assert _refusal(studio, "analyst", release_id)[0] == BARRED
        assert _refusal(studio, "release-owner", release_id) == "active"
    finally:
        studio.close()


@pytest.mark.parametrize("flagged", [False, True], ids=["workspace", "rehearsal"])
def test_a_separate_editor_and_submitter_are_barred_before_unreadable_evidence(lab, flagged):
    revision = _save(lab, "developer")
    _confirm(lab, "developer", revision)
    release = _publish(lab, "analyst", revision)
    _may_activate(lab, "analyst", "developer")
    lab.studio.put("type_release_evidence", release["id"], TEAM, ["unreadable"])
    lab.studio._case_rehearsal = flagged

    _barred(lab, "developer", release["id"])  # edited the draft
    _barred(lab, "analyst", release["id"])  # first submitted the version
    unverified = _activate(lab, "release-owner", release["id"])
    _refused(unverified, 409, "integrity_failed")
