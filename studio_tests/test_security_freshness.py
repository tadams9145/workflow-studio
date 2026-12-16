"""ST-19: author windows and fresh capture cannot refresh stale source data."""

from datetime import datetime, timedelta

import pytest
from workflow_studio_sdk.reviews import DecisionRequest
from workflow_studio_server import reviews
from workflow_studio_server.contracts import Denied
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active


def prepare(s):
    spec = review_template()
    node = next(n for n in spec.nodes if n.kind == "review")
    node.review.expires_after_seconds = 86400
    node.review.evidence_max_age_seconds = 86400
    s.save("lab", spec, 0)
    release = publish_active(s, "lab", spec.id, 1)
    run = s.submit("lab", release["id"], spec.example_input, "freshness-test")
    s.work_next()
    raw = s.get("run", run["id"], "lab")
    return raw, reviews.record(s, "lab", raw["_review_id"])


def approve(s, packet):
    return reviews.decide(
        s,
        "lab",
        "reviewer",
        packet["packet"]["id"],
        DecisionRequest(
            packet_digest=packet["packet_digest"],
            decision="approve",
            reason="Synthetic inspection",
            idempotency_key="freshness-decision",
        ),
    )


def test_st19_author_cannot_extend_trusted_window(tmp_path):
    s = Studio(tmp_path / "expiry.sqlite")
    try:
        _, packet = prepare(s)
        timestamp = datetime.fromisoformat(packet["packet"]["created_at"]) + timedelta(hours=23)
        s.clock = lambda: timestamp.isoformat()
        with pytest.raises(Denied, match="review_expired"):
            approve(s, packet)
    finally:
        s.close()


def test_st19_version_change_supersedes_packet(tmp_path):
    s = Studio(tmp_path / "version.sqlite")
    version = {"version": "source-v1", "as_of": s.clock()}
    s.source_provider = lambda team, op: dict(version)
    try:
        run, packet = prepare(s)
        version["version"] = "source-v2"
        with pytest.raises(Denied, match="review_superseded"):
            approve(s, packet)
        assert s.get("run", run["id"], "lab")["status"] == "awaiting_review"
        assert reviews.record(s, "lab", packet["packet"]["id"])["decision"] is None
    finally:
        s.close()


def test_st19_new_capture_does_not_refresh_old_source(tmp_path):
    s = Studio(tmp_path / "age.sqlite")
    old = (datetime.fromisoformat(s.clock()) - timedelta(days=2)).isoformat()
    s.source_provider = lambda team, op: {"version": "stale-source-v1", "as_of": old}
    try:
        spec = review_template()
        s.save("lab", spec, 0)
        release = publish_active(s, "lab", spec.id, 1)
        run = s.submit("lab", release["id"], spec.example_input, "stale-source-key")
        s.work_next()
        final = s.view("lab", run["id"])
        assert final["status"] == "blocked" and final["reason"]["code"] == "review_evidence_stale"
        assert not s.items("review", "lab")
    finally:
        s.close()
