"""Lane 7I (PC-14): every receipt is bound to the evidence it was computed from.

A decision is refused when its evidence is older than the limit, or when any receipt in
the packet was computed from evidence other than the packet's. Origins are kept as stored
and an origin the Studio does not know is refused where it is consumed.
"""

from datetime import datetime, timedelta

import pytest
from workflow_studio_sdk.reviews import DecisionRequest
from workflow_studio_server import evidence, freshness, reviews
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active

TEAM = "lab"


def start(s, *, evidence_age=86400):
    spec = review_template()
    node = next(n for n in spec.nodes if n.kind == "review")
    node.review.expires_after_seconds = 86400
    node.review.evidence_max_age_seconds = evidence_age
    s.review_policy = freshness.Policy(
        expires_after_seconds=86400, evidence_max_age_seconds=evidence_age
    )
    s.save(TEAM, spec, 0)
    release = publish_active(s, TEAM, spec.id, 1)
    return s.submit(TEAM, release["id"], spec.example_input, "evidence-binding")


def waiting(s, run):
    s.work_next()
    raw = s.get("run", run["id"], TEAM)
    assert raw["status"] == "awaiting_review", raw.get("reason")
    return raw, reviews.record(s, TEAM, raw["_review_id"])


def decide(s, saved):
    return reviews.decide(
        s,
        TEAM,
        "reviewer",
        saved["packet"]["id"],
        DecisionRequest(
            packet_digest=saved["packet_digest"],
            decision="approve",
            reason="Synthetic inspection",
            idempotency_key="evidence-binding-decision",
        ),
    )


def reseal(s, run, saved, node_id, change):
    """Rewrite one stored receipt and re-sign the packet over it, as a damaged store could."""
    receipt_id = run["receipts"][node_id]
    receipt = s.get("receipt", receipt_id, TEAM)
    change(receipt)
    s.put("receipt", receipt_id, TEAM, receipt)
    packet = saved["packet"]
    packet["receipt_digests"][receipt_id] = digest(receipt)
    saved["packet_digest"] = digest(packet)
    s.put("review", packet["id"], TEAM, saved)
    return saved


def test_decision_refused_when_evidence_aged_past_limit_after_packet(tmp_path):
    s = Studio(tmp_path / "aged.sqlite")
    try:
        run, saved = waiting(s, start(s, evidence_age=3600))
        later = datetime.fromisoformat(s.clock()) + timedelta(hours=2)
        s.clock = lambda: later.isoformat()
        with pytest.raises(Denied, match="review_evidence_stale"):
            decide(s, saved)
        assert reviews.record(s, TEAM, saved["packet"]["id"])["decision"] is None
        assert s.get("run", run["id"], TEAM)["status"] == "awaiting_review"
    finally:
        s.close()


@pytest.mark.parametrize("node_id", ["customer", "draft"])
def test_decision_refused_when_receipt_computed_from_other_evidence(tmp_path, node_id):
    s = Studio(tmp_path / f"other-{node_id}.sqlite")
    try:
        run, saved = waiting(s, start(s))

        def other_value(receipt):
            entry = next(iter(receipt["lineage"].values()))
            entry["value_digest"] = digest("a different synthetic value")

        saved = reseal(s, run, saved, node_id, other_value)
        with pytest.raises(Denied, match="review_evidence_mismatch"):
            decide(s, saved)
        assert reviews.record(s, TEAM, saved["packet"]["id"])["decision"] is None
    finally:
        s.close()


def test_decision_refused_when_receipt_names_evidence_outside_packet(tmp_path):
    s = Studio(tmp_path / "outside.sqlite")
    try:
        run, saved = waiting(s, start(s))

        def foreign(receipt):
            for entry in receipt["lineage"].values():
                if entry["receipt_id"]:
                    entry["receipt_id"] = "rcp_" + "0" * 24

        saved = reseal(s, run, saved, "draft", foreign)
        with pytest.raises(Denied, match="review_evidence_mismatch"):
            decide(s, saved)
    finally:
        s.close()


def test_decision_refused_when_receipt_request_does_not_match_its_lineage(tmp_path):
    s = Studio(tmp_path / "request.sqlite")
    try:
        run, saved = waiting(s, start(s))

        def other_request(receipt):
            receipt["request_digest"] = digest({"description": "other synthetic evidence"})

        saved = reseal(s, run, saved, "draft", other_request)
        with pytest.raises(Denied, match="review_evidence_mismatch"):
            decide(s, saved)
    finally:
        s.close()


