"""Role and rights invariants, as an expected and refused access matrix (lane 8C, PC-17).

These checks hold what `04-ARCHITECTURE.md` section 6 says about roles, one level below the
routes: which role may hold which right, and what a person gets when roles are combined.
They run against the role table that sign-in uses (`entra.APP_ROLES` and `entra.permissions`),
with synthetic principals and no network. A change that makes one fail widens what a role can
do, and goes to the owner (`08-SECURITY-AND-TESTS.md` section 1, WK-03).

Principles held: 2 (two people to release) and 3 (a person decides each case), at the level
of rights. The request-level rules, such as a requester never reviewing their own request,
have their own tests.

Source mapping, so that a failure points at the document or the lane that decides it:

* The spec: `04-ARCHITECTURE.md` section 6 (the rights of each role), `06-SPECS.md` section 3.1
  (`BrokerCaller` gives no right), section 5 item 7 (the audit record needs `read_audit`),
  section 14 (`read_evidence` is held by the Auditor only), `ID-03` and `ID-04`, `ID-09`.
* Lane 7C: `packages/workflow-studio-server/src/workflow_studio_server/roles.py` (`RIGHTS`, `APP_ROLES`, `rights_for`), which gives the Auditor
  `read`, `read_audit` and `read_evidence`, and leaves `read_audit` off the release owner
  because its enforcement is lane 7E's.
* Lane 7E: `packages/workflow-studio-server/src/workflow_studio_server/demo_identities.py`, which gives the release owner `read_audit`, and
  `packages/workflow-studio-server/src/workflow_studio_server/audit_routes.py`, which checks `read_audit` on each audit route. Its own
  `STUDIO_PERMISSIONS["auditor"]` omits `read_evidence`. The composed table follows the spec
  and 7C there.

The table is one of two known shapes. `SPRINT_BASE` is the build before lanes 7C and 7E: six
roles, no audit right. `SPEC` is the two lanes composed: seven roles, with `read_audit` on the
Auditor and the release owner and `read_evidence` on the Auditor. Any other table, such as 7C
without 7E, fails `test_the_role_table_is_the_sprint_base_or_the_spec_composition`, which says
what is missing. Every other check runs on whichever table is there, and the audit checks say
what each shape must give, so that nothing is skipped.
"""

import base64
import json
from itertools import combinations

import pytest
from starlette.datastructures import Headers
from workflow_studio_server import entra

AUTHORING = frozenset({"author", "author_rule", "author_uncertified", "publish"})
RELEASING = frozenset({"approve_tool", "activate"})
OID = "http://schemas.microsoft.com/identity/claims/objectidentifier"
ROLE = "http://schemas.microsoft.com/ws/2008/06/identity/claims/role"
SYNTHETIC_OBJECT = "5e5e5e5e-1111-4222-8333-444455556666"

SPRINT_BASE = {
    "developer": {"read", "submit", "author", "author_uncertified", "author_rule", "publish"},
    "rule-owner": {"read", "author_rule"},
    "analyst": {"read", "author", "publish"},
    "release-owner": {"read", "approve_tool", "activate", "manage_releases"},
    "requester": {"read", "submit"},
    "reviewer": {"read", "review"},
}
SPEC = {
    **SPRINT_BASE,
    # 04-ARCHITECTURE.md section 6: `read_audit` is new in lane 7E and held by the release owner.
    "release-owner": {"read", "approve_tool", "activate", "manage_releases", "read_audit"},
    # Reads the audit record and, within scope, request content. `read_evidence` is lane 9H's.
    "auditor": {"read", "read_audit", "read_evidence"},
}

# The role IDs that sign-in can give a person, and what each one carries on its own.
ROLE_IDS = sorted(set(entra.APP_ROLES.values()))
RIGHTS = {role: frozenset(entra.permissions((role,))) for role in ROLE_IDS}
SHAPE = (
    "spec"
    if RIGHTS == {k: frozenset(v) for k, v in SPEC.items()}
    else "sprint-base"
    if RIGHTS == {k: frozenset(v) for k, v in SPRINT_BASE.items()}
    else "unknown"
)
# Who must hold the audit rights. Nobody does in the sprint base. Any other table, a partial
# composition included, is held to the spec, so that its failures name what is missing.
AUDIT_ROLES = {"auditor", "release-owner"} if SHAPE != "sprint-base" else set()
EVIDENCE_ROLES = {"auditor"} if SHAPE != "sprint-base" else set()


def rights_of(role: str) -> frozenset[str]:
    return RIGHTS[role]


def all_role_sets():
    for size in range(len(ROLE_IDS) + 1):
        yield from combinations(ROLE_IDS, size)


def holders(right: str) -> set[str]:
    return {role for role in RIGHTS if right in RIGHTS[role]}


def principal_headers(*role_values: str) -> Headers:
    claims = [
        {"typ": OID, "val": SYNTHETIC_OBJECT},
        *({"typ": ROLE, "val": v} for v in role_values),
    ]
    body = {"auth_typ": "aad", "name_typ": "name", "role_typ": ROLE, "claims": claims}
    return Headers(
        {
            "X-MS-CLIENT-PRINCIPAL": base64.b64encode(json.dumps(body).encode()).decode(),
            "X-MS-CLIENT-PRINCIPAL-ID": SYNTHETIC_OBJECT,
            "X-MS-CLIENT-PRINCIPAL-IDP": "aad",
        }
    )


