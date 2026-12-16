"""Public Finance client keeps uncertainty and original keys across invalid acknowledgements."""

import json
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from workflow_studio_sdk import Client, FinanceClient, StudioRequestError
from workflow_studio_sdk.contracts import digest
from workflow_studio_server.finance_domain import evaluate, example_dossier

from examples.finance_review.business import make_bundle

TIME = "2026-11-16T12:00:00Z"
ACR = "ACR-5101"
RUN_ID = "run_" + "1" * 24
REL_ID = "rel_" + "2" * 24
REV_ID = "rev_" + "3" * 24
DEC_ID = "dec_" + "4" * 24
CLAIM_PATH = f"/api/finance/runs/{RUN_ID}/consume"
CONTRACT_PATH = f"/api/releases/{REL_ID}/contract"
RUN_PATH = f"/api/runs/{RUN_ID}"
REVIEW_PATH = f"/api/reviews/{REV_ID}"


class Reply:
    def __init__(self, value: Any, status: int = 200):
        self.status_code = status
        self.value = value

    def json(self) -> Any:
        return self.value


class Transport:
    def __init__(self, response: Any, status: int = 200):
        self.response = response
        self.status = status
        self.calls: list[tuple[str, str, Any]] = []
        self.routes: dict[str, Reply] = {}

    def request(self, method: str, url: str, *, json: Any, **kwargs: Any) -> Reply:
        if url == "/api/session":
            return Reply({"csrf": "fixture"})
        self.calls.append((method, url, json))
        return self.routes.get(url, Reply(self.response, self.status))


def _case_snapshot() -> dict[str, Any]:
    dossier = example_dossier(TIME)
    return {
        **{
            key: dossier[key]
            for key in ("acr_id", "revision", "division", "agreement_id", "source_as_of")
        },
        "generation": 1,
        "source_fresh": True,
        "updated_at": TIME,
        "age_seconds": 0,
        "current_run": None,
        "current_disposition": None,
        "assignment": None,
        "downstream": None,
        "dossier": dossier,
        "history": [],
        "history_truncated": False,
        "assignment_history": [],
        "assignment_history_truncated": False,
        "policy_disclaimer": "Fictional policy.",
        "sla": "not_configured",
        "risk": "not_configured",
    }


def _claim_exchange() -> dict[str, dict[str, Any]]:
    bundle = make_bundle().content
    material = {
        "spec": bundle.workflow.model_dump(),
        "operations": {op.id: op.model_dump() for op in bundle.operations},
        "team": "lab",
    }
    release = {
        "id": REL_ID,
        "workflow_id": bundle.workflow.id,
        "version": 1,
        "digest": digest(material),
        "material": material,
        "created_at": TIME,
    }
    dossier = example_dossier(TIME)
    fields = evaluate(dossier)
    origins = dict.fromkeys(fields, "assess")
    packet = {
        "schema_version": 1,
        "id": REV_ID,
        "run_id": RUN_ID,
        "workflow_id": release["workflow_id"],
        "release_id": REL_ID,
        "release_digest": release["digest"],
        "node_id": "review",
        "submitter": "author",
        "fields": fields,
        "origins": origins,
        "receipt_digests": {},
        "created_at": TIME,
        "expires_at": "2026-11-16T13:00:00Z",
        "evidence_max_age_seconds": 1800,
    }
    packet_digest = digest(packet)
    publish_id = "rcp_" + "a" * 24
    return {
        CLAIM_PATH: {
            "claim_id": "clm_" + "5" * 24,
            "acr_id": ACR,
            "generation": 1,
            "run_id": RUN_ID,
            "release_id": REL_ID,
            "review_id": REV_ID,
            "decision_id": DEC_ID,
            "packet_digest": packet_digest,
            "result_digest": digest(fields),
            "recommendation": "continue",
            "fields": deepcopy(fields),
            "claimed_at": TIME,
            "current": True,
            "synthetic": True,
        },
        CONTRACT_PATH: {"schema_version": 1, "release": release},
        RUN_PATH: {
            "id": RUN_ID,
            "workflow_name": bundle.workflow.name,
            "release_id": REL_ID,
            "release_digest": release["digest"],
            "version": 1,
            "inputs": {"dossier": dossier, "generation": 1},
            "status": "completed",
            "steps": [
                {
                    "sequence": 1,
                    "node_id": "publish",
                    "label": "Publish",
                    "status": "completed",
                    "time": TIME,
                    "receipt_id": publish_id,
                }
            ],
            "receipts": {"review": "rcp_" + "b" * 24, "publish": publish_id},
            "result": {
                "fields": fields,
                "origins": origins,
                "receipt_id": publish_id,
                "review": "approved",
            },
            "reason": None,
            "created_at": TIME,
            "finished_at": TIME,
            "approval": {"review_id": REV_ID, "packet_digest": packet_digest, "status": "approved"},
        },
        REVIEW_PATH: {
            "packet": packet,
            "status": "approved",
            "packet_digest": packet_digest,
            "decision": {
                "id": DEC_ID,
                "reviewer": "reviewer",
                "role": "reviewer",
                "packet_digest": packet_digest,
                "decision": "approve",
                "reason": "Checked the fictional result.",
                "decided_at": TIME,
                "idempotency_key": "approved-review-1",
            },
        },
    }


