"""Focused boundary and local transaction checks without network services."""

import json
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient
from finance_desk.app import create_app
from finance_desk.storage import Store
from finance_desk.web import DeskError
from workflow_studio_sdk import BoundWorkflow, Client, DecisionRequest, ReleaseContract
from workflow_studio_sdk.contracts import digest
from workflow_studio_server.api import create_app as studio_app
from workflow_studio_server.runtime import Studio

from examples.finance_review.catalog import install, operations, queue_records, workflow
from examples.finance_review.evolution import make_bundle as make_candidate
from studio_tests.security_fixtures import approve_fixture, install_fixture, publish_active

_RELEASE_ID = "rel_" + "1" * 24
_COOKIE = "finance_desk_session"


def contract() -> ReleaseContract:
    material = {
        "spec": workflow().model_dump(),
        "team": "lab",
        "operations": {operation.id: operation.model_dump() for operation in operations()},
    }
    return ReleaseContract.model_validate(
        {
            "schema_version": 1,
            "release": {
                "id": _RELEASE_ID,
                "workflow_id": "finance-acr-review",
                "version": 1,
                "material": material,
                "digest": digest(material),
                "created_at": "2026-11-13T00:00:00+00:00",
            },
        }
    )


class Response:
    def __init__(self, body: dict[str, Any], status: int = 200):
        self.body = body
        self.status_code = status

    def json(self) -> dict[str, Any]:
        return self.body


class Transport:
    def __init__(self) -> None:
        self.csrf = "bootstrap"
        self.allowed = True
        self.team = "lab"
        self.permissions = ["read", "submit"]
        self.calls: list[tuple[str, str]] = []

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
        self.calls.append((method, url))
        if (method, url) == ("GET", "/api/session"):
            return Response(
                {
                    "subject": "author",
                    "team": self.team,
                    "csrf": self.csrf,
                    "permissions": self.permissions,
                }
            )
        if (method, url) == ("POST", "/api/session/identity"):
            assert headers["x-studio-csrf"] == self.csrf
            if json["access_code"] != "local_fixture_code":
                return Response(
                    {"code": "fixture_sign_in_denied", "message": json["access_code"]}, 403
                )
            self.csrf = "explicit_fixture_session"
            return Response({"csrf": self.csrf})
        assert (method, url) == ("GET", "/api/capabilities")
        if self.allowed:
            return Response({})
        return Response({"code": "permission_denied"}, 403)


@pytest.fixture
def browser(tmp_path: Path) -> Iterator[tuple[TestClient, list[Transport]]]:
    clients: list[Transport] = []
    release = contract()

    def client_factory() -> Client:
        transport = Transport()
        clients.append(transport)
        return Client(transport)

    app = create_app(
        client_factory=client_factory,
        bind_workflow=lambda client: BoundWorkflow(client, release),
        release_contract=release,
        queue_records=queue_records(),
        db_path=tmp_path / "desk.sqlite",
        origin="http://testserver",
    )
    with TestClient(app) as client:
        yield client, clients


def sign_in(browser: TestClient, code: str = "local_fixture_code") -> dict[str, str]:
    csrf = browser.get("/desk/session").json()["csrf"]
    result = browser.post(
        "/desk/session/identity",
        json={"access_code": code},
        headers={"x-desk-csrf": csrf},
    )
    assert result.status_code == 200
    return {"x-desk-csrf": result.json()["csrf"]}


def test_unsigned_and_replaced_same_author_session_fail_closed(
    browser: tuple[TestClient, list[Transport]],
) -> None:
    client, transports = browser
    session = client.get("/desk/session")
    assert session.json()["authenticated"] is False
    assert "HttpOnly" in session.headers["set-cookie"]
    assert "SameSite=strict" in session.headers["set-cookie"]
    assert client.get("/desk/assessments").status_code == 401
    assert transports == []
    unsigned_cookie = client.cookies.get(_COOKIE)
    unsigned_csrf = session.json()["csrf"]
    signed_csrf = sign_in(client)["x-desk-csrf"]
    assert client.cookies.get(_COOKIE) != unsigned_cookie
    assert signed_csrf != unsigned_csrf
    assert client.get("/desk/assessments").status_code == 200

    # A replacement default author has the same team and subject as this signed-in author.
    transports[0].csrf = "another_default_author_csrf"
    expired = client.get("/desk/assessments")
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "session_expired"
    assert transports[0].calls[-1] == ("GET", "/api/session")
    assert client.get("/desk/session").json()["authenticated"] is False


