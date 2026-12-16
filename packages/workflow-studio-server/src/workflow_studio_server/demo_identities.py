"""Local fixture people for the synthetic workspace, and the seeding of their rights."""

from typing import TYPE_CHECKING

from . import finance, recording
from .contracts import Denied
from .roles import FIXTURE_ROLES, RIGHTS, in_pricing_review

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .runtime import WorkflowRuntime


# The local fixture people: one for each of the six roles, named by its role ID. The role
# table itself is `roles`, which a hosted sign-in imports without these.
PERMISSIONS = {role: RIGHTS[role] for role in FIXTURE_ROLES}
# The local workspace also seeds one Auditor person, whom the audit routes' tests sign in as.
# The rights are the role table's own, so the local Auditor holds `read_evidence` as the spec
# gives it, and nothing the table does not.
STUDIO_PERMISSIONS = {**PERMISSIONS, "auditor": RIGHTS["auditor"]}

# Principals every local workspace starts with.
_PRINCIPALS: dict[str, list[str]] = {
    "author": [
        "read",
        "author",
        "author_rule",
        "author_uncertified",
        "publish",
        "submit",
        "synthetic_ledger_write",
    ],
    "approver": ["read", "approve_tool"],
    "publisher": [
        "read",
        "publish",
        "author_uncertified",
        "activate",
        "manage_releases",
    ],
    "grant_admin": ["read", "manage_grants"],
    "reviewer": ["read", "review"],
    "observer": ["read"],
    "supervisor": ["read", "submit", "finance_assign"],
}
_SUPERSEDED_PRINCIPALS = {
    1: {
        "author": frozenset({"read", "author", "publish", "submit", "synthetic_ledger_write"}),
        "publisher": frozenset({"read", "publish", "activate", "manage_releases"}),
    },
    2: {"author": frozenset(_PRINCIPALS["author"]) - {"author_rule"}},
}


# The defaults each earlier version of the role table seeded. Each workspace records the
# version it has applied, so the upgrade runs at most once and a right revoked afterwards
# stays revoked. Version 1 wrote no record. Only a principal holding exactly the default of
# the workspace's recorded version is upgraded; any other set was changed deliberately.
SUPERSEDED = {
    1: {
        "developer": frozenset({"read", "submit"}),
        "release-owner": frozenset({"read", "approve_tool", "activate"}),
    },
    2: {"developer": frozenset({"read", "submit", "author", "author_uncertified", "publish"})},
    3: {"release-owner": frozenset({"read", "approve_tool", "activate", "manage_releases"})},
}
ROLE_TABLE_VERSION = 4


def seed_roles(
    service: "WorkflowRuntime",
    team: str,
    table: str,
    roles: "Mapping[str, Sequence[str]]",
    superseded: "Mapping[int, Mapping[str, frozenset[str]]]",
) -> None:
    """Create missing principals and apply the role-table upgrade at most once."""
    with finance.transaction(service):
        applied = service.get("role_table", table, team, required=False)
        records = {
            subject: service.get("principal", subject, team, required=False) for subject in roles
        }
        if applied is not None:
            version = applied.get("version")
            # No version of the Studio wrote any other value, so any other is not ours.
            if type(version) is not int or version not in (2, 3, ROLE_TABLE_VERSION):
                raise Denied("integrity_failed", "The role-table record is malformed.", 409)
        else:
            # A workspace with none of these principals is new and starts at the current table.
            version = 1 if any(records.values()) else ROLE_TABLE_VERSION
        for subject, permissions in roles.items():
            record = records[subject]
            if record is None:
                body = {"enabled": True, "permissions": list(permissions)}
                recording.principal(service, team, "studio", subject, body)
            elif (
                version < ROLE_TABLE_VERSION
                and record["enabled"]
                # The default this principal held at the recorded version: the first later
                # change to its row, so a row two versions old is still recognised.
                and frozenset(record["permissions"])
                == next(
                    (
                        superseded[prior][subject]
                        for prior in range(version, ROLE_TABLE_VERSION)
                        if subject in superseded.get(prior, {})
                    ),
                    None,
                )
            ):
                body = {**record, "permissions": list(permissions)}
                recording.principal(service, team, "studio", subject, body)
        if applied is None or version < ROLE_TABLE_VERSION:
            body = {"version": ROLE_TABLE_VERSION}
            finance.write(service, team, "role_table", table, body)


def verify_workspace_principals(service: "WorkflowRuntime") -> None:
    """Preserve the tester's integrity checks before its fixture rows can be used."""
    for subject in _PRINCIPALS:
        for team in ("lab", "other"):
            service.get("principal", subject, team, required=False)


def seed_workspace_principals(service: "WorkflowRuntime", team: str) -> None:
    seed_roles(service, team, "studio", _PRINCIPALS, _SUPERSEDED_PRINCIPALS)


def seed_local_roles(service: "WorkflowRuntime", team: str) -> None:
    if not service.fixtures or service.profile != "development":
        raise Denied("fixtures_refused", "Only development fixture workspaces can be seeded.", 403)
    seed_roles(service, team, "demo", STUDIO_PERMISSIONS, SUPERSEDED)
    finance.provision(
        service,
        team,
        reviewers={
            subject: "review" in rights
            for subject, rights in PERMISSIONS.items()
            if in_pricing_review(rights)
        },
    )


def seed_demo(service: "WorkflowRuntime", team: str) -> None:
    from . import type_packs

    seed_local_roles(service, team)
    for pack in type_packs.packs():
        # Registering operations needs the right to author. A type that also ships rules
        # needs the right to write rules, which the developer holds and the analyst does not.
        author = "developer" if pack.rules else "analyst"
        try:
            type_packs.install(service, team, pack, author=author, approver="release-owner")
        except Denied as error:
            if error.code != "permission_denied":
                raise
            # A workspace whose roles were changed by hand may no longer let these two people
            # install a type. Its parts then stay uninstalled, so nothing of that type can be
            # submitted or run, and every other type is still installed.
