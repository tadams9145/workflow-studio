"""Lane 9D (PC-23): decline, retire, the current version and where a part is used."""

from datetime import datetime, timedelta

import pytest
from workflow_studio_sdk.reviews import DecisionRequest
from workflow_studio_server import freshness, governance, reviews, versions
from workflow_studio_server.broker.adapters import SourceReply
from workflow_studio_server.contracts import Denied
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.runtime import Studio

TEAM = "lab"
OWNER = "publisher"  # holds activate and manage_releases in the plain Studio


@pytest.fixture
def s(tmp_path):
    studio = Studio(tmp_path / "versions.sqlite")
    studio.review_policy = freshness.Policy(
        expires_after_seconds=86400, evidence_max_age_seconds=86400
    )
    yield studio
    studio.close()


def spec(name="Service brief with human review"):
    workflow = review_template()
    workflow.name = name
    node = next(n for n in workflow.nodes if n.kind == "review")
    node.review.expires_after_seconds = 86400
    node.review.evidence_max_age_seconds = 86400
    return workflow


def publish(s, revision=0, name="Service brief with human review"):
    workflow = spec(name)
    saved = s.save(TEAM, workflow, revision)
    return workflow, s.publish(TEAM, workflow.id, saved["revision"])


def active(s, revision=0, name="Service brief with human review"):
    workflow, release = publish(s, revision, name)
    s.activate(TEAM, release["id"], actor=OWNER)
    return workflow, release


def waiting(s, workflow, release, key):
    run = s.submit(TEAM, release["id"], workflow.example_input, key)
    s.work_next()
    raw = s.get("run", run["id"], TEAM)
    assert raw["status"] == "awaiting_review", raw.get("reason")
    return raw, reviews.record(s, TEAM, raw["_review_id"])


def decide(s, saved, key="decision"):
    return reviews.decide(
        s,
        TEAM,
        "reviewer",
        saved["packet"]["id"],
        DecisionRequest(
            packet_digest=saved["packet_digest"],
            decision="approve",
            reason="Synthetic inspection",
            idempotency_key=key,
        ),
    )


def later(s, **delta):
    moment = datetime.fromisoformat(s.clock()) + timedelta(**delta)
    s.clock = lambda: moment.isoformat()


# ------------------------------------------------------------------ decline


def test_declined_version_can_never_run_and_keeps_its_reason(s):
    workflow, release = publish(s)
    record = s.decline(TEAM, release["id"], actor=OWNER, reason="Synthetic: wrong route")
    assert record["status"] == "declined"
    assert record["reason"] == "Synthetic: wrong route"
    with pytest.raises(Denied, match="release_state"):
        s.activate(TEAM, release["id"], actor=OWNER)
    with pytest.raises(Denied) as refused:
        s.submit(TEAM, release["id"], workflow.example_input, "declined-request")
    assert refused.value.code == "release_declined"
    assert "declined" in refused.value.message
    assert not [r for r in s.items("run", TEAM, -1) if r["release_id"] == release["id"]]


def test_decline_needs_a_reason_and_the_manage_right(s):
    _, release = publish(s)
    with pytest.raises(Denied, match="decline_reason_required"):
        s.decline(TEAM, release["id"], actor=OWNER, reason="  ")
    with pytest.raises(Denied, match="permission_denied"):
        s.decline(TEAM, release["id"], actor="reviewer", reason="Synthetic")
    assert governance.state(s, TEAM, release["id"])["status"] == "published"


def test_only_a_submitted_version_can_be_declined(s):
    _, release = active(s)
    with pytest.raises(Denied, match="release_state"):
        s.decline(TEAM, release["id"], actor=OWNER, reason="Synthetic")


# ------------------------------------------------------------------ retire and the current version


