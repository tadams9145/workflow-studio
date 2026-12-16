"""Regressions found during the independent Studio review."""

import json

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server.api import create_app
from workflow_studio_server.fixtures import template
from workflow_studio_server.runtime import Studio
from workflow_studio_server.sdk import Client

from studio_tests.security_fixtures import approve_fixture, enroll_test_principal, publish_active


@pytest.fixture
def reviewer(tmp_path):
    path = tmp_path / "review.sqlite"
    service = Studio(path)
    try:
        with TestClient(create_app(service)) as transport:
            enroll_test_principal(transport)
            yield path, service, transport, Client(transport)
    finally:
        service.close()


def test_authored_node_ids_do_not_collide_with_graph_channels(reviewer):
    _, _, _, client = reviewer
    spec = template().model_dump()
    spec["id"] = "graph-channels"
    names = {"case": "run_id", "priority": "outcome"}
    for node in spec["nodes"]:
        node["id"] = names.get(node["id"], node["id"])
        for binding in node["bindings"].values():
            binding["source"] = names.get(binding["source"], binding["source"])
    for edge in spec["edges"]:
        for end in ("source", "target"):
            edge[end] = names.get(edge[end], edge[end])
    assert client.validate(spec)["valid"]
    draft = client.save(spec, 0)
    release = publish_active(client, spec["id"], draft["revision"])
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    assert run["status"] == "completed"
    assert {"run_id", "outcome"} <= run["receipts"].keys()


def test_finalized_result_survives_graph_failure_after_commit(reviewer, monkeypatch):
    from workflow_studio_server import graph

    _, _, _, client = reviewer
    original = graph.execute

    def fail_after_commit(*args):
        original(*args)
        raise RuntimeError("post-commit error")

    monkeypatch.setattr(graph, "execute", fail_after_commit)
    release = publish_active(client, "service-brief", 1)
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    assert run["status"] == "completed"
    assert run["reason"] is None
    assert run["steps"][-1]["status"] == "completed"
    assert (
        client.evidence(run["id"], run["result"]["receipt_id"])["payload"]
        == run["result"]["fields"]
    )


def test_database_has_only_one_runtime_owner(reviewer):
    path, service, _, client = reviewer
    release = publish_active(client, "service-brief", 1)
    pending_id = "run_" + "a" * 24
    service.put("run", pending_id, "lab", {"status": "running", "next_node": "case", "steps": []})
    try:
        with pytest.raises(RuntimeError, match="already open"):
            other = Studio(path)
            other.close()
    finally:
        service.db.execute("DELETE FROM documents WHERE id=?", (pending_id,))
        service.db.commit()
    assert client.run(release["id"], {"case_id": "CASE-1042"})["status"] == "completed"


def test_non_unicode_draft_cannot_commit_before_a_failed_response(reviewer):
    _, _, transport, client = reviewer
    spec = template().model_dump()
    spec["id"] = "invalid-unicode"
    spec["name"] = "\ud800"
    response = transport.put(
        "/api/workflows/invalid-unicode",
        content=json.dumps({"spec": spec, "revision": 0}),
        headers={"Content-Type": "application/json", "x-studio-csrf": client.csrf},
    )
    assert response.status_code == 422
    assert all(draft["spec"]["id"] != spec["id"] for draft in client.workflows())


def test_sdk_route_identifiers_reject_non_identifiers_before_transport(reviewer, monkeypatch):
    _, _, transport, client = reviewer
    requests = []
    original = transport.request

    def record(method, path, **kwargs):
        requests.append((method, path))
        return original(method, path, **kwargs)

    monkeypatch.setattr(transport, "request", record)
    with pytest.raises(ValueError, match="Invalid Studio"):
        client.inspect("invalid identifier")
    assert not requests


