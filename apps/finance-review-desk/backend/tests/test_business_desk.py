"""Desk workspace isolation and original-key recovery at the public SDK boundary."""

import json
import sqlite3
from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from finance_desk.app import WorkspaceMode, create_app
from finance_desk.service import Binder
from workflow_studio_sdk import Client, ReleaseContract, generate_client
from workflow_studio_sdk.contracts import digest
from workflow_studio_server.api import create_app as studio_app
from workflow_studio_server.finance_domain import POLICY_DIGEST, demo_policy, example_dossier
from workflow_studio_server.runtime import Studio

from examples.finance_review import business, catalog
from studio_tests.security_fixtures import install_fixture

_CASES = "/desk/business/cases"
_ASSESSMENTS = "/desk/business/assessments"
_INTENTS = "/desk/business/intents"
_SOURCE_TIME = "2026-11-16T12:00:00Z"


def release(mode: WorkspaceMode) -> ReleaseContract:
    fixture = business if mode == "business" else catalog
    workflow = fixture.workflow()
    material = {
        "spec": workflow.model_dump(),
        "team": "lab",
        "operations": {operation.id: operation.model_dump() for operation in fixture.operations()},
    }
    return ReleaseContract.model_validate(
        {
            "schema_version": 1,
            "release": {
                "id": "rel_" + ("1" if mode == "business" else "2") * 24,
                "workflow_id": workflow.id,
                "version": 1,
                "material": material,
                "digest": digest(material),
                "created_at": "2026-11-16T12:00:00Z",
            },
        }
    )


def generated_binder(contract: ReleaseContract) -> Binder:
    module: dict[str, Any] = {"__name__": "fixture_business_desk_generated"}
    exec(
        compile(generate_client(contract, "python"), "<generated business binder>", "exec"), module
    )
    binder: Binder = module["bind"]
    return binder


class Response:
    def __init__(self, body: dict[str, Any], status: int = 200):
        self.body = body
        self.status_code = status

    def json(self) -> dict[str, Any]:
        return self.body


class Remote:
    def __init__(self) -> None:
        self.mutations: list[tuple[str, str, dict[str, Any]]] = []
        self.acks: dict[str, dict[str, Any]] = {}
        self.drop: set[str] = set()
        self.revoked = set[str]()

    def mutate(self, method: str, path: str, body: dict[str, Any]) -> Response:
        self.mutations.append((method, path, deepcopy(body)))
        key = body["request_key"]
        if key not in self.acks:
            acr_id = path.split("/")[4]
            if path.endswith("/events"):
                ack = {
                    "generation": 1,
                    "current": True,
                    "revision": body["revision"],
                    "sequence": body["sequence"],
                    "status": body["status"],
                    "source_time": body["source_time"],
                    "received_at": _SOURCE_TIME,
                }
            else:
                assigned = path.endswith("/assignment")
                dossier = body["dossier"] if not assigned else example_dossier(_SOURCE_TIME)
                assert dossier["acr_id"] == acr_id
                assignment = (
                    {
                        "assignee": body["assignee"],
                        "assigned_by": "supervisor",
                        "assigned_at": _SOURCE_TIME,
                    }
                    if assigned
                    else None
                )
                ack = snapshot(dossier, body["expected_generation"] + int(not assigned), assignment)
            self.acks[key] = ack
        if key in self.drop:
            self.drop.remove(key)
            raise OSError("response lost after acknowledgement")
        return Response(self.acks[key])

    def client(self) -> Client:
        return Client(Transport(self))


def snapshot(
    dossier: dict[str, Any], generation: int, assignment: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "acr_id": dossier["acr_id"],
        "generation": generation,
        "revision": dossier["revision"],
        "division": dossier["division"],
        "agreement_id": dossier["agreement_id"],
        "source_as_of": dossier["source_as_of"],
        "source_fresh": True,
        "updated_at": _SOURCE_TIME,
        "age_seconds": 0,
        "current_run": None,
        "current_disposition": None,
        "assignment": assignment,
        "assignment_history": [],
        "assignment_history_truncated": False,
        "downstream": None,
        "dossier": dossier,
        "history": [],
        "history_truncated": False,
        "policy_disclaimer": "Fictional demonstration policy.",
        "sla": "not_configured",
        "risk": "not_configured",
    }


