"""Pricing version 2's summary through the broker service, against what releases pin today.

The summary step of the pipeline (``pipeline._summarise`` with its ``Calls``, intents and
receipts) calls the real ``RemoteBroker``, the real broker service app and lane 7D's dispatch,
in process with synthetic tokens. Each answer is compared with the in-process broker's, which
is what existing releases were certified against. Nothing leaves the process.
"""

from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server.contracts import digest
from workflow_studio_server.interfaces.broker import (
    Binding,
    BrokerCall,
    CallLimits,
    ModelAnswered,
    OperationRef,
)
from workflow_studio_server.pricing_v2 import pack, pipeline
from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker, model_operation

from studio_tests.test_broker_service import _remote
from studio_tests.test_broker_service_sources import _build

SUMMARY = model_operation(pack.SUMMARY)
FINDINGS = [
    {"id": "below-floor", "label": "A line is below its floor price"},
    {"id": "price-decrease", "label": "A price decreases"},
]
GATEWAY = {
    "BROKER_MODEL_ENDPOINT": "https://gateway.invalid",
    "BROKER_MODEL_DEPLOYMENT": "synthetic",
    "BROKER_MODEL_AUDIENCE": "api://gateway",
}


@dataclass(frozen=True)
class Finding:
    rule_id: str
    label: str


@dataclass(frozen=True)
class Evaluation:
    findings: tuple[Finding, ...]


EVALUATION = Evaluation(tuple(Finding(f["id"], f["label"]) for f in FINDINGS))


def call(run_kind: str = "real", operation: OperationRef = SUMMARY) -> BrokerCall:
    inputs = {"findings": FINDINGS}
    binding = Binding("lab", "run-s", "summarise", "run-s:summarise:1", 1, digest(inputs), run_kind)
    return BrokerCall(operation, inputs, binding, CallLimits(90, 1 << 20, 60_000))


def service(model: str = "scripted"):
    extra = GATEWAY if model == "gateway" else {}
    return _build(extra, BROKER_MODEL_ADAPTER=model)[1]


def remote_answer(model: str, run_kind: str = "real", operation: OperationRef = SUMMARY):
    with TestClient(service(model)) as client:
        return _remote(client).invoke(call(run_kind, operation))


def in_process(run_kind: str = "real"):
    return InProcessPricingBroker(None, model="scripted").invoke(call(run_kind))  # type: ignore[arg-type]


def test_the_reference_is_the_one_releases_pin_with_its_prompt_and_shape():
    pinned = pack.document()["operations"][pack.SUMMARY]
    assert SUMMARY == OperationRef(pack.SUMMARY, pinned, "generate")
    assert pinned == digest(
        {"id": pack.SUMMARY, "prompt": pack.SUMMARY_PROMPT, "shape": "pricing-summary@1"}
    )


@pytest.mark.parametrize(
    ("model", "run_kind"),
    [("scripted", "real"), ("scripted", "case"), ("none", "case"), ("gateway", "case")],
)
def test_the_service_answers_exactly_as_the_certified_in_process_form(model, run_kind):
    remote, local = remote_answer(model, run_kind), in_process(run_kind)
    assert remote.status == local.status == "ok"
    assert remote.output == local.output
    assert set(remote.output) == {"sentences"}
    assert all(set(s) == {"text", "finding"} for s in remote.output["sentences"])
    assert remote.observation.output_digest == local.observation.output_digest
    assert remote.observation.output_digest == digest(remote.output)
    provenance = ModelAnswered(
        pack.SCRIPTED_MODEL, pack.SCRIPTED_MODEL, digest(pack.SUMMARY_PROMPT)
    )
    assert remote.observation.answered_by == local.observation.answered_by == provenance


@pytest.mark.parametrize("model", ["none", "gateway"])
def test_a_real_run_without_the_model_has_no_draft_and_claims_no_model(model):
    answer = remote_answer(model, "real")
    assert (answer.status, answer.reason_code, answer.output) == (
        "unavailable",
        "model_unavailable",
        None,
    )
    assert answer.observation.answered_by is None


def summarise(model: str, run_kind: str = "real"):
    notes: list[str] = []
    with TestClient(service(model)) as client:
        calls = pipeline.Calls(_remote(client), "lab", "run-s", run_kind)
        draft = pipeline._summarise(calls, EVALUATION, notes)  # type: ignore[arg-type]
    return draft, notes, calls


def test_the_pipeline_step_gets_the_same_draft_through_the_service():
    draft, notes, calls = summarise("scripted")
    local_notes: list[str] = []
    local = pipeline._summarise(
        pipeline.Calls(InProcessPricingBroker(None, model="scripted"), "lab", "run-s", "real"),  # type: ignore[arg-type]
        EVALUATION,  # type: ignore[arg-type]
        local_notes,
    )
    assert draft == local and notes == local_notes == []
    assert {s["finding"] for s in draft} == {f["id"] for f in FINDINGS}
    [receipt] = calls.receipts
    assert receipt["status"] == "ok"


@pytest.mark.parametrize("model", ["none", "gateway"])
def test_without_the_model_the_pipeline_step_goes_on_without_a_draft(model):
    draft, notes, calls = summarise(model)
    assert draft is None
    assert notes == ["No AI draft: the model did not give a usable summary."]
    # One receipt for the call, after the pipeline's three attempts, claiming no model.
    [receipt] = calls.receipts
    assert (receipt["status"], receipt["attempt"], receipt["answered_by"]) == (
        "unavailable",
        3,
        None,
    )
    assert receipt["output_digest"] is None


@pytest.mark.parametrize(
    "operation",
    [
        OperationRef(pack.SUMMARY, "0" * 64, "generate"),
        OperationRef(pack.SUMMARY, SUMMARY.digest, "read"),
        OperationRef("pricing-summary-v3", SUMMARY.digest, "generate"),
    ],
)
def test_a_summary_named_any_other_way_gets_no_draft(operation):
    answer = remote_answer("scripted", "real", operation)
    assert answer.status != "ok" and answer.output is None
