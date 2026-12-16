"""Synthetic attachment access while an authorized download is in flight."""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256

import httpx
import pytest
from workflow_studio_server import (
    attachment_reviews,
    content_access,
    demo_identities,
    finance,
    pricing_demo,
)
from workflow_studio_server.api import create_app
from workflow_studio_server.broker.attachments import AttachmentBroker
from workflow_studio_server.broker.source_http import HttpContractSource
from workflow_studio_server.contracts import digest
from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.pricing_v2 import admission, real
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

ROOT = "/api/pricing-review/v2"
CORPUS = build_corpus()
DOCUMENT = CORPUS.cases[27].request
RESTRICTED = CORPUS.cases[35].request


class SyntheticFiles:
    def __init__(self):
        self.mock = SyntheticPricingSource()
        self.fetched = []
        self.after_fetch: Callable[[], None] = lambda: None
        self.classification_only = False
        self.source = HttpContractSource(
            "http://fixture.invalid", "synthetic", transport=httpx.MockTransport(self.respond)
        )

    def respond(self, request):
        answer = self.mock(request)
        if request.url.path == "/v1/attachment":
            self.fetched.append(request.url.params["edition"])
            self.after_fetch()
        if self.classification_only and request.url.path == "/v1/attachments":
            rows = [{**row, "restricted": False} for row in answer.json()]
            return httpx.Response(
                answer.status_code,
                json=rows,
                headers={
                    key: value for key, value in answer.headers.items() if key != "content-length"
                },
            )
        return answer


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "review.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        files = SyntheticFiles()
        monkeypatch.setattr(real, "mock_source", lambda **_: files.source)
        app = create_app(studio, attachment_broker=AttachmentBroker(files.source, None))

        def login(actor):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, actor)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        yield studio, files, app, login


def _v2_request(requester, document=DOCUMENT):
    response = requester.post(
        f"{ROOT}/requests",
        json={"workflow_id": WORKFLOW, "request_id": document.acr_id, "key": "document-run"},
    )
    assert response.status_code == 202, response.text
    state = requester.get(f"{ROOT}/requests/{response.json()['reference']}").json()
    assert state["state"] == "admitted", state
    return state["run_id"]


def _path(run_id, document=DOCUMENT):
    return f"{ROOT}/runs/{run_id}/attachments/{document.attachments[0].artifact_ref}"


def test_v2_downloads_manifest_pinned_bytes_with_no_extraction(workspace, monkeypatch):
    studio, source, _, login = workspace
    active_release(monkeypatch, pin_of(installed_table()), nodes=("check", "review", "save"))
    run_id = _v2_request(login("requester"))
    reviewer = login("reviewer")
    assert source.fetched == []
    files = reviewer.get(f"{ROOT}/runs/{run_id}/attachments").json()
    expected = source.mock.attachments[DOCUMENT.attachments[0].artifact_ref]
    assert files[0]["bytes_digest"] == sha256(expected.normalized_text.encode()).hexdigest()
    result = reviewer.get(_path(run_id))
    assert result.status_code == 200, result.text
    assert result.content == expected.normalized_text.encode()
    assert source.fetched == [DOCUMENT.edition]
    reads = content_access.reads_of(studio, "lab", run_id)
    assert len(reads) == 1 and reads[0]["content"] == "attachment"
    assert expected.filename not in repr(reads)
    assert expected.filename not in repr(studio.get(admission.RUNS, run_id, "lab")["receipts"])


