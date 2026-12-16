"""The interpreter in kql_subset.py is small and written here, so it has tests of its own. If it
is wrong, every scenario that leans on it is wrong, so each operator is checked against a case whose
answer is plain. These prove the interpreter, and nothing about the real service."""

from __future__ import annotations

import pytest

from deploy.tests import kql_subset as kql


def table(*rows):
    return [{"TimeGenerated": 100, **row} for row in rows]


def run(query, rows, now=100, window=50):
    return kql.run(query, "T", rows, now=now, window=window)


def test_only_rows_inside_the_window_are_visible_and_the_edges_are_open_closed():
    rows = [
        {"TimeGenerated": 50, "n": 1},
        {"TimeGenerated": 51, "n": 2},
        {"TimeGenerated": 100, "n": 3},
        {"TimeGenerated": 101, "n": 4},
    ]
    assert [r["n"] for r in run("T | where n > 0", rows)] == [2, 3]


def test_where_keeps_the_rows_that_are_true_and_drops_a_comparison_with_a_null():
    rows = table({"a": 1}, {"a": None}, {"a": 3})
    assert [r["a"] for r in run("T | where a > 1", rows)] == [3]


def test_summarize_min_dcount_and_count_group_as_kusto_does():
    rows = table(
        {"k": "x", "v": 5, "h": "a"}, {"k": "x", "v": 3, "h": "b"}, {"k": "y", "v": 9, "h": "a"}
    )
    assert sorted((r["k"], r["v"]) for r in run("T | summarize v = min(v) by k", rows)) == [
        ("x", 3),
        ("y", 9),
    ]
    assert sorted((r["k"], r["n"]) for r in run("T | summarize n = dcount(h) by k", rows)) == [
        ("x", 2),
        ("y", 1),
    ]
    assert run("T | summarize count()", rows) == [{"count_": 3}]


def test_count_of_nothing_is_one_row_of_zero_and_a_grouped_summary_of_nothing_is_no_rows():
    assert run("T | summarize count()", []) == [{"count_": 0}]
    assert run("T | summarize n = dcount(h) by k", []) == []


def test_order_by_sorts_by_each_key_in_turn_and_a_null_comes_first_ascending():
    rows = table({"a": 2, "b": 1}, {"a": 1, "b": 2}, {"a": 1, "b": 1}, {"a": None, "b": 0})
    assert [(r["a"], r["b"]) for r in run("T | order by a asc, b asc", rows)] == [
        (None, 0),
        (1, 1),
        (1, 2),
        (2, 1),
    ]
    assert [r["a"] for r in run("T | order by a desc", rows)][:2] == [2, 1]


def test_order_by_needs_a_direction_so_a_default_is_never_assumed():
    with pytest.raises(kql.Unsupported):
        run("T | order by a", table({"a": 1}))


def test_extend_prev_reads_the_row_before_in_the_current_order_and_is_null_for_the_first():
    rows = table({"a": 1}, {"a": 2}, {"a": 3})
    out = run("T | order by a asc | extend p = prev(a)", rows)
    assert [(r["a"], r["p"]) for r in out] == [(1, None), (2, 1), (3, 2)]


def test_a_step_down_is_found_by_comparing_with_prev_and_the_first_row_never_is():
    rows = table({"a": 5}, {"a": 4}, {"a": 6})
    out = run("T | extend p = prev(a) | where a < p", rows)
    assert [r["a"] for r in out] == [4]


def test_let_toscalar_and_print_give_the_one_row_a_silence_rule_needs():
    assert run("let n = toscalar(T | summarize count()); print n = n | where n == 0", []) == [
        {"n": 0}
    ]
    assert (
        run("let n = toscalar(T | summarize count()); print n = n | where n == 0", table({"a": 1}))
        == []
    )


def test_the_entry_time_functions_read_a_json_string_and_a_missing_or_broken_one_is_null():
    rows = table(
        {"Entry": '{"time": "2027-01-01T00:00:00+00:00"}'},
        {"Entry": '{"other": 1}'},
        {"Entry": "not json"},
        {"Entry": ""},
    )
    out = run("T | extend t = todatetime(tostring(parse_json(Entry).time))", rows)
    assert out[0]["t"] == 1798761600.0 and [r["t"] for r in out[1:]] == [None, None, None]


def test_coalesce_takes_the_first_value_that_is_not_null():
    out = run("T | extend c = coalesce(a, b)", table({"a": None, "b": 2}, {"a": 1, "b": 2}))
    assert [r["c"] for r in out] == [2, 1]


@pytest.mark.parametrize(
    "query",
    ["T | project a", "T | join T on a", "U | where a > 0", "T | summarize sum(a)", "T | take 1"],
)
def test_anything_else_is_refused_and_never_quietly_ignored(query):
    with pytest.raises(kql.Unsupported):
        run(query, table({"a": 1}))


def test_durations_are_read_as_the_rules_write_them():
    assert (
        kql.duration("PT2H") == 7200
        and kql.duration("PT15M") == 900
        and kql.duration("PT6H") == 21600
    )
    with pytest.raises(kql.Unsupported):
        kql.duration("P1D")
