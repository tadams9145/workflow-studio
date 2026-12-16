"""Publish and submission refusals and ambiguous write failures through the public SDK."""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_server import custom_logic
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.runtime import Studio

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests.sample_type import rule
from studio_tests.test_release_suspension import (
    decision,
    supplier_release,
    waiting_review,
    workspace,
)
from studio_tests.test_sdk05_python import Transport


def _documents(studio):
    return studio.db.execute(
        "SELECT kind, id, body, digest FROM documents WHERE team = ? ORDER BY kind, id",
        ("lab",),
    ).fetchall()


def test_invalid_workflow_publish_is_rejected_without_creating_release(tmp_path):
    studio = Studio(tmp_path / "refusals.sqlite")
    try:
        seed_demo(studio, "lab")
        code = "synthetic-developer-code"
        app = create_app(studio, fixture_access={code: ("lab", "developer")})
        with TestClient(app) as transport:
            developer = Client(transport)
            developer.sign_in_fixture(code)
            spec = make_bundle().content.workflow.model_copy(update={"edges": []})
            draft = developer.save(spec, 0)
            before = _documents(studio)

            with pytest.raises(StudioRequestError) as refused:
                developer.publish(spec.id, draft["revision"])

        assert _documents(studio) == before
        assert (refused.value.code, refused.value.status_code) == ("invalid_workflow", 422)
        assert refused.value.outcome == "rejected"
    finally:
        studio.close()


def test_write_transport_failure_still_has_unknown_outcome():
    client = Client(Transport(OSError("synthetic transport failure")))

    with pytest.raises(StudioRequestError) as failure:
        client.publish("synthetic-workflow", 1)

    assert failure.value.code == "transport_error"
    assert failure.value.outcome == "unknown"


INACTIVE = "This version, or a version it uses, is not active. Ask a release owner to check it."


def _supplier_release(studio, stack):
    """Publish the supplier example without activating it; return its clients and release."""
    seed_demo(studio, "lab")
    codes = {role: f"synthetic-{role}-code" for role in ("developer", "release-owner", "requester")}
    app = create_app(studio, fixture_access={code: ("lab", role) for role, code in codes.items()})
    clients = {}
    for role, code in codes.items():
        client = Client(stack.enter_context(TestClient(app)))
        client.sign_in_fixture(code)
        clients[role] = client
    bundle = make_bundle()
    workflow = bundle.content.workflow
    draft = clients["developer"].import_bundle(bundle)
    for operation in bundle.content.operations:
        clients["release-owner"].approve(operation.id)
    release = clients["developer"].publish(workflow.id, draft["revision"])
    return clients, release["id"], workflow.example_input


def test_inactive_release_submission_names_the_problem_and_creates_no_run(tmp_path):
    studio = Studio(tmp_path / "inactive.sqlite")
    try:
        with ExitStack() as stack:
            clients, release_id, inputs = _supplier_release(studio, stack)
            before = _documents(studio)

            with pytest.raises(StudioRequestError) as refused:
                clients["requester"].submit_run(release_id, inputs, key="inactive-release-0001")

        assert _documents(studio) == before
        assert (refused.value.code, refused.value.status_code) == ("release_inactive", 409)
        assert refused.value.outcome == "rejected"
        assert str(refused.value).startswith(INACTIVE)
    finally:
        studio.close()


def test_retry_after_suspension_returns_the_saved_run(tmp_path):
    """An accepted request key names its run even after the version is suspended."""
    studio = Studio(tmp_path / "suspended.sqlite")
    try:
        with ExitStack() as stack:
            clients, release_id, inputs = _supplier_release(studio, stack)
            clients["release-owner"].activate(release_id)
            accepted = clients["requester"].submit_run(release_id, inputs, key="accepted-key-0001")
            clients["release-owner"].quarantine(release_id)
            before = _documents(studio)

            retried = clients["requester"].submit_run(release_id, inputs, key="accepted-key-0001")
            with pytest.raises(StudioRequestError) as refused:
                clients["requester"].submit_run(release_id, inputs, key="new-key-after-0001")

        assert retried.id == accepted.id
        assert _documents(studio) == before
        assert refused.value.code == "release_inactive"
        assert refused.value.outcome == "rejected"
    finally:
        studio.close()


def test_invalid_release_transition_is_rejected_without_writes(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        release_id, _ = supplier_release(space)
        before = _documents(space.studio)

        with pytest.raises(StudioRequestError) as refused:
            space["release-owner"].client.restore(release_id)

        assert (refused.value.code, refused.value.status_code, refused.value.outcome) == (
            "release_state",
            409,
            "rejected",
        )
        assert _documents(space.studio) == before


@pytest.mark.parametrize(
    "code", ["review_evidence_stale", "review_source_unverified", "review_superseded"]
)
def test_review_evidence_refusal_does_not_write_a_decision(tmp_path, code):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        studio = space.studio
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        space.clock.at(600)
        run_id, review_id = waiting_review(space, release_id, inputs, "review-refusal-0001")
        request = decision(space, review_id)
        if code == "review_evidence_stale":
            space.clock.at(3601)
        else:
            source = next(
                record
                for receipt in studio.get("run", run_id, "lab")["receipts"].values()
                if (record := studio.get("receipt_source", receipt, "lab", False)) is not None
            )
            observed = {"version": "updated-source", "as_of": source["as_of"]}
            studio.source_provider = lambda _team, _op: (
                observed if code == "review_superseded" else None
            )
        before = _documents(studio)

        with pytest.raises(StudioRequestError) as refused:
            space["reviewer"].client.decide_review(review_id, request)

        assert (refused.value.code, refused.value.status_code, refused.value.outcome) == (
            code,
            409,
            "rejected",
        )
        assert _documents(studio) == before


def test_rule_approval_for_the_wrong_digest_writes_no_rows(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        frozen = rule()
        studio = space.studio
        owner = "developer"
        draft = custom_logic.save(
            studio,
            "lab",
            owner,
            frozen.id,
            custom_logic.SaveLogic(
                revision=0,
                visibility="shared",
                workflow_id=None,
                definition=frozen.definition,
                case_reasons={},
            ),
        )
        custom_logic.publish(
            studio,
            "lab",
            owner,
            frozen.id,
            custom_logic.PublishLogic(revision=draft["revision"], digest=draft["digest"]),
        )
        before = _documents(studio)

        refused = space["release-owner"].post(
            f"/api/logic/definitions/{frozen.id}/versions/1/approval", {"digest": "0" * 64}
        )

        assert (refused.status_code, refused.json()["code"]) == (409, "rule_approval_mismatch")
        assert _documents(studio) == before
