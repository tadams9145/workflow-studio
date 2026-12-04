"""Answer one Studio request for the certified type browser check, from a real Studio.

Usage: python certified-type-fixture.py STORE_DIR ROLE METHOD PATH < BODY

Every call opens the same throwaway store, so the workspace keeps its drafts, versions,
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
    root / "packages/eva-workflow-dev/src",
    root / "packages/eva-workflow-sdk/src",
):
    sys.path.insert(0, str(source))

import studio_lab  # noqa: E402

# The fixture must exercise this checkout's server, never an installed copy of another.
assert pathlib.Path(studio_lab.__file__).resolve().is_relative_to(root), studio_lab.__file__

from fastapi.testclient import TestClient  # noqa: E402

from studio_lab import type_packs  # noqa: E402
from studio_lab.api import create_app  # noqa: E402
from studio_lab.demo_identities import PERMISSIONS, seed_demo  # noqa: E402
from studio_lab.runtime import Studio  # noqa: E402
from studio_tests import sample_type  # noqa: E402

TEAM = "lab"
folder, role, method, path = sys.argv[1:5]
body = sys.stdin.read() or None

type_packs.check(sample_type.PACK)
found, pinned = type_packs._registry()
registry = ((*found, sample_type.PACK), {**pinned, sample_type.TYPE.pin(): sample_type.PACK})
type_packs._registry = lambda: registry

store = pathlib.Path(folder)
studio = Studio(store / "certified.sqlite")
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
        studio, fixture_access={f"synthetic-{name}-switch": (TEAM, name) for name in PERMISSIONS}
    )
    with TestClient(app) as client:
        token, session = app.state.sessions.mint(TEAM, role)
        client.cookies.set("studio_session", token)
        client.headers["x-studio-csrf"] = session["csrf"]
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
        print(json.dumps({"status": response.status_code, "body": answer}))
finally:
    studio.close()
