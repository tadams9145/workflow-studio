"""Removing a reviewed pack must never prevent removal of its authority records."""

import pytest
from workflow_studio_server import authority, finance, scope_grants, type_packs
from workflow_studio_server.contracts import Denied
from workflow_studio_server.pricing_v2 import admission, pack

from studio_tests.test_audit_access_restore import (
    ALIASES,
    APP,
    SCOPE,
    TEAM,
    _make_lost_changes,
    _ok,
    _scenario,
    workspace,
)

PRICING = pack.TYPE_ID
INVOICE = "invoice-discrepancy"
OWNER = "release-owner"
MERCURY, NEPTUNE = pack.DIVISIONS


def _withdraw(patch, type_id, versions=None):
    offered = tuple(
        p
        for p in type_packs.packs()
        if p.descriptor.id != type_id
        or (versions is not None and p.descriptor.version not in versions)
    )
    patch.setattr(
        type_packs, "_registry", lambda: (offered, {p.descriptor.pin(): p for p in offered})
    )


@pytest.mark.parametrize("replacement", [[], [MERCURY], ["*"]])
def test_withdrawn_finance_adapter_cannot_leave_or_regrant_a_division(
    tmp_path, monkeypatch, replacement
):
    with workspace(tmp_path / "grants.sqlite", seed=True) as (s, sign_in):
        owner, reviewer = sign_in(OWNER), sign_in("reviewer")
        url = f"{SCOPE}/reviewer"
        _ok(owner.put(url, json={"values": ["*"]}))
        before = s.get("finance_grant", "reviewer", TEAM)
        assert before["divisions"] == [finance.DIVISION]
        _withdraw(monkeypatch, PRICING, {1})
        assert scope_grants.scopes()[PRICING].values == pack.DIVISIONS
        assert scope_grants.values_for(s, TEAM, "reviewer", PRICING) == set(pack.DIVISIONS)
        assert owner.put(url, json={"values": [finance.DIVISION]}).json()["code"] == "invalid_scope"
        response = (
            owner.put(url, json={"values": replacement}) if replacement else owner.delete(url)
        )
        assert _ok(response)["values"] == replacement
        assert s.get("finance_grant", "reviewer", TEAM) == {**before, "divisions": []}
        assert reviewer.get("/api/finance/policy").json()["code"] == "finance_role_denied"
        assert admission.in_scope(s, TEAM, "reviewer", MERCURY) is bool(replacement)
        assert admission.in_scope(s, TEAM, "reviewer", NEPTUNE) is ("*" in replacement)
        assert {r["kind"] for r in s.audit_chain.tail(TEAM)["changes"]} == {
            "scope_grant",
            "finance_grant",
        }
        assert s.audit_chain.verify(TEAM)["status"] == "ok"


@pytest.mark.parametrize("values", [["*"], [MERCURY, finance.DIVISION]])
def test_only_installed_values_are_effective_even_for_old_wildcards(tmp_path, monkeypatch, values):
    with workspace(tmp_path / "grants.sqlite", seed=True) as (s, _):
        scope_grants.change(s, TEAM, OWNER, PRICING, "requester", values)
        _withdraw(monkeypatch, PRICING, {2, 3})
        assert not admission.in_scope(s, TEAM, "requester", MERCURY)
        assert scope_grants.values_for(s, TEAM, "requester", PRICING) == {finance.DIVISION}
        assert scope_grants.held(s, TEAM)[0].values == {finance.DIVISION}
        finance.authorize(s, TEAM, "requester", "submit")


@pytest.mark.parametrize("person", ["requester", APP])
def test_withdrawn_grant_is_visible_to_owner_and_removable_but_gives_no_access(
    tmp_path, monkeypatch, person
):
    with workspace(tmp_path / "grants.sqlite", seed=True) as (s, sign_in):
        owner = sign_in(OWNER)
        url = f"{SCOPE}/{person}"
        _ok(owner.put(url, json={"values": [MERCURY]}))
        scope_grants.change(s, TEAM, OWNER, INVOICE, person, ["OPS"])
        scope_grants.change(s, TEAM, OWNER, PRICING, "reviewer", [NEPTUNE])
        with monkeypatch.context() as patch:
            _withdraw(patch, PRICING)
            assert scope_grants.values_for(s, TEAM, person, PRICING) == frozenset()
            assert not admission.in_scope(s, TEAM, person, MERCURY)
            assert [g.type_id for g in scope_grants.held(s, TEAM)] == [INVOICE]
            assert any(
                row["subject"] == person and row["type_id"] == PRICING
                for row in _ok(owner.get("/api/access/scope-grants"))
            )
            assert sign_in("reviewer").delete(url).json()["code"] == "permission_denied"
            for values in (["*"], [MERCURY]):
                assert (
                    owner.put(url, json={"values": values}).json()["code"] == "scope_not_declared"
                )
            assert owner.delete(f"{SCOPE}/no-such-grant").json()["code"] == "scope_not_declared"
            assert _ok(owner.delete(url))["values"] == []
            assert s.audit_chain.verify(TEAM)["status"] == "ok"
        admission.seed_local_scopes(s, TEAM)
        assert scope_grants.values_for(s, TEAM, person, PRICING) == frozenset()
        assert scope_grants.values_for(s, TEAM, "reviewer", PRICING) == {NEPTUNE}
        assert scope_grants.values_for(s, TEAM, person, INVOICE) == {"OPS"}


