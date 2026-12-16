"""H8-02: the Releases view offers Activate only to a person the server would let activate.

Its version list says, for the person reading it, whether they may activate each submitted
version. It names nobody: not the editors, the submitter or the person who confirmed the cases.
The server's own refusal is unchanged.
"""

from studio_tests.test_certified_journey import TEAM
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_independent_activation import (
    WORKFLOW,
    _active,
    _barred,
    _confirm,
    _may_activate,
    _publish,
    _save,
)


def _offer(lab, role, release_id):
    listed = lab[role].get(f"/api/workflows/{WORKFLOW}/versions")
    assert listed.status_code == 200, listed.text
    (entry,) = [v for v in listed.json()["versions"] if v["release_id"] == release_id]
    return entry


def test_the_confirmer_is_not_offered_activate_and_an_independent_owner_is(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "analyst", revision)
    release = _publish(lab, "developer", revision)
    # The confirmer later holds the release owner's rights.
    _may_activate(lab, "analyst")

    assert _offer(lab, "analyst", release["id"])["activatable"] is False
    assert _offer(lab, "release-owner", release["id"])["activatable"] is True
    # The server's refusal is the same as before, in its generic words.
    _barred(lab, "analyst", release["id"])
    _active(lab, "release-owner", release["id"])
    # Once active, nobody is offered Activate.
    assert _offer(lab, "release-owner", release["id"])["activatable"] is False


def test_editors_submitters_and_people_without_the_right_are_not_offered_activate(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "analyst", revision)
    release = _publish(lab, "developer", revision)
    _may_activate(lab, "developer")  # edited and submitted it
    for role in ("developer", "requester", "reviewer"):
        assert _offer(lab, role, release["id"])["activatable"] is False, role
    assert _offer(lab, "release-owner", release["id"])["activatable"] is True


def test_the_version_list_names_no_editor_submitter_or_confirmer(lab):
    revision = _save(lab, "developer")
    _confirm(lab, "analyst", revision)
    release = _publish(lab, "developer", revision)
    entry = _offer(lab, "release-owner", release["id"])
    assert not {"authors", "publisher", "confirmed_by", "confirmer"} & entry.keys()
    text = lab["release-owner"].get(f"/api/workflows/{WORKFLOW}/versions").text
    assert '"developer"' not in text and '"analyst"' not in text
    assert lab.studio.get("release_governance", release["id"], TEAM)["status"] == "published"
