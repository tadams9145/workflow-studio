"""ST-11; ports sandbox/05/repro_resume/test_resume_authz.py into offline pytest."""

import pytest
from workflow_studio_server.contracts import Denied, Workflow
from workflow_studio_server.fixtures import review_template, template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active


class Crash(BaseException):
    pass


@pytest.mark.parametrize("version", [1, 2, 3, 4])
@pytest.mark.parametrize(
    "stage", ["queued", "claimed", "before_dispatch", "before_commit", "restart"]
)
def test_st11_all_versions_recheck_at_every_boundary(tmp_path, version, stage):
    path = tmp_path / "revoke.sqlite"
    s = Studio(path)
    try:
        spec = Workflow.model_validate(
            {
                **template().model_dump(),
                "id": f"revoke-v{version}",
                "schema_version": version,
                **({"logic_definitions": {}} if version == 4 else {}),
            }
        )
        s.save("lab", spec, 0)
        rel = publish_active(s, "lab", spec.id, 1)
        run = s.submit("lab", rel["id"], spec.example_input, "revoke-run")
        if stage == "restart":

            def crash(current, *_):
                if current == "claimed":
                    raise Crash()

            s._boundary = crash
            with pytest.raises(Crash):
                s.work_next()
            s.close()
            s = Studio(path)
        if stage in ("queued", "restart"):
            s.revoke("lab", "author", "submit", actor="grant_admin")
        else:

            def revoke(current, *_):
                if current == stage:
                    s.revoke("lab", "author", "submit", actor="grant_admin")

            s._boundary = revoke
        s.work_next()
        final = s.view("lab", run["id"])
        assert final["status"] == "blocked"
        assert final["reason"]["code"] == "access_revoked"
        assert final["receipts"] == {}
        feed = s.get("run", run["id"], "lab")["_event_feed"]
        assert any(e["type"] == "run_blocked" and e["code"] == "access_revoked" for e in feed)
    finally:
        s.close()


def test_st11_admission_and_replay_recheck_current_grants(tmp_path):
    s = Studio(tmp_path / "admit.sqlite")
    try:
        rel = publish_active(s, "lab", "service-brief", 1)
        s.submit("lab", rel["id"], {"case_id": "CASE-1042"}, "first-key")
        s.revoke("lab", "author", "submit", actor="grant_admin")
        for key in ("first-key", "new-key"):
            with pytest.raises(Denied) as error:
                s.submit("lab", rel["id"], {"case_id": "CASE-1042"}, key)
            assert error.value.code == "access_revoked"
        assert len(s.items("run", "lab")) == 1
    finally:
        s.close()


def test_st11_review_resume_rechecks_requester(tmp_path):
    from workflow_studio_sdk.reviews import DecisionRequest
    from workflow_studio_server import reviews

    s = Studio(tmp_path / "review.sqlite")
    try:
        spec = review_template()
        s.save("lab", spec, 0)
        rel = publish_active(s, "lab", spec.id, 1)
        run = s.submit("lab", rel["id"], spec.example_input, "review-revoke")
        s.work_next()
        raw = s.get("run", run["id"], "lab")
        packet = reviews.record(s, "lab", raw["_review_id"])
        reviews.decide(
            s,
            "lab",
            "reviewer",
            packet["packet"]["id"],
            DecisionRequest(
                packet_digest=packet["packet_digest"],
                decision="approve",
                reason="Synthetic independent review.",
                idempotency_key="review-decision",
            ),
        )
        count = len(s.items("receipt", "lab"))
        s.revoke("lab", "author", "submit", actor="grant_admin")
        s.work_next()
        final = s.view("lab", run["id"])
        assert final["reason"]["code"] == "access_revoked"
        assert len(s.items("receipt", "lab")) == count
    finally:
        s.close()
