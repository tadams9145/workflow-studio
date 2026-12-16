"""What the three anchor alert rules do with the timestamps lane 7E's writer actually sends.

The clocks, as lane 7E stated them: `TimeGenerated` is the `sent_at` of every delivery attempt
(the first delivery, a retry or replay, and the hourly heartbeat). `Entry.time` is the original,
hash-bound event time, the same on every copy of an anchor, a restored one included. The rule
definition is an identity transformation and the runtime never uses the service's own
`ingestion_time()`.

These tests run the rules' OWN query text from alerts.bicep, through the small interpreter in
kql_subset.py, against synthetic rows, with each rule's window applied to `TimeGenerated` the way
a scheduled query rule is assumed to apply it. They are not live evidence. The interpreter is not
Kusto, the window assumption is the platform's, and nothing was run in a workspace: what that
leaves is listed in audit-anchors.md under "Operator validation".
"""

from __future__ import annotations

import itertools
import json
import random
import re
from datetime import UTC, datetime

import pytest

from deploy.tests import kql_subset as kql
from deploy.tests.paper_lane_support import PLATFORM, read

ALERTS = PLATFORM / "modules" / "alerts.bicep"
NAMES = json.loads(read(PLATFORM / "telemetry-names.json"))["names"]
NOW = 1_800_000_000
HOUR = 3600
MINUTE = 60
TABLE = NAMES["anchorTable"]


def rule(name: str) -> tuple[str, int]:
    """A rule's query, with its names filled in from telemetry-names.json, and its window."""
    block = re.search(rf"name: '{name}'.*?\n  \}}", read(ALERTS), re.DOTALL).group(0)
    query = re.search(r"query: '(.*)'", block).group(1)
    query = re.sub(r"\$\{telemetryNames\.(\w+)\}", lambda m: NAMES[m.group(1)], query)
    return query, kql.duration(re.search(r"window: '(\w+)'", block).group(1))


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


def anchor(store, team, sequence, digest, *, sent, event=None):
    """One delivery of one anchor: `sent` is the delivery's own time (`TimeGenerated`), and
    `event` is the original time the journal entry was made, which is in `Entry` and is the same
    on every copy. By default an anchor is sent when it happens."""
    event = sent if event is None else event
    return {
        "TimeGenerated": sent,
        "StoreId": store,
        "Team": team,
        "Sequence": sequence,
        "Hash": digest,
        "Entry": json.dumps({"time": iso(event), "action": "synthetic"}),
    }


def fires(name: str, rows: list[dict]) -> bool:
    query, window = rule(name)
    return bool(kql.run(query, TABLE, rows, now=NOW, window=window))


def in_every_order(name: str, rows: list[dict]) -> bool:
    """Whether a rule fires, which must not depend on the order the rows are stored in. The
    answer is taken over every order of a small set, or over seeded shuffles of a larger one,
    and the test fails if two orders disagree."""
    orders = (
        itertools.permutations(rows)
        if len(rows) <= 6
        else [random.Random(seed).sample(rows, len(rows)) for seed in range(12)]
    )
    answers = {fires(name, list(order)) for order in orders}
    assert len(answers) == 1, f"{name} gives different answers for different storage orders"
    return answers.pop()


BACKWARDS, TWO_HASHES, SILENCE = "anchor-number-backwards", "anchor-two-hashes", "anchor-silence"


def test_the_rules_have_the_windows_the_contract_assumes():
    assert rule(BACKWARDS)[1] == rule(TWO_HASHES)[1] == 6 * HOUR
    assert rule(SILENCE)[1] == 2 * HOUR


# ---- Silence: a fresh delivery counts, whatever the age of the anchor it carries -------------------------------------


def test_a_fresh_heartbeat_of_an_old_head_keeps_the_stream_quiet():
    heartbeat = anchor("A", "t1", 100, "h100", sent=NOW - 30 * MINUTE, event=NOW - 5 * 24 * HOUR)
    assert not in_every_order(SILENCE, [heartbeat])


def test_a_writer_that_sent_the_old_event_time_as_the_delivery_time_would_trip_it_and_that_is_why_the_contract_says_not_to():
    """The negative control. The same heartbeat, stamped with the head's own old time, is outside
    the two-hour window, so the rule would say nothing has arrived while the stream is alive."""
    stamped_old = anchor("A", "t1", 100, "h100", sent=NOW - 5 * 24 * HOUR)
    assert fires(SILENCE, [stamped_old])


