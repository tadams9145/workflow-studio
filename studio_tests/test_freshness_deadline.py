"""One monotonic deadline spans a generic review's entire remote confirmation."""

import json

import pytest
from workflow_studio_server import freshness, reviews
from workflow_studio_server.broker import remote
from workflow_studio_server.contracts import Denied

from studio_tests.test_remote_freshness import _waiting, aged, remote_studio
from studio_tests.test_reviews import request


class Probe:
    """Run the real broker client and transport stack against the in-process test service."""

    def __init__(self, studio, monkeypatch, *, preparation=0.0, token_wait=0.0, read_wait=0.0):
        self.elapsed = 0.0
        self.tokens = []
        self.limits = []
        self.transports = []
        inputs = studio.step_inputs
        token = studio.broker._token
        send = studio.broker._transport

        def prepare(*args):
            self.elapsed += preparation
            return inputs(*args)

        def authorize(audience, *, seconds):
            self.tokens.append(seconds)
            self.elapsed += token_wait
            return token(audience)

        def transport(url, headers, body, seconds):
            self.limits.append(json.loads(body)["limits"]["seconds"])
            self.transports.append(seconds)
            self.elapsed += min(read_wait, seconds)
            # Return a valid answer even at the exact deadline. It must be discarded.
            return send(url, headers, body, seconds)

        monkeypatch.setattr(freshness, "monotonic", lambda: self.elapsed)
        monkeypatch.setattr(remote, "monotonic", lambda: self.elapsed)
        monkeypatch.setattr(studio, "step_inputs", prepare)
        monkeypatch.setattr(studio.broker, "_token", authorize)
        monkeypatch.setattr(studio.broker, "_transport", transport)


def test_worker_gives_the_second_read_only_the_remaining_time_and_keeps_both_pins(
    tmp_path, monkeypatch
):
    with aged(tmp_path) as (s, _, _, _, _, run, _, before):
        probe = Probe(s, monkeypatch, read_wait=19.9)
        s.work_next()
        assert probe.transports == pytest.approx([20, 0.1])
        assert probe.limits == pytest.approx([20, 0.1])
        assert probe.elapsed == pytest.approx(20)
        assert {key: s.get("receipt_source", key, "lab") for key in before} == before
        assert s.get("run", run.id, "lab")["_refresh_retries"] == 1


def test_confirmation_budget_includes_rebuilding_inputs_and_obtaining_each_token(
    tmp_path, monkeypatch
):
    with remote_studio(tmp_path) as (s, sdk, release, _, _):
        run, _ = _waiting(s, sdk, release)
        with s.lock:
            snapshot = freshness.capture(s, "lab", run.id)
        probe = Probe(s, monkeypatch, preparation=1, token_wait=0.25, read_wait=8)
        confirmation = freshness.reread(s, snapshot)
        assert probe.tokens == pytest.approx([19, 9.75])
        assert probe.limits == pytest.approx([19, 9.75])
        assert probe.transports == pytest.approx([18.75, 9.5])
        assert probe.elapsed == pytest.approx(18.5)
        with s.lock:
            confirmation.validate(s)


def test_a_deadline_spent_preparing_the_first_read_causes_no_token_or_source_request(
    tmp_path, monkeypatch
):
    with remote_studio(tmp_path) as (s, sdk, release, _, _):
        run, packet = _waiting(s, sdk, release)
        probe = Probe(s, monkeypatch, preparation=20)
        with pytest.raises(Denied, match="review_source_unverified"):
            reviews.decide(s, "lab", "reviewer", packet.packet.id, request(packet))
        assert not probe.tokens and not probe.transports
        assert s.get("run", run.id, "lab")["status"] == "awaiting_review"
        assert reviews.record(s, "lab", packet.packet.id)["decision"] is None


def test_the_last_reply_at_the_deadline_cannot_supply_a_confirmation(tmp_path, monkeypatch):
    with remote_studio(tmp_path) as (s, sdk, release, _, _):
        run, _ = _waiting(s, sdk, release)
        with s.lock:
            snapshot = freshness.capture(s, "lab", run.id)
        probe = Probe(s, monkeypatch, read_wait=10)
        with pytest.raises(Denied, match="review_source_unverified"):
            freshness.reread(s, snapshot)
        assert probe.transports == pytest.approx([20, 10])
