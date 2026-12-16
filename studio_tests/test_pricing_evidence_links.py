"""A pricing finding must lead to the facts and proposals that actually triggered it."""

import pytest
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.pricing_v2 import packet, real, rules
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_v2_stand_in import installed_table


@pytest.fixture
def checker(tmp_path):
    studio = Studio(tmp_path / "evidence.sqlite")
    try:
        seed_demo(studio, "lab")
        yield real.checker(studio, "lab", "release-owner", installed_table())
    finally:
        studio.close()


def _facts(*prices, floor="90.00"):
    return rules.Facts(
        request={"resubmission": 0, "agreement_id": "deal", "raiser_id": "author"},
        raiser={"authorized": True, "divisions": ["SYN-MERCURY"]},
        agreement={"division": "SYN-MERCURY"},
        lines=[
            {
                "line_id": f"L{i}",
                "item": "repeated",
                "change_type": "supply",
                "requested_price": price,
                "currency": "USD",
            }
            for i, price in enumerate(prices, 1)
        ],
        attachments=[{"attachment_id": "offer", "name": "Synthetic offer.pdf"}],
        prices={"repeated": {"current_price": "80.00", "floor_price": floor}},
        rates={},
        open_changes=[],
    )


def _proposal(page, price, item="repeated", currency="USD"):
    return {
        "item": item,
        "price": price,
        "currency": currency,
        "price_status": "value",
        "where": {"attachment_id": "offer", "page": page},
    }


def _packet(checker, facts, *lines):
    extraction = {"lines": list(lines)} if lines else None
    evaluation = checker(facts, extraction)
    return packet.build(
        request_id="request",
        facts=facts,
        evaluation=evaluation,
        extraction=extraction,
        draft=None,
        notes=[],
        as_of="2026-01-01T00:00:00Z",
        receipts=[],
        source_digest="1" * 64,
    )


def test_same_item_different_prices_use_the_unique_document_locations(checker):
    built = _packet(
        checker, _facts("100.00", "150.00"), _proposal(3, "150.00"), _proposal(2, "100.00")
    )
    assert built["route"]["id"] == "standard-review"
    assert not built["findings"]
    first, second = built["comparison"]
    assert first["status"] == second["status"] == "matches"
    assert [v["where"]["page"] for v in first["extracted"]] == [2]
    assert [v["where"]["page"] for v in second["extracted"]] == [3]


def test_unrequested_item_points_only_to_its_own_proposal_and_not_request_lines(checker):
    built = _packet(
        checker, _facts("110.00"), _proposal(1, "110.00"), _proposal(4, "51.00", "other")
    )
    (finding,) = built["findings"]
    assert finding["id"] == "document.unrequested-item"
    assert finding["lines"] == []
    extra = built["comparison"][1]
    assert extra["line_id"] is None and extra["status"] == "not-on-request"
    assert finding["proposal_ids"] == [extra["extracted"][0]["proposal_id"]]
    assert extra["extracted"][0]["where"]["page"] == 4
    assert finding["source_fields"] == ["item"]
    assert set(packet.saved_result(built)["findings"][0]) == {"rule_version", "label"}


def test_only_the_offending_proposal_is_referenced(checker):
    built = _packet(checker, _facts("110.00"), _proposal(1, "110.00"), _proposal(4, "115.00"))
    (finding,) = built["findings"]
    assert finding["id"] == "document.price-differs"
    assert finding["lines"] == ["L1"]
    assert finding["source_fields"] == ["requested_price"]
    assert finding["proposal_ids"] == [built["comparison"][0]["extracted"][1]["proposal_id"]]


def test_ambiguous_document_evidence_is_not_attributed_to_either_line(checker):
    built = _packet(checker, _facts("150.00", "150.00"), _proposal(6, "150.00"))
    first, second, unassigned = built["comparison"]
    assert first["status"] == second["status"] == "not-verified"
    assert not first["extracted"] and not second["extracted"]
    assert unassigned["line_id"] is None and unassigned["status"] == "not-verified"
    assert unassigned["extracted"][0]["where"]["page"] == 6
    assert not built["findings"]


def test_real_table_fields_come_from_the_matching_pinned_rule(checker):
    built = _packet(checker, _facts("110.00", "160.00", floor="120.00"))
    (finding,) = built["findings"]
    assert finding["rule_version"].endswith("@1/price.below-floor")
    assert finding["source_fields"] == ["requested_price", "floor_price"]
    assert finding["lines"] == ["L1"]
    assert built["comparison"][0]["source"]["currency"] == "USD"
    assert built["comparison"][0]["source"]["floor_price"] == "120.00"


def test_structural_findings_and_local_checker_also_carry_source_fields(checker):
    facts = _facts("110.00", floor="120.00")
    facts.open_changes.append({"status": "open"})
    findings = _packet(checker, facts)["findings"]
    assert next(f for f in findings if f["id"] == "flight.open-change")["source_fields"] == [
        "open_changes.status"
    ]
    local = rules.evaluate(facts, extraction=None)
    floor = next(f for f in local.findings if f.rule_id == "price.below-floor")
    assert floor.wire()["source_fields"] == ["requested_price", "floor_price"]


def test_local_aggregate_difference_does_not_attribute_extra_item_to_other_lines():
    facts = _facts("110.00", "150.00")
    result = rules.evaluate(
        facts,
        extraction={
            "lines": [
                _proposal(1, "110.00"),
                _proposal(2, "150.00"),
                _proposal(3, "105.00", "other"),
            ]
        },
    )
    (finding,) = result.findings
    assert finding.wire()["lines"] == []
    assert finding.wire()["proposal_ids"] == [2]


def test_missing_currency_is_not_evidence_of_a_match(checker):
    built = _packet(checker, _facts("110.00"), _proposal(1, "110.00", currency=None))
    assert built["comparison"][0]["status"] == "not-verified"
    assert not built["findings"]
