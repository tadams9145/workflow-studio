"""The tester guide's sales movers and pricing version 2 passages match the product.

The figures are held to the sales answer key, which comes from the synthetic corpus and does not
run the rule. The words are held to the interface source and the pack that shows them.

Two passages describe screens that two branches change, and are held to the source with both in:
the version 2 decision step of lane 9F (`0b9447a`: the confirmation before an approval that
discards a typed reason, the table of changed source values, and the packet that says another
reviewer must decide) and the reviewer display of the sales owner (`d57dd6d`: the report date on
each inbox card, and a ranked list in rank order). Until both are merged, the tests of those two
passages fail on purpose, and nothing skips them.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from workflow_studio_server.packs import pricing_review_v2, sales_movers_review
from workflow_studio_server.sales_movers import answer_key, corpus

ROOT = Path(__file__).resolve().parents[1]
RAW = (ROOT / "docs/reference/tester-guide.md").read_text(encoding="utf-8")
GUIDE = " ".join(RAW.split())
DATES = {"2026-03-03": "Tue 3 March 2026", "2026-03-05": "Thu 5 March 2026"}
TOTALS = (
    "top_ten_change",
    "remainder_change",
    "remainder_count",
    "unattributed_change",
    "unchanged_count",
)


def flat(path: str) -> str:
    return " ".join((ROOT / path).read_text(encoding="utf-8").split())


def interface_text() -> str:
    sources = [
        *(ROOT / "studio-ui/src").rglob("*.ts*"),
        *(ROOT / "packages/workflow-studio-server/src/workflow_studio_server").rglob("*.py"),
    ]
    source = "\n".join(path.read_text(encoding="utf-8") for path in sources)
    # The workflow dialog adds the draft suffix when it renders a role marked as an AI draft.
    assert "role.ai_draft ? `${role.label} (draft)` : role.label" in flat(
        "studio-ui/src/type-builder.ts"
    )
    labels = [
        f"{role.label} (draft)" for role in pricing_review_v2.DESCRIPTOR.roles if role.ai_draft
    ]
    return " ".join((source + "\n" + "\n".join(labels)).split())


def outputs(day: str) -> dict:
    return answer_key.rule_outputs(corpus.day(day))


def signed(value: int) -> str:
    return f"+{value}" if value > 0 else str(value)


def date_section(day: str) -> str:
    """The guide's first table after the date's step, up to the decision the step asks for."""
    after = GUIDE.split(f"For **{DATES[day]}**, check these:", 1)[1]
    end = "Enter a **Decision reason**" if day == "2026-03-03" else "Choose **Return packet**"
    return after.split(end, 1)[0]


def test_the_two_dates_and_four_cases_are_the_shipped_ones() -> None:
    assert set(DATES) <= set(corpus.REPORT_DATES)
    names = {case.name for case in sales_movers_review.PACK.cases}
    for name in (
        "ties-by-product-key",
        "mapping-on-report-date",
        "withheld-values-accepted",
        "benchmark-differs",
    ):
        assert name in names and f"`{name}`" in GUIDE
    labels = {choice.label for choice in sales_movers_review.PACK.form[0].choices}
    for label in DATES.values():
        assert label in labels and f"`{label}`" in GUIDE


@pytest.mark.parametrize("day", sorted(DATES))
def test_every_figure_the_guide_gives_for_a_date_is_the_answer_keys(day: str) -> None:
    answer, section, the_day = outputs(day), date_section(day), corpus.day(day)
    assert f"| `route` | `{answer['route']}` |" in section
    for name in ("benchmark_check", "reconciliation", "withheld_check"):
        assert f"| `{name}` | `{answer[name]}` |" in section, name
    for name in TOTALS:
        assert f"`{name}` {answer['totals'][name]}" in section, name
    assert (
        "| `group_total_change` and `benchmark_total_change` | "
        f"{the_day.group_total_change} and {the_day.benchmark_total_change} |"
    ) in section
    by_rank = sorted(answer["top_movers"], key=lambda mover: mover["rank"])
    if day == "2026-03-03":
        first, second = by_rank[:2]
        assert first["volume_change"] == -second["volume_change"]
        assert (
            f"`{first['product_key']}` at {first['volume_change']} and "
            f"`{second['product_key']}` at {signed(second['volume_change'])}"
        ) in section
        assert answer["withheld_values"] == []
        assert "and `withheld_values` is empty" in section
    else:
        listed = ", ".join(f"`{m['product_key']}` {signed(m['volume_change'])}" for m in by_rank)
        assert listed in section
        pairs = [(w["product_key"], w["status"]) for w in answer["withheld_values"]]
        assert pairs == [("AO-107", "missing"), ("AO-109", "masked")]
        assert "`AO-107` with status `missing` and `AO-109` with status `masked`" in section


@pytest.mark.parametrize("day", sorted(DATES))
def test_the_totals_the_guide_gives_add_up_to_the_group_total(day: str) -> None:
    totals = outputs(day)["totals"]
    parts = totals["top_ten_change"] + totals["remainder_change"] + totals["unattributed_change"]
    assert parts == corpus.day(day).group_total_change


def test_the_reviewer_sees_the_date_on_each_card_and_the_movers_in_rank_order() -> None:
    inbox = flat("studio-ui/src/ReviewInbox.tsx")
    assert 'packet.origins[name] === "caller"' in inbox
    assert 'aria-label="Request"' in inbox
    field = flat("studio-ui/src/ReviewPacketField.tsx")
    assert "inRecordedRank(value) ?" in field and "Exact value as recorded" in field
    ranked = flat("studio-ui/src/ranked-list.ts")
    assert "[...rows].sort((left, right) => left.rank - right.rank)" in ranked
    assert 'return ["rank", ...Object.keys(rows[0]).filter((name) => name !== "rank")]' in ranked
    # The date is a value the requester gave, and every day's movers carry whole, distinct ranks.
    assert 'Binding(source="input", field="report_date")' in flat(
        "packages/workflow-studio-server/src/workflow_studio_server/packs/sales_movers_review.py"
    )
    for day in DATES:
        ranks = [mover["rank"] for mover in outputs(day)["top_movers"]]
        assert sorted(ranks) == list(range(1, 11))
    for sentence in (
        "Each waiting request shows its `report_date` on its card",
        "`top_movers` is a table that starts with `rank` and lists the ten movers in rank order",
        "**Exact value as recorded**",
    ):
        assert sentence in GUIDE, sentence
    for gone in (
        "listed by product key",
        "in alphabetical order",
        "readability change",
        "has been applied",
    ):
        assert gone not in GUIDE, gone


def test_the_words_the_guide_quotes_are_the_screens_words() -> None:
    source = interface_text()
    bold = set(re.findall(r"\*\*(.+?)\*\*", GUIDE))
    # Bold also marks a lead-in of this guide or a date that the pack's form lists.
    not_screens = {
        "Pricing canvas.",
        "Supplier canvas.",
        "Sales movers canvas.",
        "Finding a saved workflow.",
        "Opening the rule editor.",
        "Pricing guideline exercise",
        "Sales movers journey.",
        "Recovering a request after a reload.",
        "Pricing version 2 reviews.",
        *DATES.values(),
        # The button's words are built from the type's noun: "Submit {noun} request".
        "Submit sales movers review request",
    }
    assert sales_movers_review.DESCRIPTOR.noun == "sales movers review"
    assert "Submit ${noun} request" in source
    assert sorted(label for label in bold - not_screens if label not in source) == []
    for words in (
        "Reason for return",
        "Enter a reason before recording a decision.",
        "The source evidence is too old. Reading the source again.",
        "The source changed when it was read again. Review the current packet.",
        "This review expired before a decision.",
        "Approving will discard the return reason.",
        "Another reviewer must decide this request.",
        "Changed source values",
        "I confirm that I did not raise this request.",
        "Return reason",
        "Report date (synthetic data)",
    ):
        assert words in source, words
        assert words in GUIDE, words


def test_version_two_approval_asks_before_it_discards_a_typed_reason() -> None:
    body = flat("studio-ui/src/pricing-v2.ts")
    assert '...(action === "return" && reason.trim() && { reason: reason.trim() })' in body
    packet = flat("studio-ui/src/PricingV2Packet.tsx")

    def button_attributes(label: str) -> str:
        match = re.search(
            rf"<Button\s+((?:(?!</Button>|<Button).)*?)> {re.escape(label)} </Button>", packet
        )
        assert match, label
        return match.group(1)

    approve = button_attributes("Approve")
    returned = button_attributes("Return")
    assert "disabled={decisionDisabled || confirmApproval}" in approve
    assert (
        'onClick={() => { if (deciding) return; if (reason.trim()) setConfirmApproval(true); else void decide("approve"); }}'
        in approve
    )
    assert "disabled={decisionDisabled || !reason.trim()}" in returned
    assert 'onClick={() => void decide("return")}' in returned
    # Keep editing closes the question and leaves the reason in place. Only the second button approves.
    assert "onClick={() => { if (!deciding) setConfirmApproval(false); }}" in button_attributes(
        "Keep editing"
    )
    assert 'onClick={() => void decide("approve")}' in button_attributes(
        "Approve and discard reason"
    )
    for sentence in (
        "**Return** stays disabled until you type a reason. **Approve** with the reason box empty approves at once.",
        "Choose **Keep editing** to go back with your reason still in the box, or **Approve and discard reason** to approve.",
        "The reason is not recorded with an approval.",
    ):
        assert sentence in GUIDE, sentence


def test_version_two_packets_show_changed_source_values_and_who_may_decide() -> None:
    packet = flat("studio-ui/src/PricingV2Packet.tsx")
    for words in (
        "<caption",
        "Changed source values",
        "Item and field",
        "Before",
        "Current",
        'packet.decision_eligibility === "not_independent"',
        "Another reviewer must decide this request.",
        'packet.decision_eligibility !== "not_reviewer"',
    ):
        assert words in packet, words
    for sentence in (
        "with a **Changed source values** table",
        "item and field, with its **Before** value and its **Current** value",
        'The packet shows no decision controls and says "Another reviewer must decide this request."',
    ):
        assert sentence in GUIDE, sentence
    assert "You submitted or raised this request" not in GUIDE


def test_the_reviewer_row_tells_each_packet_kind_its_own_buttons() -> None:
    assert "Reject packet" not in GUIDE
    row = GUIDE.split(" | Reviewer | ", 1)[1].split(" | Developer | ", 1)[0]
    for words in (
        "**Decision reason**",
        "**Approve packet**",
        "**Return** on the pricing request",
        "**Return packet** on the supplier and sales movers requests",
        "**Pricing reviews (version 2)**",
    ):
        assert words in row, words
    assert "Both journeys use" not in GUIDE and "reason for either decision" not in GUIDE
    assert 'press: "Return packet"' in flat("studio-ui/src/decision-words.ts")
    review = flat("studio-ui/src/ReviewInbox.tsx")
    assert (
        '{pricing ? "Return" : business ? returnedWords.pressAssessment : returnedWords.press}'
        in review
    )
    assert '"Approve packet"' in review


def test_the_guide_keeps_the_header_mode_wording_the_other_guides_rely_on() -> None:
    assert "browser sign-in" in GUIDE
    assert "client token sign-in" in GUIDE
    assert "entra-token" not in GUIDE