class Transport:
    def __init__(self, remote: Remote):
        self.remote = remote
        self.csrf = "bootstrap"
        self.subject = "author"

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool,
    ) -> Response:
        assert not follow_redirects
        if (method, url) == ("GET", "/api/session"):
            permissions = {
                "author": ["read", "submit"],
                "supervisor": ["read", "submit", "finance_assign"],
                "observer": ["read"],
            }
            return Response(
                {
                    "subject": self.subject,
                    "team": "lab",
                    "csrf": self.csrf,
                    "permissions": permissions[self.subject],
                }
            )
        assert headers["x-studio-csrf"] == self.csrf
        if url == "/api/session/identity":
            self.subject = json["access_code"]
            self.csrf = "signed_" + self.subject
            return Response({"csrf": self.csrf})
        if url == "/api/capabilities":
            return Response({}, 403 if self.subject in self.remote.revoked else 200)
        if url == "/api/finance/policy" and method == "GET":
            return Response(
                {
                    "policy": demo_policy(),
                    "digest": POLICY_DIGEST,
                    "disclaimer": "Fictional demonstration policy.",
                    "unresolved_decisions": [],
                    "roles": [],
                }
            )
        if url == "/api/finance/cases" and method == "GET":
            return Response({"cases": []})
        if method == "GET" and "/events?" in url:
            return Response({"events": [], "next_cursor": None, "snapshot": None})
        if url.startswith("/api/finance/") and method in {"POST", "PUT"}:
            return self.remote.mutate(method, url, json)
        raise AssertionError(f"Unexpected Studio request {method} {url}")


def desk(
    path: Path,
    remote: Remote,
    mode: WorkspaceMode = "business",
    contract: ReleaseContract | None = None,
    *,
    adopt: bool = False,
) -> FastAPI:
    contract = contract or release(mode)
    return create_app(
        client_factory=remote.client,
        bind_workflow=generated_binder(contract),
        release_contract=contract,
        db_path=path,
        workspace_mode=mode,
        adopt_release=adopt,
        acknowledge_behavior_change=adopt,
    )


def sign_in(browser: TestClient, subject: str) -> dict[str, str]:
    session = browser.get("/desk/session").json()
    response = browser.post(
        "/desk/session/identity",
        json={"access_code": subject},
        headers={"x-desk-csrf": session["csrf"]},
    )
    assert response.status_code == 200
    assert response.json()["workspace_mode"] == session["workspace_mode"]
    return {"x-desk-csrf": response.json()["csrf"]}


def test_business_workspace_cannot_adopt_into_legacy_store(tmp_path: Path) -> None:
    db = tmp_path / "legacy.sqlite"
    remote = Remote()
    with TestClient(desk(db, remote, "legacy")) as browser:
        sign_in(browser, "author")
        assert browser.get("/desk/session").json()["workspace_mode"] == "legacy"
        assert browser.get(_CASES).status_code == 404
    with pytest.raises(ValueError, match="workspace mode"):
        desk(db, remote, "legacy", release("business"))
    with pytest.raises(ValueError, match="separate desk database"):
        desk(db, remote, adopt=True)
    with TestClient(desk(db, remote, "legacy")) as browser:
        sign_in(browser, "author")
        assert browser.get("/desk/releases").json()["active"]["id"] == release("legacy").release.id


