"""The distributed starter requires a separate requester for every consumer command."""

import json
import runpy
import sys
from io import StringIO
from pathlib import Path

import pytest
from workflow_studio_sdk import Client, DecisionRequest
from workflow_studio_sdk.starter import init_project
from workflow_studio_server import demo_identities

from studio_tests.test_sdk_seeded import ORIGIN
from studio_tests.test_sdk_seeded import workspace as workspace


def test_starter_hands_off_to_owner_requester_and_reviewer(workspace, monkeypatch, capsys):
    service, codes = workspace
    demo_identities.seed_local_roles(service, "lab")
    project = Path("example")
    bundle = init_project(project, "human-review")
    draft = service.import_workflow("lab", bundle.dumps())
    with Client.loopback(ORIGIN) as owner, Client.loopback(ORIGIN) as author:
        owner.sign_in_fixture(codes["release-owner"])
        author.sign_in_fixture(codes["developer"])
        for operation in bundle.content.operations:
            owner.approve(operation.id)
        release = author.publish(bundle.content.workflow.id, draft["revision"])
        owner.activate(release["id"])
    consumer = runpy.run_path(str(project / "consumer.py"))["main"]

    def command(role, *args, expected=0):
        monkeypatch.setattr(sys, "argv", ["consumer.py", ORIGIN, *args])
        monkeypatch.setattr(sys, "stdin", StringIO(codes[role] + "\n"))
        status = consumer()
        output = capsys.readouterr()
        assert codes[role] not in output.out + output.err
        assert status == expected, output.err
        if status:
            assert "requester" in output.err.lower()
            return None
        return json.loads(output.out)

    # Run the local queue synchronously when the consumer polls, without a worker.
    original = Client.get_run

    def observe(client, run_id):
        service.work_next()
        return original(client, run_id)

    monkeypatch.setattr(Client, "get_run", observe)
    args = ["submit", release["id"], "quote-python-001"]
    command("developer", *args, expected=1)
    assert service.items("run", "lab") == []
    pending = command("requester", *args)
    assert pending["status"] == "awaiting_review"
    run = service.get("run", pending["id"], "lab")
    assert run["_submitter"] == "requester"
    assert command("requester", *args, "--recovery") == pending
    assert len(service.items("run", "lab")) == 1
    with Client.loopback(ORIGIN) as reviewer:
        reviewer.sign_in_fixture(codes["reviewer"])
        review = reviewer.reviews()[0]
        reviewer.decide_review(
            review.packet.id,
            DecisionRequest(
                decision="approve",
                packet_digest=review.packet_digest,
                reason="Checked the synthetic quote.",
                idempotency_key="example-review-001",
            ),
        )
    command("reviewer", "inspect", pending["id"], expected=1)
    assert command("requester", "inspect", pending["id"]) == {
        "id": pending["id"],
        "status": "completed",
    }


@pytest.mark.parametrize("code", ["", "a" * 129, "synthetic invalid"])
def test_missing_or_malformed_starter_identity_does_not_open_a_client(
    tmp_path, code, monkeypatch, capsys
):
    init_project(tmp_path, "human-review")
    monkeypatch.setattr(sys, "argv", ["consumer.py", ORIGIN, "inspect", "run_" + "1" * 24])
    monkeypatch.setattr(sys, "stdin", StringIO(code + "\n"))
    monkeypatch.setattr(Client, "loopback", lambda *_: pytest.fail("attempted a request"))
    assert runpy.run_path(str(tmp_path / "consumer.py"))["main"]() == 2
    assert "requester" in capsys.readouterr().err.lower()
