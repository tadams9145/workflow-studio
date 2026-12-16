"""The rule that ranks the sales movers, held to the answer key (lane 11B)."""

import random
from typing import Any

import pytest
from workflow_studio_sdk.contracts import FieldSpec, check_payload
from workflow_studio_sdk.logic_contract import FrozenLogic, logic_fields
from workflow_studio_server.logic_engine import MAX_OPERATIONS, evaluate_definition
from workflow_studio_server.logic_engine import test_definition as run_cases
from workflow_studio_server.sales_movers import answer_key, corpus, rule, source

RULE = rule.ranking_rule()


def evaluate(inputs: dict[str, Any]) -> dict[str, Any]:
    result = evaluate_definition(RULE.definition, inputs)
    assert result["kind"] == "output", result
    return result


def flat(outputs: dict[str, Any]) -> dict[str, Any]:
    """The rule's outputs in the answer key's flat shape."""
    totals = outputs["totals"]
    withheld = outputs["withheld_values"]
    return {
        "top_movers": sorted(outputs["top_movers"], key=lambda mover: mover["rank"]),
        **{name: totals[name] for name in answer_key.TOTALS},
        "missing_values": sorted(i["product_key"] for i in withheld if i["status"] == "missing"),
        "masked_values": sorted(i["product_key"] for i in withheld if i["status"] == "masked"),
        **{name: outputs[name] for name in answer_key.CHECKS},
    }


def test_the_rule_is_a_valid_frozen_version_whose_own_cases_pass():
    FrozenLogic.model_validate(RULE.model_dump())
    assert (RULE.id, RULE.version) == ("rank-sales-movers", 1)
    tested = run_cases(RULE.definition)
    assert tested["passed"], [case for case in tested["cases"] if not case["passed"]]
    assert tested["analysis"]["status"] == "proven", tested["analysis"]
    names = {case["id"] for case in RULE.definition["cases"]}
    assert names == {"tie-on-sign", "mapping-boundary", "benchmark-missing", "masked-only"}


def test_an_empty_read_and_more_than_ten_movers_give_the_oracles_answer():
    empty = {
        "report_date": "2026-03-02",
        "rows": [],
        "withheld": [],
        "group_total_change": 0,
        "benchmark_total_change": 0,
    }
    outputs = evaluate(empty)["outputs"]
    assert outputs["top_movers"] == [] and outputs["route"] == "ready_to_issue"
    assert flat(outputs) == answer_key.from_reads(**empty)
    row = {"group": "all_other", "mapped_from": "2026-01-01", "mapped_until": "9999-12-31"}
    eleven = dict(
        empty,
        rows=[
            {
                "product_key": f"AO-{100 + n}",
                "product_name": f"Synthetic line {100 + n}",
                **row,
                "prior_volume": 100,
                "current_volume": 100 + 10 * n,
            }
            for n in range(1, 12)
        ],
        group_total_change=660,
        benchmark_total_change=660,
    )
    outputs = evaluate(eleven)["outputs"]
    assert outputs["totals"]["remainder_count"] == 1
    assert outputs["totals"]["remainder_change"] == 10
    assert flat(outputs) == answer_key.from_reads(**eleven)


@pytest.mark.parametrize("item", corpus.DAYS, ids=lambda item: item.report_date)
def test_the_rule_gives_the_answer_key_from_what_the_stand_in_source_returns(item):
    inputs = source.rule_inputs(item.report_date)
    assert flat(evaluate(inputs)["outputs"]) == answer_key.answer(item)
    assert answer_key.from_reads(**inputs) == answer_key.answer(item)