def test_the_role_table_is_the_sprint_base_or_the_spec_composition():
    # 7C alone has an Auditor and no `read_audit` on the release owner; 7E alone has the
    # release owner's right and an Auditor without `read_evidence`. Neither is the spec.
    expected = {k: frozenset(v) for k, v in SPEC.items()}
    gaps = {
        role: {
            "missing": sorted(expected.get(role, frozenset()) - RIGHTS.get(role, frozenset())),
            "extra": sorted(RIGHTS.get(role, frozenset()) - expected.get(role, frozenset())),
        }
        for role in sorted(set(expected) | set(RIGHTS))
        if RIGHTS.get(role) != expected.get(role)
    }
    assert SHAPE != "unknown", f"neither the sprint base nor the spec; against the spec: {gaps}"


def test_the_sign_in_roles_and_the_role_table_name_the_same_roles():
    assert set(entra.APP_ROLES.values()) == set(RIGHTS)
    assert set(entra.ROLE_LABELS) == set(RIGHTS)
    # The sets this file uses are the ones the sign-in code enforces, so that a new
    # authoring or releasing right cannot slip past the combination rule unnoticed.
    assert AUTHORING <= entra._AUTHORING and RELEASING <= entra._RELEASING
    assert entra._AUTHORING <= AUTHORING and entra._RELEASING <= RELEASING


@pytest.mark.parametrize("role", ROLE_IDS)
def test_no_single_role_holds_a_right_to_build_and_a_right_to_release(role):
    rights = rights_of(role)
    assert not (rights & AUTHORING and rights & RELEASING), role


def test_only_the_release_owner_releases_and_only_the_reviewer_decides():
    for right in RELEASING | {"manage_releases"}:
        assert holders(right) == {"release-owner"}, right
    assert holders("review") == {"reviewer"}
    assert not {role for role in RIGHTS if rights_of(role) & AUTHORING} & {"release-owner"}


def test_no_single_role_both_submits_a_request_and_decides_it():
    for role in RIGHTS:
        assert not {"submit", "review"} <= rights_of(role), role


def test_every_role_can_read_and_the_plainest_roles_can_only_read():
    assert all("read" in rights_of(role) for role in RIGHTS)
    # Nothing a role holds is unknown to the combination rule: every right is a read, a
    # building right, a releasing right, or one of the few that act on running requests or
    # read what was recorded about them.
    known = AUTHORING | RELEASING | {"read", "submit", "review", "manage_releases"}
    known |= {"read_audit", "read_evidence"}
    for role in RIGHTS:
        assert rights_of(role) <= known, (role, sorted(rights_of(role) - known))


@pytest.mark.parametrize("roles", list(all_role_sets()))
def test_a_set_of_roles_gets_everything_its_roles_hold_or_nothing(roles):
    held = set().union(*(rights_of(role) for role in roles)) if roles else set()
    got = entra.permissions(tuple(roles))
    if held & AUTHORING and held & RELEASING:
        assert got == [], roles
    else:
        assert got == sorted(held), roles
    # Never more than the roles hold, whatever the combination.
    assert set(got) <= held


# Each cell is (roles, right, expected). "Refused" cells are the ones that matter most: they
# are the separations that the principles rest on.
MATRIX = [
    (("analyst",), "author", True),
    (("analyst",), "publish", True),
    (("analyst",), "approve_tool", False),
    (("analyst",), "activate", False),
    (("rule-owner",), "author_rule", True),
    (("rule-owner",), "publish", False),
    (("rule-owner",), "activate", False),
    (("developer",), "author_uncertified", True),
    (("developer",), "approve_tool", False),
    (("developer",), "activate", False),
    (("release-owner",), "approve_tool", True),
    (("release-owner",), "activate", True),
    (("release-owner",), "author", False),
    (("release-owner",), "publish", False),
    (("release-owner",), "review", False),
    (("requester",), "submit", True),
    (("requester",), "review", False),
    (("requester",), "activate", False),
    (("reviewer",), "review", True),
    (("reviewer",), "submit", False),
    (("reviewer",), "approve_tool", False),
    # Someone who holds a building role and the releasing role gets nothing at all.
    (("developer", "release-owner"), "read", False),
    (("analyst", "release-owner"), "activate", False),
    (("rule-owner", "release-owner"), "approve_tool", False),
]


@pytest.mark.parametrize(("roles", "right", "allowed"), MATRIX)
def test_the_expected_and_refused_access_matrix(roles, right, allowed):
    assert (right in entra.permissions(roles)) is allowed, (roles, right)


# --- audit access (lanes 7C and 7E composed; 06-SPECS.md section 5 item 7 and section 14) ----

AUDITOR_MUST_NOT = AUTHORING | RELEASING | {"submit", "review", "manage_releases"}