def test_source_replay_persists_exact_payload_and_never_dispatches_on_read(tmp_path: Path) -> None:
    db = tmp_path / "business.sqlite"
    remote = Remote()
    dossier = example_dossier("2026-11-16T12:00:00Z")
    acr = dossier["acr_id"]
    update = {"dossier": dossier, "expected_generation": 0, "request_key": "original-source"}
    remote.drop.add("original-source")
    with TestClient(desk(db, remote)) as browser:
        headers = sign_in(browser, "author")
        assert browser.get("/desk/acrs").status_code == 404
        assert browser.put(f"{_CASES}/{acr}", json=update).status_code == 403
        lost = browser.put(f"{_CASES}/{acr}", json=update, headers=headers)
        assert lost.status_code == 502
        assert lost.json()["error"]["outcome"] == "unknown"
    with TestClient(desk(db, remote)) as browser:
        observer = sign_in(browser, "observer")
        assert browser.get(_INTENTS).json() == {"intents": []}
        assert (
            browser.post(f"{_INTENTS}/original-source/replay", headers=observer).status_code == 404
        )
        headers = sign_in(browser, "author")
        assert browser.get(_CASES).status_code == 200
        [intent] = browser.get(_INTENTS).json()["intents"]
        assert intent["state"] == "unknown"
        assert intent["payload"] == {"dossier": dossier, "expected_generation": 0}
        assert len(remote.mutations) == 1
        changed = browser.put(
            f"{_CASES}/{acr}", json={**update, "expected_generation": 1}, headers=headers
        )
        assert changed.json()["error"]["code"] == "idempotency_conflict"
        replay = browser.post(f"{_INTENTS}/original-source/replay", headers=headers)
        assert replay.json()["generation"] == 1
        assert remote.mutations == [remote.mutations[0]] * 2
        assert browser.get(_INTENTS).json()["intents"][0]["state"] == "accepted"


def test_business_submit_uses_generated_input_validation(tmp_path: Path) -> None:
    remote = Remote()
    dossier = example_dossier("2026-11-16T12:00:00Z")
    with TestClient(desk(tmp_path / "business.sqlite", remote)) as browser:
        headers = sign_in(browser, "author")
        wrong = browser.post(
            _ASSESSMENTS,
            json={"generation": 1, "dossier": {**dossier, "revision": "1"}, "request_key": "wrong"},
            headers=headers,
        )
        assert wrong.status_code == 422
        invalid = browser.post(
            _ASSESSMENTS,
            json={
                "generation": 1,
                "dossier": {**dossier, "revision": "1"},
                "request_key": "wrong-revision",
            },
            headers=headers,
        )
        assert invalid.json()["error"]["code"] == "invalid_inputs"
        assert browser.get(_ASSESSMENTS).json() == {"assessments": []}
        assert remote.mutations == []


def test_supervisor_permission_and_event_validation_use_current_authority(tmp_path: Path) -> None:
    remote = Remote()
    acr = example_dossier("2026-11-16T12:00:00Z")["acr_id"]
    path = f"{_CASES}/{acr}"
    with TestClient(desk(tmp_path / "business.sqlite", remote)) as browser:
        headers = sign_in(browser, "author")
        assign = {"expected_generation": 1, "assignee": "author", "request_key": "assign-author"}
        assert browser.post(path + "/assignment", json=assign, headers=headers).status_code == 403
        assert remote.mutations == []
        headers = sign_in(browser, "supervisor")
        assert "finance_assign" in browser.get("/desk/session").json()["permissions"]
        assert browser.post(path + "/assignment", json=assign, headers=headers).status_code == 200
        assert browser.get(path + "/events?limit=0").status_code == 422
        invalid_cursor = browser.get(path + "/events", params={"cursor": "invalid token!"})
        assert invalid_cursor.status_code == 422
        assert invalid_cursor.json()["error"]["code"] == "invalid_cursor"
        event = {
            "event_id": "event-1",
            "sequence": 1,
            "revision": 1,
            "status": "submitted",
            "source_time": "2026-11-16T12:00:00Z",
            "request_key": "event-intent",
        }
        remote.drop.add("event-intent")
        lost = browser.post(path + "/events", json=event, headers=headers)
        assert lost.json()["error"]["outcome"] == "unknown"
        assert browser.get(path + "/events").status_code == 200
        assert len(remote.mutations) == 2
        remote.revoked.add("supervisor")
        replay = browser.post(f"{_INTENTS}/event-intent/replay", headers=headers)
        assert replay.status_code == 403
        assert len(remote.mutations) == 2


