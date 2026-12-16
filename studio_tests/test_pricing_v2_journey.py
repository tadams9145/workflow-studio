"""An unseeded version 2 journey on lane 9A's source, lane 9I's attachments and a 9C table.

Nothing is bound by hand: the rule owner publishes the table, the run is held until a release
owner approves it, and admission binds the attachment manifest and extracts by itself. Then an
entitled reviewer downloads a pinned file and the read is recorded.
"""

import hashlib
from contextlib import ExitStack

import pytest
from workflow_studio_server import demo_identities
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied
from workflow_studio_server.pricing_v2 import admission, real
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import (
    WORKFLOW,
    active_release,
    installed_table,
    pin_of,
    publish_unapproved,
)
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"
WITH_DOCUMENT = CORPUS.cases[11].request  # case 12: one reference note, eligible
PRICE_DIFFERS = CORPUS.cases[27].request  # case 28: the document proposes 162.00


@pytest.fixture
def journey(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-journey.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        yield studio, login, monkeypatch


def _submit(client, request_id, key):
    posted = client.post(
        f"{ROOT}/requests", json={"workflow_id": WORKFLOW, "request_id": request_id, "key": key}
    )
    assert posted.status_code == 202, posted.text
    return client.get(f"{ROOT}/requests/{posted.json()['reference']}").json()


def test_a_run_waits_for_its_pinned_table_to_be_approved_and_then_names_it(journey):
    studio, login, monkeypatch = journey
    requester, reviewer = login("requester"), login("reviewer")
    # The table's owner publishes a new version; the release pins it before it is approved.
    pin = publish_unapproved(studio, "lab")
    active_release(monkeypatch, pin_of(pin))
    held = _submit(requester, WITH_DOCUMENT.acr_id, "before-approval")
    assert requester.get(f"{ROOT}/runs/{held['run_id']}").json()["status"] == "held"
    run = studio.get(admission.RUNS, held["run_id"], "lab")
    assert (run["status"], run["held_on"]) == ("held", "guideline_unapproved")
    assert reviewer.get(f"{ROOT}/runs/{held['run_id']}/packet").status_code == 409
    studio.grant("lab", "developer", "approve_tool", actor="grant_admin")
    with pytest.raises(Denied) as same_person:
        real.approve_table(studio, "lab", "developer", pin)
    assert same_person.value.code == "independent_approver_required"

    real.approve_table(studio, "lab", "release-owner", pin)
    admission.process_pending(studio, "lab", admission.real_admitter(studio))
    run = studio.get(admission.RUNS, held["run_id"], "lab")
    assert run["status"] == "in_review"
    assert run["release"]["guideline"] == pin_of(pin)
    packet = reviewer.get(f"{ROOT}/runs/{held['run_id']}/packet").json()
    assert packet["route"]["id"] == "standard-review"
    assert all(
        f["rule_version"].startswith(f"{pin.id}@{pin.version}/")
        or f["rule_version"].startswith("pricing-guideline/")
        for f in packet["findings"]
    )


def test_admission_binds_the_manifest_and_an_entitled_reviewer_downloads(journey):
    studio, login, monkeypatch = journey
    active_release(monkeypatch, pin_of(installed_table()))
    requester, reviewer, analyst, developer = (
        login(s) for s in ("requester", "reviewer", "analyst", "developer")
    )
    status = _submit(requester, PRICE_DIFFERS.acr_id, "doc-1")
    run_id = status["run_id"]

    packet = reviewer.get(f"{ROOT}/runs/{run_id}/packet").json()
    assert packet["route"]["id"] == "return-to-preparer"
    differs = [row for row in packet["comparison"] if row["status"] == "differs"]
    assert differs and differs[0]["extracted"][0]["price"] == "162.00"
    assert differs[0]["extracted"][0]["label"] == "AI-proposed"
    assert differs[0]["extracted"][0]["where"]["line"] == 3

    files = reviewer.get(f"{ROOT}/runs/{run_id}/attachments").json()
    assert [f["attachment_id"] for f in files] == [
        a.artifact_ref for a in PRICE_DIFFERS.attachments
    ]
    assert files[0]["bytes_digest"] is not None  # bound at admission, by the extraction

    url = f"{ROOT}/runs/{run_id}/attachments/{files[0]['attachment_id']}"
    before = len(admission.content_reads(studio, "lab", run_id))
    got = reviewer.get(url)
    assert got.status_code == 200
    assert hashlib.sha256(got.content).hexdigest() == files[0]["bytes_digest"]
    assert got.headers["cache-control"] == "no-store"
    assert got.headers["content-disposition"].startswith("attachment;")
    reads = admission.content_reads(studio, "lab", run_id)
    assert len(reads) == before + 1 and reads[-1]["content"] == "attachment"
    assert reads[-1]["reader"] == "reviewer"

    for outsider in (analyst, developer):
        refused = outsider.get(url)
        assert refused.status_code == 403 and refused.json()["code"] == "content_not_permitted"
    assert len(admission.content_reads(studio, "lab", run_id)) == before + 1
    missing = reviewer.get(f"{ROOT}/runs/{run_id}/attachments/doc-not-pinned")
    assert missing.status_code == 404
