"""The sales movers review's synthetic corpus and its answer key (lane 11A).

The expected answers below were worked out by hand from the corpus and are written in
docs/sales-movers-review/SPECIFICATION.md section 6. The oracle must reproduce them.
"""

import re
from datetime import date

import pytest
from workflow_studio_server.sales_movers import answer_key, corpus

# report date: (top ten in rank order, top-ten change, remainder count, remainder change,
#               unattributed change, unchanged count, missing, masked,
#               benchmark check, reconciliation, withheld check, route)
HAND_KEY = {
    "2026-03-02": (
        ["AO-104", "AO-102", "AO-108", "AO-113", "AO-114",
         "AO-106", "AO-107", "AO-103", "AO-109", "AO-110"],
        740, 4, 10, 0, 0, [], [], "matches", "balanced", "none", "ready_to_issue",
    ),
    "2026-03-03": (
        ["AO-102", "AO-106", "AO-105", "AO-109", "AO-104",
         "AO-107", "AO-110", "AO-108", "AO-112", "AO-103"],
        550, 4, -10, 0, 0, [], [], "matches", "balanced", "none", "ready_to_issue",
    ),
    "2026-03-04": (
        ["AO-108", "AO-112", "AO-103", "AO-115", "AO-105",
         "AO-111", "AO-114", "AO-107", "AO-102", "AO-109"],
        705, 4, 95, 0, 0, [], [], "matches", "balanced", "none", "ready_to_issue",
    ),
    "2026-03-05": (
        ["AO-108", "AO-103", "AO-110", "AO-113", "AO-101",
         "AO-114", "AO-105", "AO-112", "AO-102", "AO-115"],
        555, 2, 25, 40, 1, ["AO-107"], ["AO-109"],
        "matches", "withheld_values", "missing_and_masked", "check_findings",
    ),
    "2026-03-06": (
        ["AO-105", "AO-109", "AO-106", "AO-113", "AO-111",
         "AO-102", "AO-107", "AO-115", "AO-108", "AO-112"],
        1200, 5, -10, 0, 0, [], [], "differs", "balanced", "none", "check_findings",
    ),
    "2026-03-09": (
        ["AO-107", "AO-112", "AO-106", "AO-103", "AO-110",
         "AO-116", "AO-113", "AO-109", "AO-102", "AO-114"],
        115, 5, 105, 0, 0, [], [], "not_published", "balanced", "none", "check_findings",
    ),
    "2026-03-10": (
        ["AO-107", "AO-103", "AO-108", "AO-101", "AO-110", "AO-105", "AO-111"],
        50, 0, 0, 0, 8, [], [], "matches", "balanced", "none", "ready_to_issue",
    ),
    "2026-03-11": (
        ["AO-107", "AO-113", "AO-101", "AO-108", "AO-105",
         "AO-114", "AO-110", "AO-103", "AO-111", "AO-115"],
        590, 5, 15, 75, 0, [], [], "matches", "unexplained", "none", "check_findings",
    ),
}  # fmt: skip


def test_the_corpus_holds_eight_distinct_business_days_each_with_a_hand_worked_answer():
    assert list(HAND_KEY) == list(corpus.REPORT_DATES)
    assert len(set(corpus.REPORT_DATES)) == 8
    for item in corpus.DAYS:
        reported, compared = (date.fromisoformat(d) for d in (item.report_date, item.compared_with))
        assert reported.weekday() < 5 and compared.weekday() < 5 and compared < reported
        assert item.scenario
        assert corpus.day(item.report_date) is item
    with pytest.raises(KeyError):
        corpus.day("2026-03-07")


@pytest.mark.parametrize("report_date", list(HAND_KEY))
def test_the_oracle_gives_the_hand_worked_answer(report_date):
    got = answer_key.answer(corpus.day(report_date))
    (top, top_change, rest_count, rest_change, unattributed, unchanged, missing, masked,
     benchmark, reconciliation, withheld, route) = HAND_KEY[report_date]  # fmt: skip
    assert [mover["product_key"] for mover in got["top_movers"]] == top
    assert [mover["rank"] for mover in got["top_movers"]] == list(range(1, len(top) + 1))
    assert got["top_ten_change"] == top_change
    assert (got["remainder_count"], got["remainder_change"]) == (rest_count, rest_change)
    assert got["unattributed_change"] == unattributed
    assert got["unchanged_count"] == unchanged
    assert (got["missing_values"], got["masked_values"]) == (missing, masked)
    assert (got["benchmark_check"], got["reconciliation"]) == (benchmark, reconciliation)
    assert (got["withheld_check"], got["route"]) == (withheld, route)


@pytest.mark.parametrize("item", corpus.DAYS, ids=lambda item: item.report_date)
def test_the_remainder_and_the_unattributed_change_account_for_the_group_total(item):
    got = answer_key.answer(item)
    assert (
        got["top_ten_change"] + got["remainder_change"] + got["unattributed_change"]
        == item.group_total_change
    )
    for mover in got["top_movers"]:
        assert mover["current_volume"] - mover["prior_volume"] == mover["volume_change"] != 0
        assert mover["abs_change"] == abs(mover["volume_change"])


def test_each_scenario_exercises_what_its_name_says():
    first, ties, mapping, withheld, differs, unpublished, few, unexplained = corpus.DAYS
    # Equal absolute changes are broken by product key, whatever their sign.
    assert ties.changes["AO-102"] == -ties.changes["AO-106"]
    assert ties.changes["AO-103"] == -ties.changes["AO-111"]
    # A product that the read returns, with a change large enough to lead, is left out
    # when its mapping to the group is not in force: before it joins, after it leaves,
    # and when the mapping in force is to another group.
    assert first.changes["AO-115"] > max(abs(v) for k, v in first.changes.items() if k != "AO-115")
    assert mapping.changes["AO-104"] > max(abs(mapping.changes[k]) for k in ("AO-108", "AO-116"))
    assert mapping.changes["AO-116"] > abs(mapping.changes["AO-108"])
    assert not answer_key.in_group("AO-104", mapping.report_date)
    assert answer_key.in_group("AO-104", "2026-03-03")
    assert answer_key.in_group("AO-115", mapping.report_date)
    assert not answer_key.in_group("AO-115", "2026-03-03")
    assert answer_key.in_group("AO-116", withheld.report_date)
    assert not answer_key.in_group("AO-116", mapping.report_date)
    # Withheld figures are never a change of zero, and a withheld product outside the group
    # on that date is not reported.
    assert "AO-111" in withheld.changes and withheld.changes["AO-111"] == 0
    assert not set(withheld.withheld) & set(withheld.changes)
    assert withheld.withheld["AO-104"] == "masked"
    assert differs.benchmark_total_change != differs.group_total_change
    assert unpublished.benchmark_total_change is None
    assert sum(1 for change in few.changes.values() if change) < answer_key.TOP
    assert not unexplained.withheld


def test_every_mapping_history_is_ordered_and_never_overlaps():
    for key, history in corpus.MAPPINGS.items():
        assert re.fullmatch(r"AO-1[0-9]{2}", key)
        assert all(item.group in corpus.GROUPS for item in history)
        for item in history:
            assert item.mapped_from < item.mapped_until
        for earlier, later in zip(history, history[1:], strict=False):
            assert earlier.mapped_until <= later.mapped_from
    for item in corpus.DAYS:
        assert set(item.changes) | set(item.withheld) <= set(corpus.MAPPINGS)
        for key in item.changes:
            assert corpus.prior_volume(key) + item.changes[key] >= 0