def test_sdk_lost_response_preserves_generated_run_key(reviewer, monkeypatch):
    _, _, transport, client = reviewer
    release = publish_active(client, "service-brief", 1)
    original = transport.request
    inputs = {"case_id": "CASE-1042"}
    call_count = 0

    def drop_run_response(method, path, **kwargs):
        nonlocal call_count
        response = original(method, path, **kwargs)
        if method == "POST" and path == "/api/runs":
            call_count += 1
            if call_count == 1:
                raise RuntimeError("lost response")
        return response

    monkeypatch.setattr(transport, "request", drop_run_response)
    with pytest.raises(RuntimeError) as failed:
        client.run(release["id"], inputs)
    request_key = getattr(failed.value, "request_key", None)
    assert isinstance(request_key, str)
    history = client.history()
    assert len(history) == 1
    assert client.run(release["id"], inputs, request_key)["id"] == history[0]["id"]
    assert len(client.history()) == 1


def test_contract_field_names_can_be_mapped_in_an_operation(reviewer):
    _, _, _, client = reviewer
    client.register(
        {
            "id": "site.lookup.v1",
            "label": "Read fictional site",
            "connection": "snowflake-fixture",
            "inputs": [{"name": "site-id"}],
            "outputs": [{"name": "service.window"}],
            "example_input": {"site-id": "SITE-1"},
            "fixture_response": {"service.window": "Tomorrow"},
        }
    )
    approve_fixture(client, "site.lookup.v1")
    spec = {
        "id": "site-brief",
        "name": "Site brief",
        "inputs": [{"name": "site_id"}],
        "example_input": {"site_id": "SITE-1"},
        "nodes": [
            {
                "id": "site",
                "kind": "operation",
                "label": "Read site",
                "operation": "site.lookup.v1",
                "bindings": {"site-id": {"source": "input", "field": "site_id"}},
            },
            {
                "id": "result",
                "kind": "publish",
                "label": "Save window",
                "bindings": {"window": {"source": "site", "field": "service.window"}},
            },
        ],
        "edges": [{"source": "site", "target": "result"}],
    }
    assert client.validate(spec)["valid"]
    draft = client.save(spec, 0)
    release = publish_active(client, spec["id"], draft["revision"])
    run = client.run(release["id"], {"site_id": "SITE-1"})
    assert run["result"]["fields"] == {"window": "Tomorrow"}


def test_run_result_must_agree_with_its_receipt(reviewer):
    _, service, transport, client = reviewer
    release = publish_active(client, "service-brief", 1)
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    stored = service.get("run", run["id"], "lab")
    stored["result"]["origins"]["summary"] = "synthetic_source"
    service.put("run", run["id"], "lab", stored)
    response = transport.get(f"/api/runs/{run['id']}")
    assert response.status_code == 409


def test_invalid_stored_json_has_controlled_integrity_diagnostic(reviewer):
    _, service, transport, client = reviewer
    release = publish_active(client, "service-brief", 1)
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    service.db.execute("UPDATE documents SET body='{' WHERE kind='run' AND id=?", (run["id"],))
    service.db.commit()
    response = transport.get(f"/api/runs/{run['id']}")
    assert response.status_code == 409
    assert response.json()["code"] == "integrity_failed"


@pytest.mark.parametrize("csrf", [None, 1, "", "bad\nheader", "é", "a" * 257])
def test_sdk_rejects_malformed_bootstrap_without_leaking_content(reviewer, monkeypatch, csrf):
    from workflow_studio_server.sdk import StudioRequestError

    _, _, transport, _ = reviewer
    original = transport.request

    def malformed(method, path, **kwargs):
        response = original(method, path, **kwargs)
        monkeypatch.setattr(response, "json", lambda: {"csrf": csrf, "detail": "SENSITIVE_CANARY"})
        return response

    monkeypatch.setattr(transport, "request", malformed)
    with pytest.raises(StudioRequestError) as error:
        Client(transport)
    assert "SENSITIVE_CANARY" not in str(error.value)
    assert error.value.__context__ is None


