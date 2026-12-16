"""Scope grants (`06-SPECS.md` section 3.6; ID-17): on which of a type's requests a caller acts.

Rights say what a caller may do; a scope grant says on which requests. A release owner grants
a person or a calling application a type's scope, as named values or all of them, and removes
it. Each grant and removal is an authority record with its audit record, and the access review
lists them. A type with no scope kind has nothing to grant.

The pricing review's scope is a division. Its Finance checks read the division from the
caller's Finance grant, so a grant or removal here also sets that grant's divisions. In
`entra-header` mode everyone has the one fixed division, as today, and these routes are not
served. Local fixture people come with their fixture scope.
"""

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import FastAPI, Request
from pydantic import Field, StringConstraints, ValidationError
from workflow_studio_sdk.contracts import Name, TypePin

from . import authority, finance, reviews, type_packs, type_policy
from .contracts import Denied, Wire, digest
from .interfaces.access import ALL, ScopeGrant
from .pricing_v2 import pack as pricing
from .route_rights import declare
from .type_policy import ScopeKind

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

KIND = "scope_grant"
CLAIM = "scoped_record_claim"
# An object ID, or a local fixture person's role ID.
_SUBJECT = r"^[a-z0-9][a-z0-9-]{0,63}$"
Subject = Annotated[str, StringConstraints(pattern=_SUBJECT)]
ScopeValue = Annotated[str, StringConstraints(pattern=r"^(\*|[A-Z0-9][A-Z0-9_-]{0,31})$")]


def scopes() -> dict[str, ScopeKind]:
    """Read the grant vocabulary from all reviewed versions offered by this Studio."""
    return type_policy.scopes(type_packs.packs())


def scope_for(type_id: str) -> ScopeKind | None:
    return scopes().get(type_id)


class GrantScope(Wire):
    values: Annotated[list[ScopeValue], Field(min_length=1, max_length=32)]


class GrantableType(Wire):
    id: Name
    label: str
    scope: str
    values: list[ScopeValue]


class ScopeGrantRecord(Wire):
    subject: str
    type_id: str
    scope: str
    values: list[str]
    changed_by: str
    changed_at: str


class _StoredGrant(ScopeGrantRecord):
    subject: Subject
    type_id: Name
    scope: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    values: list[ScopeValue]
    enabled: bool = True

    def effective(self, kind: ScopeKind | None) -> frozenset[str]:
        # The recorded wildcard means every offered value, including after a withdrawal.
        if not self.enabled or kind is None or self.scope != kind.name:
            return frozenset()
        if ALL in self.values:
            return frozenset(kind.values) if self.values == [ALL] else frozenset()
        return frozenset(self.values).intersection(kind.values)


def _key(type_id: str, subject: str) -> str:
    return f"{type_id}.{subject}"


def _stored(key: str, row: Mapping[str, Any]) -> _StoredGrant | None:
    """The signed store key and the subject and type in its projection must agree."""
    try:
        grant = _StoredGrant.model_validate(row)
    except ValidationError:
        return None
    return grant if key == _key(grant.type_id, grant.subject) else None


def _records(service: "WorkflowRuntime", team: str) -> Iterator[_StoredGrant]:
    for key in service.keys(KIND, team, limit=10_000):
        if grant := _stored(key, service.get(KIND, key, team)):
            yield grant


def held(service: "WorkflowRuntime", team: str) -> list[ScopeGrant]:
    """Every scope grant in force in the workspace."""
    catalog = scopes()
    with service.lock:
        return [
            ScopeGrant(grant.subject, grant.type_id, values)
            for grant in _records(service, team)
            if (values := grant.effective(catalog.get(grant.type_id)))
        ]


def values_for(
    service: "WorkflowRuntime", team: str, subject: str, type_id: str
) -> frozenset[str] | None:
    """Only a missing row returns None. A revoked or inactive row must prevent reseeding."""
    key = _key(type_id, subject)
    row = service.get(KIND, key, team, required=False)
    if row is None:
        return None
    grant = _stored(key, row)
    if grant is None or grant.subject != subject or grant.type_id != type_id:
        return frozenset()
    return grant.effective(scope_for(type_id))


def seed_local_records(
    service: "WorkflowRuntime", team: str, grantor: str, subjects: Sequence[str]
) -> None:
    """Local demo only. Never restore an explicitly removed grant on restart."""
    with finance.transaction(service):
        for pack in type_packs.packs():
            scope = pack.policy.scope
            if pack.policy.record is None or scope is None:
                continue
            for subject in subjects:
                if values_for(service, team, subject, pack.descriptor.id) is None:
                    change(service, team, grantor, pack.descriptor.id, subject, [scope.values[0]])


def _unavailable() -> Denied:
    return Denied("unavailable", "This item is not available in your workspace.", 404)


