"""Exercise scoped selection on the disposable PostgreSQL 16 storage stage."""

import pytest
from workflow_studio_server.pricing_v2 import admission
from workflow_studio_server.store.list_queries import Selection, selected_keys

from storage_tests.pg_contract import ADMIN_URL, database, holder, store, url  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="STUDIO_TEST_DATABASE_URL is not set")
NOW = "2026-12-13T12:00:00+00:00"
OLD = "2026-12-13T06:00:00-05:00"
FUTURE = "2026-12-13T07:00:01-05:00"
INVALID = "2026-02-30T12:00:00+00:00"


def test_bad_timestamp_or_policy_in_a_newer_row_cannot_hide_an_older_deadline(store):  # noqa: F811
    with store.write() as tx:
        for name, mark, age in (
            ("due", OLD, 600),
            ("future", FUTURE, 600),
            ("calendar", INVALID, 600),
            ("infinity", "infinity", 600),
            ("text", "unreadable", "not-an-age"),
        ):
            tx.insert("run", name, "lab", {"_finance": {"source_as_of": mark}})
            tx.insert("receipt_source", name, "lab", {"as_of": mark})
            tx.insert(
                "review",
                name,
                "lab",
                {
                    "status": "pending",
                    "packet": {
                        "run_id": name,
                        "created_at": mark,
                        "expires_at": mark,
                        "receipt_digests": {name: "digest"},
                        "evidence_max_age_seconds": age,
                    },
                },
            )
            tx.insert(
                admission.RUNS,
                name,
                "lab",
                {
                    "status": "in_review",
                    "release": {"review_policy": {"evidence_max_age_seconds": age}},
                    "source_evidence": {"as_of": mark, "latest": mark},
                },
            )

    for kind, status, selection in (
        ("review", "pending", Selection(review_deadline=(NOW, 3600, 600, 1800))),
        (admission.RUNS, "in_review", Selection(evidence_deadline=(NOW, 600, 600))),
    ):
        page = selected_keys(store, kind, "lab", selection=selection, status=status, limit=1)
        assert page.keys == ("due",) and page.cursor is None


def test_sent_request_divisions_and_offer_candidates_are_filtered_before_limit(store):  # noqa: F811
    with store.write() as tx:
        for name, division in (("old", "A"), ("hidden", "B")):
            tx.insert(admission.RUNS, name, "lab", {"division": division})
            tx.insert(
                admission.PENDING,
                name,
                "lab",
                {
                    "submitter": "sender",
                    "state": "admitted",
                    "run_id": name,
                },
            )
        tx.insert(
            admission.PENDING, "waiting", "lab", {"submitter": "sender", "state": "being_admitted"}
        )
        for version, pin in enumerate(("pricing-review", "other"), 1):
            tx.insert(
                "release",
                pin,
                "lab",
                {
                    "workflow_id": "flow",
                    "version": version,
                    "material": {"spec": {"certified_type": {"id": pin}}},
                },
            )
            tx.insert("release_governance", pin, "lab", {"status": "active"})

    sent = Selection(sender="sender", divisions=("A",), sent_run_kind=admission.RUNS)
    first = selected_keys(store, admission.PENDING, "lab", selection=sent, limit=1)
    assert first.keys == ("waiting",) and first.cursor
    last = selected_keys(
        store, admission.PENDING, "lab", selection=sent, limit=1, cursor=first.cursor
    )
    assert last.keys == ("old",) and last.cursor is None
    # The caller verifies this candidate before resolving any older pricing release.
    offers = Selection(release_status="active", pricing_type="pricing-review")
    assert selected_keys(store, "release", "lab", selection=offers).keys == ("other",)
