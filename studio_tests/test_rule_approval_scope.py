"""Rule approvals are read only where a rule block needs them, and named when withdrawn."""

from contextlib import closing

from workflow_studio_server import custom_logic

from studio_tests import sample_type
from studio_tests import test_certified_journey as journey
from studio_tests import test_pricing_runtime as pricing_runtime
from studio_tests.certified_support import INPUTS
from studio_tests.test_certified_journey import (
    _withdraw_rule_approval,
)

# The journey's workspace, with every demo role signed in over HTTP.
open_lab = journey.open_lab
lab = journey.lab


def test_a_pricing_admission_and_its_worker_never_read_rule_approvals(tmp_path, monkeypatch):
    service, release = pricing_runtime._studio(tmp_path)
    with closing(service):

        def scanned(*_):
            raise AssertionError("The pricing review has no rule block.")

        monkeypatch.setattr(custom_logic, "approved_rules", scanned)
        run = pricing_runtime._submit(service, release)
        assert run["status"] == "awaiting_review", run["reason"]


def test_a_ticket_admission_still_reads_rule_approvals(lab, monkeypatch):
    release = lab.active(sample_type.pinned_document())
    read: list[str] = []
    original = custom_logic.approved_rules

    def counted(service, team):
        read.append(team)
        return original(service, team)

    monkeypatch.setattr(custom_logic, "approved_rules", counted)
    assert lab.submit(release["id"], INPUTS, "ticket-scan-01").status_code == 202
    assert read


def test_a_worker_that_finds_a_rule_approval_withdrawn_names_it(lab):
    release = lab.active(sample_type.pinned_document())
    submitted = lab.submit(release["id"], INPUTS, "ticket-worker-01")
    assert submitted.status_code == 202, submitted.text
    _withdraw_rule_approval(lab)
    lab.work()
    run = lab.run(submitted.json()["id"])
    assert run["status"] == "blocked" and run["reason"]["code"] == "rule_unapproved"
