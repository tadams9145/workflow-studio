"""A real logic receipt contains synthetic values; observation streams do not."""

import json
from dataclasses import asdict

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_sdk.diagnostics import inspect_diagnostics
from workflow_studio_sdk.testkit import simulate_event_delivery
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from examples.custom_logic.fixtures import workflow
from studio_tests.security_fixtures import enroll_test_principal, publish_active


def test_exact_logic_value_stays_out_of_diagnostics_events_and_failing_span_hook(
    tmp_path, monkeypatch
):
    traces = []

    def broken_hook(event):
        traces.append(asdict(event))
        raise RuntimeError("SYNTHETIC-HOOK-DETAIL")

    d = {
        "id": "annotation-copy",
        "label": "Copy a note",
        "description": "",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [{"name": "note", "type": "string"}],
        "output_fields": [{"name": "copied", "type": "string"}],
        "constraints": {},
        "derived": [],
        "table": None,
        "outputs": {"copied": {"id": "copy-note", "op": "ref", "name": "note"}},
        "cases": [
            {
                "id": "sample",
                "inputs": {"note": "demo"},
                "expect": {"kind": "output", "outputs": {"copied": "demo"}},
            }
        ],
    }
    sentinel = "PRIVATE-SYNTHETIC-FIELD-98712"
    request_key = "original-key-not-observable"
    store = Studio(tmp_path / "scope.sqlite")
    monkeypatch.setattr("workflow_studio_server.run_events.MAX_RETAINED_EVENTS", 1)
    try:
        with TestClient(create_app(store)) as transport:
            enroll_test_principal(transport)
            c = Client(transport, instrumentation=broken_hook)
            saved = c.save_logic_definition(d, revision=0, visibility="shared")
            frozen = c.publish_logic_definition(
                d["id"], revision=saved.revision, digest=saved.digest
            )
            wf = workflow("note-visibility", frozen.model_dump())
            wf["example_input"] = {"note": "demo"}
            rec = c.save(wf, 0)
            release = publish_active(c, wf["id"], rec["revision"])
            run = c.submit_run(release["id"], {"note": sentinel}, request_key)
            first = c.get_run_events(run.id)
            assert [e.type for e in first.events] == ["submitted"]
            assert store.work_next()
            done = c.get_run(run.id)
            assert done.result.fields == {"copied": sentinel}
            receipt = c.get_evidence(run.id, done.receipts["calculate"])
            assert sentinel in receipt.logic.explanation.model_dump_json()
            with pytest.raises(StudioRequestError) as err:
                c.get_run_events(run.id, cursor=first.next_cursor)
            assert err.value.code == "cursor_expired"
            tail = c.get_run_events(run.id)
            assert [e.type for e in tail.events] == ["completed"]
            delivered = list(simulate_event_delivery(tail, fault="duplicate"))
            assert [e.sequence for e in delivered] == [tail.events[0].sequence] * 2
            diagnostic = inspect_diagnostics(c, run.id)
            public = json.dumps(
                [diagnostic, first.model_dump(), tail.model_dump(), traces, str(err.value)]
            )
            assert traces
            for value in (sentinel, request_key, "SYNTHETIC-HOOK-DETAIL"):
                assert value not in public
            assert len(c.history()) == 1 and c.get_run(run.id).result.fields == done.result.fields
    finally:
        store.close()
