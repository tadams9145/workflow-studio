"""The pricing review version 2 worker: one owner per piece of work, the submitter's current
access before effects and at commit, and atomic persistence (lane 9B).

Each test is a bounded synthetic transaction on a local Studio: the corpus source, the pack's
own rules or the pinned guideline table, and the fixture people. Nothing is reached outside
the process. A "second worker" is simulated by doing, between one worker's steps, exactly what
another worker's claim or commit would do.
"""

from datetime import datetime, timedelta

import pytest
from workflow_studio_server import callers, demo_identities, scope_grants
from workflow_studio_server.contracts import Denied
from workflow_studio_server.interfaces.admission import Admitted, Refused
from workflow_studio_server.pricing_v2 import admission, fixture_source, pack, real
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import (
    WORKFLOW,
    active_release,
    pin_of,
    publish_unapproved,
)

CORPUS = build_corpus()
IN_SCOPE = CORPUS.cases[0].request.acr_id  # case 1, SYN-MERCURY
WITH_DOCUMENT = CORPUS.cases[27].request.acr_id  # case 28, SYN-MERCURY, one attachment


@pytest.fixture
def stand_in(monkeypatch):
    return active_release(monkeypatch)


@pytest.fixture
def studio(tmp_path, stand_in):
    service = Studio(tmp_path / "worker.sqlite")
    demo_identities.seed_demo(service, "lab")
    admission.seed_local_scopes(service, "lab")
    yield service
    service.close()