def test_silence_counts_every_copy_so_repeats_and_retries_keep_it_quiet():
    rows = [
        anchor("A", "t1", 100, "h100", sent=NOW - n * 10 * MINUTE, event=NOW - 3 * HOUR)
        for n in range(1, 5)
    ]
    assert not in_every_order(SILENCE, rows)


@pytest.mark.parametrize(("age", "expected"), [(119 * MINUTE, False), (121 * MINUTE, True)])
def test_silence_fires_when_the_newest_delivery_is_older_than_two_hours(age, expected):
    assert fires(SILENCE, [anchor("A", "t1", 100, "h", sent=NOW - age)]) is expected


def test_an_empty_stream_fires_and_so_does_one_that_holds_only_the_startup_probe():
    assert fires(SILENCE, [])
    assert fires(SILENCE, [anchor("probe", "probe", 0, "probe", sent=NOW - MINUTE)])


# ---- Going backwards: order by the original event time, per store and team ------------------------------------------


def test_an_old_head_a_new_anchor_and_their_heartbeats_are_quiet():
    rows = [
        anchor("A", "t1", 100, "h100", sent=NOW - 90 * MINUTE, event=NOW - 5 * 24 * HOUR),
        anchor("A", "t1", 101, "h101", sent=NOW - 60 * MINUTE),
        anchor("A", "t1", 101, "h101", sent=NOW - 5 * MINUTE, event=NOW - 60 * MINUTE),
    ]
    assert not in_every_order(BACKWARDS, rows)
    assert not in_every_order(TWO_HASHES, rows)


def test_a_delayed_retry_of_an_old_anchor_does_not_look_like_a_step_back():
    rows = [
        anchor("A", "t1", 100, "h100", sent=NOW - 3 * HOUR),
        anchor("A", "t1", 101, "h101", sent=NOW - 2 * HOUR),
        anchor("A", "t1", 100, "h100", sent=NOW - 10 * MINUTE, event=NOW - 3 * HOUR),
    ]
    assert not in_every_order(BACKWARDS, rows)


def test_a_record_whose_first_delivery_is_outside_the_window_keeps_its_original_place():
    """Seq 100 and 101 were first delivered ten and nine hours ago, outside the window. In it
    are a heartbeat of 101 and a retry of 100, sent later than the heartbeat. Ordered by
    delivery time the retry would follow 101 and look like a step back. Ordered by the original
    event time it is where it always was."""
    rows = [
        anchor("A", "t1", 101, "h101", sent=NOW - 60 * MINUTE, event=NOW - 9 * HOUR),
        anchor("A", "t1", 100, "h100", sent=NOW - 30 * MINUTE, event=NOW - 10 * HOUR),
    ]
    assert not in_every_order(BACKWARDS, rows)


def test_two_anchors_with_one_event_time_are_ordered_by_sequence_and_never_flagged_whichever_came_first():
    rows = [
        anchor("A", "t1", 7, "h7", sent=NOW - 40 * MINUTE, event=NOW - HOUR),
        anchor("A", "t1", 8, "h8", sent=NOW - 40 * MINUTE, event=NOW - HOUR),
    ]
    assert not in_every_order(BACKWARDS, rows)
    more = rows + [anchor("A", "t1", 9, "h9", sent=NOW - 40 * MINUTE, event=NOW - HOUR)]
    assert not in_every_order(BACKWARDS, more)


def test_numbers_that_overlap_across_stores_and_teams_are_never_compared_with_each_other():
    rows = [
        anchor("A", "t1", 9, "a9", sent=NOW - 3 * HOUR),
        anchor("B", "t1", 3, "b3", sent=NOW - 2 * HOUR),
        anchor("A", "t2", 5, "a5", sent=NOW - HOUR),
        anchor("B", "t1", 5, "b5", sent=NOW - 30 * MINUTE),
        anchor("A", "t1", 10, "a10", sent=NOW - 20 * MINUTE),
    ]
    assert not in_every_order(BACKWARDS, rows)
    assert not in_every_order(
        TWO_HASHES,
        rows
        + [
            anchor("A", "t2", 9, "x9", sent=NOW - MINUTE),
            anchor("B", "t1", 9, "y9", sent=NOW - MINUTE),
        ],
    )


