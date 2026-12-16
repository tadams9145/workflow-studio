"""Lane 7C: the role table stands apart from the fixture people, and the Auditor role exists.

Hosted sign-in runs through real in-process HTTP with synthetic platform headers, as in
`test_pricing_hosted`. Nothing here reaches a tenant.
"""

import ast
from pathlib import Path

from workflow_studio_server import demo_identities, entra, roles
from workflow_studio_server.interfaces import access

from studio_tests.test_pricing_hosted import studio  # noqa: F401  (fixture)

AUDITOR = "a0d1e2f3-0000-4111-8222-333344445555"


def test_the_role_table_imports_without_the_fixture_people():
    # The suite forbids child processes, so the module's imports are read instead.
    tree = ast.parse(Path(roles.__file__).read_text())
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert imported <= {"types", "collections.abc"}, imported


def test_the_role_table_matches_the_architecture():
    assert dict(roles.RIGHTS) == {
        "developer": ("read", "submit", "author", "author_uncertified", "author_rule", "publish"),
        "rule-owner": ("read", "author_rule"),
        "analyst": ("read", "author", "publish"),
        "release-owner": ("read", "approve_tool", "activate", "manage_releases", "read_audit"),
        "requester": ("read", "submit"),
        "reviewer": ("read", "review"),
        "auditor": ("read", "read_audit", "read_evidence"),
    }
    # Every right a role carries is a declared right; finance_assign is the local desk's.
    held = {right for rights in roles.RIGHTS.values() for right in rights}
    assert held == access.RIGHTS - {"finance_assign"}
    assert roles.APPLICATION_RIGHTS == {"WorkflowCaller": ("read", "submit"), "BrokerCaller": ()}
    # Application roles are never people's roles.
    assert not set(roles.APPLICATION_RIGHTS) & set(roles.APP_ROLES)


def test_local_fixture_people_stay_the_six_roles():
    assert tuple(demo_identities.PERMISSIONS) == roles.FIXTURE_ROLES
    assert "auditor" not in demo_identities.PERMISSIONS
    for role, rights in demo_identities.PERMISSIONS.items():
        assert rights == roles.RIGHTS[role]


def test_separation_of_duties_still_holds_for_every_mix():
    assert roles.rights_for(("auditor",)) == ["read", "read_audit", "read_evidence"]
    assert roles.rights_for(("auditor", "release-owner")) == [
        "activate",
        "approve_tool",
        "manage_releases",
        "read",
        "read_audit",
        "read_evidence",
    ]
    assert roles.rights_for(("analyst", "release-owner")) == []
    assert roles.rights_for(("auditor", "developer", "release-owner")) == []
    assert entra.permissions(("auditor",)) == roles.rights_for(("auditor",))


def test_an_auditor_signs_in_through_the_platform_and_reads_without_a_division(studio):  # noqa: F811
    service, _app, sign_in = studio
    auditor = sign_in(AUDITOR, "Auditor")
    session = auditor.get("/api/session").json()
    assert session["roles"] == ["Auditor"]
    assert session["permissions"] == ["read", "read_audit", "read_evidence"]
    assert auditor.get("/api/runs").status_code == 200
    assert auditor.get("/api/reviews").status_code == 200
    # Audit rights alone give no Finance division: the sandbox's fixed division goes to those
    # who take part in the pricing review, and an Auditor holds a scope only when granted one.
    assert service.get("finance_grant", AUDITOR, "lab", required=False) is None
    refused = auditor.get("/api/finance/policy")
    assert refused.status_code == 403 and refused.json()["code"] == "finance_role_denied"
    # An auditor changes nothing.
    refused = auditor.post("/api/imports/preview", json={"document": "{}"})
    assert refused.status_code == 403 and refused.json()["code"] == "permission_denied"


def test_audit_rights_never_put_a_person_in_the_pricing_review():
    assert not roles.in_pricing_review(["read", "read_audit", "read_evidence"])
    assert not roles.in_pricing_review(["read", "author_rule"])
    assert roles.in_pricing_review(roles.RIGHTS["release-owner"])
    assert roles.in_pricing_review(["read", "review"])
