"""Exercise two installed Finance Desk versions against one disposable ASGI workspace."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import sqlite3
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from importlib.metadata import version
from pathlib import Path
from threading import Barrier
from types import ModuleType
from typing import Any, Literal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_finance_consumer_journey import (
    Desk,
    Journey,
    StudioHarness,
    failure,
    load_packaged_host,
    success,
)
from workflow_studio_sdk import (
    Client,
    ReleaseContract,
    ReleaseResponse,
    StudioRequestError,
    compare_releases,
    generate_client,
)
from workflow_studio_server.runtime import Studio

type Document = dict[str, Any]

PACKAGES = {
    "workflow-studio-sdk": "workflow_studio_sdk",
    "workflow-studio-server": "workflow_studio_server",
    "eva-finance-desk": "finance_desk.app",
}


def installed_versions(desk_version: str) -> dict[str, str]:
    prefix = Path(sys.prefix).resolve()
    for module in PACKAGES.values():
        location = importlib.import_module(module).__file__
        assert location is not None and Path(location).resolve().is_relative_to(prefix)
    versions = {name: version(name) for name in PACKAGES}
    assert versions == {
        "workflow-studio-sdk": "0.8.1",
        "workflow-studio-server": "0.8.1",
        "eva-finance-desk": desk_version,
    }
    return versions


def load_project_module(project: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"verified_finance_{name}", project / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def rejects(fragment: str) -> Iterator[None]:
    try:
        yield
    except ValueError as error:
        assert fragment.casefold() in str(error).casefold(), str(error)
    else:
        raise AssertionError(f"Expected a refusal mentioning {fragment!r}.")


@contextmanager
def studio(directory: Path) -> Iterator[StudioHarness]:
    service = Studio(directory / "studio.sqlite")
    harness = StudioHarness(service)
    try:
        yield harness
    finally:
        harness.close()
        service.close()


class EvolutionJourney(Journey):
    def __init__(self, project: Path, directory: Path, harness: StudioHarness):
        super().__init__(project, directory, harness)
        self.prepare = load_project_module(project, "prepare")
        self.evolve = load_project_module(project, "evolve")

    def application(self, generated: Path, **options: Any) -> FastAPI:
        app: FastAPI = self.host.load_application(
            self.project,
            generated,
            self.db,
            "http://testserver",
            client_factory=lambda: Client(self.harness.transport()),
            **options,
        )
        return app

    @contextmanager
    def connect(self, app: FastAPI, *roles: str) -> Iterator[tuple[Desk, ...]]:
        with ExitStack() as stack:
            stack.enter_context(TestClient(app))
            desks = []
            for role in roles:
                browser = TestClient(app, raise_server_exceptions=False)
                stack.callback(browser.close)
                desk = Desk(browser, self.secrets)
                if role != "anonymous":
                    desk.sign_in(self.harness.codes[role], *self.harness.identities[role])
                desks.append(desk)
            yield tuple(desks)

    def runs(self) -> set[str]:
        return {row["id"] for row in self.harness.service.items("run", "lab")}

    def unknown_submission(self, author: Desk, key: str) -> Document:
        before = self.runs()
        self.harness.fault = "submission_ack_lost"
        assert failure(self.submit(author, "continue", key))["outcome"] == "unknown"
        assert self.harness.fault is None
        (run_id,) = self.runs() - before
        (saved,) = [
            row for row in author.get("/assessments")["assessments"] if row["request_key"] == key
        ]
        current = author.get(f"/assessments/{saved['id']}")
        assert current["intent_state"] == "unknown" and current["run_id"] is None
        return {
            "path": f"/assessments/{saved['id']}",
            "key": key,
            "run_id": run_id,
            "write": list(self.harness.writes[-1]),
        }

    def unknown_decision(self, author: Desk, reviewer: Desk, fault: str) -> Document:
        path, review = self.pending(author, "continue", f"evolution-{fault}")
        body = self.decision(review, f"evolution-decision-{fault}")
        self.harness.fault = fault
        assert failure(reviewer.post(f"{path}/decisions", body))["outcome"] == "unknown"
        assert self.harness.fault is None
        saved = self.harness.writes[-1]
        assert saved[1]["idempotency_key"] == body["request_key"]
        return {"path": path, "review": review, "body": body, "write": list(saved)}


def legacy_phase(project: Path, legacy: Path, directory: Path) -> Document:
    versions = installed_versions("0.1.0")
    with studio(directory) as harness:
        journey = EvolutionJourney(project, directory, harness)
        journey.host = load_packaged_host(legacy)
        # Use the candidate's shipped v1 pin with the untouched 0.1.0 Desk implementation.
        app = journey.application(project / "generated")
        with journey.connect(app, "author", "reviewer") as (author, reviewer):
            pending_path, pending_review = journey.pending(author, "continue", "evolution-pending")
            events = success(author.post(f"{pending_path}/events", {"limit": 1}))["events"]
            assert events["count"] == 1 and events["cursor"] and events["has_more"]
            handoff_path, reviewed = journey.pending(author, "return", "evolution-legacy-handoff")
            success(
                reviewer.post(
                    f"{handoff_path}/decisions", journey.decision(reviewed, "old-handoff")
                )
            )
            legacy_handoff = journey.check_handoff(author, handoff_path, reviewed)
            records = {
                "pending_path": pending_path,
                "pending_review": pending_review,
                "events": events,
                "handoff_path": handoff_path,
                "legacy_handoff": legacy_handoff,
                "stale_replay": journey.unknown_submission(author, "evolution-stale-replay"),
                "restart_replay": journey.unknown_submission(author, "evolution-restart-replay"),
                "ack_lost": journey.unknown_decision(author, reviewer, "decision_ack_lost"),
                "disconnected": journey.unknown_decision(author, reviewer, "decision_disconnect"),
            }
        (directory / "legacy-records.json").write_text(json.dumps(records), encoding="utf-8")
    return {"installed_packages": versions, "assessment_count": 6, "legacy_handoffs": 1}


class PublishingClient(Client):
    """Observe the v1 release after the candidate draft is saved and around publication."""

    def __init__(self, journey: EvolutionJourney):
        super().__init__(journey.harness.transport())
        self.baseline = journey.contract
        self.baseline_bytes = (journey.project / "generated/release.contract.json").read_bytes()
        self.publications = 0

    def publish(self, workflow_id: str, revision: int) -> ReleaseResponse:
        initial = self.baseline.release
        draft = next(row for row in self.workflows() if row["spec"]["id"] == workflow_id)
        assert draft["revision"] == revision
        assert draft["spec"] != initial.material.spec.model_dump(mode="json")
        assert self.get_release_contract(initial.id).dumps().encode() == self.baseline_bytes
        published = super().publish(workflow_id, revision)
        assert self.get_release_contract(initial.id).dumps().encode() == self.baseline_bytes
        self.publications += 1
        return published


def metadata(contract: ReleaseContract) -> Document:
    release = contract.release
    return {
        "id": release.id,
        "digest": release.digest,
        "version": release.version,
        "workflow_id": release.workflow_id,
    }


def pinned(record: Document, contract: ReleaseContract) -> None:
    release = contract.release
    assert (record["release_id"], record["release_digest"], record["release_version"]) == (
        release.id,
        release.digest,
        release.version,
    )
    run = record["run"]
    if run:
        assert (run["release_id"], run["release_digest"], run["version"]) == (
            release.id,
            release.digest,
            release.version,
        )
    review = record["review"]
    if review:
        assert review["packet"]["release_id"] == release.id
        assert review["packet"]["release_digest"] == release.digest


def database_dump(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as db:
        return list(db.iterdump())


def legacy_columns(path: Path) -> dict[str, tuple[str, ...]]:
    tables = ("assessments", "decisions", "events", "handoffs", "desk_release")
    with closing(sqlite3.connect(path)) as db:
        return {
            table: tuple(row[1] for row in db.execute(f"PRAGMA table_info({table})"))
            for table in tables
        }


def rows(path: Path, columns: dict[str, tuple[str, ...]]) -> dict[str, list[tuple[Any, ...]]]:
    with closing(sqlite3.connect(path)) as db:
        return {
            table: db.execute(f"SELECT {', '.join(fields)} FROM {table} ORDER BY rowid").fetchall()
            for table, fields in columns.items()
        }


def check_pin(author: Desk, *contracts: ReleaseContract) -> None:
    active = metadata(contracts[-1])
    assert author.get("/releases") == {
        "active": active,
        "retained": [
            {**metadata(contract), "active": contract == contracts[-1]} for contract in contracts
        ],
    }


def prepare_and_migrate(journey: EvolutionJourney) -> tuple[ReleaseContract, Path]:
    baseline = journey.contract
    paths = journey.project / "generated"
    baseline_files = {path.name: path.read_bytes() for path in paths.iterdir()}
    with PublishingClient(journey) as author:
        author.sign_in_fixture(journey.harness.codes["author"])
        before = {row["operation"]["id"]: row for row in author.catalog()}
        candidate = journey.evolve.publish_candidate(author, journey.project)
        assert author.publications == 1
        after = {row["operation"]["id"]: row for row in author.catalog()}
        assert all(
            after[key] == item and item["status"] == "approved" for key, item in before.items()
        )
        assert set(after) - set(before) == {
            item.removesuffix(".v1") + ".v2" for item in baseline.release.material.operations
        }
        assert (
            candidate.release.version == 2
            and candidate.release.workflow_id == baseline.release.workflow_id
        )
        assert compare_releases(baseline, candidate).status == "review_required"
        generated = journey.db.parent / "generated-v2"
        args = (author, candidate.release.id, paths / "release.contract.json", generated)
        with rejects("acknowledge"):
            journey.prepare.prepare_candidate(*args)
        assert not generated.exists()
        assert (
            journey.prepare.prepare_candidate(*args, acknowledge_behavior_change=True) == candidate
        )
        assert (generated / "release.contract.json").read_bytes() == candidate.dumps().encode()
        clients: tuple[tuple[str, Literal["python", "typescript"]], ...] = (
            ("workflow.py", "python"),
            ("workflow.ts", "typescript"),
        )
        for filename, language in clients:
            assert (generated / filename).read_bytes() == generate_client(
                candidate, language
            ).encode()
        assert (
            json.loads((generated / "compatibility.json").read_bytes())["status"]
            == "review_required"
        )
        repin = journey.db.parent / "repinned-v2"
        assert (
            journey.prepare.prepare_candidate(
                author, candidate.release.id, generated / "release.contract.json", repin
            )
            == candidate
        )
        assert json.loads((repin / "compatibility.json").read_bytes())["status"] == "compatible"
    assert {path.name: path.read_bytes() for path in paths.iterdir()} == baseline_files

    db = journey.db
    original = database_dump(db)
    columns = legacy_columns(db)
    assert (
        "release_id" not in columns["assessments"]
        and "release_digest" not in columns["assessments"]
    )
    before_migration = rows(db, columns)
    with rejects("original pinned release"):
        journey.application(generated, adopt_release=True, acknowledge_behavior_change=True)
    assert database_dump(db) == original
    journey.application(paths)
    assert rows(db, columns) == before_migration
    with closing(sqlite3.connect(db)) as connection:
        bindings = connection.execute(
            "SELECT release_id,release_digest FROM assessments"
        ).fetchall()
        assert bindings == [(baseline.release.id, baseline.release.digest)] * len(
            before_migration["assessments"]
        )
    return candidate, generated


def exact_replay(journey: EvolutionJourney, author: Desk, saved: Document) -> Document:
    path = saved["path"]
    before_writes, before_runs = list(journey.harness.writes), journey.runs()
    repeated = success(journey.submit(author, "continue", saved["key"]))
    assert repeated["id"] == path.rsplit("/", 1)[-1]
    assert repeated["intent_state"] == "unknown" and repeated["run_id"] is None
    pinned(repeated, journey.contract)
    failure(journey.submit(author, "return", saved["key"]), 409, "idempotency_conflict")
    assert journey.harness.writes == before_writes
    replayed: Document = success(author.post(f"{path}/replay"))
    assert replayed["run_id"] == saved["run_id"]
    assert replayed["request_key"] == saved["key"] and replayed["intent_state"] == "accepted"
    assert journey.harness.writes == [*before_writes, tuple(saved["write"])]
    assert journey.runs() == before_runs
    pinned(replayed, journey.contract)
    return replayed


def reject_breaking(journey: EvolutionJourney, candidate: ReleaseContract, generated: Path) -> None:
    with PublishingClient(journey) as author:
        author.sign_in_fixture(journey.harness.codes["author"])
        breaking: ReleaseContract = journey.evolve.publish_candidate(
            author, journey.project, breaking=True
        )
        assert author.publications == 1
        assert (
            breaking.release.version == 3
            and breaking.release.workflow_id == candidate.release.workflow_id
        )
        assert author.get_release_contract(candidate.release.id) == candidate
        assert compare_releases(candidate, breaking).status == "breaking"
        refused = journey.db.parent / "refused-breaking"
        with rejects("changes the Finance consumer contract"):
            journey.prepare.prepare_candidate(
                author,
                breaking.release.id,
                generated / "release.contract.json",
                refused,
                acknowledge_behavior_change=True,
            )
        assert not refused.exists()
    # Construct a valid pin directly from the published contract to test the Desk's own refusal.
    bypass = journey.db.parent / "breaking-pin"
    bypass.mkdir()
    (bypass / "release.contract.json").write_bytes(breaking.dumps().encode())
    (bypass / "workflow.py").write_bytes(generate_client(breaking, "python").encode())
    before = database_dump(journey.db)
    with rejects("breaking"):
        journey.application(bypass, adopt_release=True, acknowledge_behavior_change=True)
    assert database_dump(journey.db) == before


def adopt(
    journey: EvolutionJourney,
    candidate: ReleaseContract,
    generated: Path,
    legacy: Document,
) -> str:
    baseline = journey.contract
    old_app = journey.application(journey.project / "generated")
    with journey.connect(old_app, "author") as (old,):
        check_pin(old, baseline)
        assert old.get(legacy["pending_path"])["review"] == legacy["pending_review"]
        path, review = journey.pending(old, "continue", "evolution-after-publish-before-adopt")
        pinned(old.get(path), baseline)
        assert review["packet"]["fields"] == legacy["pending_review"]["packet"]["fields"]
        before = database_dump(journey.db)
        with rejects("pinned"):
            journey.application(generated)
        assert database_dump(journey.db) == before
        with rejects("acknowledge"):
            journey.application(generated, adopt_release=True)
        assert database_dump(journey.db) == before
        check_pin(old, baseline)

        app = journey.application(generated, adopt_release=True, acknowledge_behavior_change=True)
        with journey.connect(app, "author", "author") as (author, concurrent):
            check_pin(old, baseline, candidate)
            check_pin(author, baseline, candidate)
            pending = old.get(legacy["pending_path"])
            pinned(pending, baseline)
            assert (
                pending["review"] == legacy["pending_review"]
                and pending["events"] == legacy["events"]
            )
            assert old.get(legacy["handoff_path"])["handoff"] == legacy["legacy_handoff"]
            before_writes = list(journey.harness.writes)
            failure(
                journey.submit(old, "continue", "evolution-stale-process"),
                409,
                "desk_release_changed",
            )
            assert journey.harness.writes == before_writes
            assert all(
                item["request_key"] != "evolution-stale-process"
                for item in old.get("/assessments")["assessments"]
            )
            exact_replay(journey, old, legacy["stale_replay"])
            return race_new_key(journey, author, concurrent, candidate, pending["id"])


def race_new_key(
    journey: EvolutionJourney,
    author: Desk,
    concurrent: Desk,
    candidate: ReleaseContract,
    predecessor: str,
) -> str:
    barrier = Barrier(2, timeout=10)
    key = "evolution-v2-concurrent"

    def submit(desk: Desk) -> Document:
        barrier.wait()
        result: Document = success(journey.submit(desk, "continue", key, supersedes=predecessor))
        return result

    before_writes, before_runs = len(journey.harness.writes), journey.runs()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit, author)
        second = pool.submit(submit, concurrent)
        submissions = (first.result(timeout=30), second.result(timeout=30))
    ids = {item["id"] for item in submissions}
    (assessment_id,) = ids
    (run_id,) = journey.runs() - before_runs
    ((endpoint, request),) = journey.harness.writes[before_writes:]
    assert endpoint == "/api/submissions" and request["release_id"] == candidate.release.id
    assert request["idempotency_key"] == key
    for item in submissions:
        pinned(item, candidate)
        assert item["request_key"] == key and item["supersedes"] == predecessor
    path = f"/assessments/{assessment_id}"
    pending = journey.settled(author, path, "awaiting_review")
    assert pending["run_id"] == run_id and pending["intent_state"] == "accepted"
    fields = pending["review"]["packet"]["fields"]
    assert (
        fields["recommendation"] == "return"
        and fields["guideline_version"] == "synthetic-acr-guidelines-v2"
    )
    assert "separate revision rationale" in fields["findings"][0]
    return path


def verify_release_auth(
    journey: EvolutionJourney, app: FastAPI, old_path: str, v2_path: str
) -> None:
    with journey.connect(app, "anonymous", "outsider", "observer") as (
        anonymous,
        outsider,
        observer,
    ):
        failure(anonymous.request("GET", "/releases"), 401)
        response = outsider.request("GET", "/releases")
        failure(response, 404, "unavailable")
        observer_releases = observer.get("/releases")
        for item in observer_releases["retained"]:
            assert item["id"] not in response.text and item["digest"] not in response.text
        assert outsider.get("/assessments") == {"assessments": []}
        for path in (old_path, v2_path):
            failure(outsider.request("GET", path), 404)
            failure(outsider.request("GET", f"{path}/evidence"), 404)
            failure(outsider.post(f"{path}/events"), 404)
            failure(observer.post(f"{path}/replay"), 403)
        principal = journey.harness.service.get("principal", "observer", "lab")
        journey.harness.service.put("principal", "observer", "lab", {**principal, "enabled": False})
        try:
            failure(observer.request("GET", "/releases"), 403)
        finally:
            journey.harness.service.put("principal", "observer", "lab", principal)


def recover_decisions(journey: EvolutionJourney, reviewer: Desk, legacy: Document) -> None:
    for case, status in (("ack_lost", "accepted"), ("disconnected", "unknown")):
        saved = legacy[case]
        path, body = saved["path"], saved["body"]
        start = list(journey.harness.writes)
        # The first read reconciles a durable upstream acknowledgement without reissuing a write.
        current = reviewer.get(path)
        pinned(current, journey.contract)
        assert current["review"]["packet"] == saved["review"]["packet"]
        (intent,) = current["decision_intents"]
        assert intent["intent_state"] == status and intent["request_key"] == body["request_key"]
        assert (
            intent["reason"] == body["reason"] and intent["packet_digest"] == body["packet_digest"]
        )
        failure(
            reviewer.post(f"{path}/decisions", {**body, "reason": "Different decision reason"}), 409
        )
        if status == "unknown":
            assert current["review"]["status"] == "pending"
            failure(
                reviewer.post(f"{path}/decisions", {**body, "request_key": "changed-decision-key"}),
                409,
            )
        assert journey.harness.writes == start
        repeated = success(reviewer.post(f"{path}/decisions", body))
        assert repeated["review"]["status"] == "approved"
        decision = repeated["review"]["decision"]
        assert (
            decision["idempotency_key"] == body["request_key"]
            and decision["reason"] == body["reason"]
        )
        if status == "unknown":
            assert journey.harness.writes == [*start, tuple(saved["write"])]
        else:
            assert decision == current["review"]["decision"] and journey.harness.writes == start


def check_events(
    journey: EvolutionJourney,
    author: Desk,
    items: tuple[tuple[str, ReleaseContract], ...],
    old_checkpoint: Document,
) -> None:
    events_by_run: list[tuple[str, Document]] = []
    assert author.get(items[0][0])["events"] == old_checkpoint
    for path, contract in items:
        completed = author.get(path)
        run = completed["run_id"]
        events = success(author.post(f"{path}/events"))["events"]
        assert events["count"] > 1 and len(events["items"]) == events["count"]
        assert events["cursor"] and not events["has_more"]
        assert [event["sequence"] for event in events["items"]] == list(
            range(1, events["count"] + 1)
        )
        assert len({event["event_id"] for event in events["items"]}) == events["count"]
        for event in events["items"]:
            assert (event["run_id"], event["release_id"], event["release_digest"]) == (
                run,
                contract.release.id,
                contract.release.digest,
            )
        assert success(author.post(f"{path}/events"))["events"] == events
        events_by_run.append((run, events))
    old, new = events_by_run
    assert old[1]["items"][0] == old_checkpoint["items"][0] and old[1]["cursor"] != new[1]["cursor"]
    with Client(journey.harness.transport()) as sdk_author:
        sdk_author.sign_in_fixture(journey.harness.codes["author"])
        try:
            sdk_author.get_run_events(new[0], cursor=old[1]["cursor"])
        except StudioRequestError as error:
            assert error.code == "invalid_cursor"
        else:
            raise AssertionError("Studio reused a v1 run cursor for a v2 run.")


def verify_restarted(
    journey: EvolutionJourney,
    candidate: ReleaseContract,
    generated: Path,
    legacy: Document,
    v2_path: str,
) -> None:
    v1_path = legacy["pending_path"]
    app = journey.application(generated)
    verify_release_auth(journey, app, v1_path, v2_path)
    with journey.connect(app, "author", "reviewer", "observer") as (author, reviewer, observer):
        check_pin(author, journey.contract, candidate)
        check_pin(observer, journey.contract, candidate)
        writes = list(journey.harness.writes)
        old, new = (author.get(path) for path in (v1_path, v2_path))
        assert old["review"] == legacy["pending_review"]
        assert new["supersedes"] == old["id"] and new["run_id"] != old["run_id"]
        assert journey.harness.writes == writes
        checks = ((old, v1_path, journey.contract), (new, v2_path, candidate))
        pinned(old, journey.contract)
        pinned(new, candidate)
        records = {row["id"]: row for row in reviewer.get("/assessments")["assessments"]}
        for record, path, pin in checks:
            pinned(records[record["id"]], pin)
            assert (
                records[record["id"]]["review_summary"]["packet_digest"]
                == record["review"]["packet_digest"]
            )
            failure(
                observer.post(
                    f"{path}/decisions", journey.decision(record["review"], "observer-denied")
                ),
                403,
            )
        assert journey.harness.writes == writes
        original = journey.harness.service.get("principal", "author", "lab")
        journey.harness.service.put(
            "principal", "author", "lab", {**original, "permissions": ["read", "submit", "review"]}
        )
        try:
            failure(
                author.post(f"{v1_path}/decisions", journey.decision(old["review"], "same-person")),
                403,
                "independent_reviewer",
            )
        finally:
            journey.harness.service.put("principal", "author", "lab", original)
        exact_replay(journey, author, legacy["restart_replay"])
        recover_decisions(journey, reviewer, legacy)

        for record, path, pin in checks:
            review = record["review"]
            body = journey.decision(review, f"evolution-approve-v{pin.release.version}")
            mismatched = journey.decision(review, f"evolution-mismatch-v{pin.release.version}")
            failure(
                reviewer.post(f"{path}/decisions", {**mismatched, "packet_digest": "0" * 64}),
                409,
                "review_conflict",
            )
            assert reviewer.get(path)["review"] == review
            decided = success(reviewer.post(f"{path}/decisions", body))
            pinned(decided, pin)
            final = journey.settled(author, path, "completed")
            assert final["run"]["result"]["fields"] == review["packet"]["fields"]
            handoff = success(author.post(f"{path}/consume"))["handoff"]
            assert handoff["fields"] == review["packet"]["fields"]
            assert (handoff["release_id"], handoff["release_digest"]) == (
                pin.release.id,
                pin.release.digest,
            )
            assert handoff["packet_digest"] == review["packet_digest"]
            assert handoff["review_decision"] == decided["review"]["decision"]
            assert (
                handoff["record_type"] == "local_coe"
                and handoff["springboard_status"] == "not_connected"
            )
            assert handoff["synthetic"] and handoff["decision"] == "approve"
            assert success(author.post(f"{path}/consume"))["handoff"] == handoff
            assert author.get(path)["handoff"] == handoff
            evidence = author.get(f"{path}/evidence")
            receipts = evidence["trace"]["receipts"]
            assert (
                evidence["run_id"] == final["run_id"]
                and receipts[0]["id"] == handoff["publication_receipt_id"]
            )
            assert all(receipt["integrity"] == "verified" for receipt in receipts)
            with closing(sqlite3.connect(journey.db)) as db:
                assert db.execute(
                    "SELECT COUNT(*) FROM handoffs WHERE run_id=?", (final["run_id"],)
                ).fetchone() == (1,)
        check_events(
            journey, author, ((v1_path, journey.contract), (v2_path, candidate)), legacy["events"]
        )


def evolution_phase(project: Path, directory: Path) -> Document:
    versions = installed_versions("0.2.0")
    legacy = json.loads((directory / "legacy-records.json").read_bytes())
    with studio(directory) as harness:
        journey = EvolutionJourney(project, directory, harness)
        candidate, generated = prepare_and_migrate(journey)
        assets = journey.check_frontend_assets()
        v2_path = adopt(journey, candidate, generated, legacy)
        reject_breaking(journey, candidate, generated)
        baseline = journey.contract
    with studio(directory) as harness:
        restarted = EvolutionJourney(project, directory, harness)
        verify_restarted(restarted, candidate, generated, legacy, v2_path)
    return {
        "installed_packages": versions,
        "served_compiled_asset_sha256": {
            url: hashlib.sha256((project / "frontend" / url.lstrip("/")).read_bytes()).hexdigest()
            for url in assets
        },
        "baseline": {**metadata(baseline), "generated_python_sha256": journey.generated_sha256},
        "candidate": {
            **metadata(candidate),
            "generated_sha256": {
                name: hashlib.sha256((generated / name).read_bytes()).hexdigest()
                for name in (
                    "workflow.py",
                    "workflow.ts",
                    "release.contract.json",
                    "compatibility.json",
                )
            },
        },
        "scenarios": [
            "v1_contract_bytes_operation_pins_and_behavior_survive_v2_draft_and_publication",
            "exact_packaged_python_and_typescript_generation_against_explicit_baseline",
            "legacy_schema_migrates_only_with_original_pin_and_preserves_rows_handoff_and_cursor",
            "generation_and_adoption_refuse_unacknowledged_changes_and_breaking_shapes",
            "published_v2_does_not_adopt_and_stale_process_refuses_only_new_work",
            "unknown_v1_admission_replays_exact_original_release_payload_and_key_after_adoption_and_restart",
            "concurrent_v2_key_has_one_upstream_admission_and_same_assessment",
            "pending_v1_and_v2_reviews_survive_restart_and_preserve_exact_approved_packets",
            "v1_lost_decision_ack_reconciles_and_disconnected_decision_replays_exact_original_key",
            "duplicate_consumption_has_one_local_handoff_per_run_and_verified_evidence",
            "per_release_event_envelopes_checkpoints_and_cross_run_cursor_rejection",
            "release_read_authorization_team_scoping_and_independent_review_enforced",
        ],
    }


if __name__ == "__main__":
    phase, project_path, legacy_path, workspace = sys.argv[1:]
    project, legacy_project, directory = map(Path, (project_path, legacy_path, workspace))
    if phase == "legacy":
        report = legacy_phase(project, legacy_project, directory)
    else:
        assert phase == "evolution"
        report = evolution_phase(project, directory)
    print(json.dumps(report))