def test_live_authority_revocation_and_security_boundary(
    browser: tuple[TestClient, list[Transport]],
) -> None:
    client, transports = browser
    headers = sign_in(client)
    assert client.post("/desk/assessments", json={}).status_code == 422
    assert (
        client.post("/desk/assessments/x/replay", headers={"x-desk-csrf": "stale"}).json()["error"][
            "code"
        ]
        == "csrf_denied"
    )
    assert (
        client.get("/desk/assessments", headers={"Origin": "http://elsewhere.invalid"}).json()[
            "error"
        ]["code"]
        == "origin_denied"
    )
    for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e999}', b'["fixture-secret"]'):
        response = client.post(
            "/desk/assessments",
            headers={**headers, "content-type": "application/json"},
            content=raw,
        )
        assert response.status_code == 422
        assert raw.decode() not in response.text
    response = client.post(
        "/desk/assessments",
        headers={**headers, "content-type": "application/json"},
        content=json.dumps({"data": "a" * 8192}),
    )
    assert response.status_code == 413
    transports[0].allowed = False
    assert client.get("/desk/assessments").status_code == 403
    assert client.get("/desk/session").json()["authenticated"] is False


def test_sign_in_denial_redacts_the_submitted_code(
    browser: tuple[TestClient, list[Transport]],
) -> None:
    client, _ = browser
    csrf = client.get("/desk/session").json()["csrf"]
    denied = client.post(
        "/desk/session/identity",
        headers={"x-desk-csrf": csrf},
        json={"access_code": "unverified_fixture_code"},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "fixture_sign_in_denied"
    assert "unverified_fixture_code" not in denied.text
    assert client.get("/desk/session").json()["authenticated"] is False


def test_uncertain_decision_blocks_new_key_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "desk.sqlite"
    digest_value = "1" * 64
    store = Store(path, contract())
    row, created = store.prepare("lab", "author", "desk-original", {}, None)
    assert created
    original = DecisionRequest(
        packet_digest=digest_value,
        decision="approve",
        reason="Original",
        idempotency_key="desk-decision-original",
    )
    assert store.prepare_decision(row, "review", "reviewer", original)["intent_state"] == "prepared"
    store.decision_outcome(row["id"], original.idempotency_key, "unknown", {"code": "unverified"})
    reopened = Store(path, contract())
    changed = original.model_copy(update={"idempotency_key": "desk-decision-changed"})
    with pytest.raises(DeskError, match="Recover the original"):
        reopened.prepare_decision(row, "review", "reviewer", changed)
    recovered = reopened.prepare_decision(row, "review", "reviewer", original)
    assert (recovered["intent_state"], recovered["reason"]) == ("unknown", "Original")


def test_concurrent_handoffs_commit_once(tmp_path: Path) -> None:
    store = Store(tmp_path / "desk.sqlite", contract())
    row, _ = store.prepare("lab", "author", "desk-submit", {}, None)
    store.run_outcome(row, "accepted", None, "run")
    accepted = store.get("lab", row["id"])
    assert accepted is not None

    def save(value: int) -> None:
        store.save_handoff(accepted, {"value": value})

    with ThreadPoolExecutor(max_workers=4) as threads:
        list(threads.map(save, range(8)))
    first = store.view(accepted)["handoff"]
    assert 0 <= first["value"] < 8
    save(99)
    assert store.view(accepted)["handoff"] == first


def candidate(original: ReleaseContract, *, foreign_team: bool = False) -> ReleaseContract:
    data = original.model_dump(mode="json")
    release = data["release"]
    release["id"] = "rel_" + ("3" if foreign_team else "2") * 24
    release["version"] = 2
    material = release["material"]
    if foreign_team:
        material["team"] = "other"
    else:
        operation = next(iter(material["operations"].values()))
        operation["label"] = "Revised synthetic operation"
    release["digest"] = digest(material)
    return ReleaseContract.model_validate(data)


def test_legacy_history_migrates_atomically_and_only_with_original_contract(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    original = contract()
    release = original.release
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE desk_release (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1), id TEXT, digest TEXT
            );
            CREATE TABLE assessments (
                id TEXT PRIMARY KEY, team TEXT NOT NULL, subject TEXT NOT NULL,
                request_key TEXT NOT NULL, inputs TEXT NOT NULL, supersedes TEXT,
                created_at TEXT NOT NULL, intent_state TEXT NOT NULL,
                run_id TEXT, error TEXT, cursor TEXT, has_more INTEGER NOT NULL DEFAULT 0,
                reconciliation_required INTEGER NOT NULL DEFAULT 0, snapshot TEXT,
                cursor_sequence INTEGER, last_observed_status TEXT,
                last_observed_review_status TEXT, observation_started TEXT,
                UNIQUE (team, request_key), UNIQUE (team, run_id)
            );
            INSERT INTO assessments (id,team,subject,request_key,inputs,created_at,intent_state,cursor)
            VALUES ('old','lab','author','legacy-key','{}','2026-11-13','unknown','opaque-cursor');
            """)
        db.execute("INSERT INTO desk_release VALUES (1, ?, ?)", (release.id, release.digest))

    revised = candidate(original)
    with pytest.raises(ValueError, match="original pinned release"):
        Store(path, revised, adopt_release=True, acknowledge_behavior_change=True)
    with closing(sqlite3.connect(path)) as db:
        assert "release_id" not in {row[1] for row in db.execute("PRAGMA table_info(assessments)")}
        assert (
            db.execute("SELECT name FROM sqlite_master WHERE name='desk_releases'").fetchone()
            is None
        )

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TRIGGER fail_backfill BEFORE UPDATE ON assessments
            BEGIN SELECT RAISE(ABORT, 'synthetic backfill failure'); END
            """)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic backfill failure"):
        Store(path, original)
    with closing(sqlite3.connect(path)) as db, db:
        assert "release_id" not in {row[1] for row in db.execute("PRAGMA table_info(assessments)")}
        assert (
            db.execute("SELECT name FROM sqlite_master WHERE name='desk_releases'").fetchone()
            is None
        )
        assert db.execute("SELECT id,digest FROM desk_release").fetchone() == (
            release.id,
            release.digest,
        )
        assert db.execute("SELECT request_key,cursor FROM assessments").fetchone() == (
            "legacy-key",
            "opaque-cursor",
        )
        db.execute("DROP TRIGGER fail_backfill")

    migrated = Store(path, original)
    with pytest.raises(ValueError, match="pinned"):
        Store(path, revised)
    with pytest.raises(ValueError, match="behavior changes"):
        Store(path, revised, adopt_release=True)
    with pytest.raises(ValueError, match="breaking"):
        Store(
            path,
            candidate(original, foreign_team=True),
            adopt_release=True,
            acknowledge_behavior_change=True,
        )
    assert migrated.releases("lab") == {
        "active": {
            "id": release.id,
            "digest": release.digest,
            "version": 1,
            "workflow_id": release.workflow_id,
        },
        "retained": [
            {
                "id": release.id,
                "digest": release.digest,
                "version": 1,
                "workflow_id": release.workflow_id,
                "active": True,
            }
        ],
    }
    adopted = Store(path, revised, adopt_release=True, acknowledge_behavior_change=True)
    row = adopted.get("lab", "old")
    assert row is not None
    assert adopted.contract(row).dumps() == original.dumps()
    assert (row["request_key"], row["intent_state"], row["cursor"]) == (
        "legacy-key",
        "unknown",
        "opaque-cursor",
    )
    releases = adopted.releases("lab")
    assert releases["active"]["id"] == revised.release.id
    assert [(item["id"], item["active"]) for item in releases["retained"]] == [
        (release.id, False),
        (revised.release.id, True),
    ]
    reopened = Store(path, revised)
    assert reopened.view(row)["release_version"] == release.version