# (roles, right, allowed in the spec composition). In the sprint base no role can give an audit
# right and there is no Auditor, which `test_the_audit_matrix` asserts for the same cells.
AUDIT_MATRIX = [
    (("auditor",), "read", True),
    (("auditor",), "read_audit", True),
    (("auditor",), "read_evidence", True),
    *((("auditor",), right, False) for right in sorted(AUDITOR_MUST_NOT)),
    (("release-owner",), "read_audit", True),
    (("release-owner",), "read_evidence", False),
    (("auditor", "release-owner"), "read_audit", True),
    (("auditor", "release-owner"), "approve_tool", True),
    (("auditor", "release-owner"), "submit", False),
    *((((role,), "read_audit", False)) for role in SPRINT_BASE if role != "release-owner"),
    *((((role,), "read_evidence", False)) for role in SPRINT_BASE),
    # A building role together with the releasing role is all or nothing, audit right included,
    # and an Auditor in the mix does not change that.
    (("developer", "release-owner"), "read_audit", False),
    (("analyst", "release-owner"), "read_audit", False),
    (("rule-owner", "release-owner"), "read_audit", False),
    (("auditor", "developer", "release-owner"), "read_audit", False),
    (("auditor", "developer", "release-owner"), "read_evidence", False),
]


@pytest.mark.parametrize(("roles", "right", "allowed"), AUDIT_MATRIX)
def test_the_audit_matrix(roles, right, allowed):
    if SHAPE == "sprint-base":
        # Before lanes 7C and 7E there is no Auditor and nothing grants an audit right.
        if "auditor" in roles:
            assert "auditor" not in RIGHTS
        else:
            assert not {"read_audit", "read_evidence"} & set(entra.permissions(roles)), roles
        return
    assert (right in entra.permissions(roles)) is allowed, (roles, right)


def test_only_the_auditor_and_the_release_owner_hold_audit_access():
    assert holders("read_audit") == AUDIT_ROLES
    assert holders("read_evidence") == EVIDENCE_ROLES


@pytest.mark.parametrize("roles", list(all_role_sets()))
def test_audit_access_goes_to_the_auditor_and_the_release_owner_alone_and_never_through_a_conflict(
    roles,
):
    got = entra.permissions(tuple(roles))
    held = set().union(*(rights_of(role) for role in roles)) if roles else set()
    conflict = bool(held & AUTHORING and held & RELEASING)
    entitled = bool(set(roles) & AUDIT_ROLES)
    assert ("read_audit" in got) is (entitled and not conflict), roles
    evidence = bool(set(roles) & EVIDENCE_ROLES)
    assert ("read_evidence" in got) is (evidence and not conflict), roles


def test_the_auditor_reads_and_cannot_submit_review_release_or_assign():
    if "auditor" not in RIGHTS:
        # The sprint base has no Auditor, and a claim of one gives nothing (see below).
        assert SHAPE == "sprint-base" and "Auditor" not in entra.APP_ROLES
        return
    rights = rights_of("auditor")
    assert rights == {"read", "read_audit", "read_evidence"}
    assert not rights & AUDITOR_MUST_NOT, sorted(rights & AUDITOR_MUST_NOT)
    # "Assign" is the release owner's `manage_releases`: registering a calling application,
    # granting a scope, blocking a caller. Role assignment itself is the identity team's.
    assert "manage_releases" not in rights
    # Alone, and with the releasing role, the Auditor adds no way to submit or to decide.
    assert not {"submit", "review"} & set(entra.permissions(("auditor", "release-owner")))


def test_a_person_who_holds_the_audit_role_is_given_it_by_the_exact_claim_only():
    exact = entra.read_principal(principal_headers("Auditor"))
    assert exact.roles == (("auditor",) if SHAPE != "sprint-base" else ())
    both = entra.read_principal(principal_headers("Auditor", "ReleaseOwner"))
    assert both.roles == (
        ("auditor", "release-owner") if SHAPE != "sprint-base" else ("release-owner",)
    )


@pytest.mark.parametrize(
    "claim",
    [
        # Roles that are not in the table in any shape: application roles, which a person's
        # sign-in does not carry, and look-alikes that are not exactly a role.
        "BrokerCaller",
        "WorkflowCaller",
        "releaseowner",
        "RELEASEOWNER",
        "ReleaseOwner ",
        " ReleaseOwner",
        "Release owner",
        "Release-Owner",
        "ReleaseOwner​",
        "ReleaseOwner\x00",
        "",
        # Look-alikes of the Auditor, none of which is the Auditor.
        "auditor",
        "AUDITOR",
        "Auditor ",
        " Auditor",
        "Auditors",
        "Audit or",
        "Auditor​",
        "Auditor\x00",
        "ReadAudit",
        "read_audit",
        "read_evidence",
    ],
)
def test_a_role_claim_that_is_not_exactly_a_role_grants_nothing(claim):
    person = entra.read_principal(principal_headers(claim))
    assert person.roles == ()
    assert entra.permissions(person.roles) == []


def test_a_known_role_is_read_exactly_once_however_often_it_is_claimed():
    person = entra.read_principal(principal_headers("Analyst", "Analyst", "Reviewer"))
    assert person.roles == ("analyst", "reviewer")
