"""SD-09 applies to a workflow, independently of its author and release owner."""

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.fixtures import template
from workflow_studio_server.runtime import Studio

from examples.supplier_review.build_bundle import make_bundle
from studio_tests.security_fixtures import activate_fixture

CANVAS = {"x-studio-authoring-surface": "canvas"}


@contextmanager
def _person(studio, actor="author", team="lab", canvas=False):
    with TestClient(create_app(studio), headers=CANVAS if canvas else {}) as transport:
        token, _ = transport.app.state.sessions.mint(
            team, actor, surface="canvas" if canvas else "python"
        )
        transport.cookies.set("studio_session", token)
        client = Client(transport)
        transport.headers["x-studio-csrf"] = client.csrf
        yield client


@pytest.fixture
def studio(tmp_path):
    service = Studio(tmp_path / "surfaces.sqlite")
    try:
        yield service
    finally:
        service.close()


def _spec(workflow_id):
    return template().model_copy(update={"id": workflow_id})


@pytest.mark.parametrize("owner,other", [(True, False), (False, True)])
def test_draft_owner_is_persistent_and_does_not_travel_in_artifacts(studio, owner, other):
    spec = _spec("same-definition")
    with _person(studio, canvas=owner) as creator:
        draft = creator.save(spec, 0)
        assert draft["authoring_surface"] == ("canvas" if owner else "python")
        assert "authoring_surface" not in draft["spec"]
        assert "authoring_surface" not in creator.export_bundle(spec.id).dumps()
    with _person(studio, canvas=other) as reader:
        assert draft in reader.workflows()
        for action in (lambda: reader.save(spec, 1), lambda: reader.publish(spec.id, 1)):
            with pytest.raises(StudioRequestError) as caught:
                action()
            assert caught.value.code == "authoring_surface_mismatch"
            assert caught.value.outcome == "rejected"
        assert studio.get("draft", spec.id, "lab") == draft
        assert not studio.items("release", "lab")
    with _person(studio, canvas=owner) as creator:
        assert creator.save(spec, 1)["revision"] == 2
        with pytest.raises(StudioRequestError, match="draft"):
            creator.save(spec, 1)
        release = creator.publish(spec.id, 2)
        assert "authoring_surface" not in release["material"]
        activate_fixture(creator, release)
    with _person(studio, team="other", canvas=other) as independent:
        assert independent.save(spec, 0)["authoring_surface"] != draft["authoring_surface"]


def test_import_and_typed_creation_cannot_change_surface_through_alternate_routes(studio):
    seed_demo(studio, "lab")
    with _person(studio, canvas=True) as canvas:
        imported = canvas.import_bundle(make_bundle())
        assert imported["authoring_surface"] == "canvas"
        typed = canvas.create_from_type("pricing-review", "pricing-canvas", "Pricing", version=2)
        assert typed["authoring_surface"] == "canvas"
        panel = canvas.read_cases("pricing-canvas", 1)
    with _person(studio) as sdk:
        with pytest.raises(StudioRequestError) as caught:
            sdk.save(imported["spec"], 1)
        assert caught.value.code == "authoring_surface_mismatch"
        assert sdk.read_cases("pricing-canvas", 1).cases == panel.cases
        with pytest.raises(StudioRequestError) as caught:
            sdk.run_cases("pricing-canvas", 1, panel.cases)
        assert caught.value.code == "authoring_surface_mismatch"
        assert sdk.read_cases("pricing-canvas", 1).run is None
        separate = sdk.create_from_type("pricing-review", "pricing-python", "Pricing", version=2)
        assert separate["authoring_surface"] == "python"
        assert {**separate["spec"], "id": "pricing-canvas"} == typed["spec"]


