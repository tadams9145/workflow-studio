"""Generated release clients use the existing synthetic API and approval records."""

import io
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import (
    AsyncClient,
    Client,
    DecisionRequest,
    StudioRequestError,
    StudioWaitTimeout,
    __version__,
    generate_client,
)
from workflow_studio_sdk.cli import main
from workflow_studio_sdk.contracts import Binding, FieldSpec, Node, ValueSchema, Workflow
from workflow_studio_server.api import create_app
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal, publish_active

REVIEWER = "synthetic-reviewer-access-code"
REQUEST_KEY = "integration-intent-001"


@pytest.fixture
def workspace(tmp_path):
    service = Studio(tmp_path / "test.sqlite")
    app = create_app(service, fixture_access={REVIEWER: ("lab", "reviewer")})
    try:
        with TestClient(app) as transport:
            enroll_test_principal(transport)
            yield service, transport, Client(transport)
    finally:
        service.close()


def generated(client, release):
    contract = client.get_release_contract(release["id"])
    source = generate_client(contract, "python")
    module = {}
    exec(compile(source, "generated_workflow.py", "exec"), module)
    assert module["manifest"] == contract.manifest(__version__)
    return module


def test_generated_review_pause_reopen_and_approved_receipts(workspace):
    service, transport, client = workspace
    workflow = review_template()
    client.save(workflow, 0)
    release = publish_active(client, workflow.id, 1)
    module = generated(client, release)
    run = module["bind"](client).submit({"case_id": "CASE-1042"}, request_key=REQUEST_KEY)
    with pytest.raises(StudioWaitTimeout) as error:
        run.observe(timeout=0)
    assert error.value.run_id == run.id
    assert service.work_next()
    waiting = run.observe(timeout=0)
    assert (waiting.state, waiting.fields, waiting.approved) == ("awaiting_review", None, False)
    assert waiting.run.approval is not None

    fresh_client = Client(transport)
    handle = module["bind"](fresh_client).reopen(run.id)
    assert handle.inspect() == waiting.run
    assert len(fresh_client.history()) == 1

    fresh_client.sign_in_fixture(REVIEWER)
    packet = fresh_client.get_review(waiting.run.approval.review_id)
    fresh_client.decide_review(
        packet.packet.id,
        DecisionRequest(
            packet_digest=packet.packet_digest,
            decision="approve",
            reason="Checked the synthetic source evidence.",
            idempotency_key="review-decision-001",
        ),
    )
    assert service.work_next()
    outcome = handle.observe(timeout=0)
    assert outcome.state == "completed" and outcome.approved
    assert outcome.fields == packet.packet.fields
    trace = handle.trace()
    assert trace.receipts[0].id == outcome.run.result.receipt_id
    assert all(receipt.release_digest == release["digest"] for receipt in trace.receipts)
    assert len(fresh_client.history()) == 1


@pytest.mark.parametrize("forgery", ["wrong_record", "completed_pending"])
def test_generated_review_rejects_mismatched_approval(workspace, monkeypatch, forgery):
    service, _, client = workspace
    workflow = review_template()
    client.save(workflow, 0)
    release = publish_active(client, workflow.id, 1)
    binding = generated(client, release)["bind"](client)
    run = binding.submit({"case_id": "CASE-1042"}, request_key=REQUEST_KEY)
    assert service.work_next()
    waiting = run.observe(timeout=0).run
    assert waiting.approval is not None
    client.sign_in_fixture(REVIEWER)
    packet = client.get_review(waiting.approval.review_id)
    approved = client.decide_review(
        packet.packet.id,
        DecisionRequest(
            packet_digest=packet.packet_digest,
            decision="approve",
            reason="Checked the synthetic source evidence.",
            idempotency_key="review-decision-001",
        ),
    )
    assert service.work_next()
    if forgery == "wrong_record":
        monkeypatch.setattr(
            client, "get_review", lambda _: approved.model_copy(update={"status": "pending"})
        )
        with pytest.raises(StudioRequestError, match="recorded approval"):
            run.observe(timeout=0)
    else:
        raw = client.inspect(run.id)
        raw["approval"] = None
        raw["result"]["review"] = "pending"
        monkeypatch.setattr(client, "_call", lambda *_: deepcopy(raw))
        with pytest.raises(StudioRequestError, match="pinned review policy"):
            run.observe(timeout=0)


