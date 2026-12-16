"""Trusted catalog/release commands; no workflow or runtime state grants authority."""

from typing import TYPE_CHECKING, Any, Literal

from . import finance, freshness, recording, reviews
from .contracts import Denied, Operation, Wire, digest
from .profiles import Profile

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime


class ReleaseGovernance(Wire):
    release_digest: str
    authors: list[str]
    publisher: str
    published_at: str
    status: Literal["published", "active", "quarantined", "declined", "retired"]
    changed_by: str | None = None
    changed_at: str | None = None
    # A decline's reason, shown to the version's editors, and the state a version was
    # retired from, which decides whether its waiting requests may still be decided.
    reason: str | None = None
    retired_from: Literal["active", "quarantined"] | None = None


def registration(
    s: "WorkflowRuntime",
    team: str,
    operation: dict[str, Any],
    actor: str,
    *,
    actor_kind: recording.ActorKind = "person",
) -> dict[str, Any]:
    freshness.seed(s, team, Operation.model_validate(operation))
    key = operation["id"]
    content = digest(operation)
    record = {"operation": operation, "status": "draft"}
    recording.change(
        s,
        team,
        actor,
        "register_operation",
        "operation",
        key,
        content,
        recording.Change("operation", key, record, insert=True),
        recording.Change(
            "operation_governance",
            key,
            {
                "registered_by": actor,
                "registered_at": s.clock(),
                "operation_digest": content,
            },
            insert=True,
        ),
        actor_kind=actor_kind,
    )
    return record


def approve_operation(
    s: "WorkflowRuntime",
    team: str,
    actor: str,
    key: str,
    record: dict[str, Any],
    owner: dict[str, Any],
) -> None:
    recording.change(
        s,
        team,
        actor,
        "approve",
        "operation",
        key,
        owner["operation_digest"],
        recording.Change("operation", key, record),
        recording.Change("operation_governance", key, owner),
    )


def seed_operation(s: "WorkflowRuntime", team: str, operation: Operation) -> None:
    with s.joined():
        record = registration(
            s,
            team,
            operation.model_dump(),
            "fixture-producer",
            actor_kind="rehearsal_application",
        )
        owner = s.get("operation_governance", operation.id, team)
        owner.update(approved_by="fixture-qualifier", approved_at=s.clock())
        record["status"] = "approved"
        recording.change(
            s,
            team,
            "fixture-qualifier",
            "approve",
            "operation",
            operation.id,
            owner["operation_digest"],
            recording.Change("operation", operation.id, record),
            recording.Change("operation_governance", operation.id, owner),
            actor_kind="rehearsal_application",
        )


def saved_result(
    s: "WorkflowRuntime",
    team: str,
    run: dict[str, Any],
    disposition: dict[str, Any] | None,
) -> None:
    key = run["id"]
    rows = [recording.Change("run", key, run)]
    if disposition is not None:
        rows.append(recording.Change("finance_disposition", key, disposition))
    recording.change(
        s,
        team,
        "studio",
        "save_result",
        "run",
        key,
        digest(run["result"]),
        *rows,
        actor_kind="system",
        request_id=key,
    )


def author(s: "WorkflowRuntime", team: str, workflow: str, actor: str, revision: int) -> None:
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


def publication(
    s: "WorkflowRuntime", team: str, record: dict[str, Any], actor: str, revision: int
) -> None:
    reviews.authorize(s, team, actor, "publish")
    owner = s.get("draft_governance", record["workflow_id"], team, required=False)
    if owner is None or owner["revision"] != revision:
        raise Denied("author_unknown", "Re-save the draft with an attributed author.", 409)
    key = record["id"]
    governance = {
        "release_digest": record["digest"],
        "authors": owner["authors"],
        "publisher": actor,
        "published_at": s.clock(),
        "status": "published",
    }
    recording.change(
        s,
        team,
        actor,
        "publish",
        "release_governance",
        key,
        record["digest"],
        recording.Change("release", key, record, insert=True),
        recording.Change("release_governance", key, governance, insert=True),
    )


def state(s: "WorkflowRuntime", team: str, release_id: str) -> dict[str, Any]:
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


def require_active(s: "WorkflowRuntime", team: str, release_id: str) -> None:
    status = state(s, team, release_id)["status"]
    if status != "active":
        from . import versions

        raise versions.refusal(s, team, release_id, status)


