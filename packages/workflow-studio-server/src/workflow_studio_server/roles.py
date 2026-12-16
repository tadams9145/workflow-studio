"""The role table: the rights each role carries (`04-ARCHITECTURE.md` section 6).

It holds no fixture identity, access code or seeding, so a hosted sign-in imports it without
the local fixtures. `demo_identities` takes the local fixture people from it.
"""

from collections.abc import Iterable
from types import MappingProxyType

# Role ID -> rights. A role ID names the role inside the Studio; `APP_ROLES` maps the
# registration's app role values onto it.
RIGHTS = MappingProxyType(
    {
        "developer": ("read", "submit", "author", "author_uncertified", "author_rule", "publish"),
        "rule-owner": ("read", "author_rule"),
        "analyst": ("read", "author", "publish"),
        # `read_audit` is enforced on the audit record by lane 7E.
        "release-owner": ("read", "approve_tool", "activate", "manage_releases", "read_audit"),
        "requester": ("read", "submit"),
        "reviewer": ("read", "review"),
        # Reads the audit record and, within scope, request content. `read_audit` is enforced
        # from lane 7E and `read_evidence` from lane 9H; until then they open nothing extra.
        "auditor": ("read", "read_audit", "read_evidence"),
    }
)
# The six roles the local fixture people hold. The Auditor has no local fixture person.
FIXTURE_ROLES = ("developer", "rule-owner", "analyst", "release-owner", "requester", "reviewer")

# App role value on the registration -> role ID, in `entra-token` mode. Only people hold these.
APP_ROLES = MappingProxyType(
    {
        "Developer": "developer",
        "RuleOwner": "rule-owner",
        "Analyst": "analyst",
        "ReleaseOwner": "release-owner",
        "Requester": "requester",
        "Reviewer": "reviewer",
        "Auditor": "auditor",
    }
)
# Application roles. Only applications hold these (`06-SPECS.md` section 3.5).
WORKFLOW_CALLER = "WorkflowCaller"
# Held by `studio`'s own identity so that the broker can tell its caller (ID-06). It gives
# no right in the Studio: a token that carries it alone is refused like any caller with no role.
BROKER_CALLER = "BrokerCaller"
APPLICATION_RIGHTS = MappingProxyType({WORKFLOW_CALLER: ("read", "submit"), BROKER_CALLER: ()})

LABELS = MappingProxyType(
    {
        "developer": "Developer",
        "rule-owner": "Rule owner",
        "analyst": "Analyst",
        "release-owner": "Release owner",
        "requester": "Requester",
        "reviewer": "Reviewer",
        "auditor": "Auditor",
    }
)

# Rights that may never be held together: whoever builds a release may not approve its
# tools or activate it (ID-03). Authoring an uncertified workflow is building one too.
# Suspending or restoring a version only stops it, so it is not a releasing right.
AUTHORING = frozenset({"author", "author_rule", "author_uncertified", "publish"})
RELEASING = frozenset({"approve_tool", "activate"})


def rights_for(roles: tuple[str, ...] | list[str]) -> list[str]:
    """The rights a set of role IDs carries; none at all when it mixes building and releasing."""
    granted = {right for role in roles for right in RIGHTS[role]}
    if granted & AUTHORING and granted & RELEASING:
        return []
    return sorted(granted)


def labels(roles: tuple[str, ...] | list[str]) -> list[str]:
    return [LABELS[role] for role in sorted(roles) if role in LABELS]


# Rights that take no part in the pricing review's own work: reading, writing rules, and
# reading the audit record or request content. Holding only these gives no Finance division;
# such a person reads the type's requests only through an explicit scope grant (06-SPECS 3.6,
# 14).
_OUTSIDE_PRICING_REVIEW = frozenset({"read", "author_rule", "read_audit", "read_evidence"})


def in_pricing_review(rights: Iterable[str]) -> bool:
    """False for a person whose rights are all outside the review: they hold no Finance grant."""
    return bool(set(rights) - _OUTSIDE_PRICING_REVIEW)