def test_exact_branch_and_pinned_release_on_all_snapshots(workspace, monkeypatch):
    service, _, client = workspace
    release = publish_active(client, "service-brief", 1)
    module = generated(client, release)
    binding = module["bind"](client)
    assert "WorkflowOutputBranch2" in module
    handle = binding.submit({"case_id": "CASE-1042"}, request_key=REQUEST_KEY)
    assert service.work_next()
    outcome = handle.observe(timeout=0)
    assert outcome.state == "completed"
    assert outcome.fields and set(outcome.fields) == {"summary", "customer"}
    assert outcome.approved is False

    raw = client.inspect(handle.id)
    original_call = client._call

    def read_snapshot(method, path, body=None):
        return (
            raw
            if method == "GET" and path == f"/api/runs/{handle.id}"
            else original_call(method, path, body)
        )

    monkeypatch.setattr(client, "_call", read_snapshot)
    raw["result"]["fields"]["case"] = raw["result"]["fields"].pop("summary")
    raw["result"]["origins"]["case"] = raw["result"]["origins"].pop("summary")
    with pytest.raises(StudioRequestError, match="fields did not match"):
        handle.inspect()
    raw["release_digest"] = "0" * 64
    with pytest.raises(StudioRequestError, match="pinned release"):
        handle.observe(timeout=0)


def test_invalid_before_dispatch_and_unknown_after_bad_ack(workspace, monkeypatch):
    _, _, client = workspace
    release = publish_active(client, "service-brief", 1)
    binding = generated(client, release)["bind"](client)

    for body in ({}, {"case_id": 4}, {"case_id": "x" * 2001}):
        with pytest.raises(StudioRequestError) as error:
            binding.submit(body, request_key=REQUEST_KEY)
        assert (error.value.outcome, error.value.field, error.value.request_key) == (
            "not_sent",
            "case_id",
            REQUEST_KEY,
        )
    assert client.history() == []
    inputs = {"case_id": "CASE-1042"}
    original_call = client._call

    def malformed_ack(method, path, body=None):
        if path == "/api/submissions":
            assert body["inputs"] == {"case_id": "CASE-1042"}
            inputs["case_id"] = "edited after dispatch"
            response = original_call(method, path, body)
            return {**response, "release_digest": "0" * 64}
        return original_call(method, path, body)

    with monkeypatch.context() as patch:
        patch.setattr(client, "_call", malformed_ack)
        with pytest.raises(StudioRequestError) as error:
            binding.submit(inputs, request_key=REQUEST_KEY)
        assert (error.value.outcome, error.value.request_key) == ("unknown", REQUEST_KEY)
    replay = binding.submit({"case_id": "CASE-1042"}, request_key=REQUEST_KEY)
    assert [entry["id"] for entry in client.history()] == [replay.id]


