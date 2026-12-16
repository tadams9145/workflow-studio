"""Pricing review version 2 against the 43 synthetic cases and their unchanged answer key."""

import json
import random

import pytest
from workflow_studio_server.pricing_v2 import cases, guideline, pack, rules
from workflow_studio_synthetic import answer_key_bytes
from workflow_studio_synthetic.cases import build_corpus


def _key() -> dict:
    return json.loads(answer_key_bytes())


def test_all_43_cases_give_the_expected_route_and_outcome():
    key = _key()
    results = cases.judge(cases.run_corpus(), key)
    assert len(results) == 43
    failed = [(r.ordinal, r.expected, r.observed) for r in results if not r.passed]
    assert failed == []


def test_the_key_is_unchanged_and_read_only_by_the_judge():
    key = _key()
    assert key["suite"] == "acr-answer-key@1" and len(key["cases"]) == 43
    # The run never sees the key: it is given only the corpus.
    outcomes = cases.run_corpus()
    assert {o.case_id for o in outcomes} == {c["case_id"] for c in key["cases"]}


def test_the_mapping_table_is_in_the_pack_and_covers_every_key_answer():
    key = _key()
    for case in key["cases"]:
        expected = pack.expected_from_key(case["disposition"], case["route"])
        assert expected.route in guideline.ROUTE_ORDER
    assert pack.OUTCOME_ROUTES == {
        "eligible": "standard-review",
        "additional_review": "senior-review",
        "open_change": "return-to-preparer",
        "insufficient": "return-to-preparer",
        "outside_scope": "return-to-preparer",
    }
    assert pack.RESERVED_WORKFLOW_IDS == ()


def test_outcome_counts_match_the_key():
    counts: dict[str, int] = {}
    for outcome in cases.run_corpus():
        counts[outcome.outcome] = counts.get(outcome.outcome, 0) + 1
    assert counts == {
        "eligible": 14,
        "additional_review": 10,
        "open_change": 3,
        "insufficient": 14,
        "outside_scope": 2,
    }


def test_without_a_model_no_route_falls_below_the_source_route():
    with_model = {o.case_id: o for o in cases.run_corpus()}
    without = {o.case_id: o for o in cases.run_corpus(model="none")}
    for case_id, outcome in without.items():
        assert outcome.source_findings == with_model[case_id].source_findings
        assert guideline.rank(with_model[case_id].route) >= guideline.rank(outcome.route)
        assert all(check["status"] != "passed" for check in outcome.ai_checks)


@pytest.mark.parametrize("seed", range(25))
def test_arbitrary_extraction_never_changes_source_findings_or_lowers_the_route(seed):
    rng = random.Random(seed)
    for fixture in build_corpus().cases:
        facts = cases.facts_for(fixture)
        source_only = rules.evaluate(facts, extraction=None)
        candidates = [
            # Every line supported and every price matching: the most a model can claim.
            {
                "lines": [
                    {
                        "item": line["item"],
                        "price": line["requested_price"],
                        "currency": line["currency"],
                        "where": {"attachment_id": "x", "line": 1},
                    }
                    for line in facts.lines
                ]
            },
            {"lines": []},
            {
                "lines": [
                    {
                        "item": rng.choice(["A", "B", *(ln["item"] for ln in facts.lines)]),
                        "price": rng.choice(["0", "1.00", "150.00", "pending", "-3", "1e9"]),
                        "currency": rng.choice(["USD", "CAD", "EUR"]),
                        "where": {"attachment_id": "x", "line": rng.randint(1, 9)},
                    }
                    for _ in range(rng.randint(0, 4))
                ]
            },
        ]
        for extraction in candidates:
            evaluation = rules.evaluate(facts, extraction=extraction)
            assert evaluation.source_findings() == source_only.source_findings()
            assert guideline.rank(evaluation.route) >= guideline.rank(source_only.route)


def test_ai_assisted_rules_only_add_and_no_rule_reads_another():
    for rule in guideline.RULES:
        origins = {origin for accepted in rule.inputs.values() for origin in accepted}
        assert rule.rule_class == ("ai-assisted" if "ai-proposed" in origins else "source")
        assert "findings" not in rule.inputs
    ai_rules = [rule for rule in guideline.RULES if rule.rule_class == "ai-assisted"]
    assert [rule.id for rule in ai_rules] == ["document.price-differs"]
