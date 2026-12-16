"""Lane 9D on lane 7E (06-SPECS sections 5 and 9): what a database restore does to versions.

A decline and a retirement are restrictions: the reconciliation applies each lost one again.
A certification record is a grant: it is listed for a person to enter again, never re-entered.
"""

import shutil

import pytest
from workflow_studio_server import governance, type_packs, versions
from workflow_studio_server.contracts import Denied
from workflow_studio_server.runtime import Studio

TEAM = "lab"
OWNER = "publisher"


def _restored(tmp_path, before, after):
    """Run `before`, back the store up, run `after`, then put the backup back."""
    path, backup = tmp_path / "studio.sqlite", tmp_path / "backup.sqlite"
    s = Studio(path)
    try:
        state = before(s)
    finally:
        s.close()
    shutil.copyfile(path, backup)
    s = Studio(path)
    try:
        after(s, state)
    finally:
        s.close()
    shutil.copyfile(backup, path)
    return Studio(path), state


def test_a_lost_decline_is_applied_again(tmp_path):
    def before(s):
        return s.publish(TEAM, "service-brief", 1)["id"]

    def after(s, release):
        s.decline(TEAM, release, actor=OWNER, reason="Synthetic: needs another case")

    s, release = _restored(tmp_path, before, after)
    try:
        assert governance.state(s, TEAM, release)["status"] == "published"
        with pytest.raises(Denied, match="restore_reconciliation_required"):
            s.activate(TEAM, release, actor=OWNER)
        report = s.audit_chain.reconcile(TEAM, OWNER)
        assert [row["action"] for row in report["restrictions"]] == ["decline"]
        assert governance.state(s, TEAM, release)["status"] == "declined"
        with pytest.raises(Denied, match="release_state"):
            s.activate(TEAM, release, actor=OWNER)
        assert s.audit_chain.verify(TEAM)["status"] == "ok"
    finally:
        s.close()


@pytest.mark.parametrize("suspended", [False, True])
def test_a_lost_retirement_is_applied_again(tmp_path, suspended):
    def before(s):
        release = s.publish(TEAM, "service-brief", 1)["id"]
        s.activate(TEAM, release, actor=OWNER)
        if suspended:
            s.quarantine(TEAM, release, actor=OWNER)
        return release

    def after(s, release):
        s.retire(TEAM, release, actor=OWNER)

    s, release = _restored(tmp_path, before, after)
    try:
        report = s.audit_chain.reconcile(TEAM, OWNER)
        assert [row["action"] for row in report["restrictions"]] == ["retire"]
        assert governance.state(s, TEAM, release)["status"] == "retired"
        # New requests are refused either way.
        with pytest.raises(Denied, match="release_retired"):
            governance.require_active(s, TEAM, release)
        # Waiting work keeps the 14 days only when the version was retired while active.
        if suspended:
            with pytest.raises(Denied, match="release_retired"):
                versions.require_runnable(s, TEAM, release)
        else:
            versions.require_runnable(s, TEAM, release)
        assert s.audit_chain.verify(TEAM)["status"] == "ok"
    finally:
        s.close()


def test_a_lost_certification_record_is_listed_and_not_entered_again(tmp_path):
    kind = type_packs.packs()[0].descriptor
    entry = versions.CertificationEntry(
        type_id=kind.id,
        version=kind.version,
        process_owner="00000000-0000-4000-8000-000000000001",
        security_reviewer="00000000-0000-4000-8000-000000000002",
        signed_on="2026-12-10",
        filed_at="Synthetic review folder, item 1",
    )

    def before(s):
        return None

    def after(s, _):
        versions.certify(s, TEAM, OWNER, entry)
        assert versions.certification(s, TEAM, kind.id, kind.version) is not None

    s, _ = _restored(tmp_path, before, after)
    try:
        report = s.audit_chain.reconcile(TEAM, OWNER)
        lost = [row for row in report["grants"] if row["action"] == "certify"]
        assert [row["target"] for row in lost] == [f"{kind.id}@{kind.version}"]
        assert versions.certification(s, TEAM, kind.id, kind.version) is None
        assert report["restrictions"] == []
    finally:
        s.close()


