"""Answer one Studio request for the certified type browser check, from a real Studio.

Usage: python certified-type-fixture.py STORE_DIR ROLE METHOD PATH < BODY
       python certified-type-fixture.py STORE_DIR --stream

Stream mode reads one JSON array [role, method, path, body, surface, session_surface] per line, reusing Python imports.
Each request still opens and closes the same throwaway store, so the workspace keeps its drafts, versions,
runs and reviews between calls. The first call seeds the demo roles and installs the ticket
review type's operations and rule as two other people, as the server tests do. The Studio
offers the ticket review type beside its own for the whole check. After the request, queued
work is run, as the Studio's worker would. The answer is printed as one JSON line.
"""

import json
import os
import pathlib
import sys

root = pathlib.Path(os.environ["STUDIO_WORKTREE"]).resolve()
# This checkout's server, SDK and shared test type, wherever the caller's own path points.
for source in (
    root,
    root / "packages/workflow-studio-server/src",
    root / "packages/workflow-studio-sdk/src",
):
    sys.path.insert(0, str(source))

import workflow_studio_server  # noqa: E402

# The fixture must exercise this checkout's server, never an installed copy of another.
assert pathlib.Path(workflow_studio_server.__file__).resolve().is_relative_to(root), (
    workflow_studio_server.__file__
)

from fastapi.testclient import TestClient  # noqa: E402
from workflow_studio_server import type_packs  # noqa: E402
from workflow_studio_server.api import create_app  # noqa: E402
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo  # noqa: E402
from workflow_studio_server.runtime import Studio  # noqa: E402

from studio_tests import sample_type  # noqa: E402

TEAM = "lab"

type_packs.check(sample_type.PACK)
found, pinned = type_packs._registry()
registry = ((*found, sample_type.PACK), {**pinned, sample_type.TYPE.pin(): sample_type.PACK})
type_packs._registry = lambda: registry

store = pathlib.Path(sys.argv[1])


def answer_request(role, method, path, body, surface=None, session_surface="canvas"):
    studio = Studio(store / "certified.sqlite")
    # A part may set a synthetic time and a synthetic source version for the Studio's freshness
    # checks, by a file in the throwaway store, and removes it when it ends. Neither file is
    # written by anything but the browser check.
    clock_file, source_file = store / "synthetic-clock", store / "synthetic-source"
    if clock_file.exists():
        synthetic_now = clock_file.read_text(encoding="utf-8").strip()
        studio.clock = lambda: synthetic_now
    if source_file.exists():
        moved = source_file.read_text(encoding="utf-8").strip()

        def moved_source(team, operation):
            # "@same" is a source that answers with the version and time it had; anything else
            # is a new version of it.
            observed = studio.get("fixture_source", operation.id, team, required=False)
            if not observed or moved == "@same":
                return observed
            return {**observed, "version": moved}

        studio.source_provider = moved_source
    try:
        marker = store / "installed"
        if not marker.exists():
            seed_demo(studio, TEAM)
            type_packs.install(
                studio, TEAM, sample_type.PACK, author="developer", approver="release-owner"
            )
            marker.write_text("installed")
        # Each demo role has a synthetic access code, so a page can switch identity as a person would.
        app = create_app(
            studio,
            fixture_access={f"synthetic-{name}-switch": (TEAM, name) for name in PERMISSIONS},
        )
        with TestClient(app) as client:
            token, session = app.state.sessions.mint(TEAM, role, surface=session_surface)
            client.cookies.set("studio_session", token)
            client.headers["x-studio-csrf"] = session["csrf"]
            if surface is not None:
                client.headers["x-studio-authoring-surface"] = surface
            response = client.request(
                method, path, content=body, headers={"Content-Type": "application/json"}
            )
            for _ in range(20):
                if not studio.work_next():
                    break
            try:
                answer = response.json()
            except ValueError:
                answer = None
            return {"status": response.status_code, "body": answer}
    finally:
        studio.close()


if sys.argv[2:] == ["--stream"]:
    for line in sys.stdin:
        print(json.dumps(answer_request(*json.loads(line))), flush=True)
else:
    role, method, path = sys.argv[2:5]
    print(
        json.dumps(answer_request(role, method, path, sys.stdin.read() or None, surface="canvas"))
    )
