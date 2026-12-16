"""Who sees a request's content, the record of each read, and retention (lane 9H).

`06-SPECS.md` section 14 (ID-14, OBS-6, DA-04), checked as PC-32 asks: an analyst, a
developer and a release owner can open a run and cannot read its request content; a requester
cannot read another requester's; a reviewer outside the scope cannot read it; each read of
content leaves a record; records past their retention period are deleted, and the task's run
is in the audit record. All data is synthetic and every call stays in process.
"""

from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from workflow_studio_server import content_access, type_packs
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests import sample_type
from studio_tests.test_certified_journey import TEAM, Lab, _decide, _sign_in


@pytest.fixture
def lab(tmp_path: Any, monkeypatch: Any) -> Iterator[Lab]:
    """A demo workspace offering the synthetic ticket type, one client per demo role."""
    sample_type.offer(monkeypatch)
    with ExitStack() as stack:
        studio = Studio(
            tmp_path / "content.sqlite",
            key_provider=disposable_store_key(),
            model_adapter=ScriptedAdapter(),
        )
        stack.callback(studio.close)
        seed_demo(studio, TEAM)
        type_packs.install(
            studio, TEAM, sample_type.PACK, author="developer", approver="release-owner"
        )
        codes = {role: f"synthetic-{role}-content" for role in PERMISSIONS}
        app = create_app(studio, fixture_access={c: (TEAM, r) for r, c in codes.items()})
        yield Lab(studio, {role: _sign_in(stack, app, code) for role, code in codes.items()})


NOT_PERMITTED = content_access.CONTENT_NOT_PERMITTED


def _completed(lab: Lab, key: str) -> tuple[dict[str, Any], dict[str, Any]]:
    release = lab.active(sample_type.pinned_document())
    run, review = lab.to_review(release, key)
    _decide(lab, review)
    lab.work()
    done = lab.run(run["id"])
    assert done["status"] == "completed", done
    return done, review


def _reads(lab: Lab, run_id: str) -> list[dict[str, Any]]:
    return [
        record
        for record in lab.studio.items(content_access.ACCESS_KIND, TEAM, limit=10_000)
        if record["request_id"] == run_id
    ]


def _grant(lab: Lab, subject: str, *rights: str) -> None:
    """Give a synthetic principal rights directly, as lane 7C's role table will."""
    lab.studio.put("principal", subject, TEAM, {"enabled": True, "permissions": list(rights)})


# Who --------------------------------------------------------------------------------------


def test_the_decision_mirrors_the_shared_content_contract():
    person = content_access.Caller("someone", "person", frozenset({"read"}))
    assert content_access.may_read_content(replace(person, object_id="sub"), "sub")
    assert content_access.may_read_content(replace(person, rights=frozenset({"review"})), "sub")
    assert content_access.may_read_content(
        replace(person, rights=frozenset({"read_evidence"})), "sub"
    )
    for rights in ({"read"}, {"read", "activate", "manage_releases"}, {"read", "author"}):
        assert not content_access.may_read_content(replace(person, rights=frozenset(rights)), "sub")
    # A run with no recorded submitter is nobody's own.
    assert not content_access.may_read_content(replace(person, object_id=""), None)
    assert NOT_PERMITTED == "content_not_permitted"
    assert set(content_access.CONTENT_KINDS) == {
        "request",
        "packet",
        "evidence",
        "draft",
        "attachment",
        "result",
    }


def test_the_submitter_and_a_reviewer_read_content_and_each_read_is_recorded(lab):
    done, review = _completed(lab, "entitled-reads-01")
    before = len(_reads(lab, done["id"]))
    for role in ("requester", "reviewer"):
        view = lab[role].get(f"/api/runs/{done['id']}")
        assert view.status_code == 200, view.text
        assert view.json()["inputs"] == done["inputs"]
        assert view.json()["result"] == done["result"]
        packet = lab[role].get(f"/api/reviews/{review['packet']['id']}")
        assert packet.status_code == 200, packet.text
        receipt_id = done["receipts"]["summary"]
        evidence = lab[role].get(f"/api/runs/{done['id']}/evidence/{receipt_id}")
        assert evidence.status_code == 200, evidence.text
        outline = lab[role].get(f"/api/runs/{done['id']}/outline").json()
        assert outline["content"]["visible"] is True
    reads = _reads(lab, done["id"])[: len(_reads(lab, done["id"])) - before]
    kinds = {(r["reader"], r["content"]) for r in reads}
    for role in ("requester", "reviewer"):
        # The run gives request content and its saved result; the summary is an AI draft.
        assert {(role, "request"), (role, "result"), (role, "packet"), (role, "draft")} <= kinds
    for record in reads:
        assert set(record) == {"reader", "request_id", "content", "read_at"}
        datetime.fromisoformat(record["read_at"])


