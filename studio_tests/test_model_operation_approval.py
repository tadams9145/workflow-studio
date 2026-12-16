"""Every operation on the model connection is approved like any other and runs on the adapter."""

from contextlib import closing

import pytest
from workflow_studio_server.contracts import Denied, Workflow
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.model_adapter import MODEL_CONNECTION, ScriptedAdapter
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests import sample_type

MODEL = sample_type.MODEL


class Counting(ScriptedAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    def invoke(self, operation_id, inputs):
        self.calls.append(operation_id)
        return super().invoke(operation_id, inputs)

    def answer(self, operation_id, inputs, example):
        self.calls.append(operation_id)
        return super().answer(operation_id, inputs, example)


def _brief_workflow() -> Workflow:
    return Workflow.model_validate(
        {
            "id": "brief-only",
            "name": "Brief only",
            "inputs": [{"name": "severity"}, {"name": "queue"}],
            "example_input": {"severity": "normal", "queue": "standard"},
            "nodes": [
                {
                    "id": "brief",
                    "kind": "operation",
                    "label": "Draft a brief",
                    "operation": MODEL.id,
                    "bindings": {
                        "severity": {"source": "input", "field": "severity"},
                        "queue": {"source": "input", "field": "queue"},
                    },
                },
                {
                    "id": "save",
                    "kind": "publish",
                    "label": "Save",
                    "bindings": {"brief": {"source": "brief", "field": "brief"}},
                },
            ],
            "edges": [{"source": "brief", "target": "save"}],
        }
    )


def test_a_second_model_operation_is_approved_by_a_second_person_and_runs_on_the_adapter(
    tmp_path,
):
    adapter = Counting()
    store = tmp_path / "models.sqlite"
    with closing(Studio(store, key_provider=disposable_store_key(), model_adapter=adapter)) as s:
        seed_demo(s, "lab")
        assert MODEL.connection == MODEL_CONNECTION
        s.register("lab", MODEL, actor="developer")
        # The registrant may approve tools elsewhere, but never the one they registered.
        s.grant("lab", "developer", "approve_tool", actor="grant_admin")
        with pytest.raises(Denied) as refused:
            s.approve("lab", MODEL.id, actor="developer")
        assert refused.value.code == "independent_approver_required"
        assert s.get("operation", MODEL.id, "lab")["status"] == "draft"
        s.approve("lab", MODEL.id, actor="release-owner")
        owner = s.get("operation_governance", MODEL.id, "lab")
        assert (owner["registered_by"], owner["approved_by"]) == ("developer", "release-owner")

        spec = _brief_workflow()
        draft = s.save("lab", spec, 0, actor="developer")
        release = s.publish("lab", spec.id, draft["revision"], actor="developer")
        s.activate("lab", release["id"], actor="release-owner")
        run = s.run("lab", release["id"], dict(spec.example_input), "brief-1", actor="developer")

        assert run["status"] == "completed", run.get("reason")
        assert adapter.calls == [MODEL.id]
        receipt = s.receipt("lab", run["id"], run["receipts"]["brief"])
        assert receipt["origin"] == "ai_draft" and receipt["operation_id"] == MODEL.id
        assert receipt["model"] == {
            "status": "candidate",
            "requested_model": "scripted",
            "served_model": "scripted",
        }
        # The scripted adapter has no script for this operation, so it answers with the
        # example response of the pinned operation, which travels with the call.
        assert receipt["payload"] == MODEL.fixture_response
        assert run["result"]["fields"] == MODEL.fixture_response


def test_the_scripted_adapter_answers_an_unscripted_operation_with_the_example_it_is_given():
    adapter = ScriptedAdapter()
    with pytest.raises(ValueError):
        adapter.invoke(MODEL.id, MODEL.example_input)
    reply = adapter.answer(MODEL.id, MODEL.example_input, MODEL.fixture_response)
    assert (reply.status, dict(reply.output or {})) == ("candidate", MODEL.fixture_response)
    other = adapter.answer(MODEL.id, MODEL.example_input, {"brief": "Another example."})
    assert dict(other.output or {}) == {"brief": "Another example."}
    # Nothing is kept: the plain path still has no answer for this operation.
    with pytest.raises(ValueError):
        adapter.invoke(MODEL.id, MODEL.example_input)
    # The built-in summary keeps its own script on both paths.
    inputs = {"customer_name": "Northwind", "description": "A synthetic case."}
    for reply in (
        adapter.invoke("model.summary.v1", inputs),
        adapter.answer("model.summary.v1", inputs, {"summary": "Ignored."}),
    ):
        assert reply.output and str(reply.output["summary"]).startswith("Draft for Northwind")
