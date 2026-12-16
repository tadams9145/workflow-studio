"""An analyst builds certified workflow types only; a developer may build any workflow."""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_server import pricing_demo, type_packs
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Workflow
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo
from workflow_studio_server.runtime import Studio

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.test_pricing_hosted import ANALYST, DEVELOPER, NOBODY, api_routes
from studio_tests.test_pricing_hosted import studio as hosted_studio  # noqa: F401

UNCERTIFIED = "This role can build certified workflow types only. Choose a certified type, or ask a developer."


@pytest.fixture
def lab(tmp_path):
    """Seeded demo workspace with an SDK client and a raw HTTP client for each role."""
    studio = Studio(tmp_path / "certified.sqlite")
    with ExitStack() as stack:
        stack.callback(studio.close)
        seed_demo(studio, "lab")
        codes = {role: f"synthetic-{role}-access" for role in PERMISSIONS}
        app = create_app(studio, fixture_access={code: ("lab", r) for r, code in codes.items()})
        sdk, raw = {}, {}
        for role, code in codes.items():
            client = Client(stack.enter_context(TestClient(app)))
            client.sign_in_fixture(code)
            sdk[role] = client
            http = stack.enter_context(TestClient(app))
            http.headers["x-studio-csrf"] = http.get("/api/session").json()["csrf"]
            signed = http.post("/api/session/identity", json={"access_code": code})
            assert signed.status_code == 200, signed.text
            http.headers["x-studio-csrf"] = signed.json()["csrf"]
            raw[role] = http
        yield studio, sdk, raw


def _counts(studio):
    return {
        kind: len(studio.items(kind, "lab", -1))
        for kind in ("draft", "suite", "release", "operation", "operation_governance")
    }


def _refused(response):
    assert response.status_code == 403, response.text
    assert response.json() == {"code": "uncertified_workflow", "message": UNCERTIFIED}


def _sdk_refused(call):
    with pytest.raises(StudioRequestError) as refused:
        call()
    error = refused.value
    assert (error.code, error.status_code, error.outcome) == (
        "uncertified_workflow",
        403,
        "rejected",
    )
    assert str(error) == UNCERTIFIED


def test_supplier_workflow_is_not_a_certified_type():
    assert type_packs.certified_type_of(make_bundle().content.workflow) is None
    assert type_packs.certified_type_of(pricing_demo.workflow()) is not None


def test_role_table_gives_uncertified_authoring_to_the_developer_only():
    assert PERMISSIONS["developer"] == (
        "read",
        "submit",
        "author",
        "author_uncertified",
        "author_rule",
        "publish",
    )
    assert PERMISSIONS["analyst"] == ("read", "author", "publish")
    holders = {role for role, rights in PERMISSIONS.items() if "author_uncertified" in rights}
    assert holders == {"developer"}


def test_analyst_cannot_save_an_uncertified_workflow(lab):
    studio, sdk, raw = lab
    spec = make_bundle().content.workflow
    before = _counts(studio)

    _refused(
        raw["analyst"].put(
            f"/api/workflows/{spec.id}", json={"spec": spec.model_dump(mode="json"), "revision": 0}
        )
    )
    _sdk_refused(lambda: sdk["analyst"].save(spec, 0))

    assert studio.get("draft", spec.id, "lab", required=False) is None
    assert _counts(studio) == before


def test_analyst_cannot_import_an_uncertified_workflow(lab):
    studio, sdk, raw = lab
    bundle = make_bundle()
    before = _counts(studio)

    _refused(raw["analyst"].post("/api/imports", json={"document": bundle.dumps()}))
    _sdk_refused(lambda: sdk["analyst"].import_bundle(bundle))

    assert studio.get("draft", bundle.content.workflow.id, "lab", required=False) is None
    for operation in bundle.content.operations:
        assert studio.get("operation", operation.id, "lab", required=False) is None
    assert _counts(studio) == before