@pytest.mark.parametrize("role", ["analyst", "developer", "release-owner", "rule-owner"])
def test_a_reader_without_entitlement_opens_the_run_without_its_content(lab, role):
    done, review = _completed(lab, f"withheld-{role}-01")
    before = len(_reads(lab, done["id"]))

    refused = lab[role].get(f"/api/runs/{done['id']}")
    assert (refused.status_code, refused.json()["code"]) == (403, NOT_PERMITTED), refused.text
    receipt_id = done["receipts"]["summary"]
    evidence = lab[role].get(f"/api/runs/{done['id']}/evidence/{receipt_id}")
    assert (evidence.status_code, evidence.json()["code"]) == (403, NOT_PERMITTED)
    packet = lab[role].get(f"/api/reviews/{review['packet']['id']}")
    assert (packet.status_code, packet.json()["code"]) == (403, NOT_PERMITTED)
    assert review["packet"]["id"] not in {
        r["packet"]["id"] for r in lab[role].get("/api/reviews").json()
    }

    outline = lab[role].get(f"/api/runs/{done['id']}/outline")
    assert outline.status_code == 200, outline.text
    body = outline.json()
    assert body["id"] == done["id"] and body["status"] == "completed"
    assert (body["release_id"], body["version"]) == (done["release_id"], done["version"])
    assert [s["node_id"] for s in body["steps"]] == [s["node_id"] for s in done["steps"]]
    assert all(
        set(s) <= {"sequence", "node_id", "label", "status", "time", "outcome", "code"}
        for s in body["steps"]
    )
    assert body["decision"]["status"] == "approved"
    assert body["decision"]["decided_by"] == "reviewer" and body["decision"]["decided_at"]
    assert body["content"] == {"visible": False, "who": content_access.WHO_CAN_SEE}
    for withheld in ("inputs", "result", "receipts", "fields", "packet"):
        assert withheld not in body
    assert done["result"]["fields"]["queue"] not in repr(body)
    # A refusal and an outline write no access record.
    assert len(_reads(lab, done["id"])) == before


def test_a_requester_cannot_read_another_requesters_request(lab):
    done, review = _completed(lab, "other-requester-01")
    _grant(lab, "second-requester", "read", "submit")
    with ExitStack() as stack:
        app = create_app(
            lab.studio, fixture_access={"synthetic-second": (TEAM, "second-requester")}
        )
        other = _sign_in(stack, app, "synthetic-second")
        refused = other.get(f"/api/runs/{done['id']}")
        assert (refused.status_code, refused.json()["code"]) == (403, NOT_PERMITTED)
        assert other.get(f"/api/runs/{done['id']}/outline").status_code == 200


def test_a_reviewer_outside_the_scope_cannot_read_it(lab, monkeypatch):
    done, review = _completed(lab, "outside-scope-01")
    pack = type_packs.get(sample_type.TYPE.id)

    def outside(service: Any, team: str, actor: str, permission: str) -> None:
        if actor == "reviewer" and permission == "read":
            raise Denied("permission_denied", "Outside this synthetic scope.", 403)

    monkeypatch.setattr(
        type_packs, "get", lambda type_id, version=None: replace(pack, authorize=outside)
    )
    before = len(_reads(lab, done["id"]))
    for path in (
        f"/api/runs/{done['id']}",
        f"/api/runs/{done['id']}/outline",
        f"/api/reviews/{review['packet']['id']}",
        f"/api/runs/{done['id']}/evidence/{done['receipts']['summary']}",
    ):
        refused = lab["reviewer"].get(path)
        assert refused.status_code == 403, (path, refused.text)
    assert len(_reads(lab, done["id"])) == before
    # The submitter, inside the scope, still reads it.
    assert lab["requester"].get(f"/api/runs/{done['id']}").status_code == 200


def test_an_auditor_reads_content_and_lists_the_reads_of_a_request(lab):
    done, _ = _completed(lab, "auditor-01")
    # Lane 7C adds the Auditor role; here a synthetic principal holds its two read rights.
    _grant(lab, "auditor", "read", "read_evidence")
    with ExitStack() as stack:
        app = create_app(lab.studio, fixture_access={"synthetic-auditor": (TEAM, "auditor")})
        auditor = _sign_in(stack, app, "synthetic-auditor")
        assert auditor.get(f"/api/runs/{done['id']}").status_code == 200
        listed = auditor.get(f"/api/runs/{done['id']}/access-records")
        assert listed.status_code == 200, listed.text
        records = listed.json()
        assert {r["request_id"] for r in records} == {done["id"]}
        assert ("auditor", "request") in {(r["reader"], r["content"]) for r in records}
        assert ("requester", "request") in {(r["reader"], r["content"]) for r in records}

    for role in ("requester", "reviewer", "release-owner"):
        refused = lab[role].get(f"/api/runs/{done['id']}/access-records")
        assert refused.status_code == 403, refused.text


def test_content_is_not_shown_when_its_read_cannot_be_recorded(lab, monkeypatch):
    done, _ = _completed(lab, "unrecorded-01")

    def failing(*args: Any, **kwargs: Any) -> None:
        raise Denied("service_unavailable", "The synthetic store refused the write.", 500)

    monkeypatch.setattr(content_access, "record_read", failing)
    refused = lab["requester"].get(f"/api/runs/{done['id']}")
    assert refused.status_code == 500
    assert done["result"]["fields"]["queue"] not in refused.text