def test_live_old_process_blocks_new_intent_and_existing_key_uses_original_release(
    tmp_path: Path,
) -> None:
    original = contract()
    revised = candidate(original)
    path = tmp_path / "shared.sqlite"
    contracts = {item.release.id: item.release for item in (original, revised)}
    submissions: list[dict[str, Any]] = []
    validation_releases: list[str] = []
    runs: dict[str, dict[str, Any]] = {}
    fault = True

    class SubmissionTransport(Transport):
        def request(
            self,
            method: str,
            url: str,
            *,
            json: Any,
            headers: dict[str, str],
            follow_redirects: bool,
        ) -> Response:
            nonlocal fault
            if method == "POST" and url == "/api/submissions":
                submissions.append(json)
                release = contracts[json["release_id"]]
                run_id = "run_" + str(release.version) * 24
                run = {
                    "id": run_id,
                    "release_id": release.id,
                    "release_digest": release.digest,
                    "version": release.version,
                    "workflow_name": release.material.spec.name,
                    "inputs": json["inputs"],
                    "status": "running",
                    "steps": [],
                    "receipts": {},
                    "result": None,
                    "reason": None,
                    "created_at": "2026-11-13T00:00:00+00:00",
                    "finished_at": None,
                }
                runs[run_id] = run
                if fault:
                    fault = False
                    raise TimeoutError("synthetic lost acknowledgement")
                return Response(run, 202)
            if method == "GET" and url.startswith("/api/runs/"):
                return Response(runs[url.rsplit("/", 1)[-1]])
            return super().request(
                method, url, json=json, headers=headers, follow_redirects=follow_redirects
            )

    def open_desk(
        release: ReleaseContract,
        *,
        adopt: bool = False,
        team: str = "lab",
        binder_release: ReleaseContract | None = None,
    ) -> TestClient:
        def client_factory() -> Client:
            transport = SubmissionTransport()
            transport.team = team
            return Client(transport)

        def bind_workflow(client: Client) -> BoundWorkflow[Any, Any]:
            supplied = binder_release or release
            validation_releases.append(supplied.release.id)
            return BoundWorkflow(client, supplied)

        return TestClient(
            create_app(
                client_factory=client_factory,
                bind_workflow=bind_workflow,
                release_contract=release,
                queue_records=queue_records(),
                db_path=path,
                adopt_release=adopt,
                acknowledge_behavior_change=adopt,
            )
        )

    body = {
        "request_key": "original-intent",
        "acr_id": "ACR-4101",
        "revision": 1,
        "agreement_id": "AGR-5101",
    }
    with open_desk(original) as old:
        old_headers = sign_in(old)
        lost = old.post("/desk/assessments", headers=old_headers, json=body)
        assert lost.json()["error"]["outcome"] == "unknown"
        assessment = old.get("/desk/assessments").json()["assessments"][0]
        assessment_path = f"/desk/assessments/{assessment['id']}"
        assert assessment["release_id"] == original.release.id
        with open_desk(revised, adopt=True, binder_release=original) as new:
            new_headers = sign_in(new)
            assert old.get("/desk/releases").json()["active"]["id"] == revised.release.id
            stale = old.post(
                "/desk/assessments", headers=old_headers, json={**body, "request_key": "new-intent"}
            )
            assert stale.status_code == 409
            assert stale.json()["error"]["code"] == "desk_release_changed"
            for client, headers in ((old, old_headers), (new, new_headers)):
                repeated = client.post("/desk/assessments", headers=headers, json=body).json()
                assert (repeated["id"], repeated["intent_state"], repeated["release_version"]) == (
                    assessment["id"],
                    "unknown",
                    1,
                )
            assert len(submissions) == 1
            restarted = new.post(f"{assessment_path}/replay", headers=new_headers).json()
            assert restarted["run"]["release_id"] == original.release.id
            assert submissions[0] == submissions[1]
            new_assessment = new.post(
                "/desk/assessments", headers=new_headers, json={**body, "request_key": "new-intent"}
            ).json()
            assert new_assessment["release_id"] == revised.release.id
            assert new_assessment["release_digest"] == revised.release.digest
            assert new_assessment["release_version"] == 2
            assert submissions[2]["release_id"] == revised.release.id
            assert validation_releases == [original.release.id] * 2
            assert old.get(assessment_path).json()["run"] == restarted["run"]

    with open_desk(revised) as reopened, open_desk(revised, team="other") as foreign:
        assert reopened.get("/desk/releases").status_code == 401
        sign_in(reopened)
        assert reopened.get(assessment_path).json()["run"]["release_id"] == original.release.id
        sign_in(foreign)
        assert foreign.get("/desk/releases").status_code == 404
        assert foreign.get(assessment_path).status_code == 404


