"""Role permissions for the synthetic pricing review."""

from typing import TYPE_CHECKING

from . import finance
from .contracts import Denied

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from .runtime import Studio


PERMISSIONS = {
    "developer": ("read", "submit", "author", "author_uncertified", "author_rule", "publish"),
    "rule-owner": ("read", "author_rule"),
    "analyst": ("read", "author", "publish"),
    "release-owner": ("read", "approve_tool", "activate", "manage_releases"),
    "requester": ("read", "submit"),
    "reviewer": ("read", "review"),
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
}
ROLE_TABLE_VERSION = 3


def seed_roles(
    service: "Studio",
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
            if type(version) is not int or version not in (2, ROLE_TABLE_VERSION):
                raise Denied("integrity_failed", "The role-table record is malformed.", 409)
        else:
            # A workspace with none of these principals is new and starts at the current table.
            version = 1 if any(records.values()) else ROLE_TABLE_VERSION
        for subject, permissions in roles.items():
            record = records[subject]
            if record is None:
                body = {"enabled": True, "permissions": list(permissions)}
                finance.write(service, team, "principal", subject, body)
            elif version < ROLE_TABLE_VERSION and frozenset(
                record["permissions"]
            ) == superseded.get(version, {}).get(subject):
                body = {**record, "permissions": list(permissions)}
                finance.write(service, team, "principal", subject, body)
        if applied is None or version < ROLE_TABLE_VERSION:
            body = {"version": ROLE_TABLE_VERSION}
            finance.write(service, team, "role_table", table, body)


def in_pricing_review(rights: "Iterable[str]") -> bool:
    """False for a person who only reads and writes rules: they hold no Finance grant."""
    return bool(set(rights) - {"read", "author_rule"})


def seed_local_roles(service: "Studio", team: str) -> None:
    seed_roles(service, team, "demo", PERMISSIONS, SUPERSEDED)
    finance.provision(
        service,
        team,
        reviewers={
            subject: "review" in rights
            for subject, rights in PERMISSIONS.items()
            if in_pricing_review(rights)
        },
    )


def seed_demo(service: "Studio", team: str) -> None:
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