# Retention --------------------------------------------------------------------------------


def test_retention_settings_are_days_and_a_missing_one_keeps_everything():
    assert content_access.retention_policy({}) == content_access.RetentionPolicy()
    assert not content_access.RetentionPolicy().any()
    policy = content_access.retention_policy(
        {
            "STUDIO_RETENTION_REQUESTS_DAYS": "30",
            "STUDIO_RETENTION_ACCESS_RECORDS_DAYS": "365",
        }
    )
    assert policy.requests == timedelta(days=30)
    assert policy.access_records == timedelta(days=365)
    assert policy.deleted_drafts is None
    for bad in ("0", "-1", "thirty", "1.5", " 3"):
        with pytest.raises(ValueError) as error:
            content_access.retention_policy({"STUDIO_RETENTION_REQUESTS_DAYS": bad})
        assert "STUDIO_RETENTION_REQUESTS_DAYS" in str(error.value)
        assert bad.strip() not in str(error.value) or bad.strip() == ""


class SyntheticWriter:
    """A test stand-in for lane 7E's `audit_retention.apply`, to its contract: delete exactly
    the selection inside the open transaction, keep keyed request rows as content-free
    tombstones, strip saved form inputs, and write one content-free audit record. The real
    writer is exercised where lane 7E is composed with this lane."""

    def __call__(self, service: Any, team: str, deleted: Any, *, now: Any, **periods: Any) -> None:
        from workflow_studio_server import finance, governance

        assert service.db.in_transaction
        runs = set(deleted["requests"])
        for run_id in runs:
            run = service.get("run", run_id, team)
            rows = [("run", run_id), ("checkpoint_head", run_id)]
            rows += [
                (k, r) for r in run["receipts"].values() for k in ("receipt", "receipt_source")
            ]
            if run.get("_review_id"):
                rows.append(("review", run["_review_id"]))
            rows += [
                ("checkpoint", k)
                for k in service.keys("checkpoint", team, 10**6)
                if k.startswith(run_id + ".")
            ]
            for kind, key in rows:
                service.db.execute(
                    "DELETE FROM documents WHERE kind=? AND id=? AND team=?", (kind, key, team)
                )
        for key in service.keys("request", team, 10**6):
            if service.get("request", key, team)["run_id"] in runs:
                saved = service.get("type_request", key, team, required=False)
                if saved and "inputs" in saved:
                    body = {k: v for k, v in saved.items() if k != "inputs"}
                    finance.write(service, team, "type_request", key, {**body, "retained": True})
        for key in deleted["access_records"]:
            service.db.execute(
                "DELETE FROM documents WHERE kind=? AND id=? AND team=?",
                (content_access.ACCESS_KIND, key, team),
            )
        counts = {name: len(deleted[name]) for name in content_access.RETENTION_SETTINGS}
        governance.audit(
            service,
            team,
            "studio",
            content_access.RETENTION_ACTION,
            ";".join(f"{k}={v}" for k, v in counts.items()),
            digest({k: sorted(v) for k, v in deleted.items()}),
        )


@pytest.fixture
def writer(monkeypatch: Any) -> Any:
    """Lane 7E's audited writer where it is composed, otherwise the stand-in."""
    if content_access.writer_available():
        return content_access.default_writer()
    double = SyntheticWriter()
    monkeypatch.setattr(content_access, "_writer", double)
    return double


@pytest.fixture
def no_writer(monkeypatch: Any) -> None:
    monkeypatch.setattr(content_access, "_writer", None)


def test_configured_retention_fails_closed_without_the_audited_writer(lab, no_writer):
    done, _ = _completed(lab, "fail-closed-01")
    audits = len(lab.studio.items("security_audit", TEAM, limit=10_000))
    policy = content_access.RetentionPolicy(requests=timedelta(days=1))
    assert not content_access.writer_available()
    for attempt in (content_access.run_retention, content_access.retention_due):
        with pytest.raises(Denied) as refused:
            attempt(lab.studio, TEAM, policy, now=_later(30))
        assert refused.value.code == content_access.RETENTION_UNAVAILABLE
    assert lab.studio.get("run", done["id"], TEAM)
    assert len(lab.studio.items("security_audit", TEAM, limit=10_000)) == audits
    assert lab.studio.get("retention_state", "daily", TEAM, required=False) is None


