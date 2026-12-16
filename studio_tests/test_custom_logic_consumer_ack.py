"""Verify reconciliation reads preserve the exact committed custom-logic intent."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest, StudioRequestError
from workflow_studio_sdk.contracts import digest
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from examples.custom_logic.fixtures import result, support, support_input, workflow
from studio_tests.security_fixtures import publish_active

AUTHOR = "fictional-custom-logic-author"
REVIEWER = "fictional-custom-logic-reviewer"


class AcknowledgementLost(OSError):
    pass


class DropNextAcknowledgement:
    def __init__(self, transport):
        self.transport = transport
        self.path = None

    def request(self, method, path, **kwargs):
        response = self.transport.request(method, path, **kwargs)
        if self.path == path:
            assert method in {"PUT", "POST"} and response.is_success
            self.path = None
            raise AcknowledgementLost("Synthetic response loss after commit.")
        return response


def test_reconcile_custom_logic_save_publish_and_decision_after_response_loss(tmp_path: Path):
    service = Studio(tmp_path / "consumer.sqlite")
    app = create_app(
        service, fixture_access={AUTHOR: ("lab", "author"), REVIEWER: ("lab", "reviewer")}
    )
    try:
        with TestClient(app) as author, TestClient(app) as review_http:
            author_client = Client(author)
            author_client.sign_in_fixture(AUTHOR)
            review_transport = DropNextAcknowledgement(review_http)
            reviewer = Client(review_transport)
            reviewer.sign_in_fixture(REVIEWER)
            headers = {"x-studio-csrf": author_client.csrf}
            writer = DropNextAcknowledgement(author)
            definition = support(1)
            path = f"/api/logic/definitions/{definition['id']}"
            intent = {
                "revision": 0,
                "definition": definition,
                "visibility": "private",
                "workflow_id": "ticket-intake",
                "case_reasons": {},
            }
            writer.path = path
            with pytest.raises(AcknowledgementLost):
                writer.request("PUT", path, json=intent, headers=headers)
            response = author.get(path)
            response.raise_for_status()
            saved = response.json()
            assert saved["revision"] == intent["revision"] + 1
            assert saved["digest"] == digest(definition)
            assert all(saved[key] == value for key, value in intent.items() if key != "revision")
            assert author.put(path, json=intent, headers=headers).status_code == 409
            assert author.get(path).json() == saved

            before = author.get(path + "/versions").json()
            assert before == []
            publish_intent = {"revision": saved["revision"], "digest": saved["digest"]}
            batch = author.post(path + "/test", json=publish_intent, headers=headers).json()
            assert batch["passed"]
            if batch["analysis"]["status"] == "inconclusive":
                publish_intent["acknowledgement"] = {
                    "digest": saved["digest"],
                    "analyzer": batch["analysis"]["analyzer"],
                }
            writer.path = path + "/publish"
            with pytest.raises(AcknowledgementLost):
                writer.request("POST", writer.path, json=publish_intent, headers=headers)
            versions = author.get(path + "/versions").json()
            (frozen,) = versions
            assert frozen["version"] == 1 and frozen["digest"] == publish_intent["digest"]
            assert frozen["definition"] == intent["definition"]
            assert author.get(path + "/versions").json() == versions

            spec = workflow("ticket-intake", frozen, review=True)
            response = author.put(
                "/api/logic/workflows/ticket-intake",
                json={"revision": 0, "spec": spec},
                headers=headers,
            )
            response.raise_for_status()
            release = publish_active(author_client, "ticket-intake", response.json()["revision"])
            run = author_client.submit_run(release["id"], support_input(32), "intent-logic-ack")
            assert service.work_next()
            packet_summary = author_client.get_run(run.id).approval
            assert packet_summary is not None
            packet = reviewer.get_review(packet_summary.review_id)
            intent = DecisionRequest(
                packet_digest=packet.packet_digest,
                decision="approve",
                reason="Independently checked the fictional proposal.",
                idempotency_key="decision-logic-ack",
            )
            review_transport.path = f"/api/reviews/{packet.packet.id}/decisions"
            with pytest.raises(StudioRequestError) as uncertain:
                reviewer.decide_review(packet.packet.id, intent)
            assert uncertain.value.outcome == "unknown"
            assert uncertain.value.request_key == intent.idempotency_key
            recovered = reviewer.get_review(packet.packet.id)
            assert recovered.status == "approved" and recovered.decision is not None
            assert recovered.decision.idempotency_key == intent.idempotency_key
            assert recovered.decision.packet_digest == intent.packet_digest
            assert recovered.decision.reason == intent.reason
            assert reviewer.decide_review(packet.packet.id, intent) == recovered
            assert service.work_next()
            run_view = author_client.get_run(run.id)
            assert run_view.result is not None
            assert (
                run_view.result.fields
                == packet.packet.fields
                == result("standard", "within_target", 28)
            )
    finally:
        service.close()