def test_retired_version_refuses_new_requests_and_names_the_current_one(s):
    workflow, first = active(s)
    _, second = active(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    assert versions.current(s, TEAM, workflow.id)["id"] == second["id"]
    s.retire(TEAM, first["id"], actor=OWNER)
    with pytest.raises(Denied) as refused:
        s.submit(TEAM, first["id"], workflow.example_input, "retired-request")
    assert refused.value.code == "release_retired"
    assert second["id"] in refused.value.message and "version 2" in refused.value.message


def test_suspended_version_refusal_names_the_current_version(s):
    workflow, first = active(s)
    _, second = active(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    s.quarantine(TEAM, first["id"], actor=OWNER)
    with pytest.raises(Denied) as refused:
        s.submit(TEAM, first["id"], workflow.example_input, "suspended-request")
    assert refused.value.code == "release_inactive"
    assert "suspended" in refused.value.message and second["id"] in refused.value.message


def test_current_version_is_the_highest_active_one(s):
    workflow, first = active(s)
    _, second = active(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    s.quarantine(TEAM, second["id"], actor=OWNER)
    assert versions.current(s, TEAM, workflow.id)["id"] == first["id"]
    s.retire(TEAM, first["id"], actor=OWNER)
    assert versions.current(s, TEAM, workflow.id) is None


def test_request_waiting_on_a_retired_active_version_can_still_be_decided(s):
    workflow, release = active(s)
    run, saved = waiting(s, workflow, release, "grace-request")
    s.retire(TEAM, release["id"], actor=OWNER)
    assert decide(s, saved)["status"] == "approved"
    s.work_next()
    assert s.view(TEAM, run["id"])["status"] == "completed"


def test_request_waiting_on_a_retired_version_is_closed_after_fourteen_days(s):
    workflow, release = active(s)
    s.review_policy = freshness.Policy(expires_after_seconds=86400, evidence_max_age_seconds=86400)
    run, saved = waiting(s, workflow, release, "closing-request")
    s.retire(TEAM, release["id"], actor=OWNER)
    later(s, days=14, seconds=1)
    s.work_next()
    final = s.view(TEAM, run["id"])
    assert final["status"] == "blocked"
    assert final["reason"]["code"] in ("release_retired", "review_expired")


def test_waiting_queued_request_on_retired_version_closes_after_its_grace(s):
    workflow, release = active(s)
    run = s.submit(TEAM, release["id"], workflow.example_input, "queued-request")
    s.retire(TEAM, release["id"], actor=OWNER)
    later(s, days=15)
    s.work_next()
    final = s.view(TEAM, run["id"])
    assert final["status"] == "blocked" and final["reason"]["code"] == "release_retired"


def test_retiring_a_suspended_version_closes_its_waiting_requests_at_once(s):
    workflow, release = active(s)
    run, saved = waiting(s, workflow, release, "suspended-closing")
    s.quarantine(TEAM, release["id"], actor=OWNER)
    s.retire(TEAM, release["id"], actor=OWNER)
    final = s.view(TEAM, run["id"])
    assert final["status"] == "blocked" and final["reason"]["code"] == "release_retired"
    assert reviews.record(s, TEAM, saved["packet"]["id"])["status"] == "expired"
    with pytest.raises(Denied):
        decide(s, reviews.record(s, TEAM, saved["packet"]["id"]))


def test_retired_is_final(s):
    _, release = active(s)
    s.retire(TEAM, release["id"], actor=OWNER)
    for action in ("activate", "restore", "quarantine", "retire"):
        with pytest.raises(Denied, match="release_state"):
            governance.transition(s, TEAM, release["id"], OWNER, action)


def test_a_new_version_leaves_requests_waiting_on_the_old_one_alone(s):
    workflow, first = active(s)
    run, saved = waiting(s, workflow, first, "old-version-request")
    before = s.get("run", run["id"], TEAM)
    active(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    after = s.get("run", run["id"], TEAM)
    assert after == before
    assert after["release_id"] == first["id"]
    assert decide(s, saved)["status"] == "approved"


# ------------------------------------------------------------------ where a part is used


def test_where_used_lists_each_pinning_version_and_its_state(s):
    workflow, first = active(s)
    _, second = publish(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    used = versions.where_used(s, TEAM, "operation", "case.lookup.v1")
    mine = [u for u in used if u["workflow_id"] == workflow.id]
    assert [(u["version"], u["status"]) for u in mine] == [(2, "published"), (1, "active")]
    assert versions.where_used(s, TEAM, "operation", "no.such.operation.v1") == []
    with pytest.raises(Denied, match="invalid_part"):
        versions.where_used(s, TEAM, "block", "case.lookup.v1")


def test_lifecycle_lists_versions_states_reason_and_current(s):
    workflow, first = active(s)
    _, second = publish(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    s.decline(TEAM, second["id"], actor=OWNER, reason="Synthetic decline")
    s.retire(TEAM, first["id"], actor=OWNER)
    view = versions.lifecycle(s, TEAM, workflow.id)
    assert view["current"] is None
    states = {v["version"]: v for v in view["versions"]}
    assert states[2]["status"] == "declined" and states[2]["reason"] == "Synthetic decline"
    assert states[1]["status"] == "retired" and states[1]["decidable_until"]


# ------------------------------------------------------------------ evidence read again (BU-11)


def receipt_digests(s, run):
    return {
        rid: s.get("receipt", rid, TEAM)
        for rid in s.get("run", run["id"], TEAM)["receipts"].values()
    }


def test_a_fixture_source_older_than_the_limit_is_read_again_before_a_new_run(s):
    s.review_policy = freshness.Policy(expires_after_seconds=86400, evidence_max_age_seconds=3600)
    workflow, release = active(s)
    later(s, hours=2)
    run = s.submit(TEAM, release["id"], workflow.example_input, "after-two-hours")
    s.work_next()
    view = s.view(TEAM, run["id"])
    assert view["status"] == "awaiting_review", view.get("reason")


def test_stale_evidence_waiting_for_a_decision_is_read_again_in_the_worker(s):
    s.review_policy = freshness.Policy(expires_after_seconds=86400, evidence_max_age_seconds=3600)
    workflow, release = active(s)
    run, saved = waiting(s, workflow, release, "stale-waiting")
    before = receipt_digests(s, run)
    later(s, hours=2)
    with pytest.raises(Denied, match="review_evidence_stale"):
        decide(s, saved)
    s.work_next()  # the worker reads the unchanged source again
    assert receipt_digests(s, run) == before
    assert decide(s, saved, key="after-reread")["status"] == "approved"


def test_a_source_that_changed_when_read_again_still_refuses_the_decision(s):
    version = {"version": "source-v1", "as_of": s.clock()}
    s.source_provider = lambda team, op: dict(version)
    s.review_policy = freshness.Policy(expires_after_seconds=86400, evidence_max_age_seconds=3600)
    workflow, release = active(s)
    run, saved = waiting(s, workflow, release, "changed-source")
    later(s, hours=2)
    version.update(version="source-v2", as_of=s.clock())
    s.work_next()
    with pytest.raises(Denied, match="review_superseded"):
        decide(s, saved)
    assert reviews.record(s, TEAM, saved["packet"]["id"])["decision"] is None


def test_a_source_that_answers_with_old_evidence_stays_stale(s):
    old = s.clock()
    s.source_provider = lambda team, op: {"version": "source-v1", "as_of": old}
    s.review_policy = freshness.Policy(expires_after_seconds=86400, evidence_max_age_seconds=3600)
    workflow, release = active(s)
    run, saved = waiting(s, workflow, release, "old-answer")
    later(s, hours=2)
    s.work_next()
    with pytest.raises(Denied, match="review_evidence_stale"):
        decide(s, saved)


def test_lifecycle_names_the_parts_each_version_pins(s):
    workflow, release = active(s)
    view = versions.lifecycle(s, TEAM, workflow.id)
    parts = view["versions"][0]["parts"]
    assert "case.lookup.v1" in parts["operations"] and parts["rules"] == []


def _changed_source(s):
    """A provider that moves to a new version, and a read that answers differently there."""
    version = {"version": "source-v1", "as_of": s.clock()}
    s.source_provider = lambda team, op: dict(version)
    s.review_policy = freshness.Policy(expires_after_seconds=86400, evidence_max_age_seconds=3600)
    source = s.broker.sources["fixture"]
    real = source.read

    def read(operation, values):
        reply = real(operation, values)
        if operation.id == "case.lookup.v1" and version["version"] == "source-v2":
            return SourceReply(
                {**reply.output, "description": "Synthetic description, revised at source"},
                version["version"],
            )
        return reply

    source.read = read
    return version


def test_changed_evidence_reruns_the_request_and_shows_what_changed(s):
    version = _changed_source(s)
    workflow, release = active(s)
    run, saved = waiting(s, workflow, release, "changed-rerun")
    old_receipts = dict(s.get("run", run["id"], TEAM)["receipts"])
    later(s, hours=2)
    version.update(version="source-v2", as_of=s.clock())
    s.work_next()  # read again: the source changed

    old = s.view(TEAM, run["id"])
    assert old["status"] == "blocked" and old["reason"]["code"] == "review_superseded"
    successor = s.get("run", run["id"], TEAM)["_superseded_by"]
    assert successor in old["reason"]["message"]
    # The superseded packet keeps its refusal.
    with pytest.raises(Denied, match="review_superseded"):
        decide(s, saved)

    while s.work_next():
        pass
    fresh = s.get("run", successor, TEAM)
    assert fresh["status"] == "awaiting_review", fresh.get("reason")
    assert fresh["inputs"] == run["inputs"] and fresh["release_id"] == release["id"]
    assert not set(fresh["receipts"].values()) & set(old_receipts.values())
    new_packet = reviews.record(s, TEAM, fresh["_review_id"])

    changes = versions.evidence_changes(s, TEAM, "reviewer", fresh["_review_id"])
    assert changes["superseded_run_id"] == run["id"]
    assert changes["superseded_review_id"] == saved["packet"]["id"]
    assert {"operation_id": "case.lookup.v1", "before": "source-v1", "after": "source-v2"} in (
        changes["sources"]
    )
    assert {"operation_id": "customer.lookup.v1", "before": "source-v1", "after": "source-v2"} in (
        changes["sources"]
    )
    # The AI draft read the changed description again; the reviewer sees each changed field.
    assert any(change["field"] == "summary" for change in changes["fields"]), changes

    # A decision binds the fresh packet and its fresh receipts.
    assert decide(s, new_packet, key="fresh-decision")["status"] == "approved"
    while s.work_next():
        pass
    assert s.view(TEAM, successor)["status"] == "completed"


def test_what_changed_needs_the_review_right_and_is_empty_for_a_first_packet(s):
    workflow, release = active(s)
    _, saved = waiting(s, workflow, release, "first-packet")
    assert versions.evidence_changes(s, TEAM, "reviewer", saved["packet"]["id"]) is None
    with pytest.raises(Denied, match="permission_denied"):
        versions.evidence_changes(s, TEAM, "author", saved["packet"]["id"])


# ------------------------------------------------------------------ the active-release guard


def test_active_release_is_the_highest_active_version_in_this_workspace(s):
    workflow, first = active(s)
    _, second = active(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    assert versions.active_release(s, TEAM, workflow.id)["id"] == second["id"]
    s.quarantine(TEAM, second["id"], actor=OWNER)
    assert versions.active_release(s, TEAM, workflow.id)["id"] == first["id"]
    # Another workspace has no release of this workflow.
    with pytest.raises(Denied) as other:
        versions.active_release(s, "other", workflow.id)
    assert other.value.code == "release_inactive" and "no released version" in other.value.message


def test_active_release_refuses_with_the_state_of_the_newest_version(s):
    workflow, first = active(s)
    s.retire(TEAM, first["id"], actor=OWNER)
    with pytest.raises(Denied) as refused:
        versions.active_release(s, TEAM, workflow.id)
    assert refused.value.code == "release_retired" and "retired" in refused.value.message
    _, second = publish(s, revision=s.get("draft", workflow.id, TEAM)["revision"], name="Second")
    s.decline(TEAM, second["id"], actor=OWNER, reason="Synthetic")
    with pytest.raises(Denied) as refused:
        versions.active_release(s, TEAM, workflow.id)
    assert refused.value.code == "release_declined"


def test_a_replay_of_an_existing_request_is_not_refused_by_the_guard(s):
    workflow, first = active(s)
    run = s.submit(TEAM, first["id"], workflow.example_input, "replayed-key")
    s.quarantine(TEAM, first["id"], actor=OWNER)
    # The exact retry still names the saved run; only a new request needs an active version.
    assert s.submit(TEAM, first["id"], workflow.example_input, "replayed-key")["id"] == run["id"]
    with pytest.raises(Denied, match="release_inactive"):
        versions.active_release(s, TEAM, workflow.id)