def _later(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def test_with_no_period_set_nothing_is_deleted_and_nothing_is_audited(lab):
    done, _ = _completed(lab, "keep-everything-01")
    audits = len(lab.studio.items("security_audit", TEAM, limit=10_000))
    assert content_access.run_retention(lab.studio, TEAM, content_access.RetentionPolicy()) is None
    assert lab.studio.get("run", done["id"], TEAM)
    assert len(lab.studio.items("security_audit", TEAM, limit=10_000)) == audits


def test_retention_deletes_what_passed_its_period_and_audits_the_run_once(lab, writer):
    done, review = _completed(lab, "retention-01")
    lab["requester"].get(f"/api/runs/{done['id']}")
    reads = _reads(lab, done["id"])
    assert reads
    release = lab.studio.get("release", done["release_id"], TEAM)
    governance = lab.studio.get("release_governance", done["release_id"], TEAM)
    audits = lab.studio.items("security_audit", TEAM, limit=10_000)

    policy = content_access.RetentionPolicy(
        requests=timedelta(days=30), access_records=timedelta(days=60)
    )
    # Not yet past either period: nothing goes, and the run is still audited.
    kept = content_access.run_retention(lab.studio, TEAM, policy, now=_later(10))
    assert kept is not None and kept.counts == {
        "requests": 0,
        "access_records": 0,
        "deleted_drafts": 0,
    }
    assert lab.studio.get("run", done["id"], TEAM)

    deleted = content_access.run_retention(lab.studio, TEAM, policy, now=_later(31))
    assert deleted is not None
    assert deleted.counts == {"requests": 1, "access_records": 0, "deleted_drafts": 0}
    for kind, key in (
        ("run", done["id"]),
        ("review", review["packet"]["id"]),
        *(("receipt", receipt_id) for receipt_id in done["receipts"].values()),
        ("checkpoint_head", done["id"]),
    ):
        assert lab.studio.get(kind, key, TEAM, required=False) is None, (kind, key)
    assert not [k for k in lab.studio.keys("checkpoint", TEAM, 10_000) if k.startswith(done["id"])]
    # The keyed request record stays, content-free, so its key stays consumed.
    [tombstone] = [
        r for r in lab.studio.items("request", TEAM, limit=10_000) if r["run_id"] == done["id"]
    ]
    assert set(tombstone) == {"digest", "run_id", "actor"}
    replayed = lab.submit(done["release_id"], done["inputs"], "retention-01")
    assert (replayed.status_code, replayed.json()["code"]) == (409, "request_retained")
    assert lab.studio.get("run", done["id"], TEAM, required=False) is None
    # The access records have their own, longer period.
    assert len(_reads(lab, done["id"])) == len(reads)
    # Versions, approvals and the audit record are never deleted by it.
    assert lab.studio.get("release", done["release_id"], TEAM) == release
    assert lab.studio.get("release_governance", done["release_id"], TEAM) == governance
    after = lab.studio.items("security_audit", TEAM, limit=10_000)
    assert after[len(after) - len(audits) :] == audits

    swept = content_access.run_retention(lab.studio, TEAM, policy, now=_later(61))
    assert swept is not None and swept.counts["access_records"] == len(reads)
    assert _reads(lab, done["id"]) == []

    runs = [
        r
        for r in lab.studio.items("security_audit", TEAM, limit=10_000)
        if r["action"] == "retention"
    ]
    assert len(runs) == 3
    newest = runs[0]
    assert newest["actor"] == "studio"
    assert newest["target"] == f"requests=0;access_records={len(reads)};deleted_drafts=0"
    assert newest["digest"] == swept.ids_digest
    middle = runs[1]
    assert middle["target"] == "requests=1;access_records=0;deleted_drafts=0"
    assert middle["digest"] == digest(
        {"requests": [done["id"]], "access_records": [], "deleted_drafts": []}
    )


def test_retention_leaves_unfinished_runs_and_the_audit_holds_no_content(lab, writer):
    release = lab.active(sample_type.pinned_document())
    waiting, _ = lab.to_review(release, "still-waiting-01")
    policy = content_access.RetentionPolicy(requests=timedelta(days=1))
    report = content_access.run_retention(lab.studio, TEAM, policy, now=_later(400))
    assert report is not None and report.counts["requests"] == 0
    assert lab.studio.get("run", waiting["id"], TEAM)["status"] == "awaiting_review"
    audit = lab.studio.items("security_audit", TEAM, limit=1)[0]
    assert audit["action"] == "retention"
    for value in waiting["inputs"].values():
        assert str(value) not in audit["target"]


def test_the_daily_task_runs_at_most_once_a_day(lab, writer):
    _completed(lab, "daily-01")
    policy = content_access.RetentionPolicy(requests=timedelta(days=30))
    first = content_access.retention_due(lab.studio, TEAM, policy, now=_later(0))
    assert first is not None
    assert content_access.retention_due(lab.studio, TEAM, policy, now=_later(0)) is None
    tomorrow = (datetime.now(UTC) + timedelta(days=1, minutes=1)).isoformat()
    assert content_access.retention_due(lab.studio, TEAM, policy, now=tomorrow) is not None
    assert (
        content_access.retention_due(
            lab.studio, TEAM, content_access.RetentionPolicy(), now=_later(9)
        )
        is None
    )


# The task inside the hosted Studio --------------------------------------------------------


def test_hosted_start_refuses_retention_it_cannot_audit(no_writer):
    from workflow_studio_server import hosted

    assert hosted.load_config({}).retention == content_access.RetentionPolicy()
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config({"STUDIO_RETENTION_ACCESS_RECORDS_DAYS": "400"})
    assert error.value.code == "retention_unavailable"


def test_hosted_start_refuses_a_malformed_period_and_names_only_the_setting(writer):
    from workflow_studio_server import hosted

    config = hosted.load_config({"STUDIO_RETENTION_ACCESS_RECORDS_DAYS": "400"})
    assert config.retention.access_records == timedelta(days=400)
    with pytest.raises(hosted.HostedConfigError) as error:
        hosted.load_config({"STUDIO_RETENTION_REQUESTS_DAYS": "ninety"})
    assert error.value.code == "invalid_retention"
    assert "STUDIO_RETENTION_REQUESTS_DAYS" in error.value.message
    assert "ninety" not in error.value.message


def test_the_hosted_worker_runs_the_daily_task(tmp_path, writer):
    import time

    from fastapi.testclient import TestClient
    from workflow_studio_server import entra, hosted
    from workflow_studio_server.row_auth import disposable_store_key
    from workflow_studio_server.runtime import Studio

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    config = hosted.load_config({"STUDIO_RETENTION_REQUESTS_DAYS": "30"})
    service = Studio(tmp_path / "hosted.sqlite", key_provider=disposable_store_key())
    try:
        app = hosted.create_hosted_app(config, service, ui_directory=ui)
        with TestClient(app, base_url="http://127.0.0.1:8787"):
            deadline = time.monotonic() + 10
            audited: list[dict[str, Any]] = []
            while time.monotonic() < deadline and not audited:
                with service.lock:
                    audited = [
                        record
                        for record in service.items("security_audit", entra.TEAM, limit=10_000)
                        if record["action"] == content_access.RETENTION_ACTION
                    ]
                time.sleep(0.05)
        assert len(audited) == 1
        assert audited[0]["target"] == "requests=0;access_records=0;deleted_drafts=0"
    finally:
        service.close()


def test_the_retention_writer_gets_lane_7e_s_contract_and_must_return_its_event(lab):
    done, review = _completed(lab, "audit-seam-01")
    told: list[dict[str, Any]] = []

    def apply(service: Any, team: str, deleted: Any, **periods: Any) -> None:
        told.append({"team": team, "deleted": {k: list(v) for k, v in deleted.items()}, **periods})

    policy = content_access.RetentionPolicy(
        requests=timedelta(days=1), deleted_drafts=timedelta(days=5)
    )
    # A writer that leaves no chained event cannot be proved; the whole run refuses.
    with pytest.raises(Denied) as refused:
        content_access.run_retention(lab.studio, TEAM, policy, now=_later(2), apply=apply)
    assert refused.value.code == content_access.RETENTION_UNAVAILABLE
    assert len(told) == 1
    call = told[0]
    assert call["deleted"] == {"requests": [done["id"]], "access_records": [], "deleted_drafts": []}
    assert call["requests"] == timedelta(days=1) and call["access_records"] is None
    assert call["deleted_drafts"] == timedelta(days=5)
    assert call["now"].tzinfo is not None
    assert lab.studio.get("run", done["id"], TEAM)
    assert lab.studio.get(content_access.RETAINED_KIND, done["id"], TEAM, required=False) is None


def _status(client: Any, key: str) -> Any:
    return client.get(f"/api/submissions/by-key/{key}")


def _give_up(client: Any, key: str) -> Any:
    return client.post("/api/submissions/by-key/give-up", json={"key": key})


def _three(lab: Lab, run: dict[str, Any], key: str, role: str = "requester") -> set[Any]:
    """Replay, status by key and give-up, each as `role`: their (status, code) answers."""
    replay = lab[role].post(
        "/api/submissions",
        json={"release_id": run["release_id"], "inputs": run["inputs"], "idempotency_key": key},
    )
    answers = {(replay.status_code, replay.json().get("code"))}
    for response in (_status(lab[role], key), _give_up(lab[role], key)):
        body = response.json()
        answers.add((response.status_code, body.get("code") or body.get("state")))
    return answers


def test_a_retained_key_answers_the_same_at_every_door_and_only_to_its_owner(lab, writer):
    release = lab.active(sample_type.pinned_document())
    keep, review = lab.to_review(release, "door-retained-01")
    _decide(lab, review)
    lab.work()
    runs_before = len(lab.studio.items("run", TEAM, limit=10_000))
    policy = content_access.RetentionPolicy(requests=timedelta(days=1))
    assert content_access.run_retention(lab.studio, TEAM, policy, now=_later(2)) is not None
    assert content_access.retention_proven(lab.studio, TEAM, keep["id"])
    for _ in range(2):  # a retry gets the same answer and makes nothing
        assert _three(lab, keep, "door-retained-01") == {(409, "request_retained")}
    assert len(lab.studio.items("run", TEAM, limit=10_000)) == runs_before - 1
    # Another caller learns nothing about the key, and cannot take it over.
    other = lab["developer"]
    assert _status(other, "door-retained-01").json()["state"] == "unrecorded"
    taken = other.post(
        "/api/submissions",
        json={
            "release_id": keep["release_id"],
            "inputs": keep["inputs"],
            "idempotency_key": "door-retained-01",
        },
    )
    assert taken.status_code == 409 and taken.json()["code"] != "request_retained"
    assert len(lab.studio.items("run", TEAM, limit=10_000)) == runs_before - 1


def test_a_run_lost_without_proof_is_a_fault_at_every_door(lab, writer):
    release = lab.active(sample_type.pinned_document())
    lost, review = lab.to_review(release, "door-lost-01")
    _decide(lab, review)
    lab.work()
    from workflow_studio_server.store.testing import connection

    with connection(lab.studio):
        connection(lab.studio).execute(
            "DELETE FROM documents WHERE kind='run' AND id=? AND team=?", (lost["id"], TEAM)
        )
    assert not content_access.retention_proven(lab.studio, TEAM, lost["id"])
    for _ in range(2):
        assert _three(lab, lost, "door-lost-01") == {(409, "request_integrity")}
    assert lab.studio.get("run", lost["id"], TEAM, required=False) is None


def test_a_proof_for_another_run_or_a_forged_one_proves_nothing(lab, writer):
    release = lab.active(sample_type.pinned_document())
    first, review = lab.to_review(release, "door-forged-01")
    _decide(lab, review)
    lab.work()
    policy = content_access.RetentionPolicy(requests=timedelta(days=1))
    content_access.run_retention(lab.studio, TEAM, policy, now=_later(2))
    second, review = lab.to_review(release, "door-forged-02")
    _decide(lab, review)
    lab.work()
    from workflow_studio_server.store.testing import connection

    proof = lab.studio.get(content_access.RETAINED_KIND, first["id"], TEAM)
    with connection(lab.studio):
        connection(lab.studio).execute(
            "DELETE FROM documents WHERE kind='run' AND id=? AND team=?", (second["id"], TEAM)
        )
        # The first run's pointer copied under the second run's ID, unsigned for it.
        connection(lab.studio).execute(
            "INSERT INTO documents (kind, id, team, body, digest) "
            "SELECT kind, ?, team, body, digest FROM documents WHERE kind=? AND id=? AND team=?",
            (second["id"], content_access.RETAINED_KIND, first["id"], TEAM),
        )
    assert proof["run_id"] == first["id"]
    assert not content_access.retention_proven(lab.studio, TEAM, second["id"])
    assert _three(lab, second, "door-forged-02") == {(409, "request_integrity")}


def test_a_typed_request_keeps_only_its_form_digest_and_its_key_stays_consumed(lab, writer):
    release = lab.active(sample_type.pinned_document())
    form = {"age_minutes": "10", "severity": "normal", "contract_tier": "standard"}
    path = f"/api/releases/{release['id']}/requests"
    sent = lab["requester"].post(path, json={"form": form, "idempotency_key": "typed-keep-01"})
    assert sent.status_code == 202, sent.text
    run_id = sent.json()["id"]
    lab.work()
    review = lab["reviewer"].get(f"/api/reviews/{lab.run(run_id)['approval']['review_id']}")
    _decide(lab, review.json())
    lab.work()
    policy = content_access.RetentionPolicy(requests=timedelta(days=1))
    assert content_access.run_retention(lab.studio, TEAM, policy, now=_later(2)) is not None
    # The saved form inputs are content and go; what may stay is content-free.
    for key in lab.studio.keys("type_request", TEAM, 10_000):
        assert "inputs" not in lab.studio.get("type_request", key, TEAM)
    again = lab["requester"].post(path, json={"form": form, "idempotency_key": "typed-keep-01"})
    assert (again.status_code, again.json()["code"]) == (409, "request_retained")
    assert len(lab.studio.items("run", TEAM, limit=10_000)) == 0


def test_the_decision_answer_is_a_recorded_read_of_its_packet(lab):
    release = lab.active(sample_type.pinned_document())
    run, review = lab.to_review(release, "decision-read-01")
    before = len(_reads(lab, run["id"]))
    _decide(lab, review)
    new = _reads(lab, run["id"])[: len(_reads(lab, run["id"])) - before]
    assert [(r["reader"], r["content"]) for r in new] == [("reviewer", "packet")]


def test_an_original_pricing_request_is_gated_like_any_other(tmp_path):
    from studio_tests.test_release_suspension import workspace
    from studio_tests.test_review_status import pricing_release, pricing_review

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "pricing-content")
        release_id = pricing_release(space)
        review_id = pricing_review(space, release_id, "ACR-0101")
        packet = space["reviewer"].http.get(f"/api/reviews/{review_id}").json()["packet"]
        run_id = packet["run_id"]
        for role in ("analyst", "developer", "release-owner"):
            http = space[role].http
            refused = http.get(f"/api/runs/{run_id}")
            assert (refused.status_code, refused.json()["code"]) == (403, NOT_PERMITTED), role
            outline = http.get(f"/api/runs/{run_id}/outline")
            assert outline.status_code == 200 and outline.json()["content"]["visible"] is False
            assert http.get(f"/api/reviews/{review_id}").status_code == 403
            assert http.get("/api/finance/cases/ACR-0101").status_code == 403
        for role in ("requester", "reviewer"):
            http = space[role].http
            assert http.get(f"/api/runs/{run_id}").status_code == 200, role
            assert http.get(f"/api/runs/{run_id}/outline").json()["content"]["visible"] is True
        case = space["requester"].http.get("/api/finance/cases/ACR-0101")
        assert case.status_code == 200, case.text
        reads = [
            (r["reader"], r["content"])
            for r in space.studio.items(content_access.ACCESS_KIND, "lab", limit=10_000)
            if r["request_id"] == content_access.CASE_PREFIX + "ACR-0101"
        ]
        assert ("requester", "request") in reads


