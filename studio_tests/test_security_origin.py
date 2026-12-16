"""ST-02: synthetic port of review sandbox/01 t3; no A2A routes or remote calls."""

import pytest
from workflow_studio_sdk.contracts import Operation, Workflow, digest
from workflow_studio_sdk.validation import validate
from workflow_studio_server import runtime
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import approve_fixture, publish_active

KINDS = ["scripted-model", "model-gateway", "mcp", "a2a-fixture", "unknown-new-kind"]


def setup_flow(service, sink):
    op = Operation.model_validate(
        {
            "schema_version": 2,
            "id": "remote.test.v1",
            "label": "Synthetic remote observation",
            "connection": "synthetic-fixture",
            "inputs": [{"name": "value"}],
            "outputs": [{"name": "value"}],
            "example_input": {"value": "input"},
            "fixture_response": {"value": "APPROVED"},
        }
    )
    service.register("lab", op)
    approve_fixture(service, "lab", op.id)
    read = {
        "id": "read",
        "kind": "operation",
        "label": "Read",
        "operation": op.id,
        "bindings": {"value": {"source": "input", "field": "value"}},
    }
    publish = {
        "id": "output",
        "kind": "publish",
        "label": "Save",
        "bindings": {"value": {"source": "read", "field": "value"}},
    }
    data = {
        "schema_version": 4,
        "id": "origin-test",
        "name": "Origin test",
        "inputs": [{"name": "value"}],
        "example_input": {"value": "input"},
        "logic_definitions": {},
        "nodes": [read],
        "edges": [{"source": "read", "target": "sink"}],
    }
    if sink == "condition":
        data["nodes"] += [
            {
                "id": "sink",
                "kind": sink,
                "label": "Route",
                "equals": "APPROVED",
                "bindings": {"value": {"source": "read", "field": "value"}},
            },
            publish,
            {**publish, "id": "normal"},
        ]
        data["edges"] += [
            {"source": "sink", "target": "output", "port": "yes"},
            {"source": "sink", "target": "normal", "port": "no"},
        ]
    return Workflow.model_validate(data), op


@pytest.mark.parametrize("phase", ["validator", "runtime"])
@pytest.mark.parametrize("kind", KINDS)
# The extension and nested-workflow sinks went with their blocks (BU-06, lane 7A).
@pytest.mark.parametrize("sink", ["condition"])
def test_st02_validator_and_runtime_deny_untrusted_connections(
    tmp_path, monkeypatch, kind, sink, phase
):
    s = Studio(tmp_path / "origin.sqlite")
    try:
        spec, op = setup_flow(s, sink)
        # Inject a proposed connector class into the internal typed object only.
        # Do not widen R1's accepted connection schema or expose a protocol route.
        catalog = s.catalog("lab")
        catalog[op.id] = op.model_copy(update={"connection": kind})
        codes = {issue.code for issue in validate(spec, catalog)}
        if phase == "validator":
            assert "draft_authority" in codes
            return
        s.save("lab", spec, 0)
        rel = publish_active(s, "lab", spec.id, 1)
        run = s.submit("lab", rel["id"], spec.example_input, "origin-probe")
        # Keep the approved synthetic read identical through reservation and dispatch.
        # Supply the proposed connection only when the runtime classifies its output.
        classify = runtime.classify_origin

        def proposed_origin(connection):
            return classify(kind if connection == op.connection else connection)

        monkeypatch.setattr(runtime, "classify_origin", proposed_origin)
        for _ in range(5):
            if not s.work_next():
                break
        result = s.view("lab", run["id"])
        assert result["status"] == "blocked"
        assert result["reason"]["code"] == "draft_authority"
        assert result["result"] is None
        receipt = s.receipt("lab", run["id"], result["receipts"]["read"])
        assert receipt["origin"] == "ai_draft"
        broker = s.get("broker_receipt", receipt["id"], "lab")
        assert broker["operation"]["digest"] == digest(op)
        assert len(s.items("run", "lab")) == 1  # no child dispatch / authority acquired
    finally:
        s.close()
