"""Prove the pricing approval gate through the real Studio and separate signed-in clients."""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_server import demo_identities, pricing_demo
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal


def test_case_results_govern_submission_and_independent_activation(tmp_path):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "submission.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(TestClient(app))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        analyst, owner = login("analyst"), login("release-owner")
        spec = pricing_demo.workflow()
        revision = studio.save("lab", spec, 0, actor="analyst")["revision"]
        path = f"/api/workflows/{spec.id}"
        draft = {"revision": revision}
        cases = [c.model_dump(mode="json") for c in pricing_demo.example_cases()]
        panel = f"{path}/pricing-cases"
        assert analyst.get(panel, params=draft).status_code == 200
        assert analyst.post(f"{path}/publish", json=draft).status_code == 409
        with pytest.raises(StudioRequestError) as error:
            Client(analyst).publish(spec.id, revision)
        assert error.value.code == "pricing_cases_required" and error.value.outcome == "rejected"
        cases[0]["expected_outcome"] = "returned"
        failed = analyst.post(f"{panel}/test", json={**draft, "cases": cases})
        assert failed.is_success and not failed.json()["run"]["results"][0]["passed"]
        assert analyst.post(f"{path}/publish", json=draft).status_code == 409
        cases[0]["expected_outcome"] = "approved"
        tested = analyst.post(f"{panel}/test", json={**draft, "cases": cases}).json()
        assert all(case["passed"] for case in tested["run"]["results"])
        assert not tested["ready"]
        assert analyst.post(
            f"{panel}/confirm",
            json={
                **draft,
                "results_digest": tested["run"]["results_digest"],
                "summary_digest": tested["summary"]["digest"],
            },
        ).json()["ready"]
        release = analyst.post(f"{path}/publish", json=draft).json()
        root = f"/api/releases/{release['id']}"
        data = owner.get(f"{root}/pricing-cases").json()
        assert (
            data["version"] == release["version"]
            and data["confirmation"]["confirmed_by"] == "analyst"
        )
        denied = analyst.post(f"{root}/activate")
        assert denied.status_code == 403 and denied.json()["code"] == "permission_denied"
        inactive = analyst.get(f"{root}/governance").json()
        assert inactive["status"] == "published"
        requester = login("requester")
        supplied = pricing_demo.fresh_input(studio.clock())
        refused = requester.post(
            "/api/submissions",
            json={
                "release_id": release["id"],
                "inputs": supplied,
                "idempotency_key": "inactive-case-test",
            },
        )
        assert refused.status_code == 409 and refused.json()["code"] == "release_inactive"
        active = owner.post(f"{root}/activate").json()
        assert active["status"] == "active" and active["changed_by"] == "release-owner"
        assert active["publisher"] == "analyst" and active["published_at"] and active["changed_at"]


def test_resubmitting_changed_evidence_preserves_both_release_snapshots(tmp_path):
    from workflow_studio_server import pricing_cases

    studio = Studio(tmp_path / "edits.sqlite")
    try:
        demo_identities.seed_demo(studio, "lab")
        spec = pricing_demo.workflow()
        revision = studio.save("lab", spec, 0, actor="analyst")["revision"]
        cases = pricing_demo.example_cases()

        def submit():
            tested = pricing_cases.run_tests(
                studio,
                "lab",
                "analyst",
                spec.id,
                pricing_cases.CaseRunRequest(revision=revision, cases=cases),
            )
            pricing_cases.confirm(
                studio,
                "lab",
                "analyst",
                spec.id,
                pricing_cases.ConfirmRequest(
                    revision=revision,
                    results_digest=tested.run.results_digest,
                    summary_digest=tested.summary.digest,
                ),
            )
            return studio.publish("lab", spec.id, revision, actor="analyst")

        first = submit()
        assert studio.publish("lab", spec.id, revision, actor="analyst") == first
        cases[0] = cases[0].model_copy(update={"name": "above-reference-revisited"})
        second = submit()
        assert second["id"] != first["id"] and second["version"] == first["version"] + 1
        for release, name in ((first, "above-reference"), (second, "above-reference-revisited")):
            frozen = pricing_cases.release_evidence(studio, "lab", "release-owner", release["id"])
            assert frozen.cases[0].name == name
    finally:
        studio.close()


def test_release_owner_must_have_frozen_case_evidence_before_activation(tmp_path):
    from workflow_studio_server import governance, pricing_cases
    from workflow_studio_server.contracts import Denied

    from studio_tests.pricing_fixtures import qualify_pricing_draft

    studio = Studio(tmp_path / "old-release.sqlite")
    try:
        demo_identities.seed_demo(studio, "lab")
        spec = pricing_demo.workflow()
        revision = studio.save("lab", spec, 0, actor="analyst")["revision"]
        qualify_pricing_draft(studio, revision)
        release = studio.publish("lab", spec.id, revision, actor="analyst")
        # A release from before the case gate has an authentic pin but no case evidence.
        with studio.db:
            studio.db.execute(
                "DELETE FROM documents WHERE kind=? AND id=?",
                (pricing_cases.EVIDENCE, release["id"]),
            )
        with pytest.raises(Denied) as refused:
            studio.activate("lab", release["id"], actor="release-owner")
        assert refused.value.code == "pricing_evidence_unavailable"
        assert governance.state(studio, "lab", release["id"])["status"] == "published"
    finally:
        studio.close()
