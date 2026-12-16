"""A breakage aimed at a part the type does not have is reported as not applicable, and is
never counted as caught."""

import pytest

from scripts import type_rehearsal_breakage_check as breakage_check

BREAKAGE = {
    "name": "draft-blank",
    "what": "The AI draft in the reviewer's packet is blank",
    "step": "approved",
    "must": {"region": "the review packet", "kind": "cell differs"},
    "needs": "draft",
}


def test_a_breakage_needing_a_part_the_type_lacks_does_not_apply_and_is_not_caught():
    row = breakage_check.inapplicable(BREAKAGE, {"draft": False, "rule": True})
    assert row is not None
    assert row["ok"] is False and row["applies"] is False
    assert row["wrong"] == []
    assert breakage_check.table([row])[1] == (
        "draft-blank | step 9 | no step | not applicable: the type has no draft"
    )
    assert breakage_check.wrong_rows([row]) == []


def test_a_breakage_for_a_part_the_type_has_or_needing_nothing_is_run():
    assert breakage_check.inapplicable(BREAKAGE, {"draft": True, "rule": True}) is None
    plain = {key: value for key, value in BREAKAGE.items() if key != "needs"}
    assert breakage_check.inapplicable(plain, {"draft": False, "rule": False}) is None
    with pytest.raises(ValueError):
        breakage_check.inapplicable({**BREAKAGE, "needs": "model"}, {"draft": True, "rule": True})


def test_a_run_row_that_is_wrong_still_fails_the_check():
    caught = {"breakage": "a", "ok": True, "wrong": []}
    missed = {"breakage": "b", "ok": False, "wrong": ["did not apply"]}
    assert breakage_check.wrong_rows([caught, missed]) == ["b"]
