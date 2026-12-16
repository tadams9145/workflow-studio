"""Prepare a waiting review whose evidence can age, for the certified type browser check.

Usage: python certified-type-aging.py STORE_DIR SOURCE_AS_OF

Opens the same throwaway store as certified-type-fixture.py, and in it imports, approves,
publishes and activates the synthetic supplier approval example, whose registry read is a
source the Studio checks for freshness. Its source is observed at SOURCE_AS_OF, a synthetic
time, so the evidence reaches its age limit before the review expires. Prints one JSON line
with the release and the example request. Nothing leaves the process; the data is synthetic.
"""

import json
import os
import pathlib
import sys

root = pathlib.Path(os.environ["STUDIO_WORKTREE"]).resolve()
for source in (
    root,
    root / "packages/workflow-studio-server/src",
    root / "packages/workflow-studio-sdk/src",
):
    sys.path.insert(0, str(source))

import workflow_studio_server  # noqa: E402

assert pathlib.Path(workflow_studio_server.__file__).resolve().is_relative_to(root), (
    workflow_studio_server.__file__
)

from fastapi.testclient import TestClient  # noqa: E402
from workflow_studio_server import type_packs  # noqa: E402
from workflow_studio_server.api import create_app  # noqa: E402
from workflow_studio_server.runtime import Studio  # noqa: E402

from examples.supplier_approval.build_bundle import make_bundle  # noqa: E402
from studio_tests import sample_type  # noqa: E402

TEAM = "lab"
folder, source_as_of = sys.argv[1:3]

# The same registry as the fixture, so the store opens as it does there.
type_packs.check(sample_type.PACK)
found, pinned = type_packs._registry()
registry = ((*found, sample_type.PACK), {**pinned, sample_type.TYPE.pin(): sample_type.PACK})
type_packs._registry = lambda: registry

studio = Studio(pathlib.Path(folder) / "certified.sqlite")
try:
    # The source is observed when its operation is approved: at the synthetic time given.
    studio.clock = lambda: source_as_of
    bundle = make_bundle()
    app = create_app(studio)
    with TestClient(app) as client:

        def call(role: str, method: str, path: str, body: object = None) -> dict:
            token, session = app.state.sessions.mint(TEAM, role)
            client.cookies.set("studio_session", token)
            response = client.request(
                method, path, json=body, headers={"x-studio-csrf": session["csrf"]}
            )
            assert response.status_code < 300, (path, response.status_code, response.text)
            return response.json()

        draft = call("developer", "POST", "/api/imports", {"document": bundle.dumps()})
        for operation in bundle.content.operations:
            call("release-owner", "POST", f"/api/operations/{operation.id}/approve", {})
        workflow = bundle.content.workflow
        release = call(
            "developer",
            "POST",
            f"/api/workflows/{workflow.id}/publish",
            {"revision": draft["revision"]},
        )
        call("release-owner", "POST", f"/api/releases/{release['id']}/activate")
    print(json.dumps({"release_id": release["id"], "inputs": dict(workflow.example_input)}))
finally:
    studio.close()