def _not_independent() -> Denied:
    return Denied(
        "independent_activator_required", "Another person must activate this release.", 403
    )


def _frozen_confirmer(
    s: "WorkflowRuntime", team: str, release_id: str, record: dict[str, Any]
) -> str | None:
    """The person who confirmed the cases and summary frozen with this release, if any.

    Read from the one evidence table this kind of release uses, the same choice made when
    the evidence was written: the pricing table for the pricing review, the other table for
    every other certified type, and none for an uncertified release. No row names no one;
    the evidence check at activation still refuses a certified release that has none. A row
    that is present but cannot be read, is for another release or digest, or names no
    confirmer stops activation for anyone who passed the authorship check.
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


def transition(
    s: "WorkflowRuntime",
    team: str,
    release_id: str,
    actor: str,
    action: str,
    *,
    reason: str | None = None,
    profile: Profile = "development",
) -> dict[str, Any]:
    from . import versions
    from .interfaces.versions import next_state, required_right

    with finance.transaction(s):
        reviews.authorize(s, team, actor, required_right(action))
        if action == "activate":
            # A chain that cannot be written, or that a restore left behind its anchors, takes
            # no activation until a release owner has reconciled it (06-SPECS section 5).
            s.audit_chain.require_writer(team)
        record = state(s, team, release_id)
        if action == "activate":
            # The governance record alone bars editors and the first submitter.
            if actor in (*record["authors"], record["publisher"]):
                raise _not_independent()
            if actor == _frozen_confirmer(s, team, release_id, record):
                raise _not_independent()
        target = next_state(record["status"], action)
        totals = None
        replay: tuple[recording.Change, ...] = ()
        if action == "decline" and not (reason and reason.strip()):
            raise Denied("decline_reason_required", "Give the editors a reason to decline.", 422)
        if action == "activate":
            from . import type_cases
            from .contracts import Operation

            rel = s.release(team, release_id)
            if profile == "production" and s.release_type(rel) is None:
                raise Denied(
                    "production_requires_type",
                    "Production activation requires a workflow type.",
                    409,
                )
            s.certified_release_check(team, rel)
            evidence = None
            if not s._case_rehearsal and s.release_type(rel) is not None:
                evidence = type_cases.release_evidence(s, team, actor, release_id)
            for op in rel["material"]["operations"].values():
                s._assert_approved(team, Operation.model_validate(op))
            if record["status"] != target:
                if not s._case_rehearsal:
                    # A throwaway Studio that runs cases activates its copy; it certifies nothing.
                    versions.require_certified(s, team, rel)
                if evidence is not None:
                    totals, replay = versions.check_activation(s, team, actor, rel, evidence)
        if record["status"] == target:
            return record
        before = record["status"]
        record.update(status=target, changed_by=actor, changed_at=s.clock())
        if action == "decline":
            record["reason"] = (reason or "").strip()[:500]
        if action == "retire":
            record["retired_from"] = before
        event = recording.change(
            s,
            team,
            actor,
            action,
            "release_governance",
            release_id,
            record["release_digest"],
            recording.Change("release_governance", release_id, record),
            *replay,
            retired_from=record.get("retired_from") if action == "retire" else None,
        )
        if totals is not None:
            # Keep the legacy body shape. The signature distinguishes a current
            # aggregate from a pre-receipt total even if the replay index is lost.
            recording.write_document(
                s,
                "activation_cases",
                release_id,
                team,
                totals,
                sequence=event["sequence"] if replay else 0,
            )
        if action == "retire" and before == "quarantined":
            # Requests waiting on a suspended version are closed at once.
            versions.close_waiting(s, team, release_id, within_transaction=True)
        return record


def grant(
    s: "WorkflowRuntime", team: str, actor: str, subject: str, permission: str, *, revoke: bool
) -> None:
    with finance.transaction(s):
        reviews.authorize(s, team, actor, "manage_grants")
        record = s.get("principal", subject, team)
        permissions = set(record["permissions"])
        (permissions.discard if revoke else permissions.add)(permission)
        record["permissions"] = sorted(permissions)
        recording.principal(
            s,
            team,
            actor,
            subject,
            record,
            action="revoke" if revoke else "grant",
            actor_kind="person",
            removed_right=permission if revoke else None,
        )
