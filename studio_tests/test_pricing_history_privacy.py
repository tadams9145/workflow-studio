"""A real pricing run keeps cited request content out of operational metadata."""

import json
import logging
from contextlib import ExitStack
from dataclasses import asdict

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client
from workflow_studio_server import demo_identities, pricing_demo
from workflow_studio_server.api import create_app
from workflow_studio_server.pricing_cases import CaseRunRequest, ConfirmRequest, confirm, run_tests
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal

TEAM = "lab"
MARKER = "AGR-794680312476591085276841"


@pytest.mark.parametrize(
    ("decision", "expected_status", "decision_event"),
    [
        ("approve", "completed", "review_decided"),
        ("reject", "rejected", "review_rejected"),
    ],
)
def test_pricing_request_marker_stays_in_protected_readbacks(
    tmp_path, caplog, capfd, decision, expected_status, decision_event
):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "pricing-history.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, TEAM)
        spec = pricing_demo.workflow()
        revision = studio.save(TEAM, spec, 0, actor="analyst")["revision"]
        tested = run_tests(
            studio,
            TEAM,
            "analyst",
            spec.id,
            CaseRunRequest(revision=revision, cases=pricing_demo.example_cases()),
        )
        assert tested.run and all(result.passed for result in tested.run.results)
        assert confirm(
            studio,
            TEAM,
            "analyst",
            spec.id,
            ConfirmRequest(
                revision=revision,
                results_digest=tested.run.results_digest,
                summary_digest=tested.summary.digest,
            ),
        ).ready
        release = studio.publish(TEAM, spec.id, revision, actor="analyst")
        studio.activate(TEAM, release["id"], actor="release-owner")
        app = create_app(studio)

        def login(subject):
            transport = stack.enter_context(TestClient(app))
            enroll_test_principal(transport, subject)
            transport.headers["x-studio-csrf"] = transport.get("/api/session").json()["csrf"]
            return transport

        requester = login("requester")
        reviewer = login("reviewer")
        # Capture existing SDK duration samples in memory. Studio has no metrics exporter.
        metrics = []
        client = Client(requester, instrumentation=lambda event: metrics.append(asdict(event)))
        caplog.set_level(logging.DEBUG)
        capfd.readouterr()
        inputs = pricing_demo.fresh_input(studio.clock())
        dossier = inputs["dossier"]
        document = dossier["documents"][0]
        document["text"] = document["text"].replace(dossier["agreement_id"], MARKER, 1)
        dossier["agreement_id"] = MARKER
        registered = requester.put(
            f"/api/finance/cases/{dossier['acr_id']}",
            json={
                "expected_generation": 0,
                "request_key": "history-marker-case",
                "dossier": dossier,
            },
        )
        assert registered.is_success
        assert registered.json()["generation"] == inputs["generation"]
        accepted = client.submit_run(release["id"], inputs, "history-marker-submission")
        assert studio.work_next()
        waiting = client.get_run(accepted.id)
        assert waiting.status == "awaiting_review" and waiting.approval
        review_path = f"/api/reviews/{waiting.approval.review_id}"
        response = reviewer.get(review_path)
        assert response.is_success
        record = response.json()
        packet = record["packet"]
        assert packet["submitter"] == "requester"
        assert packet["fields"]["agreement_id"] == MARKER
        assert MARKER in packet["fields"]["ai_summary"]
        assert packet["origins"]["ai_summary"] == "ai_draft"
        assert packet["fields"]["route"]["action"] == "route"
        assert packet["fields"]["findings"]
        summary = client.get_evidence(accepted.id, waiting.receipts["summary"])
        assert summary.model and summary.model.status == "candidate"
        assert MARKER in summary.payload["summary"]
        result = reviewer.post(
            f"{review_path}/decisions",
            json={
                "decision": decision,
                "reason": "Reviewed the fictional pricing proposal.",
                "packet_digest": record["packet_digest"],
                "idempotency_key": "history-marker-decision",
            },
        )
        assert result.is_success
        assert result.json()["decision"]["reviewer"] == "reviewer"
        assert studio.work_next()
        ended = client.get_run(accepted.id)
        assert ended.status == expected_status
        assert (ended.result is not None) == (decision == "approve")
        if ended.result:
            assert "ai_summary" not in ended.result.fields

        pages = list(client.event_pages(accepted.id, limit=1))
        kinds = [event.type for page in pages for event in page.events]
        assert {"submitted", "worker_started", "review_waiting", decision_event} <= set(kinds)
        assert (kinds[-1] == "completed") == (decision == "approve")
        retained = studio.get("run", accepted.id, TEAM)["_event_feed"]
        assert [event["type"] for event in retained] == kinds
        assert MARKER not in json.dumps(retained)
        assert ended.execution
        assert MARKER not in ended.execution.model_dump_json()
        assert all(MARKER not in page.model_dump_json() for page in pages)

        finance_feed = requester.get(f"/api/finance/cases/{dossier['acr_id']}/events")
        assert finance_feed.is_success and MARKER not in finance_feed.text
        audit = studio.items("security_audit", TEAM)
        assert any(
            entry["action"] == "activate" and entry["target"] == release["id"] for entry in audit
        )
        assert MARKER not in json.dumps(audit)
        assert MARKER not in caplog.text
        assert all(MARKER not in repr(vars(entry)) for entry in caplog.records)
        captured = capfd.readouterr()
        assert MARKER not in captured.out and MARKER not in captured.err
        assert {"submit_run", "get_run", "get_run_events", "get_evidence"} == {
            event["operation"] for event in metrics
        }
        assert all(0 <= event["duration_ms"] <= 300_000 for event in metrics)
        assert MARKER not in json.dumps(metrics)