def test_a_certification_record_is_written_only_by_the_recorder(tmp_path):
    kind = type_packs.packs()[0].descriptor
    s = Studio(tmp_path / "studio.sqlite")
    try:
        versions.certify(
            s,
            TEAM,
            OWNER,
            versions.CertificationEntry(
                type_id=kind.id,
                version=kind.version,
                provisional_reason=None,
                process_owner="a",
                security_reviewer="b",
                signed_on="2026-12-10",
                filed_at="c",
            ),
        )
        entries = [e for e in s.audit_chain.entries(TEAM) if e["action"] == "certify"]
        assert len(entries) == 1 and entries[0]["kind"] == "certification"
        assert s.audit_chain.verify(TEAM)["status"] == "ok"
    finally:
        s.close()


# ------------------------------------------------------------------ retirement timing on replay

from datetime import UTC, datetime, timedelta  # noqa: E402

from workflow_studio_sdk.reviews import DecisionRequest  # noqa: E402
from workflow_studio_server import freshness, recording, reviews  # noqa: E402
from workflow_studio_server.fixtures import review_template  # noqa: E402

# Fixture sources take the real time when a Studio starts; the test clock starts after it.
T0 = (datetime.now(UTC) + timedelta(hours=1)).replace(microsecond=0)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> str:
        return self.now.isoformat()


def _open(path, clock):
    s = Studio(path)
    s.clock = clock
    s.review_policy = freshness.Policy(expires_after_seconds=86400, evidence_max_age_seconds=86400)
    return s


def _waiting_release(s, *, suspend):
    spec = review_template()
    node = next(n for n in spec.nodes if n.kind == "review")
    node.review.expires_after_seconds = 86400
    node.review.evidence_max_age_seconds = 86400
    s.save(TEAM, spec, 0)
    release = s.publish(TEAM, spec.id, 1)["id"]
    s.activate(TEAM, release, actor=OWNER)
    run = s.submit(TEAM, release, spec.example_input, "restore-waiting")
    s.work_next()
    raw = s.get("run", run["id"], TEAM)
    assert raw["status"] == "awaiting_review", raw.get("reason")
    if suspend:
        s.quarantine(TEAM, release, actor=OWNER)
    return {"release": release, "run": run["id"], "review": raw["_review_id"]}


def _retired_then_restored(tmp_path, clock, *, suspend, retire=None):
    path, backup = tmp_path / "studio.sqlite", tmp_path / "backup.sqlite"
    s = _open(path, clock)
    try:
        state = _waiting_release(s, suspend=suspend)
    finally:
        s.close()
    shutil.copyfile(path, backup)
    s = _open(path, clock)
    try:
        clock.now = T0 + timedelta(hours=1)
        (retire or (lambda s, release: s.retire(TEAM, release, actor=OWNER)))(s, state["release"])
    finally:
        s.close()
    shutil.copyfile(backup, path)
    return path, state


def _decide(s, review_id):
    saved = reviews.record(s, TEAM, review_id)
    return reviews.decide(
        s,
        TEAM,
        "reviewer",
        review_id,
        DecisionRequest(
            packet_digest=saved["packet_digest"],
            decision="approve",
            reason="Synthetic inspection",
            idempotency_key="restore-decision",
        ),
    )


