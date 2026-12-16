"""Native attachment reads and model dispatch across source and ownership changes."""

from contextlib import nullcontext
from datetime import timedelta
from hashlib import sha256
from threading import Event

import pytest
from workflow_studio_server import callers, freshness
from workflow_studio_server.broker.attachment_parser import Segment
from workflow_studio_server.broker.attachments import AttachmentBroker, ScriptedAttachmentModel
from workflow_studio_server.contracts import Denied
from workflow_studio_server.pricing_v2 import admission, real, scheduling, source
from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker
from workflow_studio_server.pricing_v2.pipeline import Calls, read_snapshot, run_review

from studio_tests.pricing_v2_stand_in import WORKFLOW
from studio_tests.test_pricing_durable_work import PERSON, TEAM, later, record
from studio_tests.test_pricing_durable_work import release as release
from studio_tests.test_pricing_durable_work import studio as studio
from studio_tests.test_pricing_v2_remote import WITH_DOCUMENT


class Model(ScriptedAttachmentModel):
    calls = 0

    def invoke(self, operation_id, inputs):
        self.calls += 1
        return super().invoke(operation_id, inputs)


def _broker(studio):
    def parse(data, media_type, remaining):
        assert media_type == "text/plain"
        return [Segment(line, line=i) for i, line in enumerate(data.decode().splitlines(), 1)]

    return AttachmentBroker(real.mock_source(clock=lambda: studio.clock()), Model(), parser=parse)


def _submit(s, broker):
    ref = admission.submit(s, TEAM, PERSON, WITH_DOCUMENT, "native", WORKFLOW)["reference"]
    admission.process_pending(s, TEAM, admission.real_admitter(s, broker=broker))
    return record(s, ref)


@pytest.mark.parametrize("missing_on_reread", [False, True])
def test_optional_digest_is_pinned_to_the_bytes_actually_read(studio, missing_on_reread):
    broker = _broker(studio)
    read = broker.source.read
    manifests = []
    documents = []

    def omit_digest(operation, **params):
        answer = read(operation, **params)
        if operation == source.ATTACHMENTS:
            if not manifests or missing_on_reread:
                answer.data[0].pop("bytes_digest")
            manifests.append(answer.data)
        elif operation == source.ATTACHMENT:
            documents.append(answer.data)
        return answer

    broker.source.read = omit_digest
    saved = _submit(studio, broker)
    assert saved["state"] == "admitted"
    assert len(manifests) == 2
    assert broker.model.calls == len(documents) == 1
    run = studio.get(admission.RUNS, saved["run_id"], TEAM)
    pin = studio.get(admission.PINS, run["id"], TEAM)
    assert pin["files"][0]["bytes_digest"] == sha256(documents[0]).hexdigest()
    assert run["packet"]["attachments"][0]["read"]
    assert admission._verified(run)


@pytest.mark.parametrize("wrong_digest", [False, True])
def test_missing_id_or_disagreeing_digest_still_prevents_a_download(studio, wrong_digest):
    broker = _broker(studio)
    (info,), _ = broker.manifest(WITH_DOCUMENT)
    pins = {info.attachment_id: "0" * 64} if wrong_digest else {}
    read = broker.source.read

    def manifest_only(operation, **params):
        assert operation == source.ATTACHMENTS
        return read(operation, **params)

    broker.source.read = manifest_only
    result = broker.extract(WITH_DOCUMENT, pinned=pins)
    assert result.files[0].reason == "source_changed"
    assert broker.model.calls == 0