def test_withdrawn_invoice_can_be_revoked_without_changing_finance(tmp_path, monkeypatch):
    with workspace(tmp_path / "grants.sqlite", seed=True) as (s, sign_in):
        scope_grants.change(s, TEAM, OWNER, INVOICE, "requester", ["*"])
        before = s.get("finance_grant", "requester", TEAM)
        with monkeypatch.context() as patch:
            _withdraw(patch, INVOICE)
            assert scope_grants.values_for(s, TEAM, "requester", INVOICE) == frozenset()
            result = _ok(sign_in(OWNER).delete(f"/api/access/scope-grants/{INVOICE}/requester"))
            assert (result["scope"], result["values"]) == ("department", [])
        scope_grants.seed_local_records(s, TEAM, OWNER, ["requester"])
        assert scope_grants.values_for(s, TEAM, "requester", INVOICE) == frozenset()
        assert s.get("finance_grant", "requester", TEAM) == before
        assert s.audit_chain.verify(TEAM)["status"] == "ok"


@pytest.mark.parametrize("recorded", [False, True])
def test_owner_can_revoke_a_finance_projection_with_no_pricing_pack(
    tmp_path, monkeypatch, recorded
):
    with workspace(tmp_path / "grants.sqlite", seed=True) as (s, sign_in):
        owner = sign_in(OWNER)
        url = f"{SCOPE}/requester"
        if recorded:
            _ok(owner.put(url, json={"values": ["*"]}))
        else:
            assert s.get("scope_grant", f"{PRICING}.requester", TEAM, required=False) is None
        _withdraw(monkeypatch, PRICING)
        before = s.get("finance_grant", "reviewer", TEAM)
        assert _ok(owner.delete(url))["values"] == []
        assert s.get("finance_grant", "requester", TEAM)["divisions"] == []
        assert s.get("finance_grant", "reviewer", TEAM) == before
        assert s.audit_chain.verify(TEAM)["status"] == "ok"


def test_withdrawn_type_with_a_dotted_id_is_bound_to_the_recorded_grantee(tmp_path):
    with workspace(tmp_path / "grants.sqlite", seed=True) as (s, _):
        previous = {
            "type_id": "archived.invoice",
            "subject": APP,
            "scope": "department",
            "values": ["OPS"],
            "changed_by": OWNER,
            "changed_at": s.clock(),
        }
        key = f"archived.invoice.{APP}"
        with finance.transaction(s):
            authority.record(s, TEAM, OWNER, "scope_granted", scope_grants.KIND, key, previous)
        removed, related = scope_grants.removal_records(s, TEAM, OWNER, key, previous)
        assert (removed["type_id"], removed["subject"], removed["values"]) == (
            "archived.invoice",
            APP,
            [],
        )
        assert not related
        with pytest.raises(Denied):
            scope_grants.change(s, TEAM, OWNER, "archived", f"invoice.{APP}", [])
        assert s.get("scope_grant", key, TEAM) == previous
        assert scope_grants.change(s, TEAM, OWNER, "archived.invoice", APP, [])["values"] == []
        assert s.audit_chain.verify(TEAM)["status"] == "ok"


@pytest.mark.parametrize("historical", [False, True])
def test_withdrawn_restore_replays_both_projection_only_and_recorded_removals(
    tmp_path, monkeypatch, historical
):
    def write_lost(s, owner):
        record = authority.record

        def writer(service, team, actor, action, *args, **kwargs):
            return record(service, team, actor, ALIASES.get(action, action), *args, **kwargs)

        with monkeypatch.context() as patch:
            if historical:
                patch.setattr(authority, "record", writer)
            _make_lost_changes(s, owner)

    path = _scenario(tmp_path, write_lost)
    _withdraw(monkeypatch, PRICING)
    with workspace(path) as (s, sign_in):
        owner = sign_in(OWNER)
        assert s.audit_chain.status(TEAM) == "restore_required"
        report = _ok(owner.post("/api/audit/reconcile"))
        assert [r["action"] for r in report["restrictions"]].count(
            "remove_scope" if historical else "scope_removed"
        ) == 2
        for subject in ("requester", "reviewer"):
            scope = s.get("scope_grant", f"{PRICING}.{subject}", TEAM)
            assert (scope["subject"], scope["scope"], scope["values"]) == (subject, "division", [])
            assert s.get("finance_grant", subject, TEAM)["divisions"] == []
        assert s.get("finance_grant", "reviewer", TEAM)["approval_levels"] == [
            finance.APPROVAL_LEVEL
        ]
        assert _ok(owner.post("/api/audit/reconcile")) == report
        assert s.audit_chain.verify(TEAM)["status"] == "ok"


@pytest.mark.parametrize(
    "malformed", [{"subject": "reviewer"}, {"type_id": INVOICE}, {"scope": "department"}]
)
def test_projection_identity_must_match_the_authenticated_key(tmp_path, monkeypatch, malformed):
    with workspace(tmp_path / "grants.sqlite", seed=True) as (s, _):
        original = scope_grants.change(s, TEAM, OWNER, PRICING, "requester", ["*"])
        wrong = {**original, **malformed}
        key = f"{PRICING}.requester"
        with finance.transaction(s):
            authority.record(s, TEAM, OWNER, "scope_granted", scope_grants.KIND, key, wrong)
        assert scope_grants.values_for(s, TEAM, "requester", PRICING) == frozenset()
        assert not scope_grants.held(s, TEAM)
        _withdraw(monkeypatch, PRICING)
        before = s.audit_chain.tail(TEAM)
        with pytest.raises(Denied) as refused:
            scope_grants.removal_records(s, TEAM, OWNER, key, wrong)
        assert refused.value.code == "restore_restriction_unknown"
        with pytest.raises(Denied):
            scope_grants.change(s, TEAM, OWNER, PRICING, "requester", [])
        assert s.audit_chain.tail(TEAM) == before
        for subject in ("requester", "reviewer"):
            assert s.get("finance_grant", subject, TEAM)["divisions"] == [finance.DIVISION]
