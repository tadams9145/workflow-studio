"""The installed Q01 authoring probe must prove ownership on new imports."""

from unittest.mock import Mock

import pytest
from workflow_studio_sdk import Client

from scripts.q01 import studio
from scripts.q01.checks import Cell


def create_sources(lab):
    for role in ("analyst", "developer") if lab.cell.pricing else ("analyst",):
        studio.ok(
            lab.as_role(role).post(
                f"/api/workflow-types/{lab.cell.kind}/workflows",
                params={"version": lab.cell.version},
                json={
                    "id": f"q01-{role}",
                    "name": "Synthetic review",
                    "optional": lab.cell.optional,
                },
            )
        )


@pytest.mark.parametrize(
    "cell",
    [
        Cell("supplier-onboarding", 1, (), "python", "local"),
        Cell("pricing-review", 3, ("extract", "summarise"), "typescript", "application"),
    ],
)
def test_imports_through_sdk_and_builder_persist_distinct_editor_and_author(
    tmp_path, monkeypatch, cell
):
    if cell.profile == "application":
        ui = tmp_path / "ui"
        ui.mkdir()
        (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
        monkeypatch.setattr(
            studio.workflow_studio_server, "__file__", str(tmp_path / "__init__.py")
        )
    with studio.Lab(tmp_path, cell) as lab:
        create_sources(lab)
        original = lab.service.get("draft", "q01-analyst", studio.TEAM)
        imports = []
        sdk_import = Client.import_bundle

        def through_sdk(client, bundle):
            imports.append(bundle.content.workflow.id)
            return sdk_import(client, bundle)

        monkeypatch.setattr(Client, "import_bundle", through_sdk)
        responses = []
        lab.as_role("analyst").event_hooks["response"].append(
            lambda response: responses.append((response.request.url.path, response.status_code))
        )
        lab.cross_surface_refusals()
        assert imports == ["q01-import-python"]
        route = "/api/logic/import" if original["spec"]["schema_version"] == 4 else "/api/imports"
        assert (route, 201) in responses
        lab.restart()
        assert lab.service.get("draft", "q01-analyst", studio.TEAM) == original
        for editor, role in (("canvas", "analyst"), ("python", "developer")):
            flow = f"q01-import-{editor}"
            draft = lab.service.get("draft", flow, studio.TEAM)
            assert draft["authoring_surface"] == editor and draft["revision"] == 1
            assert draft["spec"] == {**original["spec"], "id": flow}
            assert lab.service.get("draft_governance", flow, studio.TEAM) == {
                "authors": [lab.ids[role]],
                "revision": 1,
            }


@pytest.mark.parametrize("editor", ["canvas", "python"])
@pytest.mark.parametrize("fault", ["wrong_owner", "unrelated_conflict"])
def test_probe_rejects_wrong_saved_owner_or_unrelated_import_edit_refusal(
    tmp_path, monkeypatch, editor, fault
):
    with studio.Lab(tmp_path, Cell("sales-movers-review", 1, (), "python", "local")) as lab:
        create_sources(lab)
        flow = f"q01-import-{editor}"
        if fault == "wrong_owner":
            original = lab.service.import_workflow

            def wrong_owner(*args, **kwargs):
                reply = original(*args, **kwargs)
                if reply["spec"]["id"] == flow:
                    saved = {
                        **reply,
                        "authoring_surface": "python" if editor == "canvas" else "canvas",
                    }
                    with lab.service.store.write() as tx:
                        tx.put("draft", flow, studio.TEAM, saved)
                return reply

            monkeypatch.setattr(lab.service, "import_workflow", wrong_owner)
        else:
            opposite = lab.as_role("developer" if editor == "canvas" else "analyst")
            put = opposite.put

            def unrelated_conflict(path, **kwargs):
                if path.endswith("/" + flow):
                    return Mock(status_code=409, json=lambda: {"code": "workflow_exists"})
                return put(path, **kwargs)

            monkeypatch.setattr(opposite, "put", unrelated_conflict)
        with pytest.raises(AssertionError):
            lab.cross_surface_refusals()