@pytest.mark.parametrize("boundary", ["manifest", "file"])
@pytest.mark.parametrize("interruption", ["expired", "blocked"])
def test_direct_dispatch_revalidates_after_manifest_and_file_io(studio, boundary, interruption):
    studio.review_policy = freshness.Policy(expires_after_seconds=60)
    broker = _broker(studio)
    read = broker.source.read
    observed = []

    def interrupt(operation, **params):
        result = read(operation, **params)
        observed.append(operation)
        if (
            boundary == "manifest"
            and operation == source.ATTACHMENTS
            and observed.count(operation) == 2
        ) or (boundary == "file" and operation == source.ATTACHMENT):
            if interruption == "blocked":
                callers.change_block(studio, TEAM, "release-owner", PERSON, True)
            else:
                later(studio, 60)
        return result

    broker.source.read = interrupt
    saved = _submit(studio, broker)
    assert observed.count(source.ATTACHMENTS) == 2
    assert observed.count(source.ATTACHMENT) == int(boundary == "file")
    assert broker.model.calls == 0
    assert saved["state"] == "refused"
    assert not studio.items(admission.RUNS, TEAM)
    assert not studio.items(admission.PINS, TEAM)


def test_stale_evidence_mid_download_defers_the_model_until_revalidation(studio):
    studio.review_policy = freshness.Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
    broker = _broker(studio)
    read = broker.source.read
    observed = []

    def age_snapshot(operation, **params):
        answer = read(operation, **params)
        observed.append(operation)
        if operation == source.ATTACHMENT and observed.count(operation) == 1:
            later(studio, 61)
        return answer

    broker.source.read = age_snapshot
    saved = _submit(studio, broker)
    assert saved["state"] == "being_admitted"
    job = studio.get(scheduling.JOBS, "admission:" + saved["reference"], TEAM)
    assert job["waiting"] == "source" and job["reservation"]
    assert (
        scheduling.now(studio)
        < scheduling.instant(job["not_before"])
        < scheduling.instant(job["deadline"])
    )
    assert broker.model.calls == 0
    assert not studio.items(admission.RUNS, TEAM)
    worker = admission.real_admitter(studio, broker=broker)
    before = list(observed)
    admission.process_pending(studio, TEAM, worker)
    assert observed == before
    later(studio, 121)
    admission.process_pending(studio, TEAM, worker)
    assert broker.model.calls == 1
    done = record(studio, saved["reference"])
    assert done["state"] == "admitted" and done["run_id"] == job["run_id"]
    assert admission._verified(studio.get(admission.RUNS, done["run_id"], TEAM))


@pytest.mark.parametrize("expiry", ["before_extract", "during_file"])
@pytest.mark.parametrize("lease", ["bound", "context"])
def test_direct_extraction_honors_active_lease_even_without_a_journal(studio, expiry, lease):
    broker = _broker(studio)
    calls = Calls(InProcessPricingBroker(broker.source), TEAM, "probe", "real")
    snapshot = read_snapshot(calls, WITH_DOCUMENT, None)
    key = "held:probe"
    now = scheduling.now(studio)
    scheduling.enqueue(studio, TEAM, key, now, deadline=(now + timedelta(seconds=60)).isoformat())
    epoch = scheduling.claim(studio, TEAM, key, lambda: True)
    assert epoch is not None
    read = broker.source.read
    observed = []

    def expire(operation, **params):
        observed.append(operation)
        result = read(operation, **params)
        if operation == source.ATTACHMENT:
            later(studio, 60)
        return result

    broker.source.read = expire
    if lease == "bound":
        execution = scheduling.Execution(studio, TEAM, key, epoch, Event())
        calls.broker = scheduling.LeasedBroker(calls.broker, execution)
        scope = nullcontext()
    else:
        scope = scheduling.executing(studio, TEAM, key, epoch)
    with scope:
        if expiry == "before_extract":
            later(studio, 60)
        with pytest.raises(Denied) as refused:
            run_review(
                calls,
                WITH_DOCUMENT,
                snapshot=snapshot,
                extractor=real.extractor(broker),
                summarise=False,
            )
        assert refused.value.code == scheduling.IN_PROGRESS
    assert observed == (
        [] if expiry == "before_extract" else [source.ATTACHMENTS, source.ATTACHMENT]
    )
    assert broker.model.calls == 0
