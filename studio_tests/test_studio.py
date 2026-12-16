"""Offline authoring, execution, isolation, corruption and failure rehearsals."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import list_pages
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.fixtures import template
from workflow_studio_server.runtime import Studio
from workflow_studio_server.sdk import Client

from studio_tests.security_fixtures import approve_fixture, enroll_test_principal, publish_active


@pytest.fixture
def lab(tmp_path):
    service = Studio(tmp_path / "studio.sqlite")
    app = create_app(service)
    with TestClient(app) as transport:
        enroll_test_principal(transport)
        client = Client(transport)
        yield service, app, transport, client
    service.close()


def post(lab, path, body):
    return lab[2].post(path, json=body, headers={"x-studio-csrf": lab[3].csrf})


def publish(lab):
    return publish_active(lab[3], "service-brief", 1)


def new_run(lab, case="CASE-1042", key="test-request"):
    return lab[3].run(publish(lab)["id"], {"case_id": case}, key)


def test_sdk_urgent_path_receipt_trace_and_minimal_graph_state(lab, monkeypatch):
    from langgraph.graph import StateGraph

    captured = []
    original = StateGraph.__init__

    def capture(self, state_schema, *args, **kwargs):
        captured.append(set(state_schema.__annotations__))
        original(self, state_schema, *args, **kwargs)

    monkeypatch.setattr(StateGraph, "__init__", capture)
    run = new_run(lab)
    assert captured == [{"run_id", "outcome"}]
    assert run["status"] == "completed"
    assert run["result"]["review"] == "pending"
    assert run["result"]["origins"]["summary"] == "ai_draft"
    assert [s["node_id"] for s in run["steps"] if s["status"] == "completed"] == [
        "case",
        "customer",
        "priority",
        "draft",
        "publish",
    ]
    result = lab[3].evidence(run["id"], run["result"]["receipt_id"])
    draft = lab[3].evidence(run["id"], result["lineage"]["summary"]["receipt_id"])
    source = lab[3].evidence(run["id"], draft["lineage"]["description"]["receipt_id"])
    assert source["operation_id"] == "case.lookup.v1"
    assert source["payload"]["case_id"] == "CASE-1042"
    assert digest(result["payload"]) == result["content_digest"]
    assert result["lineage"]["summary"]["value_digest"] == digest(draft["payload"]["summary"])
    assert "team" not in run and "next_node" not in run
    assert len(lab[3].history()) == 1
    assert "inputs" not in lab[3].history()[0]


def test_alternate_branch_skips_model(lab):
    run = new_run(lab, "CASE-1043")
    assert run["status"] == "completed"
    assert run["result"]["fields"]["case"] == "Fictional rinse station needs a service visit."
    assert "draft" not in run["receipts"] and "publish" not in run["receipts"]
    assert run["receipts"]["routine"] == run["result"]["receipt_id"]


def test_blocked_run_retains_reason_without_receipts(lab):
    run = new_run(lab, "CASE-STALE")
    assert run["status"] == "blocked" and run["reason"]["code"] == "stale_source"
    assert run["result"] is None and run["receipts"] == {}
    assert [s["status"] for s in run["steps"]] == ["started", "blocked"]
    assert lab[3].inspect(run["id"]) == run


def test_published_version_is_pinned_and_save_conflict_is_non_destructive(lab):
    release = publish(lab)
    spec = template().model_dump()
    spec["nodes"][2]["equals"] = "normal"
    saved = lab[3].save(spec, 1)
    assert saved["revision"] == 2
    conflicting = lab[2].put(
        "/api/workflows/service-brief",
        json={"spec": spec, "revision": 1},
        headers={"x-studio-csrf": lab[3].csrf},
    )
    assert conflicting.status_code == 409
    assert lab[3].workflows()[0]["revision"] == 2
    old = lab[3].run(release["id"], {"case_id": "CASE-1042"})
    newer = publish_active(lab[3], "service-brief", 2)
    new = lab[3].run(newer["id"], {"case_id": "CASE-1042"})
    assert "summary" in old["result"]["fields"]
    assert "case" in new["result"]["fields"]
    assert newer["version"] == 2
    assert publish_active(lab[3], "service-brief", 2)["id"] == newer["id"]


@pytest.mark.parametrize("case", ["CASE-1042", "CASE-STALE"])
def test_idempotency_replays_without_reinvocation(lab, monkeypatch, case):
    run = new_run(lab, case)
    monkeypatch.setattr(
        lab[0], "invoke", lambda *a: pytest.fail("A replay executed a source operation")
    )
    assert new_run(lab, case) == run
    changed = post(
        lab,
        "/api/runs",
        {
            "release_id": publish(lab)["id"],
            "inputs": {"case_id": "CASE-1043"},
            "idempotency_key": "test-request",
        },
    )
    assert changed.status_code == 409
    assert len(lab[3].history()) == 1


def test_concurrent_idempotency_uses_one_run(lab):
    release = publish(lab)
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(
            pool.map(
                lambda _: lab[0].run("lab", release["id"], {"case_id": "CASE-1042"}, "same-key"),
                range(4),
            )
        )
    assert len({r["id"] for r in runs}) == 1
    assert len(lab[0].items("receipt", "lab")) == 5


def test_another_team_cannot_read_or_run_evidence(lab):
    run = new_run(lab)
    token, record = lab[1].state.sessions.mint("other", "author")
    with TestClient(lab[1]) as other:
        other.cookies.set("studio_session", token)
        assert other.get("/api/runs").json() == []
        assert other.get(f"/api/runs/{run['id']}").status_code == 404
        assert (
            other.get(f"/api/runs/{run['id']}/evidence/{run['result']['receipt_id']}").status_code
            == 404
        )
        denied = other.post(
            "/api/runs",
            json={
                "release_id": run["release_id"],
                "inputs": {"case_id": "CASE-1042"},
                "idempotency_key": "other-key",
            },
            headers={"x-studio-csrf": record["csrf"]},
        )
        assert denied.status_code == 404
        assert "CASE-1042" not in denied.text


def test_receipt_from_another_run_is_not_substitutable(lab):
    first, second = new_run(lab), new_run(lab, key="second-key")
    response = lab[2].get(f"/api/runs/{second['id']}/evidence/{first['result']['receipt_id']}")
    assert response.status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/api/catalog",
        "/api/workflows",
        "/api/releases",
        "/api/runs",
        "/api/runs/missing",
        "/api/runs/missing/evidence/missing",
    ],
)
def test_no_session_cannot_access_workspace(lab, path):
    with TestClient(lab[1]) as anonymous:
        assert anonymous.get(path).status_code == 401


def test_csrf_origin_expiry_and_team_spoofing(lab):
    assert lab[2].post("/api/validate", json=template().model_dump()).status_code == 403
    assert (
        lab[2]
        .post(
            "/api/validate",
            json=template().model_dump(),
            headers={"x-studio-csrf": "not-the-token"},
        )
        .status_code
        == 403
    )
    assert (
        lab[2].get("/api/session", headers={"Origin": "https://elsewhere.invalid"}).status_code
        == 403
    )
    assert lab[2].get("/api/session", headers={"Origin": "null"}).status_code == 403
    spec = template().model_dump()
    spec["team"] = "other"
    assert post(lab, "/api/validate", spec).status_code == 422
    for record in lab[1].state.sessions.records.values():
        record["expires"] = 0
    assert lab[2].get("/api/runs").status_code == 401
    assert post(lab, "/api/workflows/service-brief/publish", {"revision": 1}).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        '{"revision":1,"revision":2}',
        '{"revision":NaN}',
        '{"revision":Infinity}',
        '{"revision":1,"secret":"SENSITIVE_CANARY"}',
        "{",
    ],
)
def test_malformed_json_and_unknown_fields_are_bounded(lab, body):
    response = lab[2].post(
        "/api/workflows/service-brief/publish",
        content=body,
        headers={"Content-Type": "application/json", "x-studio-csrf": lab[3].csrf},
    )
    assert response.status_code in (400, 422)
    assert "SENSITIVE_CANARY" not in response.text


def test_oversized_request_and_no_step_or_real_connector_route(lab):
    response = lab[2].post("/api/validate", content="X" * 65537)
    assert response.status_code == 413
    for path in ("/api/runs/fake/step", "/api/execute", "/synthetic/operations/case.lookup.v1"):
        assert post(lab, path, {}).status_code == 404
    operation = lab[3].catalog()[0]["operation"]
    operation.update(
        id="unsafe.v1",
        url="https://example.invalid",
        credentials="SENSITIVE_CANARY",
        sql="select *",
    )
    response = post(lab, "/api/operations", operation)
    assert response.status_code == 422 and "SENSITIVE_CANARY" not in response.text


def test_duplicate_input_field_is_a_validation_result_not_server_error(lab):
    spec = template().model_dump()
    spec["inputs"] *= 2
    response = post(lab, "/api/validate", spec)
    assert response.status_code == 200
    assert response.json()["issues"][0]["code"] == "input_schema"


@pytest.mark.parametrize(
    "change,code",
    [
        ("cycle", "cycle"),
        ("disconnected", "entry_count"),
        ("missing-edge", "edge_target"),
        ("duplicate-id", "node_identity"),
        ("reserved-id", "node_identity"),
        ("undeclared", "bindings"),
        ("unknown-field", "binding_field"),
        ("future-source", "binding_order"),
        ("ai-decision", "draft_authority"),
        ("unapproved-op", "operation_unavailable"),
        ("empty-result", "empty_result"),
        ("port", "connections"),
        ("wrong-type", "condition_type"),
        ("cross-branch", "binding_order"),
        ("expression", "field_name"),
    ],
)
def test_invalid_graphs_cannot_publish(lab, change, code):
    spec = template().model_dump()
    nodes = {n["id"]: n for n in spec["nodes"]}
    if change == "cycle":
        spec["edges"].append({"source": "publish", "target": "case", "port": "next"})
    elif change == "disconnected":
        spec["edges"] = [e for e in spec["edges"] if e["source"] != "case"]
    elif change == "missing-edge":
        spec["edges"][0]["target"] = "absent"
    elif change == "duplicate-id":
        spec["nodes"][1]["id"] = "case"
    elif change == "reserved-id":
        spec["nodes"][0]["id"] = "input"
    elif change == "undeclared":
        nodes["case"]["bindings"]["extra"] = {"source": "input", "field": "case_id"}
    elif change == "unknown-field":
        nodes["customer"]["bindings"]["customer_id"]["field"] = "private"
    elif change == "future-source":
        nodes["case"]["bindings"]["case_id"] = {"source": "customer", "field": "customer_name"}
    elif change == "ai-decision":
        nodes["priority"]["bindings"]["value"] = {"source": "draft", "field": "summary"}
    elif change == "unapproved-op":
        nodes["case"]["operation"] = "unknown.v1"
    elif change == "empty-result":
        nodes["publish"]["bindings"] = {}
    elif change == "port":
        spec["edges"][0]["port"] = "yes"
    elif change == "wrong-type":
        nodes["priority"]["equals"] = 1
    elif change == "cross-branch":
        nodes["routine"]["bindings"]["case"] = {"source": "draft", "field": "summary"}
    elif change == "expression":
        nodes["publish"]["bindings"]["bad.expression"] = {"source": "case", "field": "case_id"}
    validation = lab[3].validate(spec)
    assert not validation["valid"]
    assert code in {i["code"] for i in validation["issues"]}
    saved = lab[3].save(spec, 1)
    response = post(lab, "/api/workflows/service-brief/publish", {"revision": saved["revision"]})
    assert response.status_code == 422
    assert lab[0].items("release", "lab") == []


def test_changed_operation_blocks_pinned_release(lab):
    release = publish(lab)
    record = lab[0].get("operation", "case.lookup.v1", "lab")
    record["operation"]["fixture_response"]["priority"] = "normal"
    lab[0].put("operation", "case.lookup.v1", "lab", record)
    run = lab[3].run(release["id"], {"case_id": "CASE-1042"})
    assert run["status"] == "blocked" and run["reason"]["code"] == "operation_revoked"
    assert run["result"] is None and run["receipts"] == {}


def test_revoked_operation_cannot_start_run(lab):
    release = publish(lab)
    record = lab[0].get("operation", "case.lookup.v1", "lab")
    record["status"] = "draft"
    lab[0].put("operation", "case.lookup.v1", "lab", record)
    response = post(
        lab,
        "/api/runs",
        {
            "release_id": release["id"],
            "inputs": {"case_id": "CASE-1042"},
            "idempotency_key": "revoked-test",
        },
    )
    assert response.status_code == 409 and lab[3].history() == []


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        {"case_id": 1},
        {"case_id": True},
        {"case_id": "CASE-1042", "extra": "SENSITIVE_CANARY"},
        {"case_id": "x" * 2001},
    ],
)
def test_input_contract_is_exact(lab, inputs):
    response = post(
        lab,
        "/api/runs",
        {"release_id": publish(lab)["id"], "inputs": inputs, "idempotency_key": "bad-input"},
    )
    assert response.status_code == 422
    assert "SENSITIVE_CANARY" not in response.text
    assert lab[3].history() == []


@pytest.mark.parametrize("kind", ["release", "receipt", "run"])
def test_corruption_fails_closed(lab, kind):
    run = new_run(lab)
    key = (
        run["release_id"]
        if kind == "release"
        else run["result"]["receipt_id"]
        if kind == "receipt"
        else run["id"]
    )
    lab[0].db.execute(
        "UPDATE documents SET body=? WHERE kind=? AND id=? AND team='lab'",
        ('{"secret":"SENSITIVE_CANARY"}', kind, key),
    )
    lab[0].db.commit()
    if kind == "release":
        response = post(
            lab,
            "/api/runs",
            {
                "release_id": key,
                "inputs": {"case_id": "CASE-1042"},
                "idempotency_key": "tamper-test",
            },
        )
    else:
        response = lab[2].get(f"/api/runs/{run['id']}")
    assert response.status_code == 409
    assert "SENSITIVE_CANARY" not in response.text


def test_receipt_checks_content_hash_even_if_storage_checksum_is_updated(lab):
    run = new_run(lab)
    receipt = lab[0].get("receipt", run["result"]["receipt_id"], "lab")
    receipt["payload"]["summary"] = "SENSITIVE_CANARY"
    lab[0].put("receipt", receipt["id"], "lab", receipt)
    response = lab[2].get(f"/api/runs/{run['id']}/evidence/{receipt['id']}")
    assert response.status_code == 409 and "SENSITIVE_CANARY" not in response.text


@pytest.mark.parametrize("failure", ["exception", "malformed-output", "extra-output"])
def test_adapter_failure_has_no_retry_or_sensitive_error(lab, monkeypatch, capsys, failure):
    calls = []

    def fail(*args):
        calls.append(1)
        if failure == "exception":
            raise RuntimeError("secret=SENSITIVE_CANARY https://provider.invalid")
        if failure == "malformed-output":
            return {"case_id": 17}
        return {**dict(args[0].fixture_response), "secret": "SENSITIVE_CANARY"}

    monkeypatch.setattr(lab[0], "invoke", fail)
    run = new_run(lab)
    assert len(calls) == 1 and run["status"] == "blocked"
    assert run["reason"]["code"] == "execution_unavailable"
    assert not run["receipts"] and run["result"] is None
    assert "SENSITIVE_CANARY" not in json.dumps(run) + str(capsys.readouterr())


def test_unexpected_api_failure_is_bounded(lab, monkeypatch):
    attempted = False

    def fail(*args, **kwargs):
        nonlocal attempted
        attempted = True
        raise RuntimeError("SENSITIVE_CANARY")

    monkeypatch.setattr(list_pages, "run_list", fail)
    response = lab[2].get("/api/runs")
    assert attempted
    assert response.status_code == 500
    assert response.json()["code"] == "service_unavailable"
    assert "SENSITIVE_CANARY" not in response.text


def test_receipt_and_run_transition_rollback_together(lab):
    lab[0].db.execute(
        "CREATE TRIGGER reject_receipt BEFORE INSERT ON documents WHEN NEW.kind='receipt' BEGIN SELECT RAISE(ABORT, 'SENSITIVE_CANARY'); END"
    )
    run = new_run(lab)
    assert run["status"] == "blocked" and run["receipts"] == {}
    assert lab[0].items("receipt", "lab") == []
    assert "SENSITIVE_CANARY" not in json.dumps(run)


def test_request_reservation_and_run_rollback_together(lab):
    lab[0].db.execute(
        "CREATE TRIGGER reject_key BEFORE INSERT ON documents WHEN NEW.kind='request' BEGIN SELECT RAISE(ABORT, 'SENSITIVE_CANARY'); END"
    )
    response = post(
        lab,
        "/api/runs",
        {
            "release_id": publish(lab)["id"],
            "inputs": {"case_id": "CASE-1042"},
            "idempotency_key": "reject-key",
        },
    )
    assert response.status_code == 500 and "SENSITIVE_CANARY" not in response.text
    assert lab[0].items("run", "lab") == lab[0].items("request", "lab") == []


def test_completed_run_cannot_be_forced_to_execute_another_step(lab):
    run = new_run(lab)
    with pytest.raises(Denied, match="step_denied"):
        lab[0].step("lab", run["id"], "case")
    assert len(lab[0].items("receipt", "lab")) == 5


def test_restart_preserves_runs_and_blocks_interruption_without_retry(tmp_path):
    path = tmp_path / "restart.sqlite"
    service = Studio(path)
    release = publish_active(service, "lab", "service-brief", 1)
    run = service.run("lab", release["id"], {"case_id": "CASE-1042"}, "keep-key")
    interrupted = copy.deepcopy(service.get("run", run["id"], "lab"))
    interrupted.update(
        id="run_" + "a" * 24,
        status="running",
        next_node="case",
        steps=[],
        receipts={},
        result=None,
        finished_at=None,
    )
    service.put("run", interrupted["id"], "lab", interrupted)
    service.close()
    service = Studio(path)
    assert service.view("lab", run["id"])["status"] == "completed"
    blocked = service.view("lab", interrupted["id"])
    assert blocked["status"] == "blocked" and blocked["reason"]["code"] == "process_interrupted"
    assert len(service.items("receipt", "lab")) == 5
    assert (
        service.run("lab", release["id"], {"case_id": "CASE-1042"}, "keep-key")["id"] == run["id"]
    )
    service.close()


def test_sdk_reusable_operation_builds_second_workflow_without_core_changes(lab):
    operation = {
        "id": "policy.lookup.v1",
        "label": "Read service policy",
        "description": "Synthetic team fixture",
        "connection": "snowflake-fixture",
        "inputs": [{"name": "region", "type": "string"}],
        "outputs": [{"name": "response_window", "type": "string"}],
        "example_input": {"region": "Midwest"},
        "fixture_response": {"response_window": "Next business day"},
    }
    assert lab[3].register(operation)["status"] == "draft"
    spec = {
        "id": "policy-brief",
        "name": "Policy brief",
        "inputs": operation["inputs"],
        "example_input": operation["example_input"],
        "nodes": [
            {
                "id": "policy",
                "kind": "operation",
                "label": "Read policy",
                "operation": operation["id"],
                "bindings": {"region": {"source": "input", "field": "region"}},
            },
            {
                "id": "result",
                "kind": "publish",
                "label": "Save policy",
                "bindings": {"response_window": {"source": "policy", "field": "response_window"}},
            },
        ],
        "edges": [{"source": "policy", "target": "result"}],
    }
    assert not lab[3].validate(spec)["valid"]
    approve_fixture(lab[3], operation["id"])
    assert lab[3].validate(spec)["valid"]
    saved = lab[3].save(spec, 0)
    release = publish_active(lab[3], spec["id"], saved["revision"])
    run = lab[3].run(release["id"], {"region": "Midwest"})
    assert run["result"]["fields"] == {"response_window": "Next business day"}
    assert (
        lab[3].evidence(run["id"], run["result"]["receipt_id"])["lineage"]["response_window"][
            "source"
        ]
        == "policy"
    )
    assert post(lab, "/api/operations", operation).status_code == 409
    assert lab[0].get("operation", operation["id"], "other", required=False) is None


def test_nonfinite_numeric_overflow_is_rejected_before_admission(lab):
    release = publish(lab)
    raw = (
        '{"release_id":"'
        + release["id"]
        + '","inputs":{"case_id":1e999},"idempotency_key":"overflow-test"}'
    )
    response = lab[2].post(
        "/api/runs",
        content=raw,
        headers={"Content-Type": "application/json", "x-studio-csrf": lab[3].csrf},
    )
    assert response.status_code == 422
    assert lab[3].history() == []


@pytest.mark.parametrize(
    "failure", ["transport", "json", "redirect", "error-status", "wrong-shape"]
)
def test_sdk_failure_diagnostics_do_not_echo_untrusted_responses(failure):
    class Response:
        status_code = 302 if failure == "redirect" else 500 if failure == "error-status" else 200

        def json(self):
            if failure == "json":
                raise ValueError("SENSITIVE_CANARY")
            return (
                "SENSITIVE_CANARY" if failure == "wrong-shape" else {"secret": "SENSITIVE_CANARY"}
            )

    class Transport:
        def request(self, *args, **kwargs):
            assert kwargs["follow_redirects"] is False
            if failure == "transport":
                raise RuntimeError("SENSITIVE_CANARY")
            return Response()

    with pytest.raises(RuntimeError) as error:
        Client(Transport())
    assert "SENSITIVE_CANARY" not in str(error.value)
    assert error.value.__context__ is None
