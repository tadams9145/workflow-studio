"""One bounded, in-process phase of the synthetic UAT-3 SQLite upgrade drill."""

import sqlite3
from contextlib import closing
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from workflow_studio_sdk import Client
from workflow_studio_server import demo_identities, governance, type_cases
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied, Workflow, digest
from workflow_studio_server.pricing_v2 import admission, packet
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

HISTORICAL = "pricing-before-upgrade"
CURRENT = "pricing-after-upgrade"
ABANDONED = "withdrawn-before-upgrade"
TEAM = "lab"
type Record = dict[str, Any]


class EffectConflict(AssertionError):
    """The caller must stop when a previously consumed run presents another result."""


def consume(path: Path, run_id: str, result: Record) -> bool:
    """A synthetic caller's effect and its unique receipt in one local transaction."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS effects (run_id TEXT PRIMARY KEY, outcome TEXT)")
        checksum = digest(result)
        prior = db.execute("SELECT outcome FROM effects WHERE run_id=?", (run_id,)).fetchone()
        if prior:
            if prior != (checksum,):
                raise EffectConflict("The existing effect has different result bytes")
            return False
        db.execute("INSERT INTO effects VALUES (?, ?)", (run_id, checksum))
        return True


def _activate(s: Studio, workflow: str) -> str:
    app = create_app(s)

    def login(transport: TestClient, role: str) -> Client:
        token, _ = app.state.sessions.mint(TEAM, role)
        transport.cookies.set("studio_session", token)
        return Client(transport)

    with TestClient(app) as author, TestClient(app) as owner:
        analyst = login(author, "analyst")
        analyst.create_from_type(
            "pricing-review",
            workflow,
            "Synthetic pricing",
            version=2,
            optional=["extract", "summarise"],
        )
        cases = analyst.read_cases(workflow, 1).cases
        result = analyst.run_cases(workflow, 1, cases)
        assert (
            result.run
            and len(result.run.results) == len(cases)
            and all(item["passed"] for item in result.run.results)
        )
        analyst.confirm_cases(workflow, result)
        release = analyst.publish(workflow, 1)
        login(owner, "release-owner").activate(release["id"])
    return release["id"]


def _send(s: Studio, row: Record) -> str:
    reference = admission.submit(
        s,
        TEAM,
        "requester",
        row["source"],
        row["key"],
        row["workflow"],
        release_id=row["release"],
    )["reference"]
    assert isinstance(reference, str) and reference
    return reference


def _request(s: Studio, workflow: str, release: str, index: int) -> Record:
    row = {
        "workflow": workflow,
        "release": release,
        "source": build_corpus().cases[index].request.acr_id,
        "key": f"upgrade-{index}",
    }
    row["reference"] = _send(s, row)
    saved = s.get(admission.PENDING, row["reference"], TEAM)
    assert saved["state"] == "being_admitted"
    row["at"], row["pin"] = saved["at"], digest(saved["release"])
    return row


def _intent(s: Studio, row: Record) -> Record:
    saved = s.get(admission.PENDING, row["reference"], TEAM)
    assert saved["at"] == row["at"] and digest(saved["release"]) == row["pin"]
    assert saved["request_key"] == row["key"] and saved["source_request_id"] == row["source"]
    assert saved["release"]["release_id"] == row["release"] and saved["submitter"] == "requester"
    if "run" in row:
        assert saved["run_id"] == row["run"]
    return saved


def _drain(s: Studio, *rows: Record) -> None:
    # Worker entry point without any HTTP request to trigger processing.
    worker = admission.real_admitter(s)
    for _ in range(4):
        admission.process_pending(s, TEAM, worker)
        if all(_intent(s, row)["state"] == "admitted" for row in rows):
            break
    for row in rows:
        saved = _intent(s, row)
        assert saved["state"] == "admitted" and not saved["existing"], "Pending work was lost"
        row["run"] = saved["run_id"]
        run = s.get(admission.RUNS, row["run"], TEAM)
        assert run["status"] == "in_review" and digest(run["release"]) == row["pin"]
        row["packet"] = run["packet"]["digest"]
        row["observations"] = digest([run.get("source_mark"), run["receipts"], run["created_at"]])


def _decide(s: Studio, row: Record, action: str) -> None:
    decision = admission.decide(
        s,
        TEAM,
        "reviewer",
        row["run"],
        action,
        packet_digest=row["packet"],
        reason="Synthetic discrepancy" if action == "return" else None,
    )
    assert decision["status"] == ("approved" if action == "approve" else "returned")
    assert (decision["result"] is not None) == (action == "approve")


def _effect(s: Studio, path: Path, row: Record) -> bool:
    saved = admission.read_result(s, TEAM, "requester", row["run"], row["release"])
    assert saved["request_id"] == row["source"] and saved["packet_digest"] == row["packet"]
    assert set(saved) == {
        "request_id",
        "route",
        "approval_level",
        "findings",
        "resubmission",
        "packet_digest",
    }
    return consume(path, row["run"], saved)


def _legacy(s: Studio, row: Record) -> None:
    assert governance.state(s, TEAM, row["release"])["status"] == "active"
    evidence = type_cases.release_evidence(s, TEAM, "release-owner", row["release"])
    assert evidence.release_digest == s.release(TEAM, row["release"])["digest"]
    assert evidence.confirmation.results_digest == evidence.run.results_digest
    assert s.request_status(TEAM, "requester", ABANDONED).state == "abandoned"
    # The generic draft exercises SD-09 even when an old pricing pin is no longer offered.
    for workflow, actor in (("service-brief", "author"), (HISTORICAL, "analyst")):
        draft = s.get("draft", workflow, TEAM)
        assert "authoring_surface" not in draft
        spec = Workflow.model_validate(draft["spec"])
        retired_pin = workflow == HISTORICAL and spec.certified_type not in [
            item.pin() for item in s.offered_types()
        ]
        try:
            s.save(TEAM, spec, draft["revision"], actor=actor)
        except Denied as exc:
            if retired_pin and exc.code == "certified_type_unavailable":
                continue
            assert exc.code == "authoring_surface_unknown", exc.code
        else:
            raise AssertionError("A legacy draft was edited without explicit ownership resolution")


def _resolve_legacy(s: Studio, owner: str) -> Record:
    """Run both editor sessions as the same recorded author on a disposable historical copy."""
    from workflow_studio_server import reviews

    workflow = "service-brief"
    path = f"/api/workflows/{workflow}"
    resolution = f"{path}/authoring-surface"
    draft = s.get("draft", workflow, TEAM)
    attribution = s.get("draft_governance", workflow, TEAM)
    revision = draft["revision"]
    assert "authoring_surface" not in draft and revision == attribution["revision"] == 1
    assert "author" in attribution["authors"] and "developer" not in attribution["authors"]
    reviews.authorize(s, TEAM, "developer", "author")
    other = "python" if owner == "canvas" else "canvas"
    app = create_app(s)

    def login(client: TestClient, actor: str, editor: str) -> None:
        token, session = app.state.sessions.mint(TEAM, actor, surface=editor)
        client.cookies.set("studio_session", token)
        client.headers["x-studio-csrf"] = session["csrf"]
        client.headers["x-studio-authoring-surface"] = editor

    def refusal(client: TestClient, target: str, body: Record, code: str, status: int = 409) -> str:
        response = client.put(target, json=body)
        assert response.status_code == status and response.json()["code"] == code, code
        return code

    decision = {"revision": revision, "surface": owner}
    changed = {**draft["spec"], "name": f"Resolved service brief in {owner}"}
    edit = {"revision": revision, "spec": changed}
    with TestClient(app) as original, TestClient(app) as alternate, TestClient(app) as unrelated:
        login(original, "author", owner)
        login(alternate, "author", other)
        login(unrelated, "developer", owner)
        for client in (original, alternate):
            refusal(client, path, edit, "authoring_surface_unknown")
        denied = refusal(unrelated, resolution, decision, "permission_denied", 403)
        refusal(original, resolution, {**decision, "revision": revision + 1}, "draft_conflict")
        assert s.get("draft", workflow, TEAM) == draft
        assert s.get("draft_surface_resolution", workflow, TEAM, required=False) is None

        resolved = original.put(resolution, json=decision)
        assert resolved.status_code == 200
        assert s.get("draft", workflow, TEAM) == {**draft, "authoring_surface": owner}
        evidence = s.get("draft_surface_resolution", workflow, TEAM)
        assert evidence["actor"] == "author" and evidence["revision"] == revision
        assert evidence["surface"] == owner and evidence["spec_digest"] == digest(
            Workflow.model_validate(draft["spec"])
        )
        repeated = refusal(alternate, resolution, {**decision, "surface": other}, "draft_conflict")
        assert alternate.get(path).json() == resolved.json()
        rejected = refusal(alternate, path, edit, "authoring_surface_mismatch")
        assert s.get("draft", workflow, TEAM) == {**draft, "authoring_surface": owner}

        saved = original.put(path, json=edit)
        assert saved.status_code == 200
        updated = saved.json()
        assert updated["revision"] == revision + 1 and updated["authoring_surface"] == owner
        assert updated["spec"]["name"] == changed["name"]
        assert alternate.get(path).json() == updated
        refusal(
            alternate,
            path,
            {"revision": revision + 1, "spec": draft["spec"]},
            "authoring_surface_mismatch",
        )
        assert original.get(path).json() == updated
        assert s.get("draft_surface_resolution", workflow, TEAM) == evidence
    return {
        "recorded_author": evidence["actor"],
        "revision": revision,
        "saved_revision": updated["revision"],
        "other_surface": other,
        "other_save": rejected,
        "second_resolution": repeated,
        "unrecorded_author": denied,
    }


def _second_open(path: Path, key: bytes) -> str:
    """Try opening the same SQLite store while the current service still owns it."""
    from workflow_studio_server.store import SQLiteStore, StoreInUse

    assert path.is_file() and path.stat().st_nlink == 1
    try:
        second = SQLiteStore(path, key=key)
    except StoreInUse:
        return "store_in_use"
    second.close()
    raise AssertionError("A second SQLite writer opened during the upgrade")


def _backfill(s: Studio, row: Record) -> str:
    # A pre-scheduler candidate can run the continuity checks, but must never report
    # evidence for a migration it did not perform.
    name = "workflow_studio_server.pricing_v2.recovery"
    if not find_spec(name):
        return "unavailable"
    recovery = import_module(name)
    before = _intent(s, row)
    for _ in range(8):
        if not recovery.backfill(s, limit=2):
            break
    else:
        raise AssertionError("The bounded ticket upgrade did not converge")
    assert not recovery.backfill(s, limit=2)
    assert _intent(s, row) == before
    assert s.get("pricing_v2_queue", "slots", "_store")["count"] == 1
    job = s.get("pricing_v2_work_claim", f"admission:{row['reference']}", TEAM)
    assert job["ticket"]
    if job.get("legacy"):
        events = [e for e in s.audit_chain.entries(TEAM) if e["kind"] == "pricing_v2_backfill"]
        starts = {e["target"] for e in events if e["action"] == "start_upgrade"}
        ends = {e["target"] for e in events if e["action"] == "end_upgrade"}
        assert starts and starts == ends
        return "legacy_backfilled"
    return "already_scheduled"


def _restore(s: Studio, path: Path, row: Record) -> int:
    assert s.audit_chain.verify(TEAM)["status"] == "restore_required"
    try:
        _decide(s, row, "approve")
    except Denied as exc:
        assert exc.code == "restore_reconciliation_required", exc.code
    else:
        raise AssertionError("Decision accepted before restore reconciliation")
    report = s.audit_chain.reconcile(TEAM, "release-owner")
    lost = {entry["target"] for entry in report["outcomes"] if entry["action"] == "save_result"}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        consumed = {item[0] for item in db.execute("SELECT run_id FROM effects")}
    # Reconciliation lists the loss. It cannot recreate a human decision.
    missing = {run for run in consumed if not s.get(admission.RESULTS, run, TEAM, required=False)}
    assert missing == lost == {row["run"]}
    assert s.get(admission.RUNS, row["run"], TEAM)["status"] == "in_review"
    return len(missing)


def _receipts(path: Path) -> dict[str, str]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return dict(db.execute("SELECT run_id, outcome FROM effects"))


def _replay(s: Studio, path: Path, rows: list[Record], restored_at: int) -> None:
    """Reopen the reconciled restore. Compare effects before simulating any new review."""
    assert s.audit_chain.verify(TEAM)["status"] == "ok"
    restored = s.audit_chain.reconcile(TEAM, "release-owner")
    assert restored["sequence"] == restored_at
    approval, returned = rows[2:]
    lost = restored["outcomes"]
    assert [(event["action"], event["request_id"]) for event in lost] == [
        ("review_decision", approval["run"]),
        ("save_result", approval["run"]),
        ("review_decision", returned["run"]),
    ]
    receipts = _receipts(path)
    for row, event in ((approval, lost[0]), (returned, lost[2])):
        assert _send(s, row) == row["reference"]
        assert _intent(s, row)["state"] == "admitted"
        view = admission.read_packet(s, TEAM, "reviewer", row["run"])
        assert view["run"]["status"] == "in_review" and view["freshness"]["state"] == "current"
        assert view["decision_eligibility"] == "eligible"
        assert view["digest"] == event["packet_digest"] == row["packet"]
        assert s.get(admission.RESULTS, row["run"], TEAM, required=False) is None
    projected = packet.saved_result(s.get(admission.RUNS, approval["run"], TEAM)["packet"])
    assert lost[1]["packet_digest"] == approval["packet"]
    assert (
        receipts
        == {
            rows[0]["run"]: digest(s.get(admission.RESULTS, rows[0]["run"], TEAM)),
            approval["run"]: lost[1]["digest"],
        }
        and digest(projected) == lost[1]["digest"]
    ), "Consumer receipt and anchored result differ"

    # Section 5.9 permits fresh human decisions once the release owner reconciles.
    # These are new audited actions, never a decision reconstructed from the receipt.
    _decide(s, approval, "approve")
    _decide(s, returned, "return")
    try:
        _decide(s, approval, "return")
    except Denied as exc:
        assert exc.code == "not_in_review", exc.code
    else:
        raise AssertionError("A second decision replaced an approved restored outcome")
    assert not _effect(s, path, approval), "A restored effect was replayed"
    assert s.get(admission.RESULTS, returned["run"], TEAM, required=False) is None
    route = "senior-review" if projected["route"] != "senior-review" else "standard-review"
    try:
        consume(path, approval["run"], {**projected, "route": route})
    except EffectConflict:
        pass
    else:
        raise AssertionError("A conflicting effect was accepted after restore")
    assert _receipts(path) == receipts
    new = s.audit_chain.entries(TEAM, after=restored_at)
    assert [
        (e["action"], e["request_id"])
        for e in new
        if e["action"] in {"review_decision", "save_result"}
    ] == [(e["action"], e["request_id"]) for e in lost]


def _verify(s: Studio, path: Path, rows: list[Record]) -> str:
    from workflow_studio_sdk.capabilities import for_release

    _legacy(s, rows[0])
    before = s.release(TEAM, rows[0]["release"])
    after = s.release(TEAM, rows[3]["release"])
    assert not for_release(after).export_blocker
    same = (
        before["material"]["spec"]["certified_type"] == after["material"]["spec"]["certified_type"]
    )
    if not same:
        old = for_release(before)
        assert old.export_blocker and not old.caller_targets

    try:
        _send(s, {**rows[0], "source": rows[1]["source"]})
    except Denied as exc:
        assert exc.code == "request_key_reused", exc.code
    else:
        raise AssertionError("A changed source reused a historical request key")
    for index, row in enumerate(rows):
        assert _send(s, row) == row["reference"], "An exact retry changed its original reference"
        assert _intent(s, row)["state"] == "admitted"
        run = s.get(admission.RUNS, row["run"], TEAM)
        assert run["decision"]["packet_digest"] == row["packet"]
        assert (
            digest([run.get("source_mark"), run["receipts"], run["created_at"]])
            == row["observations"]
        )
        if index in (0, 2):
            assert run["status"] == "approved"
            assert not _effect(s, path, row), "An approved effect was replayed"
        else:
            assert run["status"] == "returned"
            assert s.get(admission.RESULTS, row["run"], TEAM, required=False) is None
    for kind in (admission.PENDING, admission.SENT, admission.RUNS, admission.RECORDS):
        assert len(s.keys(kind, TEAM, -1)) == 4, f"Unexpected {kind} count"
    assert len(s.keys(admission.RESULTS, TEAM, -1)) == 2
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert {r[0] for r in db.execute("SELECT run_id FROM effects")} == {
            rows[i]["run"] for i in (0, 2)
        }
    return "same_pin" if same else "export_blocked"


def run(phase: str, directory: Path, state: Record, key: bytes) -> Record:
    database = {
        "seed": "seed",
        "resolve_canvas": "resolve_canvas",
        "resolve_python": "resolve_python",
        "restore": "restore",
        "replay": "restore",
    }.get(phase, "current")
    effects = directory / "effects.sqlite"
    rows = state.setdefault("intents", [])
    report = state.setdefault("report", {})
    with closing(Studio(directory / f"{database}.sqlite", key_provider=lambda: key)) as s:
        assert s.store.lease.held
        if phase == "seed":
            demo_identities.seed_demo(s, TEAM)
            admission.seed_local_scopes(s, TEAM)
            assert s.request_status(TEAM, "requester", ABANDONED, give_up=True).state == "abandoned"
            release = _activate(s, HISTORICAL)
            # The first corpus record was raised by the reviewer and cannot be self-approved.
            rows.extend(_request(s, HISTORICAL, release, index) for index in (4, 1))
            _drain(s, *rows)
            _decide(s, rows[0], "approve")
            assert _effect(s, effects, rows[0])
            rows.append(_request(s, HISTORICAL, release, 2))
        elif phase in ("resolve_canvas", "resolve_python"):
            editor = phase.removeprefix("resolve_")
            report.setdefault("legacy_resolution", {})[editor] = _resolve_legacy(s, editor)
        elif phase == "upgrade":
            report["sqlite_second_open"] = _second_open(directory / "current.sqlite", key)
            _legacy(s, rows[0])
            report["legacy_owner"] = "unresolved"
            assert not _effect(s, effects, rows[0])
            assert _intent(s, rows[2])["state"] == "being_admitted"
            report["scheduler"] = _backfill(s, rows[2])
            _drain(s, rows[2])
            if report["scheduler"] == "legacy_backfilled":
                recovered = s.get(admission.RUNS, rows[2]["run"], TEAM)
                assert recovered["created_at"] == rows[2]["at"]
                assert recovered["packet"]["draft"] is None, "Unknown spend was repeated"

            _decide(s, rows[1], "return")
            for row in rows:
                assert _send(s, row) == row["reference"]
            # Stop claims and close the writer immediately after one new acknowledgement.
            release = _activate(s, CURRENT)
            rows.append(_request(s, CURRENT, release, 3))
        elif phase == "drain":
            _drain(s, rows[3])
        elif phase == "resume":
            _decide(s, rows[2], "approve")
            assert _effect(s, effects, rows[2])
            _decide(s, rows[3], "return")
        elif phase == "restore":
            report["restore_gap"] = _restore(s, effects, rows[2])
        elif phase == "replay":
            _replay(s, effects, rows, report["restore_anchor"])
            report.update(
                restored_effect="suppressed",
                restored_conflict="rejected",
                second_decision="not_in_review",
            )
        elif phase == "verify":
            report["historical_projection"] = _verify(s, effects, rows)
            if report["scheduler"] != "unavailable":
                assert s.get("pricing_v2_queue", "slots", "_store")["count"] == 0
                assert not s.keys("pricing_v2_reservation", TEAM, -1)
            report.update(
                approved=2,
                returned=2,
                effects=2,
                exact_retries=len(rows),
                changed_retry="request_key_reused",
                tombstone="abandoned",
            )
        else:
            raise ValueError("Unknown phase")
        s.audit_chain.flush()
        verification = s.audit_chain.verify(TEAM)
        assert verification["status"] == "ok", verification
        head = s.audit_chain.anchors.head(s._store_id, TEAM)
        assert head and head["sequence"] == verification["sequence"]
        report[f"{phase}_anchor"] = head["sequence"]
    return state