def test_a_replayed_retirement_from_active_keeps_its_original_time(tmp_path):
    clock = Clock()
    path, state = _retired_then_restored(tmp_path, clock, suspend=False)
    clock.now = T0 + timedelta(hours=3)  # reconciled later than the retirement
    s = _open(path, clock)
    try:
        s.audit_chain.reconcile(TEAM, OWNER)
        record = governance.state(s, TEAM, state["release"])
        retired_at = (T0 + timedelta(hours=1)).isoformat()
        assert record["status"] == "retired" and record["retired_from"] == "active"
        assert record["changed_at"] == retired_at
        view = versions.lifecycle(s, TEAM, "service-review")
        assert (
            view["versions"][0]["decidable_until"]
            == (T0 + timedelta(hours=1) + versions.RETIRED_GRACE).isoformat()
        )
        # Within the original window the waiting request can still be decided.
        assert _decide(s, state["review"])["status"] == "approved"
    finally:
        s.close()


def test_a_replay_grants_no_fresh_fourteen_days(tmp_path):
    clock = Clock()
    path, state = _retired_then_restored(tmp_path, clock, suspend=False)
    # Reconciled after the original window has passed.
    clock.now = T0 + timedelta(hours=1) + versions.RETIRED_GRACE + timedelta(seconds=1)
    s = _open(path, clock)
    try:
        s.audit_chain.reconcile(TEAM, OWNER)
        record = governance.state(s, TEAM, state["release"])
        assert not versions.in_grace(s, record)
        assert versions.close_waiting(s, TEAM, state["release"])
        final = s.view(TEAM, state["run"])
        assert final["status"] == "blocked" and final["reason"]["code"] == "release_retired"
    finally:
        s.close()


def test_a_replayed_retirement_from_suspended_closes_waiting_requests_at_once(tmp_path):
    clock = Clock()
    path, state = _retired_then_restored(tmp_path, clock, suspend=True)
    clock.now = T0 + timedelta(hours=2)
    s = _open(path, clock)
    try:
        s.audit_chain.reconcile(TEAM, OWNER)
        record = governance.state(s, TEAM, state["release"])
        assert record["retired_from"] == "quarantined"
        s.work_next()
        final = s.view(TEAM, state["run"])
        assert final["status"] == "blocked" and final["reason"]["code"] == "release_retired"
        with pytest.raises(Denied):
            _decide(s, state["review"])
    finally:
        s.close()


def test_reconciling_twice_changes_nothing_more(tmp_path):
    clock = Clock()
    path, state = _retired_then_restored(tmp_path, clock, suspend=False)
    clock.now = T0 + timedelta(hours=2)
    s = _open(path, clock)
    try:
        first = s.audit_chain.reconcile(TEAM, OWNER)
        record = governance.state(s, TEAM, state["release"])
        entries = len(s.audit_chain.entries(TEAM))
        clock.now = T0 + timedelta(days=3)
        second = s.audit_chain.reconcile(TEAM, OWNER)
        assert second == first
        assert governance.state(s, TEAM, state["release"]) == record
        assert len(s.audit_chain.entries(TEAM)) == entries
    finally:
        s.close()


def _historical_retire(s, release):
    """A retirement recorded before retired_from was part of the entry."""
    with s.joined():
        record = s.get("release_governance", release, TEAM)
        record.update(status="retired", changed_by=OWNER, changed_at=s.clock())
        record.pop("retired_from", None)
        recording.change(
            s,
            TEAM,
            OWNER,
            "retire",
            "release_governance",
            release,
            record["release_digest"],
            recording.Change("release_governance", release, record),
        )


@pytest.mark.parametrize(("suspend", "expected"), [(False, "active"), (True, "quarantined")])
def test_an_old_retirement_entry_is_read_from_the_chain_before_it(tmp_path, suspend, expected):
    clock = Clock()
    path, state = _retired_then_restored(
        tmp_path, clock, suspend=suspend, retire=_historical_retire
    )
    clock.now = T0 + timedelta(hours=2)
    s = _open(path, clock)
    try:
        report = s.audit_chain.reconcile(TEAM, OWNER)
        assert "retired_from" not in report["restrictions"][0]
        record = governance.state(s, TEAM, state["release"])
        assert record["retired_from"] == expected
        assert record["changed_at"] == (T0 + timedelta(hours=1)).isoformat()
    finally:
        s.close()