def _random_reads(seed: int) -> dict[str, Any]:
    chance = random.Random(seed)
    report = f"2026-04-{chance.randint(10, 20):02d}"
    days = ["2026-04-01", "2026-04-10", report, "2026-04-21", "9999-12-31"]
    keys = [f"AO-{n}" for n in chance.sample(range(100, 140), chance.randint(0, 14))]

    def history() -> list[dict[str, str]]:
        """One or two mapping records that follow one another and never overlap."""
        points = sorted(chance.sample(days, 3))
        records = [(points[0], points[1]), (points[1], points[2])][: chance.choice([1, 1, 2])]
        return [
            {
                "group": chance.choice(["all_other", "all_other", "core"]),
                "mapped_from": first,
                "mapped_until": until,
            }
            for first, until in records
        ]

    rows: list[dict[str, Any]] = []
    withheld: list[dict[str, Any]] = []
    for key in keys:
        name = f"Synthetic line {key[3:]}"
        if chance.random() < 0.15:
            status = chance.choice(["missing", "masked"])
            for record in history()[: 20 - len(withheld)]:
                withheld.append(
                    {"product_key": key, "product_name": name, **record, "status": status}
                )
            continue
        prior = chance.randint(0, 900)
        # Few distinct sizes, so ties on size and across signs are common.
        change = chance.choice([-1, 1]) * chance.choice([0, 0, 5, 10, 10, 20, 35])
        current = max(0, prior + change)
        for record in history()[: 20 - len(rows)]:
            rows.append(
                {
                    "product_key": key,
                    "product_name": name,
                    **record,
                    "prior_volume": prior,
                    "current_volume": current,
                }
            )
    return {
        "report_date": report,
        "rows": rows,
        "withheld": withheld,
        "group_total_change": chance.randint(-300, 300),
        "benchmark_total_change": chance.choice([None, 0, 50, chance.randint(-300, 300)]),
    }


@pytest.mark.parametrize("seed", range(300))
def test_the_rule_agrees_with_the_oracle_on_random_reads(seed):
    inputs = _random_reads(seed)
    check_payload(logic_fields(RULE.definition, "inputs"), inputs)
    assert flat(evaluate(inputs)["outputs"]) == answer_key.from_reads(**inputs)


def _widest(change: int) -> dict[str, Any]:
    row = {"group": "all_other", "mapped_from": "2026-01-01", "mapped_until": "9999-12-31"}
    return {
        "report_date": "2026-03-02",
        "rows": [
            {
                "product_key": f"AO-{n}",
                "product_name": f"Synthetic line {n}",
                **row,
                "prior_volume": 500,
                "current_volume": 500 + (change if n % 2 else -change),
            }
            for n in range(100, 120)
        ],
        "withheld": [
            {"product_key": f"AO-{n}", "product_name": "x", **row, "status": "masked"}
            for n in range(200, 220)
        ],
        "group_total_change": 0,
        "benchmark_total_change": 0,
    }


def test_the_largest_read_ranks_within_the_budget_even_when_every_change_ties():
    inputs = _widest(25)
    result = evaluate(inputs)
    assert result["budget"]["operations"] < MAX_OPERATIONS * 0.9
    outputs = result["outputs"]
    assert [m["product_key"] for m in sorted(outputs["top_movers"], key=lambda m: m["rank"])] == [
        f"AO-{n}" for n in range(100, 110)
    ]
    assert outputs["totals"]["remainder_count"] == 10
    assert flat(outputs) == answer_key.from_reads(**inputs)


def test_a_read_beyond_the_limit_is_refused_before_anything_is_ranked():
    inputs = _widest(25)
    inputs["rows"].append(dict(inputs["rows"][0], product_key="AO-999"))
    result = evaluate_definition(RULE.definition, inputs)
    assert (result["kind"], result["code"]) == ("input_error", "invalid_input")
    movers = FieldSpec.model_validate(source.MOVERS.outputs[1].model_dump())
    with pytest.raises(ValueError):
        check_payload([movers], {"rows": inputs["rows"]})


def test_a_withheld_product_is_never_a_change_of_zero_and_unchanged_is_never_ranked():
    inputs = _widest(0)
    inputs["rows"] = inputs["rows"][:3]
    outputs = evaluate(inputs)["outputs"]
    assert outputs["top_movers"] == []
    assert outputs["totals"]["unchanged_count"] == 3
    assert len(outputs["withheld_values"]) == 20
    assert {item["status"] for item in outputs["withheld_values"]} == {"masked"}
    assert outputs["withheld_check"] == "masked"
    assert outputs["route"] == "check_findings"
