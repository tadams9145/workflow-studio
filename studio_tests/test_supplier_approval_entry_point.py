"""Exercise the CLI flow using the local demo's separated roles."""

import ast
import inspect
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_server import demo_identities
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from examples.supplier_approval import consumer
from examples.supplier_approval.build_bundle import make_bundle


def test_supplier_entry_point_runs_with_demo_identities(tmp_path, forbid_network):
    service = Studio(tmp_path / "supplier.sqlite")
    try:
        demo_identities.seed_demo(service, "lab")
        codes = {role: f"synthetic-{role}-code" for role in demo_identities.PERMISSIONS}
        app = create_app(
            service, fixture_access={code: ("lab", role) for role, code in codes.items()}
        )

        class PollingTransport(TestClient):
            def request(self, method, url, **kwargs):
                if method == "GET" and url.startswith("/api/runs/"):
                    service.work_next()
                return super().request(method, url, **kwargs)

        with ExitStack() as stack:
            clients = {}
            for role, code in codes.items():
                transport = PollingTransport if role == "requester" else TestClient
                client = Client(stack.enter_context(transport(app)))
                client.sign_in_fixture(code)
                clients[role] = client
            report = consumer.run_demo(
                make_bundle(),
                developer=clients["developer"],
                release_owner=clients["release-owner"],
                requester=clients["requester"],
                reviewer=clients["reviewer"],
                forbidden_attempts=forbid_network,
            )
        assert report["passed"] and report["submission_replay"]
        assert report["approved_status"] == "completed"
        assert report["rejected_status"] == "rejected"
        assert report["stale_reason"] == "stale_source"
        assert report["forbidden_attempts"] == 0
    finally:
        service.close()


def test_supplier_entry_point_refuses_the_analyst_as_builder(tmp_path):
    service = Studio(tmp_path / "supplier-analyst.sqlite")
    try:
        demo_identities.seed_demo(service, "lab")
        codes = {role: f"synthetic-{role}-code" for role in demo_identities.PERMISSIONS}
        app = create_app(
            service, fixture_access={code: ("lab", role) for role, code in codes.items()}
        )
        with ExitStack() as stack:
            clients = {}
            for role, code in codes.items():
                client = Client(stack.enter_context(TestClient(app)))
                client.sign_in_fixture(code)
                clients[role] = client
            with pytest.raises(StudioRequestError) as refused:
                consumer.run_demo(
                    make_bundle(),
                    developer=clients["analyst"],
                    release_owner=clients["release-owner"],
                    requester=clients["requester"],
                    reviewer=clients["reviewer"],
                )
        assert (refused.value.code, refused.value.outcome) == ("uncertified_workflow", "rejected")
        workflow = make_bundle().content.workflow
        assert service.get("draft", workflow.id, "lab", required=False) is None
        assert service.items("release", "lab", -1) == []
    finally:
        service.close()


def test_supplier_main_flow_call_binds():
    call = next(
        node
        for node in ast.walk(ast.parse(inspect.getsource(consumer.main)))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_demo"
    )
    inspect.signature(consumer.run_demo).bind(
        *call.args, **{keyword.arg: keyword.value for keyword in call.keywords}
    )