def test_v1_pending_review_and_exact_handoff_survive_adoption(tmp_path: Path) -> None:
    studio = Studio(tmp_path / "studio.sqlite")
    author_code, reviewer_code = "finance-author-fixture", "finance-reviewer-fixture"
    upstream = studio_app(
        studio,
        fixture_access={author_code: ("lab", "author"), reviewer_code: ("lab", "reviewer")},
    )

    with ExitStack() as resources:
        resources.callback(studio.close)

        def client_factory() -> Client:
            return Client(resources.enter_context(TestClient(upstream)))

        def browser(release: ReleaseContract, *, adopt: bool = False) -> TestClient:
            return resources.enter_context(
                TestClient(
                    create_app(
                        client_factory=client_factory,
                        bind_workflow=lambda client: BoundWorkflow(client, release),
                        release_contract=release,
                        queue_records=queue_records(),
                        db_path=tmp_path / "desk.sqlite",
                        adopt_release=adopt,
                        acknowledge_behavior_change=adopt,
                    )
                )
            )

        publisher = client_factory()
        publisher.sign_in_fixture(author_code)
        release = publisher.get_release_contract(install_fixture(install, publisher)["id"])
        author = browser(release)
        author_headers = sign_in(author, author_code)
        response = author.post(
            "/desk/assessments",
            headers=author_headers,
            json={"request_key": "desk-original", **release.release.material.spec.example_input},
        )
        assert response.status_code == 200
        run_id = response.json()["run_id"]
        detail_path = f"/desk/assessments/{response.json()['id']}"
        assert studio.work_next()
        assert publisher.get_run(run_id).status == "awaiting_review"

        content = make_candidate().content
        for operation in content.operations:
            publisher.register(operation)
            approve_fixture(publisher, operation.id)
        current = next(
            row for row in publisher.workflows() if row["spec"]["id"] == content.workflow.id
        )
        draft = publisher.save(content.workflow, current["revision"])
        revised = publisher.get_release_contract(
            publish_active(publisher, content.workflow.id, draft["revision"])["id"]
        )
        reviewer = browser(revised, adopt=True)
        reviewer_headers = sign_in(reviewer, reviewer_code)
        summaries = reviewer.get("/desk/assessments").json()["assessments"]
        assert len(summaries) == 1
        assert summaries[0]["release_id"] == release.release.id
        assert summaries[0]["review_summary"]["status"] == "pending"
        pending = reviewer.get(detail_path).json()["review"]
        decided = reviewer.post(
            f"{detail_path}/decisions",
            headers=reviewer_headers,
            json={
                "request_key": "desk-original-decision",
                "packet_digest": pending["packet_digest"],
                "decision": "approve",
                "reason": "I reviewed this exact fictional assessment.",
            },
        )
        assert decided.status_code == 200
        assert studio.work_next()
        first = reviewer.post(f"{detail_path}/consume", headers=reviewer_headers)
        second = author.post(f"{detail_path}/consume", headers=author_headers)
        assert first.status_code == second.status_code == 200
        handoff = first.json()["handoff"]
        assert handoff == second.json()["handoff"]
        assert handoff["release_id"] == release.release.id
        assert handoff["release_digest"] == release.release.digest
        assert handoff["fields"] == pending["packet"]["fields"]
        assert handoff["fields"]["recommendation"] == "continue"