@pytest.mark.parametrize(
    "change,expected", [("pin", 409), ("packet", 409), ("session", 401), ("read_right", 403)]
)
def test_v2_rechecks_the_caller_and_pin_after_the_fetch(workspace, monkeypatch, change, expected):
    studio, source, app, login = workspace
    active_release(monkeypatch, pin_of(installed_table()))
    requester = login("requester")
    run_id = _v2_request(requester)
    reviewer = login("reviewer")
    client = requester if change == "read_right" else reviewer
    before = content_access.reads_of(studio, "lab", run_id)
    source.fetched.clear()

    def change_saved_state():
        if change == "pin":
            pin = studio.get(admission.PINS, run_id, "lab")
            replacement = {**pin["files"][0], "bytes_digest": sha256(b"new edition").hexdigest()}
            studio.put(admission.PINS, run_id, "lab", {**pin, "files": [replacement]})
        elif change == "packet":
            run = studio.get(admission.RUNS, run_id, "lab")
            body = {key: value for key, value in run["packet"].items() if key != "digest"}
            body["notes"] = ["The background worker refreshed this packet."]
            studio.put(
                admission.RUNS, run_id, "lab", {**run, "packet": {**body, "digest": digest(body)}}
            )
        elif change == "session":
            cookie = next(c for c in reviewer.cookies.jar if c.name == "studio_session")
            app.state.sessions.revoke(cookie.value)
        else:
            principal = studio.get("principal", "requester", "lab")
            studio.put("principal", "requester", "lab", {**principal, "permissions": ["submit"]})

    source.after_fetch = change_saved_state
    response = client.get(_path(run_id))
    assert response.status_code == expected, response.text
    assert response.headers["content-type"] == "application/json"
    assert source.fetched == [DOCUMENT.edition]
    assert content_access.reads_of(studio, "lab", run_id) == before


def test_v2_a_historical_file_without_a_hash_is_unavailable_before_fetch(workspace, monkeypatch):
    studio, source, _, login = workspace
    active_release(monkeypatch, pin_of(installed_table()))
    run_id = _v2_request(login("requester"))
    pin = studio.get(admission.PINS, run_id, "lab")
    studio.put(
        admission.PINS,
        run_id,
        "lab",
        {
            **pin,
            "files": [{**pin["files"][0], "bytes_digest": None}],
        },
    )
    source.fetched.clear()
    before = content_access.reads_of(studio, "lab", run_id)
    assert login("reviewer").get(_path(run_id)).status_code == 404
    assert source.fetched == []
    assert content_access.reads_of(studio, "lab", run_id) == before


def test_v2_historical_file_with_matching_packet_proof_can_still_be_downloaded(
    workspace, monkeypatch
):
    studio, source, _, login = workspace
    active_release(monkeypatch, pin_of(installed_table()))
    run_id = _v2_request(login("requester"))
    pin = studio.get(admission.PINS, run_id, "lab")
    old_pin = {
        key: value for key, value in pin.items() if key not in {"release_digest", "packet_digest"}
    }
    studio.put(admission.PINS, run_id, "lab", old_pin)
    source.fetched.clear()
    assert login("reviewer").get(_path(run_id)).status_code == 200
    assert source.fetched == [DOCUMENT.edition]


def test_v2_bytes_changed_after_admission_are_refused_even_when_the_size_matches(
    workspace, monkeypatch
):
    studio, source, _, login = workspace
    active_release(monkeypatch, pin_of(installed_table()), nodes=("check", "review", "save"))
    run_id = _v2_request(login("requester"))
    artifact = DOCUMENT.attachments[0].artifact_ref
    original = source.mock.attachments[artifact]
    changed = original.normalized_text.replace("Amendment", "Reference")
    assert len(original.normalized_text) == len(changed) and original.normalized_text != changed
    source.mock.attachments[artifact] = replace(original, normalized_text=changed)
    before = content_access.reads_of(studio, "lab", run_id)
    assert login("reviewer").get(_path(run_id)).status_code == 502
    assert source.fetched == [DOCUMENT.edition]
    assert content_access.reads_of(studio, "lab", run_id) == before


def test_v2_restricted_document_class_is_neither_extracted_nor_downloaded(workspace, monkeypatch):
    studio, source, _, login = workspace
    source.classification_only = True  # the older form of the synthetic manifest
    active_release(monkeypatch, pin_of(installed_table()))
    run_id = _v2_request(login("requester"), RESTRICTED)
    assert source.fetched == []
    reviewer = login("reviewer")
    packet = reviewer.get(f"{ROOT}/runs/{run_id}/packet").json()
    assert any(finding["id"] == "document.restricted" for finding in packet["findings"])
    before = content_access.reads_of(studio, "lab", run_id)
    assert reviewer.get(_path(run_id, RESTRICTED)).status_code == 404
    assert source.fetched == []
    assert content_access.reads_of(studio, "lab", run_id) == before


