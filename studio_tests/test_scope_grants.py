"""Lane 7C: scope grants (`06-SPECS.md` section 3.6; ID-17), locally and beside header sign-in.

Synthetic fixture people sign in through real in-process HTTP. Nothing reaches a tenant.
"""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import finance, scope_grants
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo
from workflow_studio_server.runtime import Studio

from studio_tests.test_pricing_hosted import OWNER, studio  # noqa: F401  (fixture)

PRICING = "pricing-review"


@pytest.fixture
def lab(tmp_path):
    with ExitStack() as stack:
        service = Studio(tmp_path / "scopes.sqlite")
        stack.callback(service.close)
        seed_demo(service, "lab")
        codes = {f"synthetic-scope-{role}-code": ("lab", role) for role in PERMISSIONS}
        app = create_app(service, fixture_access=codes)
        people = {}
        for code, (_team, role) in codes.items():
            client = stack.enter_context(TestClient(app))
            csrf = client.get("/api/session").json()["csrf"]
            signed = client.post(
                "/api/session/identity",
                json={"access_code": code},
                headers={"x-studio-csrf": csrf},
            )
            assert signed.status_code == 200, signed.text
            client.headers["x-studio-csrf"] = signed.json()["csrf"]
            people[role] = client
        yield service, people


def test_fixture_people_come_with_their_fixture_scope(lab):
    service, people = lab
    for role in ("requester", "reviewer", "analyst"):
        assert finance.DIVISION in service.get("finance_grant", role, "lab")["divisions"]
    # No grant record is needed for the fixture scope, and the access review starts empty.
    assert people["release-owner"].get("/api/access/scope-grants").json() == []


def test_release_owner_sees_one_scope_per_offered_type_before_any_grant(lab):
    service, people = lab
    response = people["release-owner"].get("/api/access/scope-types")
    assert response.status_code == 200
    items = response.json()
    declared = scope_grants.scopes()
    assert len(items) == len(declared)
    assert {item["id"] for item in items} == set(declared)
    for item in items:
        kind = declared[item["id"]]
        first = next(t for t in service.offered_types() if t.id == item["id"])
        assert item == {
            "id": first.id,
            "label": first.label,
            "scope": kind.name,
            "values": list(kind.values),
        }
    assert people["requester"].get("/api/access/scope-types").status_code == 403


def test_a_release_owner_grants_and_removes_a_scope_and_each_is_audited(lab):
    service, people = lab
    owner = people["release-owner"]
    removed = owner.delete(f"/api/access/scope-grants/{PRICING}/requester")
    assert removed.status_code == 200, removed.text
    assert removed.json()["values"] == [] and removed.json()["changed_by"] == "release-owner"
    # Without the scope, the requester sees none of the type's requests.
    assert service.get("finance_grant", "requester", "lab")["divisions"] == []
    refused = people["requester"].get("/api/finance/policy")
    assert refused.status_code == 403 and refused.json()["code"] == "finance_role_denied"
    assert owner.get("/api/access/scope-grants").json() == []

    granted = owner.put(
        f"/api/access/scope-grants/{PRICING}/requester", json={"values": [finance.DIVISION]}
    )
    assert granted.status_code == 200, granted.text
    assert service.get("finance_grant", "requester", "lab")["divisions"] == [finance.DIVISION]
    assert people["requester"].get("/api/finance/policy").status_code == 200
    review = owner.get("/api/access/scope-grants").json()
    assert [(r["subject"], r["type_id"], r["values"]) for r in review] == [
        ("requester", PRICING, [finance.DIVISION])
    ]
    # All values covers every division this Studio knows.
    owner.put(f"/api/access/scope-grants/{PRICING}/reviewer", json={"values": ["*"]})
    assert service.get("finance_grant", "reviewer", "lab")["divisions"] == [finance.DIVISION]

    audit = [
        (row["actor"], row["action"], row["target"])
        for row in service.items("security_audit", "lab")
        if row["action"].startswith("scope_")
    ]
    assert audit == [
        ("release-owner", "scope_granted", f"{PRICING}.reviewer"),
        ("release-owner", "scope_granted", f"{PRICING}.requester"),
        ("release-owner", "scope_removed", f"{PRICING}.requester"),
    ]
    assert scope_grants.values_for(service, "lab", "requester", PRICING) == {finance.DIVISION}


@pytest.mark.parametrize("role", ["analyst", "developer", "requester", "reviewer", "rule-owner"])
def test_only_a_release_owner_changes_or_lists_scopes(lab, role):
    service, people = lab
    person = people[role]
    url = f"/api/access/scope-grants/{PRICING}/requester"
    for response in (
        person.put(url, json={"values": [finance.DIVISION]}),
        person.delete(url),
        person.get("/api/access/scope-grants"),
    ):
        assert response.status_code == 403, (role, response.text)
        assert response.json()["code"] == "permission_denied"
    assert service.items(scope_grants.KIND, "lab") == []


def test_unknown_types_values_and_subjects_are_refused(lab):
    service, people = lab
    owner = people["release-owner"]
    no_scope = owner.put(
        "/api/access/scope-grants/supplier-onboarding/requester", json={"values": ["*"]}
    )
    assert no_scope.status_code == 404 and no_scope.json()["code"] == "scope_not_declared"
    for values in (["NORTH"], ["*", finance.DIVISION]):
        bad = owner.put(f"/api/access/scope-grants/{PRICING}/requester", json={"values": values})
        assert bad.status_code == 422 and bad.json()["code"] == "invalid_scope", values
    for values in ([], ["lower"], ["X" * 40]):
        bad = owner.put(f"/api/access/scope-grants/{PRICING}/requester", json={"values": values})
        assert bad.status_code == 422, values
    bad_subject = owner.put(
        f"/api/access/scope-grants/{PRICING}/Not%20An%20Id", json={"values": ["*"]}
    )
    assert bad_subject.status_code == 422
    assert service.items(scope_grants.KIND, "lab") == []


def test_header_sign_in_keeps_the_one_fixed_division_and_serves_no_scope_routes(studio):  # noqa: F811
    service, app, sign_in = studio
    owner = sign_in(OWNER, "ReleaseOwner")
    assert owner.get("/api/access/scope-grants").status_code == 404
    response = owner.put(f"/api/access/scope-grants/{PRICING}/{OWNER}", json={"values": ["*"]})
    assert response.status_code == 404
    assert service.get("finance_grant", OWNER, "lab")["divisions"] == [finance.DIVISION]
    assert not {r.path for r in app.routes if getattr(r, "path", "").startswith("/api/access")}