def test_a_run_that_names_a_parent_or_children_is_kept_for_investigation(tmp_path, writer):
    # No workflow embeds another (BU-06), so a run that names a family is not one this
    # build made: retention leaves it for investigation and removes an ordinary run.
    from fastapi.testclient import TestClient

    from studio_tests import test_custom_logic_runtime as logic

    service = Studio(tmp_path / "family.sqlite", key_provider=disposable_store_key())
    try:
        with TestClient(create_app(service)) as client:
            logic.identity(client.app, client)
            saved = logic.checked(logic.save_rule(client, logic.support(), workflow=None))
            frozen = logic.checked(logic.publish_rule(client, saved))
            logic.checked(logic.save_workflow(client, logic.create_workflow(frozen)))
            release = logic.checked(logic.publish_workflow(client, "intake"))
            run = logic.submit(client, release, {"backlog": 11}, "retention-family-01")
            while service.work_next():
                pass
            done = logic.read(client, run)
            assert done["status"] == "completed", done
        policy = content_access.RetentionPolicy(requests=timedelta(days=1))
        stored = service.get("run", run["id"], "lab")
        from workflow_studio_server import finance

        for family in ({"_children": {"call": "run_" + "0" * 24}}, {"_parent": {"run": "x"}}):
            with service.joined():
                aged = {**stored, **family, "finished_at": "2000-01-01T00:00:00+00:00"}
                finance.write(service, "lab", "run", run["id"], aged)
            kept = content_access.run_retention(service, "lab", policy, now=_later(2))
            assert kept is not None and kept.counts["requests"] == 0
            assert service.get("run", run["id"], "lab")

        with service.joined():
            aged = {**stored, "finished_at": "2000-01-01T00:00:00+00:00"}
            finance.write(service, "lab", "run", run["id"], aged)
        gone = content_access.run_retention(service, "lab", policy, now=_later(2))
        assert gone is not None and gone.deleted["requests"] == [run["id"]]
        assert service.items("run", "lab", limit=10_000) == []
    finally:
        service.close()


