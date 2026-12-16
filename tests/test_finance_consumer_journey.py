"""Installed Finance Desk journey, launched in isolation by finance_consumer_check.py."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import re
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from secrets import token_urlsafe
from types import ModuleType
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import httpx
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client
from workflow_studio_sdk.codegen import generate_client
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_server.api import create_app as studio_app
from workflow_studio_server.runtime import Studio

type JSONObject = dict[str, Any]


class Response(Protocol):
    @property
    def is_success(self) -> bool: ...
    @property
    def is_error(self) -> bool: ...
    @property
    def status_code(self) -> int: ...
    @property
    def request(self) -> Any: ...
    @property
    def headers(self) -> Any: ...
    @property
    def text(self) -> str: ...
    @property
    def content(self) -> bytes: ...
    def json(self) -> Any: ...


PRIVATE_MARKER = "finance-verification-private-transport-diagnostic"


class StudioHarness:
    """Run real Studio ASGI requests, with one-shot faults at the SDK transport boundary."""

    def __init__(self, service: Studio):
        self.service = service
        self.identities = {
            "author": ("lab", "author"),
            "reviewer": ("lab", "reviewer"),
            "observer": ("lab", "observer"),
            "outsider": ("other", "author"),
        }
        self.codes = {role: token_urlsafe(24) for role in self.identities}
        self.app = studio_app(
            service,
            fixture_access={
                self.codes[role]: identity for role, identity in self.identities.items()
            },
        )
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.fault: str | None = None
        self.event_pages: list[dict[str, Any]] = []
        self.transports: list[TestClient] = []

    def transport(self) -> StudioTransport:
        client = TestClient(self.app, raise_server_exceptions=False)
        self.transports.append(client)
        return StudioTransport(self, client)

    def drain(self) -> None:
        for _ in range(30):
            if not self.service.work_next():
                return
        raise AssertionError("Studio work did not settle within the verification bound.")

    def close(self) -> None:
        for transport in self.transports:
            transport.close()


class StudioTransport:
    def __init__(self, harness: StudioHarness, client: TestClient):
        self.harness = harness
        self.client = client

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Any,
        headers: dict[str, str],
        follow_redirects: bool,
    ) -> Response:
        path = urlsplit(url).path
        writing = method == "POST" and (path == "/api/submissions" or path.endswith("/decisions"))
        events = method == "GET" and path.endswith("/events")
        if writing:
            self.harness.writes.append((path, json))
        if writing and path.endswith("/decisions") and self.harness.fault == "decision_disconnect":
            self.harness.fault = None
            raise TimeoutError(PRIVATE_MARKER)
        if events and self.harness.fault == "event_disconnect":
            self.harness.fault = None
            raise TimeoutError(PRIVATE_MARKER)

        response = self.client.request(
            method, url, json=json, headers=headers, follow_redirects=follow_redirects
        )
        if (
            path == "/api/submissions"
            and self.harness.fault == "submission_ack_lost"
            and response.status_code == 202
        ) or (
            writing
            and path.endswith("/decisions")
            and self.harness.fault == "decision_ack_lost"
            and response.status_code == 200
        ):
            self.harness.fault = None
            raise TimeoutError(PRIVATE_MARKER)

        if (
            method == "GET"
            and re.fullmatch(r"/api/runs/run_[a-f0-9]{24}", path)
            and self.harness.fault == "alter_published_fields"
            and response.is_success
        ):
            self.harness.fault = None
            altered = response.json()
            altered["result"]["fields"]["findings"] = [PRIVATE_MARKER]
            return httpx.Response(200, json=altered)

        if events and response.is_success:
            page = response.json()
            if self.harness.fault == "event_duplicate":
                self.harness.fault = None
                return httpx.Response(200, json=self.harness.event_pages[0])
            self.harness.event_pages.append(page)
            if self.harness.fault == "event_gap":
                self.harness.fault = None
                page = {
                    **page,
                    "events": [
                        {**event, "sequence": event["sequence"] + 1} for event in page["events"]
                    ],
                }
                return httpx.Response(200, json=page)
            if self.harness.fault == "event_out_of_order":
                self.harness.fault = None
                page = {**page, "events": page["events"][::-1]}
                assert len(page["events"]) >= 2
                return httpx.Response(200, json=page)
        return response


class Desk:
    def __init__(self, browser: TestClient, secrets: tuple[str, ...]):
        self.browser = browser
        self.secrets = secrets
        self.csrf = self.get("/session")["csrf"]

    def request(self, method: str, path: str, **kwargs: Any) -> Response:
        response = self.browser.request(method, f"/desk{path}", **kwargs)
        assert all(secret not in response.text for secret in self.secrets), (
            "A response disclosed private fixture material."
        )
        return response

    def get(self, path: str) -> Any:
        return success(self.request("GET", path))

    def post(self, path: str, body: Any = None) -> Response:
        return self.request("POST", path, json=body, headers={"x-desk-csrf": self.csrf})

    def sign_in(self, code: str, team: str, subject: str) -> None:
        result = success(self.post("/session/identity", {"access_code": code}))
        self.csrf = result["csrf"]
        assert result["authenticated"] and result["synthetic"]
        assert (result["team"], result["subject"]) == (team, subject)


def success(response: Response) -> Any:
    assert response.is_success, f"{response.request.url.path} returned {response.status_code}"
    return response.json()


def failure(response: Response, status: int | None = None, code: str | None = None) -> JSONObject:
    assert response.is_error, f"{response.request.url.path} unexpectedly succeeded"
    if status is not None:
        assert response.status_code == status, (response.request.url.path, response.status_code)
    error = response.json()["error"]
    assert isinstance(error["message"], str) and isinstance(error["code"], str)
    if code is not None:
        assert error["code"] == code, (response.request.url.path, error["code"])
    return cast(JSONObject, error)


def inputs(row: dict[str, Any]) -> dict[str, Any]:
    return {name: row[name] for name in ("acr_id", "revision", "agreement_id")}


def load_packaged_host(project: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("verified_finance_host", project / "serve.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_release(project: Path, harness: StudioHarness, contract: ReleaseContract) -> str:
    source = (project / "generated" / "workflow.py").read_bytes()
    assert source == generate_client(contract, "python").encode()
    with Client(harness.transport()) as author:
        author.sign_in_fixture(harness.codes["author"])
        assert author.get_release_contract(contract.release.id).dumps() == contract.dumps()
    return hashlib.sha256(source).hexdigest()


class Journey:
    def __init__(self, project: Path, directory: Path, harness: StudioHarness):
        self.harness = harness
        self.project = project
        self.host = load_packaged_host(project)
        self.frontend = project / "frontend"
        self.db = directory / "desk.sqlite"
        self.contract = ReleaseContract.load(
            (project / "generated" / "release.contract.json").read_bytes()
        )
        self.generated_sha256 = check_release(project, harness, self.contract)
        self.queue = json.loads((project / "queue.json").read_bytes())
        self.rows = {row["scenario"]: row for row in self.queue}
        self.secrets = (PRIVATE_MARKER, *harness.codes.values())

    @contextmanager
    def desks(self, *roles: str) -> Iterator[tuple[Desk, ...]]:
        app = self.host.load_application(
            self.project,
            self.project / "generated",
            self.db,
            "http://testserver",
            client_factory=lambda: Client(self.harness.transport()),
        )
        with TestClient(app, raise_server_exceptions=False, base_url="http://testserver"):
            desks = []
            for role in roles:
                browser = TestClient(
                    app, raise_server_exceptions=False, base_url="http://testserver"
                )
                desk = Desk(browser, self.secrets)
                if role != "anonymous":
                    desk.sign_in(self.harness.codes[role], *self.harness.identities[role])
                desks.append(desk)
            try:
                yield tuple(desks)
            finally:
                for desk in desks:
                    desk.browser.close()

    def submit(self, desk: Desk, scenario: str, key: str, **extras: Any) -> Response:
        return desk.post(
            "/assessments", {**inputs(self.rows[scenario]), "request_key": key, **extras}
        )

    def settled(self, desk: Desk, path: str, status: str) -> JSONObject:
        self.harness.drain()
        assessment = desk.get(path)
        assert assessment["run"]["status"] == status
        return cast(JSONObject, assessment)

    def pending(self, desk: Desk, scenario: str, key: str) -> tuple[str, JSONObject]:
        accepted = success(self.submit(desk, scenario, key))
        assert accepted["request_key"] == key
        assert accepted["inputs"] == inputs(self.rows[scenario])
        assert accepted["intent_state"] == "accepted" and accepted["run_id"]
        path = f"/assessments/{accepted['id']}"
        review = self.settled(desk, path, "awaiting_review")["review"]
        assert review["status"] == "pending"
        assert review["packet"]["fields"]["recommendation"] == scenario
        return path, review

    @staticmethod
    def decision(review: JSONObject, key: str, choice: str = "approve") -> JSONObject:
        return {
            "packet_digest": review["packet_digest"],
            "decision": choice,
            "reason": "Independent synthetic COE verification",
            "request_key": key,
        }

    def check_handoff(self, desk: Desk, path: str, review: JSONObject) -> JSONObject:
        final = self.settled(desk, path, "completed")
        assert final["handoff"] is None
        self.harness.fault = "alter_published_fields"
        failure(desk.post(f"{path}/consume"))
        assert self.harness.fault is None
        assert desk.get(path)["handoff"] is None
        handoff = success(desk.post(f"{path}/consume"))["handoff"]
        assert handoff["fields"] == review["packet"]["fields"] == final["run"]["result"]["fields"]
        assert handoff["fields"]["synthetic"] is True
        assert handoff["run_id"] == final["run_id"]
        assert handoff["release_id"] == self.contract.release.id
        assert handoff["release_digest"] == self.contract.release.digest
        assert handoff["packet_digest"] == review["packet_digest"]
        assert handoff["publication_receipt_id"] == final["run"]["result"]["receipt_id"]
        assert handoff["springboard_status"] == "not_connected"
        assert handoff["record_type"] == "local_coe" and handoff["synthetic"] is True
        assert handoff["decision"] == "approve"
        assert handoff["decision_id"] == final["review"]["decision"]["id"]
        assert handoff["review_decision"] == final["review"]["decision"]
        assert handoff["review_decision"]["reviewer"] == "reviewer"
        assert handoff["review_decision"]["reason"] == "Independent synthetic COE verification"
        assert success(desk.post(f"{path}/consume"))["handoff"] == handoff
        assert desk.get(path)["handoff"] == handoff
        with closing(sqlite3.connect(self.db)) as db:
            assert db.execute(
                "SELECT COUNT(*) FROM handoffs WHERE run_id=?", (final["run_id"],)
            ).fetchone() == (1,)
        return cast(JSONObject, handoff)

    def check_review_paths(self) -> tuple[str, str]:
        with self.desks("author", "reviewer", "observer") as (author, reviewer, observer):
            path, review = self.pending(author, "continue", "finance-continue")
            body = self.decision(review, "finance-continue-decision")
            failure(observer.post(f"{path}/decisions", body), 403)
            # Grant review permission so the actual independent-person rule is reached.
            original = self.harness.service.get("principal", "author", "lab")
            self.harness.service.put(
                "principal",
                "author",
                "lab",
                {**original, "permissions": ["read", "submit", "review"]},
            )
            try:
                failure(author.post(f"{path}/decisions", body), 403, "independent_reviewer")
            finally:
                self.harness.service.put("principal", "author", "lab", original)

            failure(reviewer.post(f"{path}/decisions", {**body, "packet_digest": "0" * 64}), 409)
            assert reviewer.get(path)["review"]["status"] == "pending"
            approved = {**body, "request_key": "finance-continue-exact"}
            success(reviewer.post(f"{path}/decisions", approved))
            failure(
                reviewer.post(f"{path}/decisions", {**approved, "reason": "Changed payload"}), 409
            )
            assert reviewer.get(path)["review"]["decision"]["reason"] == approved["reason"]
            self.check_handoff(author, path, review)
            evidence = author.get(f"{path}/evidence")
            assert evidence["run_id"] == author.get(path)["run_id"]
            assert evidence["diagnostics"]["status"] == "completed"
            assert len(evidence["trace"]["receipts"]) >= 4
            assert all(
                receipt["integrity"] == "verified" for receipt in evidence["trace"]["receipts"]
            )
            before = list(self.harness.writes)
            assert author.get(path)["run"]["status"] == "completed"
            assert self.harness.writes == before

            second, review = self.pending(author, "return", "finance-return")
            success(
                reviewer.post(f"{second}/decisions", self.decision(review, "finance-return-ok"))
            )
            assert (
                self.check_handoff(author, second, review)["fields"]["recommendation"] == "return"
            )

            rejected, review = self.pending(author, "continue", "finance-reject")
            body = self.decision(review, "finance-reject-decision", "reject")
            success(reviewer.post(f"{rejected}/decisions", body))
            result = self.settled(author, rejected, "rejected")
            assert result["run"].get("result") is None and result["handoff"] is None
            failure(author.post(f"{rejected}/consume"))
            assert author.get(rejected)["handoff"] is None
            return path, second

    def check_review_discovery(self) -> None:
        with self.desks("author") as (author,):
            accepted = success(self.submit(author, "return", "finance-inbox-discovery"))
            assert accepted["run"]["status"] == "queued"
            assert accepted["review"] is None
            self.harness.drain()

        writes = list(self.harness.writes)
        with self.desks("reviewer") as (reviewer,):
            (summary,) = [
                item
                for item in reviewer.get("/assessments")["assessments"]
                if item["id"] == accepted["id"]
            ]
            assert summary["review_summary"]["status"] == "pending"
            assert summary["run"] is None and summary["review"] is None
            assert self.harness.writes == writes
            path = f"/assessments/{summary['id']}"
            review = reviewer.get(path)["review"]
            assert review["status"] == "pending"
            assert summary["review_summary"]["review_id"] == review["packet"]["id"]
            assert summary["review_summary"]["packet_digest"] == review["packet_digest"]
            assert self.harness.writes == writes

    def check_blocked_paths(self, supersedes: str) -> None:
        with self.desks("author", "reviewer") as (author, reviewer):
            for scenario, code in (
                ("stale_source", "stale_source"),
                ("missing_agreement", "fixture_unavailable"),
            ):
                accepted = success(self.submit(author, scenario, f"finance-{scenario}"))
                path = f"/assessments/{accepted['id']}"
                result = self.settled(author, path, "blocked")
                assert result["run"]["reason"]["code"] == code
                assert result["review"] is None and result["handoff"] is None
                failure(author.post(f"{path}/consume"))

            first = author.get(supersedes)
            accepted = success(
                self.submit(author, "continue", "finance-expiring", supersedes=first["id"])
            )
            assert accepted["supersedes"] == first["id"]
            path = f"/assessments/{accepted['id']}"
            assert accepted["run_id"] != first["run_id"]
            review = self.settled(author, path, "awaiting_review")["review"]
            clock = self.harness.service.clock
            self.harness.service.clock = lambda: review["packet"]["expires_at"]
            try:
                failure(
                    reviewer.post(
                        f"{path}/decisions", self.decision(review, "finance-expiring-decision")
                    )
                )
                blocked = self.settled(author, path, "blocked")
                assert blocked["run"]["reason"]["code"] == "review_expired"
                assert blocked["handoff"] is None
            finally:
                self.harness.service.clock = clock
            assert author.get(supersedes) == first

            stale, review = self.pending(author, "continue", "finance-stale-review")
            self.harness.service.clock = lambda: (
                datetime.fromisoformat(review["packet"]["created_at"])
                + timedelta(seconds=review["packet"]["evidence_max_age_seconds"] + 1)
            ).isoformat()
            try:
                failure(
                    reviewer.post(
                        f"{stale}/decisions", self.decision(review, "finance-stale-evidence")
                    ),
                    409,
                    "review_evidence_stale",
                )
                assert author.get(stale)["handoff"] is None
            finally:
                self.harness.service.clock = clock

    def check_restart(self) -> None:
        key = "finance-lost-submission"
        with self.desks("author", "observer") as (author, observer):
            before = {row["id"] for row in self.harness.service.items("run", "lab")}
            self.harness.fault = "submission_ack_lost"
            error = failure(self.submit(author, "continue", key))
            assert self.harness.fault is None and error["outcome"] == "unknown"
            (admitted,) = {row["id"] for row in self.harness.service.items("run", "lab")} - before
            (saved,) = [
                row
                for row in author.get("/assessments")["assessments"]
                if row["request_key"] == key
            ]
            path = f"/assessments/{saved['id']}"
            before_writes = list(self.harness.writes)
            # A second subject with submit authority is still barred from replay.
            principal = self.harness.service.get("principal", "observer", "lab")
            self.harness.service.put(
                "principal", "observer", "lab", {**principal, "permissions": ["read", "submit"]}
            )
            try:
                failure(observer.post(f"{path}/replay"), 403)
            finally:
                self.harness.service.put("principal", "observer", "lab", principal)

            failure(self.submit(author, "return", key), 409)
            assert author.get(path)["intent_state"] == "unknown"
            assert self.harness.writes == before_writes

        with self.desks("author", "reviewer") as (author, reviewer):
            assert author.get(path)["run_id"] is None
            assert self.harness.writes == before_writes
            replayed = success(author.post(f"{path}/replay"))
            assert replayed["run_id"] == admitted
            assert self.harness.writes[-1] == before_writes[-1]
            assert {row["id"] for row in self.harness.service.items("run", "lab")} - before == {
                admitted
            }
            review = self.settled(author, path, "awaiting_review")["review"]
            body = self.decision(review, "finance-lost-decision")
            self.harness.fault = "decision_ack_lost"
            error = failure(reviewer.post(f"{path}/decisions", body))
            assert self.harness.fault is None and error["outcome"] == "unknown"
            decision_writes = list(self.harness.writes)
            assert decision_writes[-1][1]["idempotency_key"] == body["request_key"]

        with self.desks("author", "reviewer") as (author, reviewer):
            saved = reviewer.get(path)["review"]["decision"]
            assert saved["idempotency_key"] == body["request_key"]
            assert saved["reason"] == body["reason"]
            (intent,) = [
                intent
                for intent in reviewer.get(path)["decision_intents"]
                if intent["request_key"] == body["request_key"]
            ]
            assert intent["intent_state"] == "accepted" and intent["reason"] == body["reason"]
            assert self.harness.writes == decision_writes
            failure(reviewer.post(f"{path}/decisions", {**body, "reason": "Changed intent"}), 409)
            result = success(reviewer.post(f"{path}/decisions", body))
            assert result["review"]["decision"] == saved
            assert all(
                item == decision_writes[-1] for item in self.harness.writes[len(decision_writes) :]
            )
            self.check_handoff(author, path, review)

    def check_unacknowledged_decision_replay(self) -> None:
        with self.desks("author", "reviewer") as (author, reviewer):
            path, review = self.pending(author, "continue", "finance-decision-disconnect")
            body = self.decision(review, "finance-disconnected-decision")
            self.harness.fault = "decision_disconnect"
            error = failure(reviewer.post(f"{path}/decisions", body))
            assert error["outcome"] == "unknown" and self.harness.fault is None
            writes = list(self.harness.writes)

        with self.desks("author", "reviewer") as (author, reviewer):
            current = reviewer.get(path)
            assert current["review"]["status"] == "pending"
            (intent,) = current["decision_intents"]
            assert intent["intent_state"] == "unknown"
            assert (
                intent["request_key"] == body["request_key"] and intent["reason"] == body["reason"]
            )
            failure(
                reviewer.post(f"{path}/decisions", {**body, "request_key": "finance-new-decision"}),
                409,
            )
            assert self.harness.writes == writes
            result = success(reviewer.post(f"{path}/decisions", body))
            assert result["review"]["decision"]["idempotency_key"] == body["request_key"]
            assert self.harness.writes == [*writes, writes[-1]]
            self.check_handoff(author, path, review)

    def check_events(self, path: str, second: str) -> None:
        with self.desks("author", "observer", "outsider") as (author, observer, outsider):
            self.harness.event_pages.clear()
            first = success(author.post(f"{path}/events", {"limit": 1}))["events"]
            assert first["count"] == 1 and first["has_more"]
            assert first["items"][0]["sequence"] == 1
            assert first["cursor"]
            self.harness.fault = "event_duplicate"
            # The SDK rejects a nonempty page whose next cursor equals the supplied cursor.
            failure(author.post(f"{path}/events", {"limit": 1}))
            assert author.get(path)["events"] == first
            self.harness.fault = "event_out_of_order"
            failure(author.post(f"{path}/events"))
            assert author.get(path)["events"] == first
            self.harness.fault = "event_gap"
            failure(author.post(f"{path}/events"))
            assert author.get(path)["events"] == first
            self.harness.fault = "event_disconnect"
            failure(author.post(f"{path}/events"))
            assert author.get(path)["events"] == first
            failure(outsider.post(f"{path}/events"), 404)
            second_events = success(observer.post(f"{second}/events", {"limit": 1}))["events"]
            assert second_events["cursor"] != first["cursor"]

        with self.desks("author") as (author,):
            assert author.get(path)["events"] == first
            current = success(author.post(f"{path}/events"))["events"]
            assert current["count"] > first["count"]
            assert [event["sequence"] for event in current["items"]] == list(
                range(1, current["count"] + 1)
            )
            assert len({event["event_id"] for event in current["items"]}) == current["count"]
            assert all(
                event["release_id"] == self.contract.release.id for event in current["items"]
            )
            assert success(author.post(f"{path}/events"))["events"] == current
            self.harness.fault = "event_duplicate"
            older = success(author.post(f"{path}/events"))
            assert older["events"] == current
            assert author.get(path)["events"] == current

            # Apply retention to the isolated Studio run while leaving its signed cursor intact.
            run_id = author.get(second)["run_id"]
            run = self.harness.service.get("run", run_id, "lab")
            assert len(run["_event_feed"]) > 3
            run["_event_feed"] = run["_event_feed"][2:]
            self.harness.service.put("run", run_id, "lab", run)
            failure(author.post(f"{second}/events"), 410, "cursor_expired")
            expired = author.get(second)["events"]
            assert expired["reconciliation_required"]
            assert expired["cursor"] == second_events["cursor"]
            assert expired["count"] == second_events["count"]
            reconciled = success(author.post(f"{second}/reconcile-events"))["events"]
            assert not reconciled["reconciliation_required"] and reconciled["snapshot"]
            assert reconciled["count"] > expired["count"]
            sequences = [event["sequence"] for event in reconciled["items"]]
            assert sequences == [1, *range(3, len(run["_event_feed"]) + 3)]
            assert success(author.post(f"{second}/events"))["events"] == reconciled

    def check_frontend_assets(self) -> list[str]:
        with self.desks("anonymous") as (desk,):
            index = desk.browser.get("/")
            assert index.is_success and index.content == (self.frontend / "index.html").read_bytes()
            references = re.findall(r'(?:src|href)="([^"]+)"', index.text)
            scripts = [url for url in references if url.endswith(".js")]
            styles = [url for url in references if url.endswith(".css")]
            assert scripts and styles
            assert all(url.startswith("/assets/") for url in references)
            for url in [*scripts, *styles]:
                asset = desk.browser.get(url)
                assert asset.is_success
                assert asset.content == (self.frontend / url.lstrip("/")).read_bytes()
            return sorted([*scripts, *styles])

    def check_permissions_and_redaction(self, path: str) -> None:
        with self.desks("anonymous", "author", "outsider", "observer") as (
            anonymous,
            author,
            outsider,
            observer,
        ):
            before = list(self.harness.writes)
            assert anonymous.get("/session")["authenticated"] is False
            failure(anonymous.request("GET", "/acrs"), 401)
            failure(anonymous.post("/session/identity", {"access_code": PRIVATE_MARKER}), 403)
            assert anonymous.get("/session")["authenticated"] is False
            assert author.get("/acrs") == {"acrs": self.queue}
            assert outsider.get("/assessments") == {"assessments": []}
            failure(outsider.request("GET", path), 404)
            failure(outsider.request("GET", f"{path}/evidence"), 404)
            failure(outsider.post(f"{path}/consume"), 404)
            failure(author.request("POST", f"{path}/consume"), 403)
            failure(
                author.request(
                    "POST",
                    f"{path}/consume",
                    headers={"origin": "https://example.invalid", "x-desk-csrf": author.csrf},
                ),
                403,
            )
            cookie = author.request("GET", "/session").headers["set-cookie"].lower()
            assert "httponly" in cookie and "samesite=strict" in cookie
            failure(
                author.request(
                    "POST",
                    "/assessments",
                    json={"private": PRIVATE_MARKER},
                    headers={"x-desk-csrf": author.csrf},
                ),
                422,
                "invalid_request",
            )
            failure(
                author.request(
                    "POST",
                    "/assessments",
                    content="x" * 8193,
                    headers={"content-type": "application/json", "x-desk-csrf": author.csrf},
                ),
                413,
                "request_too_large",
            )
            principal = self.harness.service.get("principal", "observer", "lab")
            self.harness.service.put(
                "principal", "observer", "lab", {**principal, "enabled": False}
            )
            try:
                failure(observer.request("GET", path), 403)
            finally:
                self.harness.service.put("principal", "observer", "lab", principal)

            # Studio mints an anonymous author on an expired cookie. Desk must reject that
            # identity transition even when its upstream team and subject strings match.
            with self.harness.app.state.sessions.lock:
                for record in self.harness.app.state.sessions.records.values():
                    record["expires"] = 0
            failure(author.request("GET", path), 401)
            assert self.harness.writes == before

        for database in self.db.parent.glob("desk.sqlite*"):
            data = database.read_bytes()
            assert all(secret.encode() not in data for secret in self.secrets)


def installed_journey(project: Path, directory: Path) -> dict[str, object]:
    packages = {
        "workflow-studio-sdk": "workflow_studio_sdk",
        "workflow-studio-server": "workflow_studio_server",
        "eva-finance-desk": "finance_desk.app",
    }
    prefix = Path(sys.prefix).resolve()
    for module_name in packages.values():
        module_file = importlib.import_module(module_name).__file__
        assert module_file is not None and Path(module_file).resolve().is_relative_to(prefix)
    studio_db = directory / "studio.sqlite"
    shutil.copyfile(project / "seed" / "studio.sqlite", studio_db)
    service = Studio(studio_db)
    harness = StudioHarness(service)
    try:
        journey = Journey(project, directory, harness)
        assets = journey.check_frontend_assets()
        path, second = journey.check_review_paths()
        journey.check_review_discovery()
        journey.check_blocked_paths(path)
        journey.check_restart()
        journey.check_unacknowledged_decision_replay()
        journey.check_events(path, second)
        journey.check_permissions_and_redaction(path)
        return {
            "transport": "in_process_asgi",
            "installed_packages": {name: version(name) for name in packages},
            "served_compiled_assets": assets,
            "generated_workflow_sha256": journey.generated_sha256,
            "release_id": journey.contract.release.id,
            "release_digest": journey.contract.release.digest,
            "scenarios": [
                "continue_and_return_approved_with_exact_duplicate_safe_handoff",
                "reject_without_handoff",
                "independent_reviewer_exact_packet_and_altered_result_denial",
                "stale_source_missing_agreement_stale_evidence_and_expired_review",
                "explicit_reassessment_preserves_history",
                "lost_submission_and_decision_acknowledgements_across_app_restart",
                "unacknowledged_decision_replayed_with_original_key_after_restart",
                "changed_payload_and_foreign_replay_denied",
                "read_only_fresh_reviewer_discovery_reopen_and_evidence",
                "event_duplicate_disconnect_order_restart_and_expiry_reconciliation",
                "team_scoping_current_permissions_csrf_origin_cookie_and_body_bound",
                "expired_upstream_session_and_redaction",
            ],
        }
    finally:
        harness.close()
        service.close()


if __name__ == "__main__":
    print(json.dumps(installed_journey(Path(sys.argv[1]), Path(sys.argv[2]))))
