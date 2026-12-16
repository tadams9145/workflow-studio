"""Rights on routes, callers, scope grants and blocks (``06-SPECS.md`` 3; lane 7C).

Every route declares what it needs in its own definition, through ``route_right``, which the
route passes as FastAPI's ``openapi_extra``. ``declared_right`` refuses a route with no
declaration or an unknown one, so every route is denied unless it says otherwise. Rights are
worked out per request from the role table and never read from a stored copy.

A declaration is a right, or one of three access levels that need no right:

- ``public``: the health check only. No sign-in, and it answers no data.
- ``public_asset``: the interface's shell and static files, so that in ``entra-token`` mode a
  page can load and start the code flow before it holds a token (3.2). They carry no data.
  Only GET and HEAD outside ``/api``; anything else needs sign-in.
- ``signed_in``: a signed-in person, with any roles or none, so that a person with no role
  can read their session and be told to ask for one, or switch a local fixture identity.
  Applications, which can do only what 3.3 lists, are refused.

Every API and data route declares a right. ``admits_without_sign_in`` and ``allows`` are the
gate's two decisions.

Rights say what a caller may do; scope grants say on which requests (ID-17). No grant covers
nothing.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, get_args

Right = Literal[
    "read",
    "submit",
    "author",
    "author_uncertified",
    "author_rule",
    "publish",
    "review",
    "approve_tool",
    "activate",
    "manage_releases",
    "read_audit",  # new in lane 7E
    "read_evidence",  # new in lane 9H; the Auditor role only
    # The Finance desk's supervisor right for assigning a case. No role in the Release 1
    # table carries it; only the local desk's fixture supervisor holds it. It goes with the
    # desk in lane 9F.
    "finance_assign",
]
RIGHTS: frozenset[str] = frozenset(get_args(Right))

Access = Literal["public", "public_asset", "signed_in"]
PUBLIC: Access = "public"
PUBLIC_ASSET: Access = "public_asset"
SIGNED_IN: Access = "signed_in"
ACCESS: frozenset[str] = frozenset(get_args(Access))
Declaration = Right | Access

CallerKind = Literal["person", "application", "rehearsal_application", "system"]
# Callers a ``signed_in`` route admits. A rehearsal application is accepted as a person's
# role where it is switched on (3.7), so it is admitted as that person would be.
SIGNED_IN_KINDS: frozenset[str] = frozenset({"person", "rehearsal_application"})

# The extension key a route's definition carries.
ROUTE_RIGHT_KEY = "x-workflow-studio-right"
HEALTH_PATH = "/healthz"
_READ_METHODS = frozenset({"GET", "HEAD"})

# Refusal codes.
UNREGISTERED_APPLICATION = "application_not_registered"  # 3.3; the smoke check relies on it
CALLER_BLOCKED = "caller_blocked"  # 3.1, ID-15
TOKEN_INVALID = "token_invalid"  # 401, one code whichever check failed (3.1)


def route_right(declaration: Declaration) -> dict[str, Any]:
    """The ``openapi_extra`` a route passes to declare what it needs."""
    if declaration not in RIGHTS and declaration not in ACCESS:
        raise ValueError(f"Unknown route declaration: {declaration}")
    return {ROUTE_RIGHT_KEY: declaration}


def declared_right(openapi_extra: Mapping[str, Any] | None) -> str:
    """What a route declared. Raises ``LookupError`` if it declared nothing or an unknown value."""
    value = (openapi_extra or {}).get(ROUTE_RIGHT_KEY)
    if value not in RIGHTS and value not in ACCESS:
        raise LookupError("The route declares no known right.")
    return str(value)


def _segments(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment]


def admits_without_sign_in(declaration: str, method: str, path: str) -> bool:
    """True only for the health check and for reading the interface's own files."""
    if method.upper() not in _READ_METHODS:
        return False
    if declaration == PUBLIC:
        return path == HEALTH_PATH
    if declaration == PUBLIC_ASSET:
        parts = _segments(path)
        return ".." not in parts and (not parts or parts[0].lower() != "api")
    return False


def allows(declaration: str, caller: "Caller") -> bool:
    """Whether a signed-in caller may use a route with this declaration."""
    if declaration in (PUBLIC, PUBLIC_ASSET):
        return True
    if declaration == SIGNED_IN:
        return caller.kind in SIGNED_IN_KINDS
    return declaration in RIGHTS and declaration in caller.rights


@dataclass(frozen=True)
class Caller:
    object_id: str
    kind: CallerKind
    rights: frozenset[str]


ALL = "*"


@dataclass(frozen=True)
class ScopeGrant:
    """A release owner's grant of a type's scope to a person or a calling application."""

    subject: str  # object ID
    type_id: str
    values: frozenset[str]  # named values, or {ALL}


def scope_covers(grants: Iterable[ScopeGrant], subject: str, type_id: str, value: str) -> bool:
    """True only when a grant to this subject for this type names the value or all of them."""
    return any(
        grant.subject == subject
        and grant.type_id == type_id
        and (ALL in grant.values or value in grant.values)
        for grant in grants
    )


@dataclass(frozen=True)
class ApplicationRegistration:
    """A calling application, registered by a release owner (3.3)."""

    object_id: str
    display_name: str
    workflow_ids: frozenset[str]


@dataclass(frozen=True)
class Block:
    object_id: str
    blocked_by: str
    blocked_at: str
