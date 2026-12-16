"""Prove SDK-only team authoring and application integration under the offline guard."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workflow_studio_server.offline import install_guard

attempts = install_guard()


def demonstrate() -> dict:
    from fastapi.testclient import TestClient
    from workflow_studio_sdk import Client
    from workflow_studio_server.api import create_app
    from workflow_studio_server.developer import run_bundle_tests
    from workflow_studio_server.runtime import Studio

    from examples.supplier_review.build_bundle import make_bundle, make_connector
    from examples.supplier_review.consumer import create_review_packet

    bundle = make_bundle()
    report = run_bundle_tests(bundle)
    assert report["passed"]
    with TemporaryDirectory(prefix="workflow-studio-sdk-consumer-") as temporary:
        service = Studio(Path(temporary) / "consumer.sqlite")
        try:
            with TestClient(create_app(service)) as transport:
                client = Client(transport)
                registration = client.register_connector(make_connector())
                assert registration["status"] == "draft"
                for operation_id in registration["operations"]:
                    client.approve(operation_id)
                draft = client.save(bundle.content.workflow, 0)
                release = client.publish(bundle.content.workflow.id, draft["revision"])
                packet = create_review_packet(
                    transport, release["id"], "SUP-01", "sdk-consumer-demo"
                )
                assert packet["status"] == "completed" and packet["review"] == "pending"
                assert (
                    create_review_packet(transport, release["id"], "SUP-01", "sdk-consumer-demo")[
                        "run_id"
                    ]
                    == packet["run_id"]
                )
                run = client.get_run(packet["run_id"])
                saved = client.get_evidence(run.id, run.result.receipt_id)
                source = client.get_evidence(run.id, saved.lineage["supplier"].receipt_id)
                assert source.operation_id == "supplier.lookup.v1"
                assert saved.lineage["supplier"].path == ["name"]
                report["consumer"] = {
                    "status": packet["status"],
                    "review": packet["review"],
                    "receipt_trace": "saved packet -> supplier lookup",
                    "request_replay": "passed",
                }
        finally:
            service.close()
    report["forbidden_attempts"] = len(attempts)
    assert not attempts
    return report


if __name__ == "__main__":
    print(json.dumps(demonstrate(), indent=2))