@pytest.mark.parametrize("response", [{}, {"acr_id": "ACR-999", "generation": 1}])
def test_malformed_write_retains_unknown_and_original_key(response: Any) -> None:
    transport = Transport(response)
    finance = FinanceClient(Client(transport))
    with pytest.raises(StudioRequestError) as caught:
        finance.update_case("ACR-5101", {}, expected_generation=0, request_key="source-intent-001")
    assert caught.value.outcome == "unknown"
    assert caught.value.request_key == "source-intent-001"
    assert len(transport.calls) == 1


def test_superseded_is_definitive_denial_without_echoing_source_text() -> None:
    transport = Transport({"code": "finance_case_superseded", "message": "PRIVATE DOCUMENT"}, 409)
    finance = FinanceClient(Client(transport))
    with pytest.raises(StudioRequestError) as caught:
        finance.consume("run_" + "1" * 24, request_key="consume-intent-001")
    assert caught.value.code == "finance_case_superseded"
    assert caught.value.outcome == "rejected"
    assert caught.value.request_key == "consume-intent-001"
    assert "PRIVATE DOCUMENT" not in str(caught.value)


def test_event_read_does_not_write_or_reconcile() -> None:
    transport = Transport({"events": [], "next_cursor": "cursor_001", "snapshot": None})
    finance = FinanceClient(Client(transport))
    assert finance.events("ACR-5101", cursor="cursor_001", limit=2)["events"] == []
    assert transport.calls == [
        ("GET", "/api/finance/cases/ACR-5101/events?limit=2&cursor=cursor_001", None)
    ]


@pytest.mark.parametrize("generation", [-1, 0, float("inf"), 2**53, 1.0, True])
def test_nested_case_acknowledges_only_a_portable_integer_generation(generation: Any) -> None:
    snapshot = _case_snapshot()
    transport = Transport({**snapshot, "generation": generation})
    finance = FinanceClient(Client(transport))
    with pytest.raises(StudioRequestError) as caught:
        finance.update_case(
            ACR, snapshot["dossier"], expected_generation=0, request_key="source-key"
        )
    assert caught.value.code == "invalid_response"
    assert caught.value.outcome == "unknown"
    assert caught.value.request_key == "source-key"


def test_missing_nested_dossier_and_case_summary_do_not_pass_as_objects() -> None:
    snapshot = _case_snapshot()
    finance = FinanceClient(Client(Transport(snapshot)))
    assert finance.case(ACR) == snapshot
    del snapshot["dossier"]["changes"][0]["pc1"]
    with pytest.raises(StudioRequestError) as missing:
        finance.case(ACR)
    assert missing.value.outcome == "read_only"
    transport = Transport({"cases": [{"acr_id": ACR, "generation": 1}]})
    with pytest.raises(StudioRequestError, match="Invalid Finance response"):
        FinanceClient(Client(transport)).cases()


def test_malformed_downstream_nested_generation_and_missing_status_are_refused() -> None:
    event = {
        "event_id": "demo-event-1",
        "generation": 1,
        "revision": 1,
        "sequence": 1,
        "status": "submitted",
        "source_time": TIME,
        "received_at": TIME,
        "current": True,
    }
    page = {"events": [event], "next_cursor": "cursor_001", "snapshot": None}
    transport = Transport(page)
    finance = FinanceClient(Client(transport))
    assert finance.events(ACR)["events"] == [event]
    event["generation"] = -1
    with pytest.raises(StudioRequestError) as invalid_generation:
        finance.events(ACR)
    assert invalid_generation.value.outcome == "read_only"
    event["generation"] = 1
    del event["status"]
    with pytest.raises(StudioRequestError):
        finance.events(ACR)


def test_claim_requires_nested_result_and_full_identity_before_follow_up_reads() -> None:
    transport = Transport({"run_id": RUN_ID, "fields": {}, "current": True})
    finance = FinanceClient(Client(transport))
    with pytest.raises(StudioRequestError) as caught:
        finance.consume(RUN_ID, request_key="claim-empty-key")
    assert caught.value.outcome == "unknown"
    assert caught.value.request_key == "claim-empty-key"
    assert transport.calls == [("POST", CLAIM_PATH, {"request_key": "claim-empty-key"})]


