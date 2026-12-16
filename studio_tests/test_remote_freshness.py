"""Source freshness with the broker as a service (06-SPECS.md 4.1 and 9; lane 7D).

The normal pricing review and decision run against the broker service, served in-process with
lane 7C's validator and synthetic signed tokens. The step's snapshot is the broker's own answer
to its read. At the decision the source is read again through the broker's one route, with the
receipt's own inputs, and must hold the same version and kind of data. Nothing local stands for
the source: a studio-side fixture record never approves a remote-source decision.
"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_server import fixtures, freshness
from workflow_studio_server.api import create_app
from workflow_studio_server.broker import service as broker_service
from workflow_studio_server.broker.adapters import FixtureSource, SourceReply, Unreachable
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.gateway import Response
from workflow_studio_server.broker.remote import RemoteBroker
from workflow_studio_server.broker.table import shipped_table
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal, publish_active
from studio_tests.test_broker_service import GOOD, RULE, verify
from studio_tests.test_reviews import ACCESS, REVIEWER, request, workflow


class Moving(FixtureSource):
    """The synthetic source at the service, whose version a test can move on."""

    version_tag = ""
    down = False

    def read(self, operation, inputs):
        if self.down:
            raise Unreachable(False)
        reply = super().read(operation, inputs)
        return SourceReply(reply.output, reply.version + self.version_tag)


@contextmanager
def remote_studio(tmp_path, clock=None):
    """The review workflow of `test_reviews` through the normal API, on the broker service."""
    source = Moving()
    broker = Broker(
        model=ScriptedAdapter(),
        table=shipped_table(workspace_operations=False),
        sources={"fixture": source},
        **({"clock": clock} if clock else {}),
    )
    service_app = broker_service.create_broker_app(broker, broker_service.CallerGuard(RULE, verify))
    with TestClient(service_app) as client:

        def send(url, headers, body, seconds):
            answer = client.post(urlsplit(url).path, content=body, headers=dict(headers))
            return Response(answer.status_code, answer.content)

        studio = Studio(
            tmp_path / "remote.sqlite",
            broker_factory=lambda state: RemoteBroker(
                "https://broker.invalid", RULE.audience, lambda a: GOOD, transport=send
            ),
        )
        try:
            assert studio.broker_client.remote
            with TestClient(create_app(studio, fixture_access=ACCESS)) as http:
                enroll_test_principal(http)
                sdk = Client(http)
                spec = workflow()
                sdk.save(spec, 0)
                release = publish_active(sdk, spec.id, 1)
                yield studio, sdk, release["id"], broker, source
        finally:
            studio.close()


def _waiting(studio, sdk, release):
    run = sdk.submit_run(release, {"case_id": "CASE-1042"}, "remote-review-001")
    assert studio.work_next()
    run = sdk.get_run(run.id)
    assert run.status == "awaiting_review", run
    return run, sdk.get_review(run.approval.review_id)


def _freshness_reads(broker):
    return [line for line in broker.log.lines if line["binding"]["step_id"].endswith(".freshness")]


def test_a_decision_reads_the_source_again_through_the_broker(tmp_path):
    with remote_studio(tmp_path) as (studio, sdk, release, broker, _):
        run, packet = _waiting(studio, sdk, release)
        pinned = [
            studio.get("receipt_source", r, "lab", required=False) for r in run.receipts.values()
        ]
        pinned = [row for row in pinned if row]
        assert pinned and {row["data"] for row in pinned} == {"synthetic"}
        before = len(_freshness_reads(broker))
        sdk.sign_in_fixture(REVIEWER)
        decided = sdk.decide_review(packet.packet.id, request(packet))
        assert decided.decision.decision == "approve"
        reads = _freshness_reads(broker)[before:]
        assert reads and {line["status"] for line in reads} == {"ok"}
        assert studio.work_next()
        assert sdk.get_run(run.id).status == "completed"


def test_a_source_that_moved_on_at_the_broker_supersedes_the_decision(tmp_path):
    with remote_studio(tmp_path) as (studio, sdk, release, _, source):
        run, packet = _waiting(studio, sdk, release)
        source.version_tag = "-moved"
        sdk.sign_in_fixture(REVIEWER)
        with pytest.raises(StudioRequestError) as refused:
            sdk.decide_review(packet.packet.id, request(packet))
        assert refused.value.code == "review_superseded"


def test_a_broker_that_cannot_confirm_the_source_refuses_and_no_local_fixture_stands_in(
    tmp_path,
):
    with remote_studio(tmp_path) as (studio, sdk, release, _, source):
        run, packet = _waiting(studio, sdk, release)
        # The studio still holds its own record of the synthetic fixture; it is not consulted.
        case = next(o for o in fixtures.operations() if o.id == "case.lookup.v1")
        assert studio.get("fixture_source", case.id, "lab", required=False) is not None
        assert studio.broker.source_version("lab", case) is None
        source.down = True
        sdk.sign_in_fixture(REVIEWER)
        with pytest.raises(StudioRequestError) as refused:
            sdk.decide_review(packet.packet.id, request(packet))
        assert refused.value.code == "review_source_unverified"


def test_remote_evidence_ages_from_the_brokers_read(tmp_path):
    read_at = datetime(2026, 1, 1, 9, 0, tzinfo=UTC).isoformat()
    with remote_studio(tmp_path, clock=lambda: read_at) as (studio, sdk, release, _, _s):
        run = sdk.submit_run(release, {"case_id": "CASE-1042"}, "remote-stale-001")
        assert studio.work_next()
        # The broker read the source long ago: the review step refuses to put stale evidence
        # before a reviewer, whatever the studio holds locally.
        stale = sdk.get_run(run.id)
        assert stale.status == "blocked" and stale.reason.code == "review_evidence_stale"


# --- the worker reads stale evidence again through the broker (BU-11, AR-25; lane 9D's job) ---


class Clock:
    """One clock for the studio and the broker service, moved by the test; nothing sleeps."""

    def __init__(self) -> None:
        self.moment = datetime.now(UTC)

    def __call__(self) -> str:
        return self.moment.isoformat()


@contextmanager
def aged(tmp_path):
    clock = Clock()
    with remote_studio(tmp_path, clock=clock) as (studio, sdk, release, broker, source):
        studio.clock = clock
        # Evidence may be 30 minutes old; the review stays open for an hour.
        studio.review_policy = freshness.Policy(
            expires_after_seconds=3600, evidence_max_age_seconds=1800
        )
        run, packet = _waiting(studio, sdk, release)
        before = {
            rid: studio.get("receipt_source", rid, "lab", required=False)
            for rid in run.receipts.values()
        }
        before = {rid: row for rid, row in before.items() if row}
        # Fifty minutes on: past the evidence limit, inside the review window.
        clock.moment += timedelta(minutes=50)
        yield studio, sdk, broker, source, clock, run, packet, before


def test_the_pin_keeps_the_source_time_apart_from_the_brokers_observation(tmp_path):
    with remote_studio(tmp_path) as (studio, sdk, release, _, _s):
        run, _ = _waiting(studio, sdk, release)
        rows = [
            studio.get("receipt_source", r, "lab", required=False) for r in run.receipts.values()
        ]
        rows = [row for row in rows if row]
        # The shared answer names no as-of time of the source's own: what is established is the
        # version and data mark, and when the broker observed them. Evidence ages from that.
        assert rows and all(row["source_as_of"] is None for row in rows)
        assert {row["as_of_basis"] for row in rows} == {"broker_observation"}
        assert all(row["as_of"] == row["observed_at"] for row in rows)


def test_an_unchanged_source_read_again_in_the_worker_keeps_the_receipts(tmp_path):
    with aged(tmp_path) as (studio, sdk, broker, _, clock, run, packet, before):
        assert studio.work_next() is not None
        after = {rid: studio.get("receipt_source", rid, "lab") for rid in before}
        assert all(after[rid]["as_of"] == clock() for rid in before)  # read again just now
        assert all(after[rid]["version"] == before[rid]["version"] for rid in before)
        current = sdk.get_run(run.id)
        assert current.status == "awaiting_review" and current.receipts == run.receipts
        sdk.sign_in_fixture(REVIEWER)
        assert sdk.decide_review(packet.packet.id, request(packet)).decision.decision == "approve"
        assert studio.work_next()
        assert sdk.get_run(run.id).status == "completed"


def test_changed_evidence_supersedes_the_packet_and_the_request_runs_again(tmp_path):
    with aged(tmp_path) as (studio, sdk, broker, source, clock, run, packet, before):
        source.version_tag = "-moved"
        studio.work_next()
        old = sdk.get_run(run.id)
        assert old.status == "blocked" and old.reason.code == "review_superseded"
        sdk.sign_in_fixture(REVIEWER)
        with pytest.raises(StudioRequestError):
            sdk.decide_review(packet.packet.id, request(packet))
        assert old.result is None
        successor = studio.get("run", run.id, "lab")["_superseded_by"]
        while studio.work_next():
            pass
        again = sdk.get_run(successor)
        assert again.status == "awaiting_review"
        assert again.receipts != run.receipts
        moved = studio.get("run", successor, "lab")["_continues"]["sources"]
        assert moved and all(m["after"].endswith("-moved") for m in moved)


@pytest.mark.parametrize("fault", ["unavailable", "still_old"])
def test_unconfirmed_or_still_stale_evidence_keeps_the_decision_refused(tmp_path, fault):
    with aged(tmp_path) as (studio, sdk, broker, source, clock, run, packet, before):
        if fault == "unavailable":
            source.down = True
        else:
            # The broker's own clock is stuck: it confirms the version, at an old time.
            broker._clock = lambda: (clock.moment - timedelta(minutes=40)).isoformat()
        studio.work_next()
        after = {rid: studio.get("receipt_source", rid, "lab") for rid in before}
        assert all(
            datetime.fromisoformat(after[rid]["as_of"]) <= clock.moment - timedelta(minutes=31)
            for rid in before
        )
        sdk.sign_in_fixture(REVIEWER)
        with pytest.raises(StudioRequestError) as refused:
            sdk.decide_review(packet.packet.id, request(packet))
        expected = "review_source_unverified" if fault == "unavailable" else "review_evidence_stale"
        assert refused.value.code == expected
        assert studio.work_next() in (True, False)
        current = sdk.get_run(run.id)
        assert current.status == "awaiting_review" and current.result is None