def test_sdk_rejects_incomplete_run_envelope_and_retains_key(reviewer, monkeypatch):
    from workflow_studio_server.sdk import StudioRequestError

    _, _, transport, client = reviewer
    release = publish_active(client, "service-brief", 1)
    original = transport.request

    def incomplete(method, path, **kwargs):
        response = original(method, path, **kwargs)
        monkeypatch.setattr(response, "json", lambda: {"reason": "SENSITIVE_CANARY"})
        return response

    monkeypatch.setattr(transport, "request", incomplete)
    with pytest.raises(StudioRequestError, match="Invalid Studio response shape") as error:
        client.run(release["id"], {"case_id": "CASE-1042"}, key="review-key")
    assert error.value.request_key == "review-key"
    assert error.value.__context__ is None


def test_non_ascii_csrf_is_a_bounded_denial(reviewer):
    _, _, transport, _ = reviewer
    response = transport.post(
        "/api/validate", json=template().model_dump(), headers=[(b"x-studio-csrf", b"\xe9")]
    )
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_denied"


@pytest.mark.parametrize("field,value", [("version", True), ("workflow_id", "different-flow")])
def test_sdk_rejects_inconsistent_publish_envelope(reviewer, monkeypatch, field, value):
    from workflow_studio_server.sdk import StudioRequestError

    _, _, transport, client = reviewer
    original = transport.request

    def inconsistent(method, path, **kwargs):
        response = original(method, path, **kwargs)
        payload = response.json()
        monkeypatch.setattr(response, "json", lambda: {**payload, field: value})
        return response

    monkeypatch.setattr(transport, "request", inconsistent)
    with pytest.raises(StudioRequestError):
        publish_active(client, "service-brief", 1)


@pytest.mark.parametrize("read", ["inspect", "evidence", "run"])
def test_sdk_checks_response_identity(reviewer, monkeypatch, read):
    from workflow_studio_server.sdk import StudioRequestError

    _, _, transport, client = reviewer
    release = publish_active(client, "service-brief", 1)
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    original = transport.request
    field, substitute = {
        "inspect": ("id", "run_" + "f" * 24),
        "evidence": ("id", "rcp_" + "f" * 24),
        "run": ("release_id", "rel_" + "f" * 24),
    }[read]

    def inconsistent(method, path, **kwargs):
        response = original(method, path, **kwargs)
        payload = response.json()
        monkeypatch.setattr(response, "json", lambda: {**payload, field: substitute})
        return response

    monkeypatch.setattr(transport, "request", inconsistent)
    with pytest.raises(StudioRequestError):
        if read == "inspect":
            client.inspect(run["id"])
        elif read == "evidence":
            client.evidence(run["id"], run["result"]["receipt_id"])
        else:
            client.run(release["id"], {"case_id": "CASE-1042"})


def test_execution_rechecks_ai_draft_authority_after_admission(reviewer, monkeypatch):
    from workflow_studio_server import runtime

    _, _, _, client = reviewer
    spec = template().model_dump()
    spec["id"] = "draft-guard"
    condition = next(node for node in spec["nodes"] if node["kind"] == "condition")
    condition["bindings"]["value"] = {"source": "draft", "field": "summary"}
    spec["edges"] = [
        {"source": "case", "target": "customer"},
        {"source": "customer", "target": "draft"},
        {"source": "draft", "target": "priority"},
        {"source": "priority", "target": "publish", "port": "yes"},
        {"source": "priority", "target": "routine", "port": "no"},
    ]
    checked = client.validate(spec)
    assert {item["code"] for item in checked["issues"]} == {"draft_authority"}

    # Simulate a regression in the admission validator to exercise the runtime guard.
    monkeypatch.setattr(runtime, "validate", lambda *_: [])
    draft = client.save(spec, 0)
    release = publish_active(client, spec["id"], draft["revision"])
    run = client.run(release["id"], {"case_id": "CASE-1042"})
    assert run["status"] == "blocked"
    assert run["reason"]["code"] == "draft_authority"
    assert run["result"] is None
    assert set(run["receipts"]) == {"case", "customer", "draft"}
    assert run["steps"][-1]["node_id"] == "priority"