def test_two_stores_that_use_the_same_team_name_are_never_compared_with_each_other():
    """With nothing between them in the order, the last row of one store sits just before the
    first of the next. Only the store comparison keeps a lower number there from looking like a step back."""
    rows = [
        anchor("A", "t1", 9, "a9", sent=NOW - 3 * HOUR),
        anchor("B", "t1", 3, "b3", sent=NOW - HOUR),
    ]
    assert not in_every_order(BACKWARDS, rows)


def test_a_new_lower_numbered_entry_with_a_later_event_time_is_a_genuine_step_back():
    rows = [
        anchor("A", "t1", 100, "h100", sent=NOW - 3 * HOUR),
        anchor("A", "t1", 91, "h91", sent=NOW - HOUR),
    ]
    assert in_every_order(BACKWARDS, rows)


def test_a_step_back_in_one_team_is_found_beside_a_healthy_one():
    rows = [
        anchor("A", "t1", 100, "h100", sent=NOW - 3 * HOUR),
        anchor("A", "t1", 91, "h91", sent=NOW - HOUR),
        anchor("A", "t2", 5, "x5", sent=NOW - 2 * HOUR),
        anchor("A", "t2", 6, "x6", sent=NOW - 30 * MINUTE),
    ]
    assert in_every_order(BACKWARDS, rows)


def test_a_step_back_is_still_found_while_the_old_head_keeps_arriving_as_a_heartbeat():
    rows = [
        anchor("A", "t1", 100, "h100", sent=NOW - 40 * MINUTE, event=NOW - 20 * HOUR),
        anchor("A", "t1", 91, "h91", sent=NOW - 5 * MINUTE, event=NOW - 6 * MINUTE),
    ]
    assert in_every_order(BACKWARDS, rows)


def test_a_restored_entry_keeps_its_original_time_so_it_sorts_where_it_was():
    """A restored entry is re-sent with its original event time, so its place in the order is the
    old one. It is not a step back, and it is not hidden either: a lower number made after it,
    with a later time, still is."""
    restored = anchor("A", "t1", 90, "h90", sent=NOW - 20 * MINUTE, event=NOW - 30 * HOUR)
    head = anchor("A", "t1", 100, "h100", sent=NOW - 40 * MINUTE, event=NOW - 20 * HOUR)
    assert not in_every_order(BACKWARDS, [head, restored])
    assert in_every_order(
        BACKWARDS,
        [
            head,
            restored,
            anchor("A", "t1", 91, "h91", sent=NOW - 5 * MINUTE, event=NOW - 6 * MINUTE),
        ],
    )


# ---- Two hashes for one number -----------------------------------------------------------------------------------------


def test_two_hashes_for_one_number_in_one_store_and_team_is_a_conflict_whichever_order_they_arrive():
    rows = [
        anchor("A", "t1", 50, "first", sent=NOW - 2 * HOUR),
        anchor("A", "t1", 50, "second", sent=NOW - HOUR),
    ]
    assert in_every_order(TWO_HASHES, rows)


def test_one_number_with_two_hashes_in_different_stores_or_teams_is_no_conflict():
    rows = [
        anchor("A", "t1", 50, "a", sent=NOW - HOUR),
        anchor("B", "t1", 50, "b", sent=NOW - HOUR),
        anchor("A", "t2", 50, "c", sent=NOW - HOUR),
    ]
    assert not in_every_order(TWO_HASHES, rows)


def test_identical_copies_of_one_anchor_are_not_a_conflict_however_many_arrive():
    rows = [
        anchor("A", "t1", 50, "same", sent=NOW - n * 20 * MINUTE, event=NOW - 4 * HOUR)
        for n in range(1, 6)
    ]
    assert not in_every_order(TWO_HASHES, rows)


# ---- What the windows cannot see (limits, held here so that they are not forgotten) -------------------------------------