def _record_pack(release: Mapping[str, Any]) -> type_packs.TypePack | None:
    """A new scoped release needs its exact installed resolver even for historical reads."""
    material = release["material"]
    definition = material.get("certified_type") or {}
    if "policy_digest" not in definition:
        return None
    pin = TypePin.model_validate(material["spec"]["certified_type"])
    pack = type_packs.pinned(pin)
    if (
        pack is None
        or pack.policy.fingerprint(pack.operations, pack.observed) != definition["policy_digest"]
    ):
        raise _unavailable()
    return pack


def require_record(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    release: Mapping[str, Any],
    inputs: Mapping[str, Any],
    *,
    new: bool = False,
) -> str | None:
    """Resolve the department or other entitlement from the frozen, approved fixture.

    Return a content-free business key only for a new submission that needs a claim.
    A key replay is handled separately by the ordinary caller-bound request ledger.
    """
    if service._private_case:
        return None
    pack = _record_pack(release)
    operations = release["material"]["operations"]
    if new:
        # A copied or untyped graph cannot use another pack's protected reads.
        for installed in type_packs.packs():
            if (
                installed.policy.record is not None
                and (pack is None or installed.descriptor.id != pack.descriptor.id)
                and any(op.id in operations for op in installed.operations)
            ):
                raise _unavailable()
    if pack is None or pack.policy.record is None:
        return None
    policy = pack.policy
    record, scope = policy.record, policy.scope
    assert record is not None and scope is not None
    # Compare just this variant's reads with the installed pin. A matching ID alone
    # cannot authorize a changed fixture, even if the new row is in the same department.
    approved = {op.id: op for op in pack.operations}
    used = {
        node["operation"] for node in release["material"]["spec"]["nodes"] if node.get("operation")
    }
    if (
        record.operation not in used
        or used != set(operations)
        or any(
            name not in approved or digest(operations[name]) != digest(approved[name])
            for name in used
        )
    ):
        raise _unavailable()
    operation = approved[record.operation]
    identity = inputs.get(record.key)
    row = next(
        (item.response for item in operation.fixture_cases if item.inputs[record.key] == identity),
        None,
    )
    value = row.get(scope.name) if row else None
    granted = values_for(service, team, actor, pack.descriptor.id)
    if value not in scope.values or not granted or (ALL not in granted and value not in granted):
        raise _unavailable()
    if not new or not record.unique:
        return None
    key = digest(["workflow-studio.scoped-record.v1", pack.descriptor.id, identity])
    claim = service.get(CLAIM, key, team, required=False)
    if claim is not None:
        prior = service.get("run", claim["run_id"], team, required=False)
        if prior is None or prior.get("_submitter") != actor:
            raise _unavailable()
        raise Denied(
            "idempotency_conflict",
            "This record was already submitted. Use the original request key.",
            409,
        )
    return key


def require_run(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    release: Mapping[str, Any],
    run_id: str,
) -> None:
    """A review ID alone cannot identify the department. Check its signed run."""
    if "policy_digest" not in (release["material"].get("certified_type") or {}):
        return
    run = service.get("run", run_id, team)
    if run["release_id"] != release["id"] or run["release_digest"] != release["digest"]:
        raise _unavailable()
    require_record(service, team, actor, release, run["inputs"])


def divisions(values: frozenset[str] | None) -> list[str]:
    """The pricing divisions a grant's values cover."""
    if not values:
        return []
    return [d for d in (finance.DIVISION,) if ALL in values or d in values]


def _applied(
    service: "WorkflowRuntime", team: str, subject: str, type_id: str, values: list[str]
) -> list[authority.Row]:
    """The Finance grant a pricing scope change rewrites, if the subject holds one."""
    offered = any(
        pack.descriptor.id == type_id and pack.policy.admission == "finance"
        for pack in type_packs.packs()
    )
    # Pricing v1 wrote a separate Finance grant in UAT-3. After withdrawal this
    # projection still needs clearing, even when a replacement grants all v2 values.
    if not offered and type_id != pricing.TYPE_ID:
        return []
    held_grant = service.get("finance_grant", subject, team, required=False)
    if held_grant is None:
        return []
    body = {**held_grant, "divisions": divisions(frozenset(values)) if offered else []}
    return [] if body == held_grant else [("finance_grant", subject, body)]


def _record(
    service: "WorkflowRuntime",
    actor: str,
    type_id: str,
    subject: str,
    scope: str,
    values: list[str],
) -> dict[str, Any]:
    return {
        "subject": subject,
        "type_id": type_id,
        "scope": scope,
        "values": values,
        "changed_by": actor,
        "changed_at": service.clock(),
    }


def _unprojected(row: dict[str, Any]) -> bool:
    # The first scope rows held no type or subject projection.
    return set(row) == {"enabled", "values"} and type(row["enabled"]) is bool


