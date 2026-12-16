"""Offline public-contract approval and restart/failure/security checks."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest, ReviewPolicy, StudioRequestError
from workflow_studio_sdk.contracts import Edge, Node, Workflow
from workflow_studio_server import reviews
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied
from workflow_studio_server.fixtures import template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal, publish_active

AUTHOR = "synthetic-author-access-code"
REVIEWER = "synthetic-reviewer-access-code"
OBSERVER = "synthetic-observer-access-code"
OTHER = "synthetic-other-reviewer-code"
ACCESS = {
    AUTHOR: ("lab", "author"),
    REVIEWER: ("lab", "reviewer"),
    OBSERVER: ("lab", "observer"),
    OTHER: ("other", "reviewer"),
}


def workflow() -> Workflow:
    spec = template()
    spec.schema_version = 3
    spec.id, spec.name = "service-review", "Service brief with human review"
    spec.nodes = [n for n in spec.nodes if n.id not in ("priority", "routine")]
    publish = next(n for n in spec.nodes if n.id == "publish")
    spec.nodes.insert(
        -1,
        Node(
            id="review",
            kind="review",
            label="Review service brief",
            bindings=publish.bindings,
            review=ReviewPolicy(),
        ),
    )
    spec.edges = [
        Edge(source=a, target=b, port="approved" if a == "review" else "next")
        for a, b in zip(
            ["case", "customer", "draft", "review"],
            ["customer", "draft", "review", "publish"],
            strict=True,
        )
    ]
    return spec


@pytest.fixture
def lab(tmp_path):
    s = Studio(tmp_path / "reviews.sqlite")
    app = create_app(s, fixture_access=ACCESS)
    with TestClient(app) as t:
        enroll_test_principal(t)
        client = Client(t)
        spec = workflow()
        client.save(spec, 0)
        release = publish_active(client, spec.id, 1)
        yield s, app, t, client, release["id"]
    s.close()


def wait(lab, key="review-request-001"):
    s, _, _, c, release = lab
    run = c.submit_run(release, {"case_id": "CASE-1042"}, key)
    assert s.work_next()
    run = c.get_run(run.id)
    assert run.status == "awaiting_review", run
    assert not s.work_next()
    return run, c.get_review(run.approval.review_id)


def request(packet, decision="approve", key="decision-request-001"):
    return DecisionRequest(
        packet_digest=packet.packet_digest,
        decision=decision,
        reason="Checked the synthetic proposal and source evidence.",
        idempotency_key=key,
    )


def test_review_approve_and_exact_packet(lab):
    s, _, _, c, _ = lab
    run, packet = wait(lab)
    assert len(packet.packet.receipt_digests) == 3
    assert c.wait_for_run(run.id, timeout=0).status == "awaiting_review"
    c.sign_in_fixture(REVIEWER)
    decision = c.decide_review(packet.packet.id, request(packet))
    assert decision.decision.reviewer == "reviewer"
    assert c.decide_review(packet.packet.id, request(packet)) == decision
    assert s.work_next()
    result = c.get_run(run.id)
    assert result.status == "completed" and result.result.review == "approved"
    assert result.result.fields == packet.packet.fields
    assert len(result.receipts) == 5
    assert not s.work_next()


def test_rejection_is_terminal_without_result(lab):
    s, _, _, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)
    c.decide_review(packet.packet.id, request(packet, "reject"))
    assert s.work_next()
    result = c.wait_for_run(run.id, timeout=0)
    assert result.status == "rejected" and result.result is None and result.reason is None
    assert result.approval.status == "rejected"
    assert "publish" not in result.receipts


@pytest.mark.parametrize("code", [AUTHOR, OBSERVER, OTHER])
def test_unentitled_decision_and_scope(lab, code):
    _, _, t, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(code)
    with pytest.raises(StudioRequestError):
        c.decide_review(packet.packet.id, request(packet))
    if code == OTHER:
        for path in [
            f"/api/reviews/{packet.packet.id}",
            f"/api/runs/{run.id}",
            f"/api/runs/{run.id}/evidence/{next(iter(run.receipts.values()))}",
        ]:
            assert t.get(path).status_code == 404
        assert c.reviews() == []


def test_no_self_approval_even_with_review_permission(lab):
    s, _, _, c, _ = lab
    _, packet = wait(lab)
    s.put(
        "principal",
        "author",
        "lab",
        {"enabled": True, "permissions": ["read", "author", "submit", "review"]},
    )
    with pytest.raises(StudioRequestError) as e:
        c.decide_review(packet.packet.id, request(packet))
    assert e.value.status_code == 403


@pytest.mark.parametrize("when", ["decision", "resume", "publish", "commit"])
def test_revocation_never_authorizes_result(lab, when):
    s, _, _, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)

    def revoke():
        s.put("principal", "reviewer", "lab", {"enabled": False, "permissions": ["read", "review"]})

    if when == "decision":
        revoke()
        with pytest.raises(StudioRequestError):
            c.decide_review(packet.packet.id, request(packet))
    else:
        c.decide_review(packet.packet.id, request(packet))
        if when == "resume":
            revoke()
        else:
            s._boundary = lambda stage, _, node="": (
                revoke()
                if (stage == "review_completed" and when == "publish")
                or (stage == "before_commit" and node == "publish" and when == "commit")
                else None
            )
        assert s.work_next()
    assert s.view("lab", run.id)["result"] is None
    if when != "decision":
        assert s.view("lab", run.id)["status"] == "blocked"
        assert reviews.record(s, "lab", packet.packet.id)["status"] == "approved"


def test_expiry_stale_and_forged_payload(lab):
    s, _, t, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)
    for extra in [{"reviewer": "author"}, {"resume": True}, {"epoch": 1}, {"team": "other"}]:
        response = t.post(
            f"/api/reviews/{packet.packet.id}/decisions",
            json={**request(packet).model_dump(), **extra},
            headers={"x-studio-csrf": c.csrf},
        )
        assert response.status_code == 422
    wrong = request(packet).model_copy(update={"packet_digest": "0" * 64})
    with pytest.raises(StudioRequestError):
        c.decide_review(packet.packet.id, wrong)
    s.clock = lambda: (
        datetime.fromisoformat(packet.packet.expires_at) + timedelta(seconds=1)
    ).isoformat()
    with pytest.raises(StudioRequestError):
        c.decide_review(packet.packet.id, request(packet))
    assert s.work_next()
    assert c.get_run(run.id).reason.code == "review_expired"
    assert c.get_review(packet.packet.id).status == "expired"


def test_concurrent_conflicting_decisions(lab):
    s, _, _, c, _ = lab
    run, packet = wait(lab)

    def decide(value):
        try:
            return reviews.decide(
                s, "lab", "reviewer", packet.packet.id, request(packet, value, "same-decision-key")
            )["status"]
        except Denied:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(decide, ["approve", "reject"]))
    assert outcomes.count("conflict") == 1
    assert s.work_next()
    assert len(s.items("review", "lab")) == 1
    assert c.get_run(run.id).status in ("completed", "rejected")


class Crash(BaseException):
    pass


@pytest.mark.parametrize(
    "stage", ["review_prepared", "review_waiting", "review_decided", "review_completed"]
)
def test_restart_review_windows(tmp_path, stage):
    path = tmp_path / "restart.sqlite"
    s = Studio(path)
    spec = workflow()
    s.save("lab", spec, 0)
    rel = publish_active(s, "lab", spec.id, 1)["id"]
    run = s.submit("lab", rel, {"case_id": "CASE-1042"}, "restart-request")

    def crash(point, *_):
        if stage == point:
            raise Crash()

    s._boundary = crash
    if stage in ("review_prepared", "review_waiting"):
        with pytest.raises(Crash):
            s.work_next()
    else:
        assert s.work_next()
        raw = s.items("review", "lab")[0]
        packet = reviews.ReviewRecord.model_validate(raw)
        if stage == "review_decided":
            with pytest.raises(Crash):
                reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet))
        else:
            reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet))
            with pytest.raises(Crash):
                s.work_next()
    ids = s.get("run", run["id"], "lab")["receipts"].copy()
    s.close()
    s = Studio(path)
    try:
        s.work_next()
        if s.view("lab", run["id"])["status"] == "awaiting_review":
            raw = s.items("review", "lab")[0]
            packet = reviews.ReviewRecord.model_validate(raw)
            reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet))
            s.work_next()
        final = s.view("lab", run["id"])
        assert final["status"] == "completed", final
        assert all(final["receipts"][k] == v for k, v in ids.items())
        assert len(s.items("review", "lab")) == 1 and len(s.items("receipt", "lab")) == 5
    finally:
        s.close()


def test_stale_evidence_after_approval_blocks_continuation(lab):
    s, _, _, c, _ = lab
    spec = workflow()
    next(n for n in spec.nodes if n.kind == "review").review.evidence_max_age_seconds = 60
    c.save(spec, 1)
    rel = publish_active(c, spec.id, 2)
    run, packet = wait((*lab[:4], rel["id"]))
    c.sign_in_fixture(REVIEWER)
    c.decide_review(packet.packet.id, request(packet))
    assert c.get_run(run.id).status == "queued"
    s.clock = lambda: (
        datetime.fromisoformat(packet.packet.created_at) + timedelta(seconds=61)
    ).isoformat()
    assert s.work_next()
    final = c.get_run(run.id)
    assert final.status == "blocked" and final.reason.code == "review_evidence_stale"
    assert final.approval.status == "approved" and final.result is None


@pytest.mark.parametrize("target", ["review", "receipt"])
def test_transaction_failure_cannot_commit_partial_review(lab, target):
    s, _, _, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)
    if target == "receipt":
        c.decide_review(packet.packet.id, request(packet))
    # Fail only the protected write; retain the ability to record a safe block.
    s.db.execute(
        f"CREATE TRIGGER fail_review BEFORE UPDATE ON documents WHEN NEW.kind='{target}' BEGIN SELECT RAISE(ABORT, 'SENSITIVE-INTERNAL-FAULT'); END"
        if target == "review"
        else "CREATE TRIGGER fail_review BEFORE INSERT ON documents WHEN NEW.kind='receipt' AND json_extract(NEW.body, '$.operation_id')='review' BEGIN SELECT RAISE(ABORT, 'SENSITIVE-INTERNAL-FAULT'); END"
    )
    if target == "review":
        with pytest.raises(StudioRequestError) as error:
            c.decide_review(packet.packet.id, request(packet))
        assert "SENSITIVE" not in str(error.value)
        assert c.get_review(packet.packet.id).decision is None
        assert c.get_run(run.id).status == "awaiting_review"
    else:
        assert s.work_next()
        final = c.get_run(run.id)
        assert final.status == "blocked" and "review" not in final.receipts and final.result is None
        assert "SENSITIVE" not in repr(final)
        assert "SENSITIVE" not in repr(s.items("checkpoint", "lab"))


def test_authority_csrf_and_no_raw_resume_controls(lab):
    s, _, t, c, release = lab
    run, packet = wait(lab)
    prior_epoch = s.get("run", run.id, "lab")["_execution"]["epoch"]
    c.sign_in_fixture(REVIEWER)
    response = t.post(
        f"/api/reviews/{packet.packet.id}/decisions", json=request(packet).model_dump()
    )
    assert response.status_code == 403
    assert (
        t.post(
            f"/api/runs/{run.id}/resume",
            json={"decision": "approve"},
            headers={"x-studio-csrf": c.csrf},
        ).status_code
        == 404
    )
    assert (
        t.post(
            "/api/workflows/service-review/publish",
            json={"revision": 1},
            headers={"x-studio-csrf": c.csrf},
        ).status_code
        == 403
    )
    with pytest.raises(StudioRequestError):
        c.submit_run(release, {"case_id": "CASE-1042"}, "reviewer-submit")
    c.decide_review(packet.packet.id, request(packet))
    with pytest.raises(Denied, match="worker_fenced"):
        reviews.finish(s, "lab", run.id, "review", prior_epoch, "dec_" + "0" * 24)
    assert s.work_next()


def test_sensitive_unexpected_decision_failure_is_bounded(lab, monkeypatch, capsys):
    s, _, t, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)

    def fail(*_):
        raise RuntimeError("SENSITIVE-PRIVATE-DATA")

    monkeypatch.setattr(reviews, "live", fail)
    response = t.post(
        f"/api/reviews/{packet.packet.id}/decisions",
        json=request(packet).model_dump(),
        headers={"x-studio-csrf": c.csrf},
    )
    assert response.status_code == 500 and "SENSITIVE" not in response.text
    assert c.get_review(packet.packet.id).decision is None
    assert c.get_run(run.id).status == "awaiting_review"
    assert "SENSITIVE" not in repr(capsys.readouterr())


def test_review_read_requires_current_evidence_permission(lab):
    s, _, _, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)
    s.put("principal", "reviewer", "lab", {"enabled": True, "permissions": ["review"]})
    for call in [
        lambda: c.get_review(packet.packet.id),
        c.reviews,
        lambda: c.get_run(run.id),
        lambda: c.get_evidence(run.id, next(iter(run.receipts.values()))),
        lambda: c.decide_review(packet.packet.id, request(packet)),
    ]:
        with pytest.raises(StudioRequestError) as error:
            call()
        assert error.value.status_code == 403


def test_review_cannot_be_skipped_or_downgraded(lab):
    _, _, _, c, _ = lab
    spec = workflow()
    spec.edges = [e for e in spec.edges if e.source != "draft"] + [
        Edge(source="draft", target="publish")
    ]
    assert c.validate(spec)["valid"] is False
    data = workflow().model_dump()
    data["schema_version"] = 2
    with pytest.raises(ValueError):
        Workflow.model_validate(data)
    with pytest.raises(StudioRequestError) as error:
        c.start_run(lab[4], {"case_id": "CASE-1042"})
    assert error.value.status_code == 409
    assert c.history() == []


def test_new_proposal_cannot_reuse_previous_approval(lab):
    s, _, _, c, release = lab
    first, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)
    c.decide_review(packet.packet.id, request(packet))
    s.work_next()
    c.sign_in_fixture(AUTHOR)
    second = c.submit_run(release, {"case_id": "CASE-1043"}, "different-proposal")
    s.work_next()
    second = c.get_run(second.id)
    c.sign_in_fixture(REVIEWER)
    with pytest.raises(StudioRequestError):
        c.decide_review(second.approval.review_id, request(packet))
    assert c.get_run(second.id).status == "awaiting_review"
    assert c.get_run(first.id).status == "completed"


def test_review_pending_checkpoint_controls_have_no_embedded_packet(lab):
    s, _, _, _, _ = lab
    run, packet = wait(lab)
    stored = s.items("checkpoint", "lab")
    controls = [w for cp in stored for w in cp["writes"] if w["channel"] == "__interrupt__"]
    assert len(controls) == 1
    assert controls[0]["value"][0]["value"] == {"review_id": packet.packet.id}
    assert packet.packet.fields["summary"] not in repr(stored)


def test_damaged_waiting_review_does_not_starve_healthy_work(lab):
    s, _, _, c, release = lab
    damaged, packet = wait(lab)
    with s.db:
        s.db.execute(
            "UPDATE documents SET body=? WHERE kind='review' AND id=?",
            ('{"marker":"SENSITIVE-CORRUPTION"}', packet.packet.id),
        )
    healthy = c.submit_run(release, {"case_id": "CASE-1042"}, "healthy-request-002")
    assert s.work_next()
    assert c.get_run(healthy.id).status == "awaiting_review"
    stopped = s.get("run", damaged.id, "lab")
    assert stopped["status"] == "blocked" and stopped["reason"]["code"] == "review_integrity"
    assert "SENSITIVE" not in str(stopped)
    with pytest.raises(StudioRequestError):
        c.get_review(packet.packet.id)
    assert (
        "SENSITIVE-CORRUPTION"
        in s.db.execute(
            "SELECT body FROM documents WHERE kind='review' AND id=?", (packet.packet.id,)
        ).fetchone()[0]
    )


def test_sdk_review_response_substitution_and_sensitive_failure(lab):
    _, _, _, c, _ = lab
    _, packet = wait(lab)
    from workflow_studio_sdk import ReviewRecord
    from workflow_studio_server.contracts import digest

    for change in ("digest", "origin", "receipt", "date", "lifetime", "state"):
        raw = packet.model_dump()
        if change == "digest":
            raw["packet"]["fields"]["summary"] = "changed"
        elif change == "origin":
            raw["packet"]["origins"] = {}
        elif change == "receipt":
            raw["packet"]["receipt_digests"] = {"../secret": "0" * 64}
        elif change == "date":
            raw["packet"]["created_at"] = "invalid"
        elif change == "lifetime":
            raw["packet"]["expires_at"] = raw["packet"]["created_at"]
        else:
            raw["status"] = "approved"
        if change != "digest":
            raw["packet_digest"] = digest(raw["packet"])
        with pytest.raises(ValueError):
            ReviewRecord.model_validate(raw)


def test_sdk_lost_decision_response_retains_same_request(lab):
    s, _, t, c, _ = lab
    run, packet = wait(lab)
    c.sign_in_fixture(REVIEWER)
    original = c.transport

    class LostAck:
        def request(self, method, path, **kwargs):
            original.request(method, path, **kwargs)
            raise RuntimeError("SENSITIVE-TRANSPORT-DETAIL")

    c.transport = LostAck()
    with pytest.raises(StudioRequestError) as error:
        c.decide_review(packet.packet.id, request(packet))
    assert error.value.request_key == "decision-request-001"
    assert "SENSITIVE" not in str(error.value)
    c.transport = original
    decision = c.decide_review(packet.packet.id, request(packet))
    assert decision.decision is not None
    assert s.work_next() and c.get_run(run.id).status == "completed"


def test_sdk_review_states_require_matching_decision_and_attempt_bound(lab):
    from workflow_studio_sdk.models import RunView

    _, _, _, _, _ = lab
    run, _ = wait(lab)
    for change in ("missing", "decided", "attempt"):
        raw = run.model_dump()
        if change == "missing":
            raw["approval"] = None
        elif change == "decided":
            raw["approval"]["status"] = "approved"
        else:
            raw["execution"].update(attempt=4, max_attempts=3)
        with pytest.raises(ValueError):
            RunView.model_validate(raw)
