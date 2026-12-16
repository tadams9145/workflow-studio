"""Hosted sign-in boundary. Trusts platform principal headers only in `entra` mode.

The platform's built-in sign-in adds X-MS-CLIENT-PRINCIPAL and its companions after it
has authenticated the person. The Studio re-reads them on every request, keys the person
by object ID, and derives permissions from app roles. Nothing here calls a tenant.
"""

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from . import authority, finance, recording, reviews, roles
from .contracts import Denied, digest
from .roles import in_pricing_review

if TYPE_CHECKING:
    from starlette.datastructures import Headers

    from . import entra_token
    from .runtime import WorkflowRuntime

TEAM = "lab"
OBJECT_ID_CLAIMS = frozenset(
    {"http://schemas.microsoft.com/identity/claims/objectidentifier", "oid"}
)
# The role table lives in `roles`, apart from the local fixture people. Both Entra modes
# read the same seven roles of people.
APP_ROLES = roles.APP_ROLES
ROLE_LABELS = roles.LABELS
PERMISSIONS = roles.RIGHTS
_AUTHORING = roles.AUTHORING
_RELEASING = roles.RELEASING
# Hosted responses keep each code but describe it without local-fixture wording.
HOSTED_MESSAGES = {
    "permission_denied": "Your current role does not permit this.",
    "finance_role_denied": "Your current role cannot act in this division.",
    "independent_reviewer": "A different person must review this request.",
    "session_expired": "The studio session expired. Reload to start a new session.",
    "finance_case_limit": "The workspace case limit was reached.",
    "checkpoint_limit": "The checkpoint limit was exceeded.",
}
_OBJECT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MAX_PRINCIPAL = 16 * 1024


@dataclass(frozen=True)
class Boundary:
    """Hosted request boundary shared by the sign-in modes.

    `entra` reads the platform's principal headers. `entra-token` validates a bearer token
    on every request with `validator`, keeps no session and no cookie, and puts
    `content_security_policy` on every response.
    """

    sign_in_mode: Literal["local", "entra", "entra-token"]
    public_origin: str
    allowed_hosts: tuple[str, ...]
    secure_cookies: bool
    idle_seconds: int = 1800
    validator: "entra_token.Validator | None" = None
    allow_role_applications: bool = False
    content_security_policy: str | None = None
    spa_client_id: str | None = None


@dataclass(frozen=True)
class Principal:
    subject: str
    roles: tuple[str, ...]


def sign_in_required() -> Denied:
    return Denied("sign_in_required", "Sign in through the platform to use this studio.", 401)


def _single(headers: "Headers", name: str) -> str:
    values = headers.getlist(name)
    if len(values) != 1 or not values[0].isascii():
        raise sign_in_required()
    return values[0]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def read_principal(headers: "Headers") -> Principal:
    """Parse the platform principal strictly. Any doubt is a refusal."""
    encoded = _single(headers, "x-ms-client-principal")
    header_id = _single(headers, "x-ms-client-principal-id").lower()
    if _single(headers, "x-ms-client-principal-idp").lower() != "aad":
        raise sign_in_required()
    if len(encoded) > _MAX_PRINCIPAL:
        raise sign_in_required()
    try:
        document = json.loads(
            base64.b64decode(encoded, validate=True), object_pairs_hook=_unique_object
        )
    except (binascii.Error, ValueError, UnicodeDecodeError, RecursionError):
        raise sign_in_required() from None
    if not isinstance(document, dict) or document.get("auth_typ") != "aad":
        raise sign_in_required()
    claims, role_type = document.get("claims"), document.get("role_typ")
    if not isinstance(claims, list) or not isinstance(role_type, str):
        raise sign_in_required()
    object_ids, roles = set(), set()
    for claim in claims:
        if not (
            isinstance(claim, dict)
            and isinstance(claim.get("typ"), str)
            and isinstance(claim.get("val"), str)
        ):
            raise sign_in_required()
        if claim["typ"] in OBJECT_ID_CLAIMS:
            object_ids.add(claim["val"].lower())
        elif claim["typ"] in (role_type, "roles") and claim["val"] in APP_ROLES:
            roles.add(APP_ROLES[claim["val"]])
    if len(object_ids) != 1:
        raise sign_in_required()
    (subject,) = object_ids
    if not _OBJECT_ID.fullmatch(subject) or subject != header_id:
        raise sign_in_required()
    return Principal(subject, tuple(sorted(roles)))


def permissions(held: tuple[str, ...]) -> list[str]:
    return roles.rights_for(held)


def labels(held: tuple[str, ...] | list[str]) -> list[str]:
    return roles.labels(held)