def _removable_scope(
    service: "WorkflowRuntime",
    team: str,
    type_id: str,
    subject: str,
    previous: dict[str, Any] | None,
) -> str | None:
    """Only a removal can use an old identity in place of a current declaration."""
    if not re.fullmatch(_SUBJECT, subject):
        return None
    if previous is not None and not _unprojected(previous):
        grant = _stored(_key(type_id, subject), previous)
        if grant is None or (type_id == pricing.TYPE_ID and grant.scope != "division"):
            return None
        return grant.scope
    if kind := scope_for(type_id):
        return kind.name
    # A UAT-3 backup can predate the scope row but still carry its Finance projection.
    if type_id == pricing.TYPE_ID and service.get("finance_grant", subject, team, required=False):
        return "division"
    return None


def removal_records(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    key: str,
    previous: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[authority.Row]]:
    # The key identifies the projection even when the backup predates the scope row.
    type_id, _, subject = key.rpartition(".")
    if (scope := _removable_scope(service, team, type_id, subject, previous)) is not None:
        body = _record(service, actor, type_id, subject, scope, [])
        if previous is not None and "enabled" in previous:
            body["enabled"] = False
        return body, _applied(service, team, subject, type_id, [])
    if previous is not None and _unprojected(previous):
        return {**previous, "enabled": False, "values": []}, []
    raise Denied("restore_restriction_unknown", "A lost scope has no matching identity.", 409)


def change(
    service: "WorkflowRuntime", team: str, actor: str, type_id: str, subject: str, values: list[str]
) -> dict[str, Any]:
    """Grant (values) or remove (no values) a type's scope, as one authority record."""
    with finance.transaction(service):
        reviews.authorize(service, team, actor, "manage_releases")
        if not re.fullmatch(_SUBJECT, subject):
            raise Denied("invalid_scope", "Choose a valid grantee.", 422)
        key = _key(type_id, subject)
        if values:
            kind = scope_for(type_id)
            if kind is None:
                raise Denied("scope_not_declared", "This type has no scope to grant.", 404)
            if ALL in values and len(values) > 1:
                raise Denied("invalid_scope", "Grant all values, or name them.", 422)
            if set(values) - {ALL, *kind.values}:
                raise Denied("invalid_scope", f"This Studio has no such {kind.name}.", 422)
            scope = kind.name
        else:
            previous = service.get(KIND, key, team, required=False)
            recorded = _removable_scope(service, team, type_id, subject, previous)
            if recorded is None:
                raise Denied("scope_not_declared", "This type has no scope to remove.", 404)
            scope = recorded
        granted = sorted(set(values))
        body = _record(service, actor, type_id, subject, scope, granted)
        action = "scope_granted" if values else "scope_removed"
        # The grant and the Finance grant it rewrites are one authority change.
        authority.record(
            service,
            team,
            actor,
            action,
            KIND,
            key,
            body,
            also=_applied(service, team, subject, type_id, granted),
        )
    return body


def register(
    app: FastAPI,
    team_dependency: Any,
    service: "WorkflowRuntime",
    subject: Callable[[Request], str],
) -> None:
    path = "/api/access/scope-grants/{type_id}/{grantee}"

    @app.get(
        "/api/access/scope-types",
        response_model=list[GrantableType],
        openapi_extra=declare("manage_releases"),
    )
    def scope_types(request: Request, team: team_dependency) -> list[GrantableType]:
        """Each offered type has one grant vocabulary across all its versions."""
        with service.lock:
            reviews.authorize(service, team, subject(request), "manage_releases")
            kinds = scopes()
            result = []
            for offered in service.offered_types():
                kind = kinds.pop(offered.id, None)
                if kind is not None:
                    result.append(
                        GrantableType(
                            id=offered.id,
                            label=offered.label,
                            scope=kind.name,
                            values=list(kind.values),
                        )
                    )
            return result

    @app.get(
        "/api/access/scope-grants",
        response_model=list[ScopeGrantRecord],
        openapi_extra=declare("manage_releases"),
    )
    def access_review(request: Request, team: team_dependency) -> list[dict[str, Any]]:
        with service.lock:
            reviews.authorize(service, team, subject(request), "manage_releases")
            # Keep withdrawn grants visible for removal, with their stored wildcard intact.
            return [
                grant.model_dump(exclude={"enabled"})
                for grant in _records(service, team)
                if grant.enabled and grant.values
            ]

    @app.put(path, response_model=ScopeGrantRecord, openapi_extra=declare("manage_releases"))
    def grant_scope(
        type_id: str, grantee: Subject, body: GrantScope, request: Request, team: team_dependency
    ) -> dict[str, Any]:
        return change(service, team, subject(request), type_id, grantee, body.values)

    @app.delete(path, response_model=ScopeGrantRecord, openapi_extra=declare("manage_releases"))
    def remove_scope(
        type_id: str, grantee: Subject, request: Request, team: team_dependency
    ) -> dict[str, Any]:
        return change(service, team, subject(request), type_id, grantee, [])