def test_limit_a_step_back_whose_older_head_was_not_delivered_inside_the_window_is_not_seen():
    """The rules read only the rows delivered in their window. A head that is the last record, and
    that stops arriving as a heartbeat for longer than the window, leaves nothing to compare a
    later, lower number with. The studio's own verifier, which reads its anchors back, and the
    audit-chain alert are the backstop. Operator validation names this limit."""
    long_ago = anchor("A", "t1", 100, "h100", sent=NOW - 8 * HOUR)
    lower = anchor("A", "t1", 91, "h91", sent=NOW - HOUR)
    assert not in_every_order(BACKWARDS, [long_ago, lower])
    assert in_every_order(
        BACKWARDS,
        [
            long_ago,
            lower,
            anchor("A", "t1", 100, "h100", sent=NOW - 30 * MINUTE, event=NOW - 8 * HOUR),
        ],
    )


def test_limit_a_conflicting_hash_is_seen_only_beside_a_copy_of_the_first_inside_the_window():
    first_outside = anchor("A", "t1", 50, "first", sent=NOW - 9 * HOUR)
    second = anchor("A", "t1", 50, "second", sent=NOW - HOUR)
    assert not in_every_order(TWO_HASHES, [first_outside, second])
    assert in_every_order(
        TWO_HASHES,
        [
            first_outside,
            second,
            anchor("A", "t1", 50, "first", sent=NOW - 20 * MINUTE, event=NOW - 9 * HOUR),
        ],
    )


# ---- Staged part rows for a large entry (a negative Sequence, the same StoreId, Team and Hash) -----------------------


def part(store, team, original_sequence, digest, index, *, sent):
    """One staged part of a large entry: Sequence is minus the original number, the Entry holds
    only the part's index and a fragment, and it carries no event time, as lane 7E designed it."""
    return {
        "TimeGenerated": sent,
        "StoreId": store,
        "Team": team,
        "Sequence": -original_sequence,
        "Hash": digest,
        "Entry": json.dumps({"part": index, "fragment": "value-free"}),
    }


def test_part_rows_alone_are_no_anchor_so_silence_still_fires():
    parts = [part("A", "t1", 100, "h100", index, sent=NOW - MINUTE) for index in range(3)]
    assert fires(SILENCE, parts)


def test_part_rows_beside_a_fresh_manifest_change_nothing_in_any_rule():
    manifest = anchor("A", "t1", 100, "h100", sent=NOW - 20 * MINUTE, event=NOW - 30 * MINUTE)
    parts = [part("A", "t1", 100, "h100", index, sent=NOW - 25 * MINUTE) for index in range(3)]
    older = anchor("A", "t1", 99, "h99", sent=NOW - 2 * HOUR)
    for name in (BACKWARDS, TWO_HASHES, SILENCE):
        assert fires(name, [older, manifest] + parts) == fires(name, [older, manifest]), name
    assert not in_every_order(BACKWARDS, [older, manifest] + parts)
    assert not in_every_order(TWO_HASHES, [older, manifest] + parts)
    assert not in_every_order(SILENCE, [older, manifest] + parts)


def test_part_rows_and_their_manifest_are_never_a_conflict_though_they_share_the_hash_and_differ_in_sequence():
    rows = [
        part("A", "t1", 100, "h100", 0, sent=NOW - HOUR),
        anchor("A", "t1", 100, "h100", sent=NOW - 50 * MINUTE),
    ]
    assert not in_every_order(TWO_HASHES, rows)


def test_a_part_row_with_no_event_time_cannot_disturb_the_order_because_it_is_filtered_before_it():
    """The parts carry no `time` member, so their event time is null and would sort first. The
    positive-sequence filter comes before the order, so none is ever read."""
    rows = [
        part("A", "t1", 101, "h101", 0, sent=NOW - HOUR),
        anchor("A", "t1", 100, "h100", sent=NOW - 50 * MINUTE),
        anchor("A", "t1", 101, "h101", sent=NOW - 40 * MINUTE),
    ]
    assert not in_every_order(BACKWARDS, rows)


def test_every_anchor_rule_filters_to_positive_sequences_as_the_first_thing_it_does():
    for name in (BACKWARDS, TWO_HASHES, SILENCE):
        query = rule(name)[0]
        pattern = rf"^(let \w+ = toscalar\()?{TABLE} \| where {NAMES['anchorSequence']} > 0 \| "
        assert re.match(pattern, query), name
