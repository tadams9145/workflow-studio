"""Admission by source request ID, the one-run rule and who may decide (PC-21)."""

from datetime import datetime, timedelta

import pytest
from workflow_studio_server import demo_identities
from workflow_studio_server.contracts import Denied
from workflow_studio_server.interfaces.admission import (
    REQUEST_NOT_AVAILABLE,
    Admitted,
    Admitter,
    Refused,
)
from workflow_studio_server.pricing_v2 import admission, fixture_source
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release

CORPUS = build_corpus()
IN_SCOPE = CORPUS.cases[0].request.acr_id  # case 1, SYN-MERCURY
OUT_OF_SCOPE = CORPUS.cases[36].request.acr_id  # case 37, SYN-NEPTUNE
RESUBMITTED = CORPUS.cases[39].request.acr_id  # cases 40 and 41, two resubmissions


@pytest.fixture
def stand_in(monkeypatch):
    return active_release(monkeypatch)


@pytest.fixture
def studio(tmp_path, stand_in):
    service = Studio(tmp_path / "admission.sqlite")
    demo_identities.seed_demo(service, "lab")
    admission.seed_local_scopes(service, "lab")
    yield service
    service.close()


def _admit(studio, submitter, request_id, key):
    answer = admission.submit(studio, "lab", submitter, request_id, key, WORKFLOW)
    assert answer["state"] == "being_admitted"
    admission.process_pending(studio, "lab", admission.local_admitter(studio))
    return admission.status(studio, "lab", submitter, answer["reference"])


def test_the_admitter_meets_the_shared_contract(studio):
    assert Admitter in type(admission.local_admitter(studio)).__mro__


def test_an_admitted_request_runs_to_a_packet(studio):
    status = _admit(studio, "requester", IN_SCOPE, "k1")
    assert status["state"] == "admitted" and not status["existing"]
    run = admission.run_view(studio, "lab", "requester", status["run_id"])
    assert run["status"] == "in_review"
    packet = admission.read_packet(studio, "lab", "requester", status["run_id"])
    assert packet["route"]["id"] == "standard-review"
    assert packet["evidence"]["synthetic"] is True


def test_outside_scope_and_missing_get_the_same_refusal(studio):
    outside = _admit(studio, "requester", OUT_OF_SCOPE, "k1")
    missing = _admit(studio, "requester", "SYN-ACR-DOES-NOT-EXIST", "k2")
    for status in (outside, missing):
        assert status.keys() == {"reference", "state", "code", "message"}
    assert {k: v for k, v in outside.items() if k != "reference"} == {
        k: v for k, v in missing.items() if k != "reference"
    }
    assert outside["code"] == REQUEST_NOT_AVAILABLE
    assert admission.runs(studio, "lab") == []


def test_a_second_request_for_the_same_record_makes_no_second_run(studio):
    first = _admit(studio, "requester", IN_SCOPE, "k1")
    again = _admit(studio, "requester", IN_SCOPE, "k2")
    assert again["state"] == "admitted" and again["existing"]
    assert again["run_id"] == first["run_id"]
    # Another submitter who may not read that request's content gets the same refusal.
    other = _admit(studio, "developer", IN_SCOPE, "k1")
    assert other["state"] == "refused" and other["code"] == REQUEST_NOT_AVAILABLE
    assert len(admission.runs(studio, "lab")) == 1


def test_a_resubmission_is_a_new_record(studio):
    first = _admit(studio, "requester", RESUBMITTED, "k1")
    assert first["state"] == "admitted"
    run = admission.run_view(studio, "lab", "requester", first["run_id"])
    assert run["resubmission"] == 1


def test_the_same_key_answers_the_same_reference(studio):
    one = admission.submit(studio, "lab", "requester", IN_SCOPE, "same", WORKFLOW)
    two = admission.submit(studio, "lab", "requester", IN_SCOPE, "same", WORKFLOW)
    assert one["reference"] == two["reference"]
    with pytest.raises(Denied) as error:
        admission.submit(studio, "lab", "requester", OUT_OF_SCOPE, "same", WORKFLOW)
    assert error.value.code == "request_key_reused"


def test_a_caller_cannot_read_another_callers_reference(studio):
    answer = admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", WORKFLOW)
    with pytest.raises(Denied) as error:
        admission.status(studio, "lab", "developer", answer["reference"])
    assert error.value.status == 404