def test_unattributed_history_needs_an_explicit_once_only_resolution(studio):
    spec = _spec("historical")
    draft = studio.save("lab", spec, 0)
    draft.pop("authoring_surface", None)
    with studio.store.write() as tx:
        tx.put("draft", spec.id, "lab", draft)
    path = f"/api/workflows/{spec.id}/authoring-surface"
    body = {"revision": 1, "surface": "canvas"}
    with _person(studio) as sdk:
        with pytest.raises(StudioRequestError) as caught:
            sdk.save(spec, 1)
        assert caught.value.code == "authoring_surface_unknown"
        assert sdk.transport.put(path, json={**body, "revision": 2}).status_code == 409
        assert studio.get("draft", spec.id, "lab") == draft
    seed_demo(studio, "lab")
    with _person(studio, "observer", canvas=True) as observer:
        assert observer.transport.put(path, json=body).status_code == 403
    with _person(studio, "developer", canvas=True) as unrelated:
        assert unrelated.transport.put(path, json=body).status_code == 403
    with _person(studio, canvas=True) as canvas:
        stale = canvas.transport.put(path, json={**body, "revision": 2})
        assert stale.status_code == 409 and stale.json()["code"] == "draft_conflict"
        response = canvas.transport.put(path, json=body)
        assert response.status_code == 200, response.text
        assert response.json() == {**draft, "authoring_surface": "canvas"}
        assert canvas.transport.put(path, json=body).status_code == 409
        assert canvas.save(spec, 1)["revision"] == 2
    assert studio.get("draft_surface_resolution", spec.id, "lab")["revision"] == 1


def test_unknown_surface_never_creates_a_draft(studio):
    with _person(studio) as sdk:
        sdk.transport.headers["x-studio-authoring-surface"] = "unsupported"
        with pytest.raises(StudioRequestError):
            sdk.save(_spec("unsupported"), 0)
        assert studio.get("draft", "unsupported", "lab", required=False) is None


def test_existing_sdk_session_cannot_switch_editors_by_header(studio):
    with _person(studio) as sdk:
        sdk.transport.headers.update(CANVAS)
        with pytest.raises(StudioRequestError) as caught:
            sdk.save(_spec("wrong-session"), 0)
        assert caught.value.code == "authoring_surface_mismatch"
        assert studio.get("draft", "wrong-session", "lab", required=False) is None


def test_standard_import_requires_current_author_role(studio):
    from workflow_studio_server import type_packs
    from workflow_studio_server.contracts import Denied

    seed_demo(studio, "lab")
    kind = type_packs.get("pricing-review", 1).descriptor
    spec = next(iter(kind.templates())).model_copy(update={"certified_type": kind.pin()})
    with pytest.raises(Denied) as caught:
        studio.import_workflow("lab", spec.model_dump_json(), actor="observer")
    assert caught.value.code == "permission_denied"


def test_token_surface_uses_signed_client_identity(tmp_path):
    from contextlib import ExitStack

    from studio_tests import entra_fixtures as fx
    from studio_tests.test_entra_token_mode import PUBLIC, make

    with ExitStack() as stack:
        service, app = make(tmp_path, stack)
        client = stack.enter_context(TestClient(app, base_url=PUBLIC))
        path = "/api/workflow-types/pricing-review/workflows?version=2"
        for index, (client_id, header, valid) in enumerate(
            (
                (fx.API, "canvas", True),
                (fx.API, "python", False),
                (fx.CALLER_APP, "canvas", False),
                (fx.CALLER_APP, "python", True),
                (None, "canvas", False),
            )
        ):
            client.headers["Authorization"] = "Bearer " + fx.person(
                fx.ANALYST, "Analyst", azp=client_id
            )
            client.headers["x-studio-authoring-surface"] = header
            workflow = f"token-draft-{index}"
            response = client.post(
                path, json={"id": workflow, "name": "Synthetic pricing", "optional": []}
            )
            if valid:
                assert response.status_code == 201, response.text
                assert response.json()["authoring_surface"] == header
            else:
                assert response.status_code == 409, response.text
                assert response.json()["code"] == "authoring_surface_mismatch"
                assert service.get("draft", workflow, "lab", required=False) is None