class FailOnceTransport:
    def __init__(self, upstream_browser: TestClient, lost_after_commit: set[str]):
        self.upstream_browser = upstream_browser
        self.lost_after_commit = lost_after_commit

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool,
    ) -> Any:
        response = self.upstream_browser.request(
            method, url, json=json, headers=headers, follow_redirects=follow_redirects
        )
        if method == "POST" and url in self.lost_after_commit:
            assert response.is_success
            self.lost_after_commit.remove(url)
            raise TimeoutError("Synthetic acknowledgement lost after commit.")
        return response


def test_business_claim_reopen_reads_authoritative_supersession(tmp_path: Path) -> None:
    studio = Studio(tmp_path / "studio.sqlite")
    author_code, reviewer_code = "business-author-fixture", "business-reviewer-fixture"
    supervisor_code = "business-supervisor-fixture"
    upstream = studio_app(
        studio,
        fixture_access={
            author_code: ("lab", "author"),
            reviewer_code: ("lab", "reviewer"),
            supervisor_code: ("lab", "supervisor"),
        },
    )
    with ExitStack() as resources:
        resources.callback(studio.close)
        lost_after_commit: set[str] = set()

        def client_factory() -> Client:
            return Client(
                FailOnceTransport(resources.enter_context(TestClient(upstream)), lost_after_commit)
            )

        publisher = client_factory()
        publisher.sign_in_fixture(author_code)
        contract = publisher.get_release_contract(
            install_fixture(business.install, publisher)["id"]
        )
        desk_db = tmp_path / "business.sqlite"
        app = create_app(
            client_factory=client_factory,
            bind_workflow=generated_binder(contract),
            release_contract=contract,
            db_path=desk_db,
            workspace_mode="business",
        )
        author = resources.enter_context(TestClient(app))
        author_headers = sign_in(author, author_code)
        reviewer = resources.enter_context(TestClient(app))
        reviewer_headers = sign_in(reviewer, reviewer_code)
        dossier = example_dossier(datetime.now(UTC).isoformat())
        case_path = f"{_CASES}/{dossier['acr_id']}"
        registered = author.put(
            case_path,
            headers=author_headers,
            json={"dossier": dossier, "expected_generation": 0, "request_key": "produce-source"},
        )
        assert registered.status_code == 200, registered.json()
        created = author.post(
            _ASSESSMENTS,
            headers=author_headers,
            json={"generation": 1, "dossier": dossier, "request_key": "produce-assessment"},
        )
        assert created.status_code == 200, created.json()
        assessment_path = f"{_ASSESSMENTS}/{created.json()['id']}"
        assert studio.work_next()
        review = reviewer.get(assessment_path).json()["review"]
        decision_path = assessment_path + "/decisions"
        decision_body = {
            "packet_digest": review["packet_digest"],
            "decision": "approve",
            "reason": "The submitted source supports this fictional recommendation.",
            "request_key": "produce-decision",
        }
        decided = reviewer.post(decision_path, headers=reviewer_headers, json=decision_body)
        assert decided.status_code == 200, decided.json()
        grant = studio.get("finance_grant", "reviewer", "lab")
        studio.put("finance_grant", "reviewer", "lab", {**grant, "approval_levels": []})
        assert "review" in reviewer.get("/desk/session").json()["permissions"]
        denied = reviewer.post(decision_path, headers=reviewer_headers, json=decision_body)
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "finance_role_denied"
        acknowledged = reviewer.get(assessment_path).json()["review"]["decision"]
        assert acknowledged == decided.json()["review"]["decision"]
        studio.put("finance_grant", "reviewer", "lab", grant)
        replayed_decision = reviewer.post(
            decision_path, headers=reviewer_headers, json=decision_body
        )
        assert replayed_decision.status_code == 200, replayed_decision.json()
        assert replayed_decision.json()["review"]["decision"] == acknowledged
        assert studio.work_next()
        run_id = created.json()["run_id"]
        lost_after_commit.add(f"/api/finance/runs/{run_id}/consume")
        lost = author.post(
            assessment_path + "/consume",
            headers=author_headers,
            json={"request_key": "produce-handoff"},
        )
        assert lost.json()["error"]["outcome"] == "unknown"
        assert author.get(assessment_path).json()["handoff"] is None
        consumed = author.post(f"{_INTENTS}/produce-handoff/replay", headers=author_headers)
        assert consumed.status_code == 200, consumed.json()
        handoff = consumed.json()
        assert handoff["fields"] == review["packet"]["fields"]
        assert handoff["current"] is True

        supervisor = resources.enter_context(TestClient(app))
        supervisor_headers = sign_in(supervisor, supervisor_code)
        assigned = supervisor.post(
            case_path + "/assignment",
            headers=supervisor_headers,
            json={"assignee": "author", "expected_generation": 1, "request_key": "assign-current"},
        )
        assert assigned.status_code == 200, assigned.json()
        assert assigned.json()["assignment"]["assigned_by"] == "supervisor"

        event = author.post(
            case_path + "/events",
            headers=author_headers,
            json={
                "event_id": "report-submitted",
                "sequence": 1,
                "revision": dossier["revision"],
                "status": "submitted",
                "source_time": datetime.now(UTC).isoformat(),
                "request_key": "record-submitted",
            },
        )
        assert event.status_code == 200, event.json()
        snapshot_before = event.json()
        assert snapshot_before["generation"] == 1 and snapshot_before["current"] is True

        updated = deepcopy(dossier)
        updated["documents"][0]["text"] = updated["documents"][0]["text"].replace(
            "|120.00|", "|105.00|", 1
        )
        updated["changes"][0]["requested"] = "105.00"
        replaced = author.put(
            case_path,
            headers=author_headers,
            json={
                "dossier": updated,
                "expected_generation": 1,
                "reason": "Corrected price evidence supersedes the previously reviewed snapshot.",
                "request_key": "replacement-source",
            },
        )
        assert replaced.status_code == 200, replaced.json()
        assert replaced.json()["current_run"] is None
        snapshot_after = {**snapshot_before, "current": False}
        assert replaced.json()["downstream"] == snapshot_after
        page = author.get(case_path + "/events")
        assert page.status_code == 200, page.json()
        assert page.json()["snapshot"] == snapshot_after
        assert page.json()["events"] == [{"event_id": "report-submitted", **snapshot_after}]
        forged_cursor = author.get(case_path + "/events", params={"cursor": "not-issued"})
        assert forged_cursor.json()["error"]["code"] == "invalid_cursor"
        replayed_event = author.post(f"{_INTENTS}/record-submitted/replay", headers=author_headers)
        assert replayed_event.json() == snapshot_after

        historical = {**handoff, "current": False}
        reopened = author.get(assessment_path).json()
        assert reopened["current"] is False
        assert reopened["handoff"] == historical
        discarded = author.post(
            assessment_path + "/consume",
            headers=author_headers,
            json={"request_key": "new-claim-on-superseded"},
        )
        assert discarded.status_code == 409, discarded.json()
        replayed = author.post(f"{_INTENTS}/produce-handoff/replay", headers=author_headers)
        assert replayed.json() == historical
        assert author.get(case_path).json()["current_run"] is None

        tampered = deepcopy(handoff)
        tampered["fields"]["note"] = "A forged note in the local cache."
        with closing(sqlite3.connect(desk_db)) as db, db:
            db.execute("UPDATE handoffs SET body=?", (json.dumps(tampered),))
        invalid = author.get(assessment_path)
        assert invalid.status_code == 409
        assert invalid.json()["error"]["code"] == "assessment_integrity"
        assert "forged note" not in invalid.text


