"""A comparison uses the verified editor for both reads of the draft."""

import pytest
from fastapi.testclient import TestClient

from studio_tests.test_certified_journey import TEAM, Lab, _refused
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_type_cases_api import CASES, panel, release


@pytest.mark.parametrize("owner", ["canvas", "python"])
def test_comparison_checks_the_verified_editor_for_the_same_analyst(lab, owner):
    python = lab["analyst"]
    with TestClient(python.app) as canvas:
        token, session = python.app.state.sessions.mint(TEAM, "analyst", surface="canvas")
        canvas.cookies.set("studio_session", token)
        canvas.headers["x-studio-csrf"] = session["csrf"]
        canvas.headers["x-studio-authoring-surface"] = "canvas"
        author, other = (canvas, python) if owner == "canvas" else (python, canvas)
        workspace = Lab(lab.studio, {**lab.clients, "analyst": author})
        active = release(workspace)
        assert workspace.activate(active["id"]).status_code == 200
        state = panel(workspace)
        body = {"revision": 1, "cases": state["cases"]}
        path = f"{CASES}/compare"

        answer = author.post(path, json=body)
        assert answer.status_code == 200, answer.text
        assert answer.json()["active_release_id"] == active["id"]
        assert all(row["comparable"] for row in answer.json()["cases"])
        _refused(other.post(path, json=body), 409, "authoring_surface_mismatch")
        changed_label = other.post(path, json=body, headers={"x-studio-authoring-surface": owner})
        _refused(changed_label, 409, "authoring_surface_mismatch")
        assert panel(workspace) == state
