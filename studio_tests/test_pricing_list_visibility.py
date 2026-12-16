"""A caller's sent requests and pricing offers follow current verified records."""

from threading import RLock

from workflow_studio_server import scope_grants
from workflow_studio_server.contracts import digest
from workflow_studio_server.pricing_v2 import admission, pack
from workflow_studio_server.store.list_queries import Selection, selected_keys
from workflow_studio_server.store.postgres import PostgresStore

from studio_tests.pricing_v2_stand_in import WORKFLOW
from studio_tests.test_invoice_journey import TEAM, workspace
from studio_tests.test_pricing_v2_release_journey import _release
from studio_tests.test_pricing_v2_run_scope import MERCURY, NEPTUNE, _admit
from studio_tests.test_scoped_pages import ROOT, lab, page  # noqa: F401

SENT = ROOT + "/requests"


def grant(service, *values):
    scope_grants.change(service, TEAM, "release-owner", pack.TYPE_ID, "requester", list(values))


def test_sent_requests_seek_past_newer_admissions_outside_the_current_division(lab, monkeypatch):  # noqa: F811
    service, login = lab
    requester = login("requester")
    own = _admit(service, "requester", MERCURY, "first")
    grant(service, "*")
    other = _admit(service, "requester", NEPTUNE, "second")
    newest = service.items(admission.PENDING, TEAM)[0]
    assert newest["run_id"] == other
    with service.store.write() as tx:
        # Additional request keys legitimately resolve to the same existing run.
        for n in range(270):
            key = f"adm-{n:032x}"
            tx.insert(
                admission.PENDING,
                key,
                TEAM,
                {
                    **newest,
                    "reference": key,
                    "request_key": f"additional-{n}",
                    "existing": True,
                },
            )
    cursor = page(requester, SENT, limit=1)["next_cursor"]
    grant(service, "SYN-MERCURY")
    assert requester.get(SENT, params={"cursor": cursor}).json()["code"] == "invalid_cursor"
    original = admission.status
    calls = []

    def observe(s, team, subject, ref):
        calls.append(ref)
        return original(s, team, subject, ref)

    monkeypatch.setattr(admission, "status", observe)
    for filters in ({}, {"workflow_id": WORKFLOW, "status": "admitted"}):
        result = page(requester, SENT, **filters)
        assert [row["run_id"] for row in result["items"]] == [own]
        assert result["next_cursor"] is None
    assert len(calls) == 2
    assert service.get(admission.RUNS, other, TEAM)["status"] == "in_review"


def test_pending_and_refused_sent_requests_need_a_current_grant_before_projection(lab, monkeypatch):  # noqa: F811
    service, login = lab
    requester = login("requester")
    for state in ("being_admitted", "refused"):
        service.put(
            admission.PENDING,
            state,
            TEAM,
            {
                "reference": state,
                "state": state,
                "submitter": "requester",
                "source_request_id": "SYN-UNRESOLVED",
                "workflow_id": WORKFLOW,
            },
        )
    cursor = page(requester, SENT, limit=1)["next_cursor"]
    assert cursor
    grant(service)
    assert requester.get(SENT, params={"cursor": cursor}).json()["code"] == "invalid_cursor"
    with monkeypatch.context() as checks:

        def never(*args):
            raise AssertionError("No unscoped reference should be projected.")

        checks.setattr(admission, "status", never)
        for filters in ({}, {"status": "being_admitted"}, {"status": "refused"}):
            assert page(requester, SENT, **filters) == {"items": [], "next_cursor": None}
        assert requester.get(SENT).json() == []
    grant(service, "SYN-NEPTUNE")
    assert [r["state"] for r in page(requester, SENT)["items"]] == ["refused", "being_admitted"]


def test_pricing_offer_uses_verified_current_even_after_bad_newer_governance(tmp_path):
    with workspace(tmp_path / "offers.sqlite") as space:
        service = space.studio
        original, _ = _release(service, space.__getitem__)
        release = service.get("release", original, TEAM)
        state = service.get("release_governance", original, TEAM)
        flow = release["workflow_id"]
        requester = space["requester"]
        current = f"/api/workflows/{flow}/current-release"

        def assert_match(expected):
            assert requester.get(current).json()["id"] == expected
            result = page(requester, ROOT + "/workflows", workflow_id=flow)
            assert [r["release_id"] for r in result["items"]] == [expected]
            assert result["next_cursor"] is None

        bad = "rel_" + "1" * 24
        with service.store.write() as tx:
            tx.insert("release", bad, TEAM, {**release, "id": bad, "version": 7})
            tx.insert("release_governance", bad, TEAM, {**state, "release_digest": "0" * 64})
        assert_match(original)

        # A different type with broken governance must not hide the working release
        # either. Once verified, the newer non-pricing version removes the old offer.
        new = "rel_" + "2" * 24
        material = {
            "team": TEAM,
            "operations": {},
            "spec": {"id": flow, "name": "Other"},
        }
        with service.store.write() as tx:
            tx.insert(
                "release",
                new,
                TEAM,
                {
                    **release,
                    "id": new,
                    "version": 8,
                    "material": material,
                    "digest": digest(material),
                },
            )
            tx.insert("release_governance", new, TEAM, {**state, "authors": "malformed"})
        assert_match(original)
        service.put("release_governance", new, TEAM, {**state, "release_digest": digest(material)})
        assert requester.get(current).json()["id"] == new
        assert page(requester, ROOT + "/workflows", workflow_id=flow)["items"] == []


def test_postgres_attention_validates_each_stored_timestamp_before_casting(monkeypatch):
    store = object.__new__(PostgresStore)
    store.lock = RLock()
    statements = []

    def execute(sql, **params):
        statements.append(sql)
        return []

    monkeypatch.setattr(store, "_run", execute)
    now = "2026-12-13T03:00:00+00:00"
    selected_keys(store, "review", TEAM, selection=Selection(review_deadline=(now, 600, 600, 1800)))
    selected_keys(
        store, admission.RUNS, TEAM, selection=Selection(evidence_deadline=(now, 600, 600))
    )
    for statement in statements:
        assert "pg_input_is_valid" in statement
        assert statement.count("AS timestamptz") == 2 * statement.count("'timestamptz'")


def test_a_broken_pricing_watermark_does_not_mask_a_different_overdue_watermark(lab):  # noqa: F811
    from datetime import datetime, timedelta

    service, login = lab
    reviewer = login("reviewer")
    run_id = _admit(service, "requester", MERCURY, "stale")
    run = service.get(admission.RUNS, run_id, TEAM)
    stale = datetime.fromisoformat(service.clock()) - timedelta(days=3)
    service.put(
        admission.RUNS,
        run_id,
        TEAM,
        {
            **run,
            "source_evidence": {
                **run["source_evidence"],
                "as_of": "invalid",
                "latest": stale.isoformat(),
            },
        },
    )
    result = page(reviewer, ROOT + "/inbox", needs_attention=True)
    assert [r["id"] for r in result["items"]] == [run_id]
    assert result["items"][0]["overdue"]