def test_cached_business_records_require_current_finance_read_grant(tmp_path: Path) -> None:
    studio = Studio(tmp_path / "studio.sqlite")
    author_code, observer_code = "business-author-fixture", "business-observer-fixture"
    upstream = studio_app(
        studio,
        fixture_access={author_code: ("lab", "author"), observer_code: ("lab", "observer")},
    )
    with ExitStack() as resources:
        resources.callback(studio.close)
        faults: set[str] = set()

        def client_factory() -> Client:
            return Client(FailOnceTransport(resources.enter_context(TestClient(upstream)), faults))

        publisher = client_factory()
        publisher.sign_in_fixture(author_code)
        contract = publisher.get_release_contract(
            install_fixture(business.install, publisher)["id"]
        )
        desk_db = tmp_path / "business.sqlite"
        app = create_app(
            client_factory=client_factory,
            bind_workflow=generated_binder(contract),
            release_contract=contract,
            db_path=desk_db,
            workspace_mode="business",
        )
        author = resources.enter_context(TestClient(app))
        author_headers = sign_in(author, author_code)
        observer = resources.enter_context(TestClient(app))
        observer_headers = sign_in(observer, observer_code)
        dossier = example_dossier(datetime.now(UTC).isoformat())
        case_path = f"{_CASES}/{dossier['acr_id']}"
        updated = author.put(
            case_path,
            headers=author_headers,
            json={"dossier": dossier, "expected_generation": 0, "request_key": "cache-source"},
        )
        assert updated.status_code == 200, updated.json()
        inputs = {"generation": 1, "dossier": dossier}
        admitted = author.post(
            _ASSESSMENTS,
            headers=author_headers,
            json={**inputs, "request_key": "cache-admitted"},
        )
        assert admitted.status_code == 200, admitted.json()
        admitted_path = f"{_ASSESSMENTS}/{admitted.json()['id']}"
        faults.add("/api/submissions")
        lost = author.post(
            _ASSESSMENTS,
            headers=author_headers,
            json={**inputs, "request_key": "cache-pending"},
        )
        assert lost.json()["error"]["outcome"] == "unknown"
        rows = author.get(_ASSESSMENTS).json()["assessments"]
        [pending] = [row for row in rows if row["request_key"] == "cache-pending"]
        assert pending["run_id"] is None
        pending_path = f"{_ASSESSMENTS}/{pending['id']}"
        assert author.get(pending_path).json()["inputs"] == inputs
        assert observer.get(pending_path).status_code == 404
        # Request content goes to its submitter, reviewers and auditors (06-SPECS.md
        # section 14): the read-only observer neither lists nor opens the author's request.
        assert observer.get(_ASSESSMENTS).json()["assessments"] == []
        withheld = observer.get(admitted_path)
        assert withheld.status_code == 403
        assert withheld.json()["error"]["code"] == "content_not_permitted"
        assert dossier["documents"][0]["text"] not in withheld.text
        [own] = [
            row
            for row in author.get(_ASSESSMENTS).json()["assessments"]
            if row["id"] == admitted.json()["id"]
        ]
        assert author.get(admitted_path).json()["inputs"] == inputs == own["inputs"]
        assert observer.get("/desk/releases").status_code == 200

        observer_grant = studio.get("finance_grant", "observer", "lab")
        studio.put("finance_grant", "observer", "lab", {**observer_grant, "divisions": []})
        assert observer.get("/desk/session").json()["permissions"] == ["read"]
        for path in (
            case_path,
            "/desk/releases",
            _INTENTS,
            _ASSESSMENTS,
            admitted_path,
            pending_path,
        ):
            blocked = observer.get(path)
            assert blocked.status_code == 403
            assert blocked.json()["error"]["code"] == "finance_role_denied"
            assert dossier["documents"][0]["text"] not in blocked.text
        blocked_events = observer.post(admitted_path + "/events", headers=observer_headers)
        assert blocked_events.status_code == 403

        author_grant = studio.get("finance_grant", "author", "lab")
        studio.put("finance_grant", "author", "lab", {**author_grant, "divisions": []})
        assert "submit" in author.get("/desk/session").json()["permissions"]
        for path in (
            pending_path,
            _INTENTS,
            _ASSESSMENTS,
            "/desk/releases",
        ):
            assert author.get(path).status_code == 403
        source_replay = f"{_INTENTS}/cache-source/replay"
        for path in (source_replay, pending_path + "/replay"):
            assert author.post(path, headers=author_headers).status_code == 403
        studio.put("finance_grant", "author", "lab", author_grant)
        assert author.post(source_replay, headers=author_headers).json()["generation"] == 1
        recovered = author.post(pending_path + "/replay", headers=author_headers)
        assert recovered.status_code == 200, recovered.json()
        assert recovered.json()["intent_state"] == "accepted"
        assert recovered.json()["request_key"] == "cache-pending"