def sync(service: "WorkflowRuntime", person: Principal) -> list[str]:
    """Write the rights the current roles imply. Runs on every request; writes only changes."""
    rights = permissions(person.roles)
    record = {"enabled": bool(rights), "permissions": rights}
    grant = {
        "divisions": [finance.DIVISION],
        "approval_levels": [finance.APPROVAL_LEVEL] if "review" in rights else [],
    }
    with finance.transaction(service):
        reviews.refuse_blocked(service, TEAM, person.subject)
        if service.audit_chain.status(TEAM) != "ok":
            return rights
        current: Mapping[str, Any] | None = service.get(
            "principal", person.subject, TEAM, required=False
        )
        if current != record:
            recording.principal(service, TEAM, "studio", person.subject, record)
        held = service.get("finance_grant", person.subject, TEAM, required=False)
        if in_pricing_review(rights) and held != grant:
            recording.change(
                service,
                TEAM,
                "studio",
                "grant_scope",
                "finance_grant",
                person.subject,
                digest(grant),
                recording.Change("finance_grant", person.subject, grant),
                actor_kind="system",
            )
    return rights


def token_rights(
    token: "entra_token.Token", *, allow_role_applications: bool = False
) -> tuple[Principal, list[str], str]:
    """The roles, rights and kind of caller a validated token names (`06-SPECS.md` 3.1, 3.7).

    A person's rights come from the person roles in the token. An application's come from
    `WorkflowCaller`; `BrokerCaller` gives none. With rehearsal applications allowed, an
    application holding exactly one person's role, and nothing else, acts as that role.
    """
    if token.kind == "person":
        held = tuple(sorted({roles.APP_ROLES[r] for r in token.roles if r in roles.APP_ROLES}))
        return Principal(token.object_id, held), roles.rights_for(held), "person"
    person_roles = [r for r in token.roles if r in roles.APP_ROLES]
    if person_roles:
        if allow_role_applications and len(token.roles) == 1:
            held = (roles.APP_ROLES[person_roles[0]],)
            return Principal(token.object_id, held), roles.rights_for(held), "rehearsal"
        # A person's role on an application is refused outright (3.5, 3.7).
        return Principal(token.object_id, ()), [], "application"
    granted = sorted({right for r in token.roles for right in roles.APPLICATION_RIGHTS.get(r, ())})
    return Principal(token.object_id, ()), granted, "application"


def store_rights(
    service: "WorkflowRuntime",
    subject: str,
    rights: list[str],
    divisions: list[str],
    *,
    scoped: bool = False,
) -> bool:
    """Store a caller's rights only when they changed, with an audit record of the change.

    The Finance grant follows the caller's scope grant. A caller whose rights take part in the
    pricing review always holds one, empty without a scope. A caller who only reads, such as
    an Auditor, holds one only once a release owner has granted it the type's scope: audit
    rights alone give no division (06-SPECS 3.6, 14). A request that changes nothing opens no
    write transaction. Returns whether it wrote.

    Limit: requests use the rights in their own token or headers. Background work, such as
    the worker resuming a run (`reviews.authorize_submitter`), uses the last roles this Studio
    synchronized. It may use earlier rights until a request with updated roles reaches that
    synchronization. A still-valid token may carry earlier roles, and an ordinary API request
    with no roles is refused before synchronization in token mode. The session route can
    synchronize even an empty role set. A release owner's block takes effect at once in both
    places (06-SPECS 3.1, ID-15).
    """
    record = {"enabled": bool(rights), "permissions": rights}
    grant = {
        "divisions": divisions,
        "approval_levels": [finance.APPROVAL_LEVEL] if "review" in rights else [],
    }
    wants_grant = in_pricing_review(rights) or (scoped and "read" in rights)

    def stale() -> bool:
        current = service.get("principal", subject, TEAM, required=False)
        held = service.get("finance_grant", subject, TEAM, required=False)
        return current != record or (wants_grant and held != grant)

    if not stale():
        return False
    with finance.transaction(service):
        if not stale():
            return False
        # Worked out from the caller's own token, so the system records it for them.
        if service.get("principal", subject, TEAM, required=False) != record:
            authority.record(
                service,
                TEAM,
                subject,
                "rights_changed",
                "principal",
                subject,
                record,
                actor_kind="system",
            )
        if wants_grant and service.get("finance_grant", subject, TEAM, required=False) != grant:
            authority.record(
                service,
                TEAM,
                subject,
                "scope_applied",
                "finance_grant",
                subject,
                grant,
                actor_kind="system",
            )
    return True