@pytest.mark.parametrize("fault", [None, "digest", "fields", "decision", "proof_denied"])
def test_claim_matches_immutable_release_and_exact_approved_packet(fault: str | None) -> None:
    exchange = _claim_exchange()
    ack = exchange[CLAIM_PATH]
    if fault == "digest":
        ack["result_digest"] = "0" * 64
    elif fault == "fields":
        del ack["fields"]["findings"][0]["citation"]
        ack["result_digest"] = digest(ack["fields"])
    elif fault == "decision":
        ack["decision_id"] = "dec_" + "9" * 24
    transport = Transport(None)
    transport.routes = {path: Reply(body) for path, body in exchange.items()}
    if fault == "proof_denied":
        transport.routes[REVIEW_PATH] = Reply({"code": "finance_role_denied"}, 403)
    finance = FinanceClient(Client(transport))
    if fault is None:
        assert finance.consume(RUN_ID, request_key="claim-known-key") == ack
        assert {url for method, url, _ in transport.calls if method == "GET"} == {
            CONTRACT_PATH,
            RUN_PATH,
            REVIEW_PATH,
        }
    else:
        with pytest.raises(StudioRequestError) as caught:
            finance.consume(RUN_ID, request_key="claim-known-key")
        assert caught.value.code == "invalid_response"
        assert caught.value.outcome == "unknown"
        assert caught.value.request_key == "claim-known-key"
    assert [call for call in transport.calls if call[0] != "GET"] == [
        ("POST", CLAIM_PATH, {"request_key": "claim-known-key"})
    ]


def _typescript_probe(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    tsc = root / "studio-ui/node_modules/.bin/tsc"
    node = shutil.which("node")
    if node is None or not tsc.is_file():
        raise SystemExit("TypeScript and Node are required for the offline client probe.")
    subprocess.run(
        [
            str(tsc),
            "-p",
            "packages/workflow-studio-client/tsconfig.json",
            "--outDir",
            str(tmp_path),
        ],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=30,
    )
    (tmp_path / "package.json").write_text('{"type": "module"}\n')
    exchange = _claim_exchange()
    result = subprocess.run(
        [node, "--input-type=module", "-e", _NODE_PROBE, (tmp_path / "index.js").as_uri()],
        input=json.dumps(
            {
                "case": _case_snapshot(),
                "exchange": exchange,
                "contractPath": CONTRACT_PATH,
                "contractWire": json.dumps(exchange[CONTRACT_PATH]),
                "claimPath": CLAIM_PATH,
                "reviewPath": REVIEW_PATH,
                "runId": RUN_ID,
            }
        ),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


_NODE_PROBE = """
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const { Client, FinanceClient } = await import(process.argv[1]);
const fixture = JSON.parse(readFileSync(0, "utf8"));
const key = "ts-original-intent";
const writes = [];
let variant = "valid";
const finance = new FinanceClient(new Client(async (path, request) => {
  if (request.method !== "GET") writes.push([request.method, path, JSON.parse(request.body)]);
  if (path === fixture.contractPath) return { status: 200, text: async () => fixture.contractWire };
  let value = structuredClone(fixture.exchange[path] ?? fixture.case);
  let status = 200;
  if (path === fixture.claimPath) {
    if (variant === "empty") value = { run_id: fixture.runId, fields: {}, current: true };
    if (variant === "decision") value.decision_id = "dec_" + "9".repeat(24);
    if (variant === "digest") value.result_digest = "9".repeat(64);
  } else if (path === fixture.reviewPath && variant === "proof_denied") {
    status = 403;
    value = { code: "finance_role_denied" };
  } else if (path.startsWith("/api/finance/cases/")) {
    if (variant === "nested") delete value.dossier.changes[0].pc1;
    if (variant === "negative") value.generation = -1;
    if (variant === "unsafe") value.generation = 2 ** 53;
  }
  const encoded = JSON.stringify(value);
  return { status, text: async () => variant === "float_generation" ?
    encoded.replace('"generation":1', '"generation":1.0') : encoded };
}));

assert.deepEqual(await finance.consume(fixture.runId, { requestKey: key }), fixture.exchange[fixture.claimPath]);
for (variant of ["empty", "decision", "digest", "proof_denied"])
  await assert.rejects(finance.consume(fixture.runId, { requestKey: key }),
    (error) => error.code === "invalid_response" && error.outcome === "unknown" && error.requestKey === key);
assert.deepEqual(writes, Array.from({ length: 5 }, () => ["POST", fixture.claimPath, { request_key: key }]));
for (variant of ["nested", "negative", "unsafe", "float_generation"])
  await assert.rejects(finance.case(fixture.case.acr_id),
    (error) => error.code === "invalid_response" && error.outcome === "read_only" && error.requestKey === undefined);
assert.equal(writes.length, 5);
"""


if __name__ == "__main__":
    # The ordinary pytest session forbids subprocesses. Run this offline probe directly.
    with TemporaryDirectory(prefix="workflow-studio-finance-ts-") as directory:
        _typescript_probe(Path(directory))
    print("TypeScript Finance acknowledgement and claim checks passed.")