def test_content_is_refused_to_a_reader_without_the_right(studio):
    status = _admit(studio, "requester", IN_SCOPE, "k1")
    with pytest.raises(Denied) as error:
        admission.read_packet(studio, "lab", "analyst", status["run_id"])
    assert error.value.code == "content_not_permitted"
    view = admission.run_view(studio, "lab", "analyst", status["run_id"])
    assert "packet" not in view and "route" not in view
    assert admission.content_reads(studio, "lab", status["run_id"]) == []
    admission.read_packet(studio, "lab", "reviewer", status["run_id"])
    reads = admission.content_reads(studio, "lab", status["run_id"])
    assert {r["reader"] for r in reads} == {"reviewer"}
    assert {"request", "packet", "evidence"} <= {r["content"] for r in reads}


def test_the_raiser_cannot_review(studio):
    status = _admit(studio, "requester", fixture_source.SELF_REVIEW_REQUEST, "k1")
    with pytest.raises(Denied) as error:
        admission.decide(studio, "lab", "reviewer", status["run_id"], "approve")
    assert error.value.code == "reviewer_not_independent"


def test_the_submitter_cannot_review(studio):
    demo_identities_grant = studio.get("principal", "reviewer", "lab")
    studio.put(
        "principal",
        "reviewer",
        "lab",
        {**demo_identities_grant, "permissions": [*demo_identities_grant["permissions"], "submit"]},
    )
    status = _admit(studio, "reviewer", IN_SCOPE, "k1")
    with pytest.raises(Denied) as error:
        admission.decide(studio, "lab", "reviewer", status["run_id"], "approve")
    assert error.value.code == "reviewer_not_independent"


def test_a_raiser_with_no_directory_identity_needs_the_reviewers_confirmation(studio):
    status = _admit(studio, "requester", fixture_source.NO_DIRECTORY_REQUEST, "k1")
    with pytest.raises(Denied) as error:
        admission.decide(studio, "lab", "reviewer", status["run_id"], "approve")
    assert error.value.code == "raiser_confirmation_required"
    decided = admission.decide(
        studio, "lab", "reviewer", status["run_id"], "approve", not_raiser_confirmed=True
    )
    assert decided["status"] == "approved"


def test_approval_saves_no_extracted_value_and_no_ai_text(studio):
    document_case = CORPUS.cases[27].request.acr_id  # case 28: a document price differs
    status = _admit(studio, "requester", document_case, "k1")
    packet = admission.read_packet(studio, "lab", "reviewer", status["run_id"])
    assert packet["route"]["id"] == "return-to-preparer"
    assert any(f["class"] == "ai-assisted" for f in packet["findings"])
    decided = admission.decide(studio, "lab", "reviewer", status["run_id"], "approve")
    saved = decided["result"]
    assert set(saved) == {
        "request_id",
        "resubmission",
        "route",
        "approval_level",
        "findings",
        "packet_digest",
    }
    assert {
        "rule_version": "pricing-guideline/document.price-differs@1",
        "label": "AI-assisted",
    } in (saved["findings"])
    flat = repr(saved)
    assert "162" not in flat and "AI draft" not in flat
    with pytest.raises(Denied):
        admission.decide(studio, "lab", "reviewer", status["run_id"], "return")


@pytest.mark.parametrize("failure", ["refused", "unavailable"])
def test_a_refused_source_read_at_admission_refuses(studio, failure):
    class Down(fixture_source.CorpusPricingSource):
        def read(self, operation, **params):
            from workflow_studio_server.pricing_v2.source import SourceError

            raise SourceError(failure)

    admitter = admission.local_admitter(studio, source=Down())
    answer = admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", WORKFLOW)
    admission.process_pending(studio, "lab", admitter)
    waiting = admission.status(studio, "lab", "requester", answer["reference"])
    if failure == "refused":
        assert waiting["state"] == "refused"
        assert waiting["code"] == REQUEST_NOT_AVAILABLE
        assert waiting["message"] == admission.NOT_AVAILABLE_MESSAGE
        return
    assert waiting["state"] == "being_admitted"
    expired = datetime.fromisoformat(studio.clock()) + timedelta(days=1)
    studio.clock = lambda: expired.isoformat()
    admission.process_pending(studio, "lab", admitter)
    status = admission.status(studio, "lab", "requester", answer["reference"])
    assert status["state"] == "refused"
    assert status["code"] == "source_wait_expired"


def test_outcomes_are_the_shared_types(studio):
    admitter = admission.local_admitter(studio)
    answer = admission.submit(studio, "lab", "requester", IN_SCOPE, "k1", WORKFLOW)
    pending = admission.pending(studio, "lab", answer["reference"])
    assert isinstance(admitter.admit(pending), Admitted)
    answer = admission.submit(studio, "lab", "requester", OUT_OF_SCOPE, "k2", WORKFLOW)
    assert isinstance(
        admitter.admit(admission.pending(studio, "lab", answer["reference"])), Refused
    )
