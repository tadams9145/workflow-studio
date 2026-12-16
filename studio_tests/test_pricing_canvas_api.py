"""The answers the pricing canvas shows come from /api/validate for an enrolled analyst.

Each workflow below is built the way the canvas builds it: blueprint settings, random
block IDs, the blueprint's labels, and one change an analyst can make on the screen.
"""

import copy
from contextlib import ExitStack
from typing import Any

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities, fixtures, pricing_demo
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal
from studio_tests.test_custom_logic_runtime import publish_rule, save_rule, support

ROLES = {
    "opa": "condition",
    "opa-in-flight": "in_flight",
    "assess": "rules",
    "summary": "summary",
    "review": "review",
    "publish": "save",
}
MINE = "analyst.lookup.v1"


@pytest.fixture
def analyst(tmp_path):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "canvas.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        client = stack.enter_context(TestClient(create_app(studio)))
        enroll_test_principal(client, "analyst")
        client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
        own = fixtures.operations()[0].model_dump(mode="json")
        own.update(id=MINE, label="My price lookup")
        assert client.post("/api/operations", json=own).json()["status"] == "draft"
        yield client


def canvas(include_summary: bool = True) -> tuple[dict[str, Any], dict[str, str]]:
    """The review as the canvas sends it, and each role's block ID."""
    data = pricing_demo.workflow(include_summary=include_summary).model_dump(mode="json")
    ids = {node["id"]: f"block-{index + 1:08x}" for index, node in enumerate(data["nodes"])}
    for node in data["nodes"]:
        node["id"] = ids[node["id"]]
        for binding in node["bindings"].values():
            binding["source"] = ids.get(binding["source"], binding["source"])
    for edge in data["edges"]:
        edge["source"], edge["target"] = ids[edge["source"]], ids[edge["target"]]
    return data, {ROLES[old]: new for old, new in ids.items()}


def issues(client: TestClient, data: dict[str, Any]) -> list[tuple[str, str | None]]:
    response = client.post("/api/validate", json=data)
    assert response.status_code == 200, response.json()
    return [(i["code"], i["node_id"]) for i in response.json()["issues"]]


def test_the_review_built_on_the_canvas_validates_with_and_without_the_ai_summary(analyst):
    assert issues(analyst, canvas()[0]) == []
    assert issues(analyst, canvas(include_summary=False)[0]) == []


@pytest.mark.parametrize(
    ("target", "code"),
    [("rules", "cycle"), ("save", "pricing_connection"), ("condition", "cycle")],
)
def test_connecting_the_ai_summary_elsewhere_is_refused_on_the_summary(analyst, target, code):
    data, at = canvas()
    data["edges"].append({"source": at["summary"], "target": at[target], "port": "next"})
    assert issues(analyst, data)[0] == (code, at["summary"])
    message = analyst.post("/api/validate", json=data).json()["issues"][0]["message"].lower()
    assert "draft" in message and "review" in message and "save" in message


def test_a_second_review_is_refused_on_the_extra_block(analyst):
    data, _ = canvas()
    extra = copy.deepcopy(next(node for node in data["nodes"] if node["kind"] == "review"))
    extra["id"] = "block-0000ffff"
    data["nodes"].append(extra)
    assert issues(analyst, data)[0] == ("pricing_block_duplicate", "block-0000ffff")


def test_a_loop_is_refused_on_the_block_it_leaves(analyst):
    data, at = canvas()
    data["edges"].append({"source": at["rules"], "target": at["condition"], "port": "next"})
    assert issues(analyst, data)[0] == ("cycle", at["rules"])


def test_a_removed_required_block_is_refused_for_the_whole_workflow(analyst):
    data, at = canvas()
    gone = at["rules"]
    data["nodes"] = [node for node in data["nodes"] if node["id"] != gone]
    data["edges"] = [e for e in data["edges"] if gone not in (e["source"], e["target"])]
    for node in data["nodes"]:
        for binding in node["bindings"].values():
            if binding["source"] == gone:
                binding["source"] = "assess"  # the canvas falls back to the blueprint source
    assert issues(analyst, data)[0] == ("pricing_block_missing", None)


def test_the_analysts_own_operation_stays_refused_until_a_release_owner_approves_it(analyst):
    data, _ = canvas()
    data["nodes"].append(
        {
            "id": "block-0000eeee",
            "kind": "operation",
            "label": "My price lookup",
            "operation": MINE,
            "bindings": {},
            "position": {"x": 0, "y": 0},
        }
    )
    assert ("operation_unavailable", "block-0000eeee") in issues(analyst, data)
    result = analyst.post("/api/validate", json=data).json()
    refusal = next(issue for issue in result["issues"] if issue["code"] == "operation_unavailable")
    assert "My price lookup" in refusal["message"] and "approved" in refusal["message"]
    catalog = {
        item["operation"]["id"]: item["status"] for item in analyst.get("/api/catalog").json()
    }
    assert catalog[MINE] == "draft"


def test_the_summary_reads_only_the_blueprint_fields(analyst):
    data, at = canvas()
    summary = next(node for node in data["nodes"] if node["id"] == at["summary"])
    summary["bindings"]["description"]["path"] = ["agreement_id"]
    assert issues(analyst, data) == [("pricing_block_settings", at["summary"])]


@pytest.mark.parametrize(("minutes", "status"), [(1, 200), (1440, 200), (0, 422), (1441, 422)])
def test_the_decision_window_bounds_match_the_canvas_form(analyst, minutes, status):
    data, _ = canvas()
    review = next(node for node in data["nodes"] if node["kind"] == "review")
    review["review"]["expires_after_seconds"] = minutes * 60
    response = analyst.post("/api/validate", json=data)
    assert response.status_code == status
    if status == 200:
        assert response.json()["issues"] == []


def test_a_custom_logic_block_sent_straight_to_the_api_is_refused(analyst):
    """The canvas never offers custom logic; a pinned rule posted directly is still refused."""
    with TestClient(analyst.app) as owner:
        enroll_test_principal(owner, "rule-owner")
        owner.headers["x-studio-csrf"] = owner.get("/api/session").json()["csrf"]
        draft = save_rule(owner, support(), workflow=None).json()
        tested = owner.post(
            f"/api/logic/definitions/{draft['id']}/test",
            json={"revision": draft["revision"], "digest": draft["digest"]},
        )
        assert tested.status_code == 200
        frozen = publish_rule(owner, draft).json()
    pin = {key: frozen[key] for key in ("id", "version", "digest")}
    data, _ = canvas()
    data["schema_version"] = 4
    data["logic_definitions"] = {pin["digest"]: frozen}
    data["nodes"].append(
        {
            "id": "block-0000dddd",
            "kind": "logic",
            "label": "My own step",
            "logic": pin,
            "bindings": {},
            "position": {"x": 0, "y": 0},
        }
    )
    shared = analyst.post("/api/validate", json=data)
    assert shared.status_code == 422 and shared.json()["code"] == "logic_route_required"
    response = analyst.post("/api/logic/validate", json=data)
    assert response.status_code == 200
    found = [(i["code"], i["node_id"]) for i in response.json()["issues"]]
    assert found[0] == ("pricing_block_forbidden", "block-0000dddd")