def test_rich_inputs_are_validated_and_snapshotted(workspace):
    _, _, client = workspace
    field = FieldSpec(
        name="records",
        type="array",
        max_items=2,
        items=ValueSchema(
            type="object",
            properties=[
                FieldSpec(name="amount", format="decimal"),
                FieldSpec(name="due", format="date", nullable=True, required=False),
            ],
        ),
    )
    valid = {
        "records": [{"amount": "1.00", "due": None}, {"amount": "-20.010", "due": "2024-02-29"}]
    }
    spec = Workflow(
        schema_version=2,
        id="rich-release",
        name="Rich release",
        inputs=[field],
        example_input=valid,
        nodes=[
            Node(
                id="publish",
                kind="publish",
                label="Save",
                bindings={"records": Binding(source="input", field="records")},
            ),
        ],
        edges=[],
    )
    client.save(spec, 0)
    release = publish_active(client, spec.id, 1)
    binding = generated(client, release)["bind"](client)
    snapshot = binding.validate_inputs(valid)
    assert snapshot == valid
    for invalid in (
        {"records": [{"amount": "1", "due": None}]},
        {"records": [{"amount": "1.00", "due": "2023-02-29"}]},
        {"records": [{"amount": "1.00", "extra": 1}]},
        {"records": [{"amount": "1.00"}] * 3},
    ):
        with pytest.raises(StudioRequestError, match="pinned release schema") as error:
            binding.validate_inputs(invalid)
        assert error.value.field == "records"
    valid["records"][0]["amount"] = "0"
    assert snapshot["records"][0]["amount"] == "1.00"


@pytest.mark.parametrize("reason_code", ["invalid_projection", "private-code-canary"])
def test_cli_generate_and_inspect_are_pinned_and_redacted(
    workspace, tmp_path, monkeypatch, capsys, reason_code
):
    service, transport, client = workspace
    release = publish_active(client, "service-brief", 1)
    contract = client.get_release_contract(release["id"])
    source = tmp_path / "release-contract.json"
    source.write_text(contract.dumps())
    target = tmp_path / "generated.py"
    cli = ["generate-client", str(source), "--language", "python", "--output", str(target)]
    assert main(cli) == 0
    assert target.read_text() == generate_client(contract, "python")
    assert main(cli) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "output_exists"

    run = client.submit_run(release["id"], {"case_id": "private-input-canary"}, REQUEST_KEY)
    assert service.work_next()
    raw = client.inspect(run.id)
    assert raw["status"] == "blocked"
    raw["reason"]["message"] = "private-reason-canary"
    raw["reason"]["code"] = reason_code
    original_call = client._call

    def fake_read(method, path, body=None):
        return (
            deepcopy(raw)
            if method == "GET" and path == f"/api/runs/{run.id}"
            else original_call(method, path, body)
        )

    monkeypatch.setattr(Client, "loopback", lambda *_: client)
    monkeypatch.setattr(client, "_call", fake_read)
    monkeypatch.setattr("sys.stdin", io.StringIO(REVIEWER + "\n"))
    export = tmp_path / "redacted.json"
    before = service.db.total_changes
    reads = len(service.items("access_record", "lab", limit=10_000))
    assert (
        main(
            [
                "inspect",
                run.id,
                "--origin",
                "http://127.0.0.1:8765",
                "--access-code-stdin",
                "--json",
                "--diagnostics",
                str(export),
            ]
        )
        == 0
    )
    report = export.read_text()
    assert report == capsys.readouterr().out
    assert all(
        canary not in report
        for canary in ("private-input-canary", "private-reason-canary", REVIEWER)
    )
    diagnostic = json.loads(report)
    assert diagnostic["schema_version"] == 1
    assert (
        diagnostic["release_id"] == release["id"] and diagnostic["workflow_id"] == "service-brief"
    )
    assert diagnostic["status"] == "blocked"
    assert diagnostic["reason_code"] == (
        "invalid_projection" if reason_code == "invalid_projection" else "unrecognized"
    )
    assert "private-code-canary" not in report
    assert transport.get(f"/api/runs/{run.id}").json()["status"] == "blocked"
    # Nothing is written but the record of that one read of the request (OBS-6).
    written = service.items("access_record", "lab", limit=10_000)
    assert [(r["request_id"], r["content"]) for r in written[: len(written) - reads]] == [
        (run.id, "request")
    ]
    assert service.db.total_changes == before + 1


@pytest.mark.asyncio
async def test_async_client_reads_pinned_contract(workspace):
    _, transport, client = workspace
    release = publish_active(client, "service-brief", 1)
    async with await AsyncClient.connect(transport) as asynchronous:
        assert await asynchronous.get_release_contract(
            release["id"]
        ) == client.get_release_contract(release["id"])