def test_review_status_follows_the_packet_s_entitlement(lab):
    release = lab.active(sample_type.pinned_document())
    run, review = lab.to_review(release, "status-entitlement-01")
    review_id = review["packet"]["id"]
    for role in ("analyst", "release-owner"):
        single = lab[role].get(f"/api/review-status/{review_id}")
        assert (single.status_code, single.json()["code"]) == (403, NOT_PERMITTED)
        assert review_id not in {e["review_id"] for e in lab[role].get("/api/review-status").json()}
    for role in ("requester", "reviewer"):
        assert lab[role].get(f"/api/review-status/{review_id}").status_code == 200


def test_whoever_writes_a_finance_case_reads_it_back_and_nobody_else_does(tmp_path):
    from workflow_studio_server import pricing_demo

    from studio_tests.test_release_suspension import workspace

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "case-writer")
        dossier = pricing_demo.fresh_input(space.clock(), acr_id="ACR-0202")["dossier"]
        from workflow_studio_sdk.finance import FinanceClient

        FinanceClient(space["requester"].client).update_case(
            "ACR-0202", dossier, expected_generation=0, request_key="case-writer-01"
        )
        own = space["requester"].http.get("/api/finance/cases/ACR-0202")
        assert own.status_code == 200 and own.json()["dossier"] == dossier
        for role in ("analyst", "release-owner"):
            refused = space[role].http.get("/api/finance/cases/ACR-0202")
            assert refused.status_code == 403, (role, refused.text)
        listed = space["analyst"].http.get("/api/finance/cases")
        if listed.status_code == 200:
            assert (
                "dossier" not in listed.text and dossier["documents"][0]["text"] not in listed.text
            )