def test_analyst_cannot_publish_an_uncertified_draft_a_developer_saved(lab):
    studio, sdk, raw = lab
    bundle = make_bundle()
    workflow = bundle.content.workflow
    draft = sdk["developer"].import_bundle(bundle)
    for operation in bundle.content.operations:
        sdk["release-owner"].approve(operation.id)
    before = _counts(studio)

    _refused(
        raw["analyst"].post(
            f"/api/workflows/{workflow.id}/publish", json={"revision": draft["revision"]}
        )
    )
    _sdk_refused(lambda: sdk["analyst"].publish(workflow.id, draft["revision"]))

    assert studio.items("release", "lab") == []
    assert _counts(studio) == before


def test_analyst_still_saves_and_publishes_the_pricing_review(lab):
    studio, sdk, _raw = lab
    spec = pricing_demo.workflow()
    draft = sdk["analyst"].save(spec, 0)
    qualify_pricing_draft(studio, draft["revision"])

    release = sdk["analyst"].publish(spec.id, draft["revision"])

    assert release["workflow_id"] == spec.id
    assert [r["id"] for r in studio.items("release", "lab")] == [release["id"]]


def test_developer_builds_an_uncertified_workflow_a_release_owner_activates(lab):
    studio, sdk, raw = lab
    spec = make_bundle().content.workflow
    saved = sdk["developer"].save(spec, 0)
    bundle = make_bundle()
    for operation in bundle.content.operations:
        sdk["developer"].register(operation)
        sdk["release-owner"].approve(operation.id)
    release = sdk["developer"].publish(spec.id, saved["revision"])

    refused = raw["developer"].post(f"/api/releases/{release['id']}/activate", json={})
    assert refused.status_code == 403
    assert refused.json()["code"] == "permission_denied"

    sdk["release-owner"].activate(release["id"])
    run = sdk["requester"].submit_run(release["id"], spec.example_input, key="developer-built-01")
    assert run.release_id == release["id"]
    assert [r["id"] for r in studio.items("run", "lab")] == [run.id]


def test_legacy_author_still_saves_and_publishes_an_uncertified_workflow(tmp_path):
    studio = Studio(tmp_path / "legacy.sqlite")
    try:
        bundle = make_bundle()
        draft = studio.import_workflow("lab", bundle.dumps(), actor="author")
        for operation in bundle.content.operations:
            studio.approve("lab", operation.id, actor="approver")
        spec = bundle.content.workflow.model_copy(update={"description": "Revised by author."})
        saved = studio.save("lab", spec, draft["revision"], actor="author")

        release = studio.publish("lab", spec.id, saved["revision"], actor="author")

        assert release["workflow_id"] == spec.id
        assert studio.publish("lab", spec.id, saved["revision"], actor="publisher") == release
    finally:
        studio.close()


def _save(client, spec):
    return client.put(
        f"/api/workflows/{spec.id}", json={"spec": spec.model_dump(mode="json"), "revision": 0}
    )


def test_hosted_developer_builds_uncertified_workflows_and_analyst_cannot(hosted_studio):  # noqa: F811
    service, _app, sign_in = hosted_studio
    spec = make_bundle().content.workflow
    developer = sign_in(DEVELOPER, "Developer")
    analyst = sign_in(ANALYST, "Analyst")

    assert set(developer.get("/api/session").json()["permissions"]) == {
        "read",
        "submit",
        "author",
        "author_uncertified",
        "author_rule",
        "publish",
    }
    _refused(_save(analyst, spec))
    assert service.get("draft", spec.id, "lab", required=False) is None
    saved = _save(developer, spec)
    assert saved.status_code == 200, saved.text
    assert service.get("draft", spec.id, "lab")["revision"] == 1


def test_hosted_developer_with_a_releasing_role_can_do_nothing(hosted_studio):  # noqa: F811
    service, app, sign_in = hosted_studio
    person = sign_in(NOBODY, "Developer", "ReleaseOwner")

    assert person.get("/api/session").json()["permissions"] == []
    for method, path in [*api_routes(app), ("GET", "/api/openapi.json")]:
        if path == "/api/session":
            continue
        response = person.request(method, path, json={} if method != "GET" else None)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["code"] == "role_required"
    spec = make_bundle().content.workflow
    assert _save(person, spec).json()["code"] == "role_required"
    assert service.get("draft", spec.id, "lab", required=False) is None
    assert not service.items("release", "lab")


