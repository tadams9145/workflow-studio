"""Offline supplier approval host; the separate application uses only the public SDK."""

import json
import secrets
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workflow_studio_server.offline import install_guard

attempts = install_guard()


def demonstrate() -> dict[str, Any]:
    from fastapi.testclient import TestClient
    from workflow_studio_sdk import Client, StudioRequestError
    from workflow_studio_sdk.client import Transport
    from workflow_studio_server.api import create_app
    from workflow_studio_server.developer import run_bundle_tests
    from workflow_studio_server.runtime import Studio

    from examples.supplier_approval.build_bundle import make_bundle
    from examples.supplier_approval.consumer import SupplierApproval
    from examples.supplier_review.build_bundle import make_bundle as legacy_bundle

    def identities() -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
        codes = {
            role: secrets.token_urlsafe(24)
            for role in ("author", "reviewer", "observer", "approver", "publisher")
        }
        return codes, {code: ("lab", role) for role, code in codes.items()}

    bundle = make_bundle()
    scenarios = run_bundle_tests(bundle)
    assert scenarios["passed"]
    with TemporaryDirectory(prefix="workflow-studio-supplier-approval-") as directory:
        database = Path(directory) / "supplier.sqlite"
        codes, access = identities()
        service = Studio(database)
        try:
            app = create_app(service, fixture_access=access)
            with TestClient(app) as transport, TestClient(app) as at, TestClient(app) as pt:
                approver, activator = Client(at), Client(pt)
                approver.sign_in_fixture(codes["approver"])
                activator.sign_in_fixture(codes["publisher"])
                client = Client(cast(Transport, transport))
                client.sign_in_fixture(codes["author"])
                legacy = legacy_bundle()
                old_draft = client.import_bundle(legacy)
                application = SupplierApproval(client)
                release = application.install_demo(bundle, approver=approver, activator=activator)
                old_release = client.publish(legacy.content.workflow.id, old_draft["revision"])
                activator.activate(old_release["id"])
                old_run = client.start_run(old_release["id"], legacy.content.workflow.example_input)
                assert old_run.result and old_run.result.review == "pending"
                runs = application.submit(release)
                for _ in range(3):
                    assert service.work_next()
                before = client.get_run(runs["approve"])
                assert before.status == "awaiting_review" and before.result is None
                packet = application.packet(before.id)
                try:
                    application.decide(packet, "approve")
                except StudioRequestError as error:
                    assert error.status_code == 403
                else:
                    raise AssertionError("The author approved its own supplier request.")
                prior_digest, prior_receipts = packet.packet_digest, dict(before.receipts)
        finally:
            service.close()

        # A new runtime opens only this harness-owned disposable database. Codes rotate.
        codes, access = identities()
        service = Studio(database)
        try:
            app = create_app(service, fixture_access=access)
            with TestClient(app) as transport, TestClient(app) as at, TestClient(app) as pt:
                approver, activator = Client(at), Client(pt)
                approver.sign_in_fixture(codes["approver"])
                activator.sign_in_fixture(codes["publisher"])
                client = Client(cast(Transport, transport))
                client.sign_in_fixture(codes["author"])
                application = SupplierApproval(client)
                restarted = client.get_run(runs["approve"])
                packet = application.packet(restarted.id)
                assert (
                    restarted.status == "awaiting_review" and packet.packet_digest == prior_digest
                )
                assert restarted.receipts == prior_receipts
                client.sign_in_fixture(codes["observer"])
                try:
                    application.decide(packet, "approve")
                except StudioRequestError as error:
                    assert error.status_code == 403
                else:
                    raise AssertionError("The observer approved a supplier request.")
                client.sign_in_fixture(codes["reviewer"])
                application.decide(packet, "approve")
                application.decide(application.packet(runs["reject"]), "reject")
                for _ in range(2):
                    assert service.work_next()
                report = application.report(runs)
                finished = client.get_run(runs["approve"])
                assert all(finished.receipts[k] == v for k, v in prior_receipts.items())
                client.sign_in_fixture(codes["author"])
                assert (
                    application.install_demo(bundle, approver=approver, activator=activator)
                    == release
                )
                assert application.submit(release) == runs
                assert client.export_bundle(legacy.content.workflow.id).digest == legacy.digest
                report.update(
                    mode="synthetic/offline",
                    bundle_scenarios=scenarios,
                    runtime_reopen=True,
                    same_packet_after_restart=True,
                    retained_source_receipts=True,
                    author_and_observer_denied=True,
                    submission_replay=True,
                    existing_supplier_bundle_unchanged=True,
                    original_supplier_result_review="pending",
                    core_runtime_changes_required=False,
                    forbidden_attempts=len(attempts),
                )
        finally:
            service.close()
    assert not attempts
    return report


if __name__ == "__main__":
    print(json.dumps(demonstrate(), indent=2))