def test_an_attachment_goes_to_the_entitled_and_its_download_is_in_the_record_of_reads(tmp_path):
    import httpx
    from fastapi.testclient import TestClient
    from workflow_studio_server import attachment_reviews, demo_identities, finance, pricing_demo
    from workflow_studio_server.broker.attachments import AttachmentBroker
    from workflow_studio_server.broker.source_http import HttpContractSource
    from workflow_studio_server.mock_source import SyntheticPricingSource

    from studio_tests.pricing_fixtures import qualify_pricing_draft
    from studio_tests.security_fixtures import enroll_test_principal

    source = SyntheticPricingSource()
    adapter = HttpContractSource(
        "http://localhost", "synthetic", transport=httpx.MockTransport(source)
    )
    broker = AttachmentBroker(adapter, None)
    source_request = next(case.request for case in source.corpus.cases if case.request.attachments)
    manifest, _ = broker.manifest(source_request.acr_id, edition=source_request.edition)
    item = manifest[0]
    service = Studio(tmp_path / "attachments.sqlite", key_provider=disposable_store_key())
    try:
        demo_identities.seed_demo(service, TEAM)
        _grant_store = service.get("principal", "reviewer", TEAM)
        service.put(
            "principal",
            "auditor",
            TEAM,
            {"enabled": True, "permissions": ["read", "read_evidence"]},
        )
        service.put(
            "finance_grant", "auditor", TEAM, service.get("finance_grant", "reviewer", TEAM)
        )
        spec = pricing_demo.workflow()
        revision = service.save(TEAM, spec, 0, actor="analyst")["revision"]
        qualify_pricing_draft(service, revision)
        release = service.publish(TEAM, spec.id, revision, actor="analyst")
        service.activate(TEAM, release["id"], actor="release-owner")
        with TestClient(create_app(service, attachment_broker=broker)) as client:
            enroll_test_principal(client, "requester")
            headers = {"x-studio-csrf": client.get("/api/session").json()["csrf"]}
            inputs = pricing_demo.fresh_input(service.clock())
            dossier = inputs["dossier"]
            case = {"expected_generation": 0, "request_key": "attach-case", "dossier": dossier}
            assert client.put(
                f"/api/finance/cases/{dossier['acr_id']}", headers=headers, json=case
            ).is_success
            body = {"release_id": release["id"], "inputs": inputs, "idempotency_key": "attach-run"}
            assert client.post("/api/submissions", headers=headers, json=body).status_code == 202
            assert service.work_next()
            packet = client.get("/api/reviews").json()[0]["packet"]
            attachment_reviews.bind_manifest(
                service,
                TEAM,
                packet["run_id"],
                request_id=source_request.acr_id,
                edition=source_request.edition,
                division=finance.DIVISION,
                files=manifest,
            )
            document = f"/api/reviews/{packet['id']}/attachments/{item.attachment_id}"
            for role, status in (("analyst", 403), ("release-owner", 403), ("reviewer", 200)):
                client.cookies.clear()
                enroll_test_principal(client, role)
                assert client.get(document).status_code == status, role
            client.cookies.clear()
            enroll_test_principal(client, "auditor")
            reads = client.get(f"/api/runs/{packet['run_id']}/access-records")
            assert reads.status_code == 200, reads.text
            assert ("reviewer", "attachment") in {(r["reader"], r["content"]) for r in reads.json()}
            assert ("requester", "packet") in {(r["reader"], r["content"]) for r in reads.json()}
    finally:
        service.close()