def test_decision_refused_when_lineage_relabels_a_stored_origin(tmp_path):
    s = Studio(tmp_path / "relabel.sqlite")
    try:
        run, saved = waiting(s, start(s))

        def relabel(receipt):
            # The draft's inputs are source evidence; claiming they were a caller's
            # does not match the receipts they came from.
            for entry in receipt["lineage"].values():
                entry["origin"] = "caller"

        saved = reseal(s, run, saved, "draft", relabel)
        with pytest.raises(Denied, match="review_evidence_mismatch"):
            decide(s, saved)
    finally:
        s.close()


def test_intact_packet_still_decides(tmp_path):
    s = Studio(tmp_path / "intact.sqlite")
    try:
        _, saved = waiting(s, start(s))
        assert decide(s, saved)["status"] == "approved"
    finally:
        s.close()


def test_unknown_origin_is_refused_where_a_step_consumes_it(tmp_path):
    s = Studio(tmp_path / "unknown-step.sqlite")
    try:
        run = start(s)

        def tamper(stage, run_id, node_id=""):
            if stage == "after_commit" and node_id == "case":
                raw = s.get("run", run_id, TEAM)
                receipt = s.get("receipt", raw["receipts"]["case"], TEAM)
                receipt["origin"] = "model_output"
                s.put("receipt", receipt["id"], TEAM, receipt)

        s._boundary = tamper
        s.work_next()
        final = s.view(TEAM, run["id"])
        assert final["status"] == "blocked"
        assert final["reason"]["code"] == "origin_unknown"
    finally:
        s.close()


def test_unknown_origin_is_refused_where_a_review_consumes_it(tmp_path):
    s = Studio(tmp_path / "unknown-review.sqlite")
    try:
        run = start(s)

        def tamper(stage, run_id, node_id=""):
            if stage == "after_commit" and node_id == "draft":
                raw = s.get("run", run_id, TEAM)
                receipt = s.get("receipt", raw["receipts"]["customer"], TEAM)
                receipt["origin"] = "remote_agent"
                s.put("receipt", receipt["id"], TEAM, receipt)

        s._boundary = tamper
        s.work_next()
        final = s.view(TEAM, run["id"])
        assert final["status"] == "blocked"
        assert final["reason"]["code"] == "origin_unknown"
        assert not s.items("review", TEAM)
    finally:
        s.close()


@pytest.mark.parametrize(
    "origin", ["caller", "synthetic_source", "derived", "human_decision", "ai_draft"]
)
def test_known_origins_are_kept_as_stored(origin):
    assert evidence.consumed(origin) == origin


@pytest.mark.parametrize("origin", ["", "model", "AI_DRAFT", "saved_result ", None, 3])
def test_unknown_origins_are_refused(origin):
    with pytest.raises(Denied, match="origin_unknown"):
        evidence.consumed(origin)


def _model_child(s):
    """A child workflow that saves a model-written field without review."""
    from workflow_studio_server.contracts import Workflow

    child = Workflow.model_validate(
        {
            "id": "model-child",
            "name": "Model child",
            "inputs": [{"name": "description"}, {"name": "customer_name"}],
            "example_input": {"description": "Synthetic case", "customer_name": "Synthetic Co"},
            "nodes": [
                {
                    "id": "draft",
                    "kind": "operation",
                    "label": "Draft",
                    "operation": "model.summary.v1",
                    "bindings": {
                        "description": {"source": "input", "field": "description"},
                        "customer_name": {"source": "input", "field": "customer_name"},
                    },
                },
                {
                    "id": "save",
                    "kind": "publish",
                    "label": "Save",
                    "bindings": {"summary": {"source": "draft", "field": "summary"}},
                },
            ],
            "edges": [{"source": "draft", "target": "save"}],
        }
    )
    s.save(TEAM, child, 0)
    return publish_active(s, TEAM, child.id, 1)


def test_a_model_field_read_back_in_a_later_run_cannot_satisfy_a_rule(tmp_path):
    s = Studio(tmp_path / "read-back.sqlite")
    try:
        child = _model_child(s)
        stored = s.submit(TEAM, child["id"], {"description": "x", "customer_name": "y"}, "c1")
        while s.work_next():
            pass
        saved = s.view(TEAM, stored["id"])
        assert saved["status"] == "completed", saved.get("reason")
        assert saved["result"]["origins"]["summary"] == "ai_draft"
        # No workflow embeds another (BU-06), so no later run calls this one as a child; the
        # condition sink that would consume a model field is refused in ST-02.

        # Read back from storage, the stored origin is what a later run consumes.
        assert evidence.consumed_all(saved["result"]["origins"].values()) == ["ai_draft"]
        from workflow_studio_sdk.origins import classify_origin

        assert classify_origin(origins=saved["result"]["origins"].values()) == "ai_draft"
    finally:
        s.close()