def test_suspending_a_version_is_not_a_release_power_that_excludes_building():
    from workflow_studio_server import entra

    # Approving tools and activating keep builders out; suspending a version does not.
    assert "manage_releases" not in entra._RELEASING
    assert entra.permissions(("developer", "release-owner")) == []
    assert entra.permissions(("analyst", "release-owner")) == []
    owner = set(entra.permissions(("release-owner",)))
    assert {"approve_tool", "activate", "manage_releases"} <= owner
    without = set(entra.PERMISSIONS["release-owner"]) - {"manage_releases"}
    assert without & entra._RELEASING == {"approve_tool", "activate"}


def _documents(studio):
    with studio.lock:
        return set(studio.db.execute("SELECT kind, id, team, digest FROM documents").fetchall())


def _logic_workflow(raw):
    """A developer's schema-4 workflow built on a published rule; returns it and its bundle."""
    from studio_tests.test_custom_logic_runtime import (
        create_workflow,
        publish_rule,
        save_rule,
        save_workflow,
        support,
    )

    developer = raw["developer"]
    draft = save_rule(developer, support(), workflow=None)
    assert draft.status_code == 200, draft.text
    frozen = publish_rule(developer, draft.json())
    assert frozen.status_code == 200, frozen.text
    workflow = create_workflow(frozen.json())
    saved = save_workflow(developer, workflow)
    assert saved.status_code == 200, saved.text
    bundle = developer.get(f"/api/workflows/{workflow['id']}/bundle")
    assert bundle.status_code == 200, bundle.text
    return frozen.json(), bundle.json()


def test_analyst_cannot_save_a_logic_workflow_on_the_logic_route(lab):
    from studio_tests.test_custom_logic_runtime import create_workflow

    studio, _sdk, raw = lab
    frozen, _bundle = _logic_workflow(raw)
    workflow = create_workflow(frozen, "analyst-intake")
    before = _documents(studio)

    _refused(
        raw["analyst"].put(
            f"/api/logic/workflows/{workflow['id']}", json={"spec": workflow, "revision": 0}
        )
    )

    assert studio.get("draft", workflow["id"], "lab", required=False) is None
    assert _documents(studio) == before


def test_analyst_cannot_import_a_logic_workflow(lab):
    studio, _sdk, raw = lab
    _frozen, bundle = _logic_workflow(raw)
    workflow_id = bundle["content"]["workflow"]["id"]
    with studio.lock, studio.db:
        studio.db.execute(
            "DELETE FROM documents WHERE kind IN ('draft', 'draft_governance') AND id=?",
            (workflow_id,),
        )
    before = _documents(studio)

    _refused(raw["analyst"].post("/api/logic/import", json={"document": bundle}))

    assert studio.get("draft", workflow_id, "lab", required=False) is None
    assert _documents(studio) == before


def test_analyst_cannot_save_the_pricing_review_under_another_workflow_id(lab):
    studio, sdk, raw = lab
    spec = pricing_demo.workflow().model_copy(update={"id": "pricing-review-copy"})
    assert type_packs.certified_type_of(spec) is None
    before = _documents(studio)

    _refused(
        raw["analyst"].put(
            f"/api/workflows/{spec.id}", json={"spec": spec.model_dump(mode="json"), "revision": 0}
        )
    )
    _sdk_refused(lambda: sdk["analyst"].save(spec, 0))

    assert studio.get("draft", spec.id, "lab", required=False) is None
    assert _documents(studio) == before


def test_analyst_cannot_publish_the_seeded_service_brief_draft(lab):
    studio, sdk, raw = lab
    draft = studio.get("draft", "service-brief", "lab")
    assert type_packs.certified_type_of(Workflow.model_validate(draft["spec"])) is None
    before = _documents(studio)

    _refused(
        raw["analyst"].post(
            "/api/workflows/service-brief/publish", json={"revision": draft["revision"]}
        )
    )
    _sdk_refused(lambda: sdk["analyst"].publish("service-brief", draft["revision"]))

    assert studio.items("release", "lab") == []
    assert _documents(studio) == before
