"""Trusted catalog/release commands; no workflow or runtime state grants authority."""

from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from . import finance, freshness, reviews
from .contracts import Denied, Wire, digest

if TYPE_CHECKING:
    from .runtime import Studio


class ReleaseGovernance(Wire):
    release_digest: str
    authors: list[str]
    publisher: str
    published_at: str
    status: Literal["published", "active", "quarantined"]
    changed_by: str | None = None
    changed_at: str | None = None


def audit(s: "Studio", team: str, actor: str, action: str, target: str, content: str) -> None:
    s._insert(
        "security_audit",
        "audit_" + uuid4().hex,
        team,
        {
            "actor": actor,
            "action": action,
            "target": target,
            "digest": content,
            "time": s.clock(),
        },
    )


def registration(s: "Studio", team: str, operation: dict[str, Any], actor: str) -> None:
    from .contracts import Operation

    freshness.seed(s, team, Operation.model_validate(operation))
    s._insert(
        "operation_governance",
        operation["id"],
        team,
        {
            "registered_by": actor,
            "registered_at": s.clock(),
            "operation_digest": digest(operation),
        },
    )


def author(s: "Studio", team: str, workflow: str, actor: str, revision: int) -> None:
    old = s.get("draft_governance", workflow, team, required=False) or {"authors": []}
    finance.write(
        s,
        team,
        "draft_governance",
        workflow,
        {
            "authors": sorted(set(old["authors"]) | {actor}),
            "revision": revision,
        },
    )


def publication(s: "Studio", team: str, record: dict[str, Any], actor: str, revision: int) -> None:
    reviews.authorize(s, team, actor, "publish")
    owner = s.get("draft_governance", record["workflow_id"], team, required=False)
    if owner is None or owner["revision"] != revision:
        raise Denied("author_unknown", "Re-save the draft with an attributed author.", 409)
    s._insert(
        "release_governance",
        record["id"],
        team,
        {
            "release_digest": record["digest"],
            "authors": owner["authors"],
            "publisher": actor,
            "published_at": s.clock(),
            "status": "published",
        },
    )
    audit(s, team, actor, "publish", record["id"], record["digest"])


def state(s: "Studio", team: str, release_id: str) -> dict[str, Any]:
    release = s.release(team, release_id)
    record = s.get("release_governance", release_id, team, required=False)
    try:
        # A record that does not fit the schema has no state any route may act on.
        parsed = None if record is None else ReleaseGovernance.model_validate(record)
    except ValueError:
        parsed = None
    if record is None or parsed is None or parsed.release_digest != release["digest"]:
        raise Denied(
            "release_inactive", "This release requires attributed publication and activation.", 409
        )
    return record


def require_active(s: "Studio", team: str, release_id: str) -> None:
    if state(s, team, release_id)["status"] != "active":
        raise Denied("release_inactive", "This release is not active.", 409)


def _not_independent() -> Denied:
    return Denied(
        "independent_activator_required", "Another person must activate this release.", 403
    )


def _frozen_confirmer(
    s: "Studio", team: str, release_id: str, record: dict[str, Any]
) -> str | None:
    """The person who confirmed the cases and summary frozen with this release, if any.

    Read from the one evidence table this kind of release uses, the same choice made when
    the evidence was written: the pricing table for the pricing review, the other table for
    every other certified type, and none for an uncertified release. No row names no one;
    the evidence check at activation still refuses a certified release that has none. A row
    that is present but cannot be read, is for another release or digest, or names no
    confirmer stops activation for everyone, since who confirmed cannot be known.
    """
    from . import pricing_cases, type_cases

    release = s.release(team, release_id)
    if pricing_cases.reserves(release["workflow_id"]):
        records: Any = pricing_cases.RECORDS
    elif s.release_type(release) is not None:
        records = type_cases.RECORDS
    else:
        return None
    # An unreadable row is refused here with integrity_failed, as on every other read.
    raw = s.get(records.evidence_kind, release_id, team, required=False)
    if raw is None:
        return None
    try:
        evidence = records.evidence_model.model_validate(raw)
    except ValueError:
        evidence = None
    if (
        evidence is None
        or evidence.release_id != release_id
        or evidence.release_digest != record["release_digest"]
        or not evidence.confirmation.confirmed_by
    ):
        raise Denied(
            f"{records.prefix}_evidence_unavailable",
            "This release has no case evidence. Submit it again from the case panel.",
            404,
        )
    confirmer: str = evidence.confirmation.confirmed_by
    return confirmer


def transition(s: "Studio", team: str, release_id: str, actor: str, action: str) -> dict[str, Any]:
    with finance.transaction(s):
        reviews.authorize(s, team, actor, "activate" if action == "activate" else "manage_releases")
        record = state(s, team, release_id)
        # Decided before any state or rule check, and whatever kind of workspace this is,
        # so a barred person learns nothing else about the release. Whoever edited the draft
        # or first submitted this version is barred from the governance record alone; a later
        # identical submission returns the same release and is not recorded as its publisher.
        if action == "activate":
            if actor in (*record["authors"], record["publisher"]):
                raise _not_independent()
            if actor == _frozen_confirmer(s, team, release_id, record):
                raise _not_independent()
        expected, target = {
            "activate": ({"published", "active"}, "active"),
            "quarantine": ({"published", "active"}, "quarantined"),
            "restore": ({"quarantined"}, "published"),
        }[action]
        if record["status"] not in expected:
            raise Denied("release_state", "This release transition is not permitted.", 409)
        if action == "activate":
            from . import child_calls, type_cases
            from .contracts import Operation, Workflow

            rel = s.release(team, release_id)
            s.certified_release_check(team, rel)
            if not s._case_rehearsal and s.release_type(rel) is not None:
                type_cases.release_evidence(s, team, actor, release_id)
            child_calls.verify_releases(s, team, Workflow.model_validate(rel["material"]["spec"]))
            for op in rel["material"]["operations"].values():
                s._assert_approved(team, Operation.model_validate(op))
        if record["status"] == target:
            return record
        record.update(status=target, changed_by=actor, changed_at=s.clock())
        finance.write(s, team, "release_governance", release_id, record)
        audit(s, team, actor, action, release_id, record["release_digest"])
        return record


def grant(
    s: "Studio", team: str, actor: str, subject: str, permission: str, *, revoke: bool
) -> None:
    with finance.transaction(s):
        reviews.authorize(s, team, actor, "manage_grants")
        record = s.get("principal", subject, team)
        permissions = set(record["permissions"])
        (permissions.discard if revoke else permissions.add)(permission)
        record["permissions"] = sorted(permissions)
        finance.write(s, team, "principal", subject, record)
        audit(s, team, actor, "revoke" if revoke else "grant", subject, digest(record))