def test_revoking_a_grant_or_a_right_stops_the_next_content_read(tmp_path):
    from workflow_studio_server import recording, scope_grants

    from studio_tests.test_release_suspension import workspace
    from studio_tests.test_review_status import pricing_release, pricing_review

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "revocation")
        release_id = pricing_release(space)
        review_id = pricing_review(space, release_id, "ACR-0303")
        run_id = space["reviewer"].http.get(f"/api/reviews/{review_id}").json()["packet"]["run_id"]
        reviewer = space["reviewer"].http
        assert reviewer.get(f"/api/runs/{run_id}").status_code == 200

        # Lane 7C: the reviewer's pricing scope is removed; the next read is refused.
        scope_grants.change(space.studio, "lab", "release-owner", "pricing-review", "reviewer", [])
        assert reviewer.get(f"/api/runs/{run_id}").status_code == 403
        assert reviewer.get(f"/api/runs/{run_id}/outline").status_code == 403
        scope_grants.change(
            space.studio, "lab", "release-owner", "pricing-review", "reviewer", ["*"]
        )
        assert reviewer.get(f"/api/runs/{run_id}").status_code == 200

        # The review right is removed; the run still opens, its content does not.
        held = space.studio.get("principal", "reviewer", "lab")
        recording.principal(
            space.studio,
            "lab",
            "release-owner",
            "reviewer",
            {**held, "permissions": [p for p in held["permissions"] if p != "review"]},
            action="revoke",
            removed_right="review",
            actor_kind="person",
        )
        refused = reviewer.get(f"/api/runs/{run_id}")
        assert (refused.status_code, refused.json()["code"]) == (403, NOT_PERMITTED)
        assert reviewer.get(f"/api/runs/{run_id}/outline").json()["content"]["visible"] is False
        assert space.studio.audit_chain.verify("lab")["status"] == "ok"