def test_dormant_v1_route_cannot_fetch_a_restricted_class(workspace):
    studio, source, _, login = workspace
    source.classification_only = True
    spec = pricing_demo.workflow()
    revision = studio.save("lab", spec, 0, actor="analyst")["revision"]
    qualify_pricing_draft(studio, revision)
    release = studio.publish("lab", spec.id, revision, actor="analyst")
    studio.activate("lab", release["id"], actor="release-owner")
    requester = login("requester")
    inputs = pricing_demo.fresh_input(studio.clock())
    dossier = inputs["dossier"]
    assert requester.put(
        f"/api/finance/cases/{dossier['acr_id']}",
        json={"expected_generation": 0, "request_key": "prepare-case", "dossier": dossier},
    ).is_success
    assert (
        requester.post(
            "/api/submissions",
            json={
                "release_id": release["id"],
                "inputs": inputs,
                "idempotency_key": "prepare-run",
            },
        ).status_code
        == 202
    )
    assert studio.work_next()
    packet = requester.get("/api/reviews").json()[0]["packet"]
    files, _ = AttachmentBroker(source.source, None).manifest(
        RESTRICTED.acr_id, edition=RESTRICTED.edition
    )
    attachment_reviews.bind_manifest(
        studio,
        "lab",
        packet["run_id"],
        request_id=RESTRICTED.acr_id,
        edition=RESTRICTED.edition,
        division=finance.DIVISION,
        files=files,
    )
    response = login("reviewer").get(
        f"/api/reviews/{packet['id']}/attachments/{RESTRICTED.attachments[0].artifact_ref}"
    )
    assert response.status_code == 404
    assert not source.fetched
    assert not studio.items(attachment_reviews.ACCESS, "lab")


def test_token_lifetime_is_checked_again_without_a_second_key_lookup(tmp_path, monkeypatch):
    from workflow_studio_server import entra
    from workflow_studio_server.entra_token import (
        CLOCK_SKEW,
        Settings,
        SigningKeys,
        Validator,
        parse_key_set,
    )

    from studio_tests import entra_fixtures as fx

    now = [fx.NOW]
    key_reads = []
    pair = fx.key_pair()

    def keys():
        key_reads.append("keys")
        return parse_key_set(fx.key_set(pair))

    validator = Validator(
        Settings(fx.TENANT, fx.API, fx.SCOPE),
        SigningKeys(keys),
        now=lambda: now[0],
    )
    with ExitStack() as stack:
        studio = Studio(tmp_path / "token.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        source = SyntheticFiles()
        broker = real.attachment_broker(source.source)
        app = create_app(
            studio,
            boundary=entra.Boundary(
                "entra-token",
                "https://studio.example.test",
                ("studio.example.test",),
                True,
                validator=validator,
            ),
            attachment_broker=broker,
        )

        def login(actor, role, expiry):
            client = stack.enter_context(
                PricingClient(app, studio, base_url="https://studio.example.test")
            )
            client.headers["authorization"] = (
                f"Bearer {fx.person(actor, role, pair=pair, exp=expiry)}"
            )
            return client

        requester = login(fx.REQUESTER, "Requester", fx.NOW + 3600)
        reviewer_expires = fx.NOW + 60
        reviewer = login(fx.REVIEWER, "Reviewer", reviewer_expires)
        active_release(monkeypatch, pin_of(installed_table()))
        from workflow_studio_server import scope_grants
        from workflow_studio_server.pricing_v2 import pack

        for actor in (fx.REQUESTER, fx.REVIEWER):
            scope_grants.change(
                studio, "lab", "release-owner", pack.TYPE_ID, actor, ["SYN-MERCURY"]
            )
        run_id = _v2_request(requester)
        before = content_access.reads_of(studio, "lab", run_id)
        initial_key_reads = list(key_reads)
        source.fetched.clear()

        def elapse():
            now[0] = reviewer_expires + CLOCK_SKEW

        source.after_fetch = elapse
        response = reviewer.get(_path(run_id))
        assert response.status_code == 401, response.text
        assert response.json()["code"] == "token_invalid"
        assert source.fetched == [DOCUMENT.edition]
        assert key_reads == initial_key_reads
        assert content_access.reads_of(studio, "lab", run_id) == before