def test_admission_serializes_with_release_adoption(tmp_path: Path) -> None:
    path = tmp_path / "desk.sqlite"
    original = contract()
    revised = candidate(original)
    old = Store(path, original)
    inputs = original.release.material.spec.example_input
    validating, allow_admission = Event(), Event()

    def validate(_contract: ReleaseContract, values: dict[str, Any]) -> dict[str, Any]:
        validating.set()
        assert allow_admission.wait(timeout=5)
        return values

    with ThreadPoolExecutor(max_workers=2) as threads:
        admitted = threads.submit(
            old.prepare,
            "lab",
            "author",
            "original-intent",
            inputs,
            None,
            validate_inputs=validate,
        )
        try:
            assert validating.wait(timeout=5)
            with closing(sqlite3.connect(path, timeout=0)) as competing_writer:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    competing_writer.execute("BEGIN IMMEDIATE")
            adopting = threads.submit(
                Store,
                path,
                revised,
                adopt_release=True,
                acknowledge_behavior_change=True,
            )
        finally:
            allow_admission.set()
        row, created = admitted.result(timeout=5)
        new = adopting.result(timeout=5)
        assert created and row["release_id"] == original.release.id

        def duplicate(store: Store) -> tuple[str, bool]:
            saved, created = store.prepare("lab", "author", "original-intent", inputs, None)
            return saved["id"], created

        assert list(threads.map(duplicate, (old, new))) == [(row["id"], False)] * 2

    with pytest.raises(DeskError, match="active release"):
        old.prepare("lab", "author", "new-intent", inputs, None)
    new_row, created = new.prepare("lab", "author", "new-intent", inputs, None)
    assert created and new_row["release_id"] == revised.release.id
