"""Exercise demo roles through signed-in Finance, submission and review routes."""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest, FinanceClient, StudioRequestError
from workflow_studio_server import finance_domain
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import PERMISSIONS, seed_local_roles
from workflow_studio_server.runtime import Studio

from examples.finance_review.business import install


def test_demo_finance_grants_and_permissions_are_both_required(tmp_path):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "roles.sqlite")
        stack.callback(studio.close)
        seed_local_roles(studio, "lab")
        access = {f"synthetic-test-role-{role}": ("lab", role) for role in PERMISSIONS}
        app = create_app(studio, fixture_access=access)
        clients = {}
        for code, (_, role) in access.items():
            client = Client(stack.enter_context(TestClient(app)))
            client.sign_in_fixture(code)
            clients[role] = client
            if role == "rule-owner":
                # A rule owner takes no part in the pricing review, so holds no Finance grant.
                with pytest.raises(StudioRequestError) as refused:
                    FinanceClient(client).policy()
                assert refused.value.code == "finance_role_denied"
                continue
            policy = FinanceClient(client).policy()
            assert role in {grant["subject"] for grant in policy["roles"]}

        owner = clients["release-owner"]
        release = install(clients["developer"], approver=owner, activator=owner)
        requester, reviewer = clients["requester"], clients["reviewer"]
        dossier = finance_domain.example_dossier(studio.clock())
        source = FinanceClient(requester).update_case(
            dossier["acr_id"], dossier, expected_generation=0, request_key="synthetic-source"
        )
        run = requester.submit_run(
            release["id"], {"dossier": dossier, "generation": source["generation"]}, "synthetic-run"
        )
        assert studio.work_next()
        pending = requester.get_run(run.id)
        packet = reviewer.get_review(pending.approval.review_id)
        action = DecisionRequest(
            packet_digest=packet.packet_digest,
            decision="approve",
            reason="Checked synthetic findings.",
            idempotency_key="synthetic-decision",
        )
        with pytest.raises(StudioRequestError) as denied:
            requester.decide_review(packet.packet.id, action)
        assert denied.value.code == "permission_denied"
        reviewer.decide_review(packet.packet.id, action)
        assert studio.work_next()
        assert requester.get_run(run.id).status == "completed"

        studio.put("finance_grant", "requester", "lab", {"divisions": [], "approval_levels": []})
        with pytest.raises(StudioRequestError) as denied:
            FinanceClient(requester).case(dossier["acr_id"])
        assert denied.value.code == "finance_role_denied"