class CountingSource(fixture_source.CorpusPricingSource):
    """The corpus source, counting its reads: a read is the worker's first effect."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reads = 0

    def read(self, operation, **params):
        self.reads += 1
        return super().read(operation, **params)


def _send(studio, request_id=IN_SCOPE, key="k1", submitter="requester"):
    return admission.submit(studio, "lab", submitter, request_id, key, WORKFLOW)["reference"]


def _state(studio, reference):
    return studio.get(admission.PENDING, reference, "lab")["state"]


def _runs(studio):
    return list(studio.items(admission.RUNS, "lab"))


def _later(studio, monkeypatch, seconds):
    moment = datetime.fromisoformat(studio.clock()) + timedelta(seconds=seconds)
    monkeypatch.setattr(studio, "clock", lambda: moment.isoformat())


def _block(studio, subject):
    callers.change_block(studio, "lab", "release-owner", subject, True)


def _between_review_and_commit(monkeypatch, admitter, action):
    """Run ``action`` once, after the worker has read and reviewed, before it commits."""
    review = admitter._review
    pending = [action]

    def reviewed(team, run):
        done = review(team, run)
        if pending:
            pending.pop()()
        return done

    monkeypatch.setattr(admitter, "_review", reviewed)


# Admission.


def test_the_run_its_index_its_pin_and_the_outcome_commit_together(studio, monkeypatch):
    admitter = admission.local_admitter(studio)
    reference = _send(studio)
    put = studio.put

    def failing_put(kind, key, team, body, *args, **kwargs):
        if kind == admission.PENDING and body.get("state") == "admitted":
            raise RuntimeError("synthetic failure inside the commit")
        return put(kind, key, team, body, *args, **kwargs)

    monkeypatch.setattr(studio, "put", failing_put)
    with pytest.raises(RuntimeError):
        admission.process_pending(studio, "lab", admitter)
    monkeypatch.setattr(studio, "put", put)
    # Nothing of the half-made admission remains: no run, no index, no pin.
    assert _state(studio, reference) == "being_admitted"
    assert _runs(studio) == []
    assert list(studio.items(admission.RECORDS, "lab")) == []
    assert list(studio.items(admission.PINS, "lab")) == []
    # The retry admits it once.
    admission.process_pending(studio, "lab", admitter)
    assert _state(studio, reference) == "admitted"
    assert [run["status"] for run in _runs(studio)] == ["in_review"]


def test_an_admitted_run_with_a_document_has_its_pin_from_the_same_commit(studio, monkeypatch):
    admitter = admission.local_admitter(studio)
    _send(studio, WITH_DOCUMENT)
    admission.process_pending(studio, "lab", admitter)
    (run,) = _runs(studio)
    assert run["status"] == "in_review"
    pin = studio.get(admission.PINS, run["id"], "lab")
    assert pin["run_id"] == run["id"] and pin["files"]
    # Never the intermediate queued state: the run is written once, reviewed.
    assert "queued" not in {r["status"] for r in _runs(studio)}


def test_a_request_another_worker_owns_is_left_to_it_until_its_claim_lapses(studio, monkeypatch):
    admitter = admission.local_admitter(studio)
    reference = _send(studio)
    other = admission._claim(studio, "lab", f"admission:{reference}", lambda: True)
    assert other == 1
    assert admission.process_pending(studio, "lab", admitter) == 0
    with pytest.raises(Denied) as busy:
        admitter.admit(admission.pending(studio, "lab", reference))
    assert busy.value.code == admission.IN_PROGRESS
    assert _state(studio, reference) == "being_admitted" and _runs(studio) == []
    # A claim not released in time belongs to a worker that stopped; it is taken over once.
    _later(studio, monkeypatch, admission.CLAIM_SECONDS + 1)
    assert admission.process_pending(studio, "lab", admitter) == 1
    assert _state(studio, reference) == "admitted" and len(_runs(studio)) == 1


def test_a_worker_whose_claim_was_taken_over_cannot_commit(studio, monkeypatch):
    admitter = admission.local_admitter(studio)
    reference = _send(studio)
    key = f"admission:{reference}"

    def taken_over():
        _later(studio, monkeypatch, admission.CLAIM_SECONDS + 1)
        assert admission._claim(studio, "lab", key, lambda: True) == 2

    _between_review_and_commit(monkeypatch, admitter, taken_over)
    with pytest.raises(Denied) as fenced:
        admitter.admit(admission.pending(studio, "lab", reference))
    assert fenced.value.code == admission.IN_PROGRESS
    assert _state(studio, reference) == "being_admitted" and _runs(studio) == []


def test_two_sends_of_one_record_racing_make_one_run(studio, monkeypatch):
    admitter = admission.local_admitter(studio)
    first, second = _send(studio, key="k1"), _send(studio, key="k2")

    # The second key can win only before the first reserves this business record.
    # After reservation it must wait. The durable-work tests cover that ordering.
    reads = admission.admission_reads

    def second_commits_first(*args, **kwargs):
        admitted = reads(*args, **kwargs)
        monkeypatch.setattr(admission, "admission_reads", reads)
        admitter.admit(admission.pending(studio, "lab", second))
        return admitted

    monkeypatch.setattr(admission, "admission_reads", second_commits_first)
    outcome = admitter.admit(admission.pending(studio, "lab", first))
    (run,) = _runs(studio)
    assert outcome == Admitted(run["id"], run["resubmission"], existing=True)
    recorded = {r: studio.get(admission.PENDING, r, "lab") for r in (first, second)}
    assert {(v["run_id"], v["existing"]) for v in recorded.values()} == {
        (run["id"], False),
        (run["id"], True),
    }


def test_a_submitter_blocked_after_sending_is_refused_before_any_source_read(studio):
    source = CountingSource()
    admitter = admission.local_admitter(studio, source=source)
    reference = _send(studio)
    _block(studio, "requester")
    admission.process_pending(studio, "lab", admitter)
    assert _state(studio, reference) == "refused"
    assert source.reads == 0 and _runs(studio) == []


def test_a_submitter_without_submit_after_sending_is_refused_before_any_source_read(studio):
    source = CountingSource()
    admitter = admission.local_admitter(studio, source=source)
    reference = _send(studio)
    record = studio.get("principal", "requester", "lab")
    studio.put(
        "principal",
        "requester",
        "lab",
        {**record, "permissions": [p for p in record["permissions"] if p != "submit"]},
    )
    admission.process_pending(studio, "lab", admitter)
    assert _state(studio, reference) == "refused"
    assert source.reads == 0 and _runs(studio) == []


@pytest.mark.parametrize("revoke", ["block", "scope"])
def test_access_revoked_during_review_refuses_at_commit_and_writes_no_run(
    studio, monkeypatch, revoke
):
    admitter = admission.local_admitter(studio)
    reference = _send(studio, WITH_DOCUMENT)

    def revoked():
        if revoke == "block":
            _block(studio, "requester")
        else:
            scope_grants.change(studio, "lab", "release-owner", pack.TYPE_ID, "requester", [])

    _between_review_and_commit(monkeypatch, admitter, revoked)
    assert admitter.admit(admission.pending(studio, "lab", reference)) == Refused()
    assert _state(studio, reference) == "refused"
    assert _runs(studio) == [] and list(studio.items(admission.PINS, "lab")) == []


def test_a_release_suspended_during_review_refuses_at_commit(studio, monkeypatch, stand_in):
    admitter = admission.local_admitter(studio)
    reference = _send(studio)
    _between_review_and_commit(monkeypatch, admitter, stand_in.suspend)
    assert admitter.admit(admission.pending(studio, "lab", reference)) == Refused()
    assert _runs(studio) == []


def test_a_repeated_admission_of_a_settled_request_changes_nothing(studio):
    admitter = admission.local_admitter(studio)
    reference = _send(studio)
    first = admitter.admit(admission.pending(studio, "lab", reference))
    before = studio.get(admission.PENDING, reference, "lab")
    assert admitter.admit(admission.pending(studio, "lab", reference)) == first
    assert studio.get(admission.PENDING, reference, "lab") == before
    assert len(_runs(studio)) == 1


# Held runs.


@pytest.fixture
def held(studio, monkeypatch):
    """A run held on its pinned, unapproved guideline table, then the table approved."""
    pin = publish_unapproved(studio, "lab")
    release = active_release(monkeypatch, pin_of(pin))
    admitter = admission.real_admitter(studio)
    reference = _send(studio, WITH_DOCUMENT)
    admission.process_pending(studio, "lab", admitter)
    run_id = studio.get(admission.PENDING, reference, "lab")["run_id"]
    run = studio.get(admission.RUNS, run_id, "lab")
    assert (run["status"], run["held_on"]) == ("held", "guideline_unapproved")
    assert studio.get(admission.PINS, run_id, "lab", required=False) is None
    real.approve_table(studio, "lab", "release-owner", pin)
    return admitter, run_id, release


def test_a_held_run_resumes_once_its_table_is_approved(studio, held):
    admitter, run_id, _ = held
    original = studio.get(admission.RUNS, run_id, "lab")
    # Older workers could save a pin while held, before there was a packet.
    studio.put(admission.PINS, run_id, "lab", admission._file_pin(original, [], None))
    assert admitter.retry_held("lab", run_id)
    run = studio.get(admission.RUNS, run_id, "lab")
    pin = studio.get(admission.PINS, run_id, "lab")
    assert run["status"] == "in_review" and pin["files"]
    assert pin["packet_digest"] == run["packet"]["digest"]
    # Nothing is held any more, so a second retry does nothing.
    assert not admitter.retry_held("lab", run_id)


def test_a_queued_run_from_an_older_worker_resumes_on_the_same_reference(studio, held):
    admitter, run_id, _ = held
    run = studio.get(admission.RUNS, run_id, "lab")
    studio.put(admission.RUNS, run_id, "lab", {**run, "status": "queued"})
    assert admission.process_pending(studio, "lab", admitter) == 0
    assert [row["id"] for row in _runs(studio)] == [run_id]
    assert studio.get(admission.RUNS, run_id, "lab")["status"] == "in_review"


def test_a_held_retry_has_one_owner(studio, held, monkeypatch):
    admitter, run_id, _ = held
    reviews = []
    review = admitter._review

    def counted(team, run):
        reviews.append(run["id"])
        # A second worker meets the first one's live claim and does nothing.
        assert not admitter.retry_held(team, run["id"])
        return review(team, run)

    monkeypatch.setattr(admitter, "_review", counted)
    assert admitter.retry_held("lab", run_id)
    assert reviews == [run_id]


def test_a_held_retry_never_overwrites_a_later_state(studio, held, monkeypatch):
    admitter, run_id, _ = held
    later = {**studio.get(admission.RUNS, run_id, "lab"), "status": "expired"}

    def moved_on():
        studio.put(admission.RUNS, run_id, "lab", later)

    _between_review_and_commit(monkeypatch, admitter, moved_on)
    assert not admitter.retry_held("lab", run_id)
    assert studio.get(admission.RUNS, run_id, "lab") == later


@pytest.mark.parametrize("revoke", ["block", "scope", "release"])
def test_a_held_run_whose_access_is_revoked_is_not_run_again(studio, held, monkeypatch, revoke):
    admitter, run_id, release = held
    before = studio.get(admission.RUNS, run_id, "lab")
    if revoke == "block":
        _block(studio, "requester")
    elif revoke == "scope":
        scope_grants.change(studio, "lab", "release-owner", pack.TYPE_ID, "requester", [])
    else:
        release.suspend()
    reviewed = []
    monkeypatch.setattr(admitter, "_review", lambda team, run: reviewed.append(run))
    admission.process_pending(studio, "lab", admitter)
    assert reviewed == []
    assert studio.get(admission.RUNS, run_id, "lab") == before


def test_a_held_run_whose_submitter_is_blocked_during_review_is_not_committed(
    studio, held, monkeypatch
):
    admitter, run_id, _ = held
    before = studio.get(admission.RUNS, run_id, "lab")
    _between_review_and_commit(monkeypatch, admitter, lambda: _block(studio, "requester"))
    assert not admitter.retry_held("lab", run_id)
    assert studio.get(admission.RUNS, run_id, "lab") == before
    # Unblocked, the same run resumes: holding is not a refusal.
    callers.change_block(studio, "lab", "release-owner", "requester", False)
    monkeypatch.undo()
    active_release(monkeypatch, before["release"]["guideline"])
    assert admitter.retry_held("lab", run_id)
    assert studio.get(admission.RUNS, run_id, "lab")["status"] == "in_review"
