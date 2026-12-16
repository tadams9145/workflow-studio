"""The sales movers review fits the generic type rehearsal's declared shape (lane 11C)."""

from workflow_studio_sdk import starter
from workflow_studio_server import type_packs

from scripts import type_demo_rehearsal as rehearsal

TYPE = "sales-movers-review"


def test_the_type_fits_the_rehearsals_shape_with_a_rule_and_no_ai_draft():
    pack = type_packs.get(TYPE)
    assert rehearsal.shape_problems(pack, starter.TEMPLATES) == []
    assert rehearsal.applicable(pack) == {"rule": True, "draft": False}
    chosen = rehearsal.examples(pack)
    assert chosen is not None
    assert {role: case.name for role, case in chosen.items()} == {
        "approval": "ties-by-product-key",
        "returned": "benchmark-differs",
        "waiting": "withheld-values-accepted",
    }
