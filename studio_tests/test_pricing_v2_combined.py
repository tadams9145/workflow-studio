"""The 43 cases on lane 9A's source, lane 9I's extraction and an approved 9C table (PC-21).

Cases 29, 35 and 36 are held to the reason the key gives, through the rule class that may
give it: the currency a document states (AI-assisted), a price a document states as pending
(AI-assisted, a faithful extraction and not a model fault), and a restricted document named by
the source's attachment list (source). A model that refuses or answers out of shape changes no
route, case 35 included.
"""

import json

import pytest
from workflow_studio_server import demo_identities
from workflow_studio_server.broker.attachments import AttachmentBroker, ScriptedAttachmentModel
from workflow_studio_server.model_adapter import Reply
from workflow_studio_server.pricing_v2 import cases, guideline, real
from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker
from workflow_studio_server.pricing_v2.pipeline import Calls, run_review
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic import answer_key_bytes
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import installed_table, publish_unapproved

KEY = json.loads(answer_key_bytes())
CORPUS = build_corpus()


@pytest.fixture
def approved(tmp_path):
    studio = Studio(tmp_path / "combined.sqlite")
    demo_identities.seed_demo(studio, "lab")
    yield studio, installed_table()
    studio.close()


def _run(studio, pin, ordinal, model):
    request = CORPUS.cases[ordinal - 1].request
    source = real.mock_source()
    return run_review(
        Calls(InProcessPricingBroker(source), "lab", f"case-{ordinal}", "case"),
        request.acr_id,
        edition=request.edition,
        extractor=real.extractor(AttachmentBroker(source, model)),
        checker=real.checker(studio, "lab", "release-owner", pin),
    )


def test_all_43_cases_give_the_keys_route_and_outcome(approved):
    studio, pin = approved
    results = cases.judge(real.run_corpus(studio, "lab", "release-owner", pin), KEY)
    assert len(results) == 43
    assert [(r.ordinal, r.expected, r.observed) for r in results if not r.passed] == []


@pytest.mark.parametrize(
    "ordinal,rule,rule_class",
    [
        (29, "document.currency-differs", "ai-assisted"),
        (35, "document.price-not-stated", "ai-assisted"),
        (36, "document.restricted", "source"),
    ],
)
def test_the_three_hard_cases_are_decided_by_the_right_rule_class(
    approved, ordinal, rule, rule_class
):
    studio, pin = approved
    result = _run(studio, pin, ordinal, ScriptedAttachmentModel())
    found = {f.rule_id: f.rule_class for f in result.evaluation.findings}
    assert found.get(rule) == rule_class
    assert result.evaluation.route == "return-to-preparer"
    if rule_class == "ai-assisted":
        # Nothing but that AI-assisted finding returns the case: its source route is standard.
        assert {f.rule_class for f in result.evaluation.findings} == {"ai-assisted"}


class _Malformed:
    def invoke(self, operation_id, inputs):
        return Reply("candidate", {"values": [{"field": "nonsense"}]}, "scripted", "scripted")


class _Refusing:
    def invoke(self, operation_id, inputs):
        return Reply("refused", None, "scripted", "scripted")


@pytest.mark.parametrize(
    "model", [_Malformed(), _Refusing(), None], ids=["malformed", "refused", "none"]
)
def test_a_model_fault_never_changes_case_35s_route(approved, model):
    studio, pin = approved
    result = _run(studio, pin, 35, model)
    assert result.evaluation.route == "standard-review"
    assert result.evaluation.outcome == "eligible"
    assert not any(f.rule_class == "ai-assisted" for f in result.evaluation.findings)
    statuses = {c["rule"]: c["status"] for c in result.evaluation.checks}
    assert statuses["document.price-not-stated"] == "not-verified"


def test_an_unapproved_table_is_refused_before_any_case_runs(tmp_path):
    studio = Studio(tmp_path / "unapproved.sqlite")
    demo_identities.seed_demo(studio, "lab")
    try:
        pin = publish_unapproved(studio, "lab")
        with pytest.raises(RuntimeError, match="guideline_unapproved"):
            real.run_corpus(studio, "lab", "release-owner", pin)
    finally:
        studio.close()


def test_on_these_parts_the_model_never_changes_a_source_finding_or_lowers_a_route(approved):
    studio, pin = approved
    with_model = real.run_corpus(studio, "lab", "release-owner", pin)
    without = real.run_corpus(studio, "lab", "release-owner", pin, with_model=False)
    for one, other in zip(with_model, without, strict=True):
        assert one.source_findings == other.source_findings
        assert guideline.rank(one.route) >= guideline.rank(other.route)
        assert all(check["status"] != "passed" for check in other.ai_checks)
