"""The approval transaction accepts exactly what an entitled reader can verify."""

import pytest
from pydantic import TypeAdapter
from workflow_studio_server.broker import pricing_source
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.pricing_v2 import admission, scheduling

from studio_tests.test_pricing_v2_admission import (
    IN_SCOPE,
    _admit,
)
from studio_tests.test_pricing_v2_admission import (
    stand_in as stand_in,
)
from studio_tests.test_pricing_v2_admission import (
    studio as studio,
)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("request_id", "SYN-OTHER"),
        ("resubmission", 2),
        ("resubmission", 2**53),
        ("division", "SYN-NEPTUNE"),
    ],
)
def test_decline_mismatched_result_before_either_write(studio, monkeypatch, field, value):
    run_id = _admit(studio, "requester", IN_SCOPE, "approval")["run_id"]
    before = studio.get(admission.RUNS, run_id, "lab")
    packet = before["packet"]
    assert packet["request"][field] != value
    packet["request"][field] = value
    packet["digest"] = digest({k: v for k, v in packet.items() if k != "digest"})
    before["receipt_proof"] = admission.receipt_proof(before)
    studio.put(admission.RUNS, run_id, "lab", before)
    assert admission._verified(before)
    writes = []
    original = admission.recording.change

    def record(*args, **kwargs):
        writes.append(args[3])
        return original(*args, **kwargs)

    monkeypatch.setattr(admission.recording, "change", record)
    with pytest.raises(Denied) as refused:
        admission.decide(studio, "lab", "reviewer", run_id, "approve")
    assert (refused.value.status, refused.value.code) == (409, "integrity_failed")
    assert writes == []
    assert studio.get(admission.RUNS, run_id, "lab") == before
    assert not studio.keys(admission.RESULTS, "lab")


@pytest.mark.parametrize("value", [-1, True, "1", 2**53])
def test_unsupported_resubmission_cannot_reserve(studio, monkeypatch, value):
    original = admission.admission_reads

    def malformed(*args, **kwargs):
        observed = original(*args, **kwargs)
        observed.request["resubmission"] = value
        return observed

    monkeypatch.setattr(admission, "admission_reads", malformed)
    assert _admit(studio, "requester", IN_SCOPE, "invalid")["state"] == "refused"
    assert not studio.keys(scheduling.RESERVATIONS, "lab")
    assert not studio.keys(admission.RUNS, "lab")


@pytest.mark.parametrize("model", [pricing_source.Changed, pricing_source.RequestDetails])
def test_source_resubmission_uses_the_approved_projection_range(model):
    adapter = TypeAdapter(model.model_fields["resubmission"].rebuild_annotation())
    for value in (0, 2**53 - 1):
        assert adapter.validate_python(value, strict=True) == value
    for value in (-1, 2**53):
        with pytest.raises(ValueError):
            adapter.validate_python(value, strict=True)
