"""Version life cycle (lane 9D; ``06-SPECS.md`` section 9; BU-09, BU-10, BU-11, PR-07).

The state table is the shared one in ``interfaces.versions``. This module adds what the
table leaves to the governance code: refusals that name the state and the current version,
the 14 days a retired version's waiting requests may still be decided, closing what waits
too long, the cases run again at activation, certification records, and where a part is used.
"""

import os
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import Field

from .contracts import Denied, Wire, Workflow, digest
from .health import Timing
from .interfaces.versions import CertificationRecord, certification_counts
from .store.due import schedule, stamp

if TYPE_CHECKING:
    from .recording import Change
    from .runtime import WorkflowRuntime

# BU-10: requests waiting on a retired active version may be decided this long.
RETIRED_GRACE = timedelta(days=14)

_WORDS = {
    "published": "submitted and not yet active",
    "active": "active",
    "quarantined": "suspended",
    "declined": "declined",
    "retired": "retired",
}
_CODES = {"declined": "release_declined", "retired": "release_retired"}


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


# ---------------------------------------------------------------- the current version


def releases_of(s: "WorkflowRuntime", team: str, workflow_id: str) -> list[dict[str, Any]]:
    """Every version of one workflow with its state, newest first. Unverifiable states are None."""
    from .list_pages import version_rows

    found = version_rows(s, team, "", workflow_id)
    return sorted(found, key=lambda item: -item["release"]["version"])


def current(s: "WorkflowRuntime", team: str, workflow_id: str) -> dict[str, Any] | None:
    """The current version is the highest active one (BU-10)."""
    from .list_pages import current as lookup

    return lookup(s, team, workflow_id)


class ReleaseRefusal(Denied):
    """An inactive pin and the verified current version of its own workflow, if any."""

    def __init__(self, code: str, message: str, replacement: dict[str, Any] | None):
        super().__init__(code, message, 409)
        self.replacement_id: str | None = replacement["id"] if replacement else None
        self.replacement_version: int | None = replacement["version"] if replacement else None


def refusal(s: "WorkflowRuntime", team: str, release_id: str, status: str) -> Denied:
    """A refusal because a version is not active names its state and the current version."""
    release = s.release(team, release_id)
    message = f"This release is not active. Version {release['version']} is {_WORDS[status]}."
    now = current(s, team, release["workflow_id"])
    if now is not None and now["id"] != release_id:
        message += f" The current version is version {now['version']} ({now['id']})."
    elif now is None:
        message += " No version of this workflow is active."
    return ReleaseRefusal(
        _CODES.get(status, "release_inactive"),
        message,
        now if now is not None and now["id"] != release_id else None,
    )


def active_release(s: "WorkflowRuntime", team: str, workflow_id: str) -> dict[str, Any]:
    """The release a new request runs on: the highest active version of this workflow in this
    workspace. Otherwise the refusal names the newest version's state and, where one exists,
    the current version.

    For new admissions only. An exact retry of a request already admitted names its saved run
    through the admission's replay, before this guard is asked.
    """
    from .list_pages import version_rows

    active = current(s, team, workflow_id)
    if active is not None:
        return active
    found = version_rows(s, team, "", workflow_id, limit=1, newest=True)["items"]
    if not found:
        raise Denied(
            "release_inactive",
            f"The workflow {workflow_id} has no released version; "
            "only an active version takes new requests.",
            409,
        )
    newest = found[0]
    if newest["governance"] is None:
        raise Denied("release_inactive", "The newest version's state cannot be read.", 409)
    raise refusal(s, team, newest["release"]["id"], newest["governance"]["status"])


# ---------------------------------------------------------------- retired versions


def in_grace(s: "WorkflowRuntime", record: dict[str, Any]) -> bool:
    """A version retired while active lets its waiting requests be decided for 14 days."""
    if record.get("status") != "retired" or record.get("retired_from") != "active":
        return False
    changed = record.get("changed_at")
    return isinstance(changed, str) and _time(s.clock()) < _time(changed) + RETIRED_GRACE


def require_runnable(s: "WorkflowRuntime", team: str, release_id: str) -> None:
    """For a request already admitted: active, or retired from active within its 14 days."""
    from . import governance

    record = governance.state(s, team, release_id)
    if record["status"] == "active" or in_grace(s, record):
        return
    raise refusal(s, team, release_id, record["status"])


def _close(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], review: dict[str, Any] | None
) -> None:
    from . import finance

    run.update(
        status="blocked",
        reason={
            "code": "release_retired",
            "message": "This request was closed because its version was retired.",
        },
        finished_at=s.clock(),
    )
    s._event(run, "blocked")
    records = [("run", run["id"], run)]
    if review is not None and review["status"] == "pending":
        review["status"] = "expired"
        records.append(("review", review["packet"]["id"], review))
    for kind, key, body in records:
        finance.write(s, team, kind, key, body)


def close_waiting(
    s: "WorkflowRuntime",
    team: str | None = None,
    release_id: str | None = None,
    *,
    within_transaction: bool = False,
) -> bool:
    """Close requests waiting on a retired version once it no longer lets them be decided.

    Called by the worker at a deadline sweep and at once when a suspended version is retired.
    A record that cannot be read is left for the checks that already refuse it.
    """
    from . import governance, reviews

    if release_id is not None and team is not None:
        # Pricing review version 2 keeps its runs apart; close its waiting reviews too.
        from .pricing_v2 import admission as pricing_v2

        pricing_v2.close_retired(s, team, release_id)

    from .due_work import BATCH_SIZE

    changed = False
    cutoff = _time(s.clock()) - RETIRED_GRACE
    keys = schedule(s.store).retired(cutoff, BATCH_SIZE, team, release_id)
    for run_id, owner in keys:
        run = s._verified_run(owner, run_id)
        if run is None:
            continue
        if (team is not None and owner != team) or (
            release_id is not None and run["release_id"] != release_id
        ):
            continue
        if run["status"] not in ("queued", "awaiting_review", "recovering"):
            continue
        try:
            record = governance.state(s, owner, run["release_id"])
        except Denied:
            continue
        if record["status"] != "retired" or in_grace(s, record):
            continue
        review = None
        if run.get("_review_id"):
            try:
                review = reviews.record(s, owner, run["_review_id"])
            except Denied:
                review = None
        with s.joined():
            _close(s, owner, s.get("run", run_id, owner), review)
        changed = True
    return changed


# ---------------------------------------------------------------- evidence read again (BU-11)


def prepare_fixtures(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], maximum_age: int
) -> None:
    """Re-observe fixed synthetic sources for this run only. Never manufacture a remote pin."""
    from workflow_studio_sdk.origins import DETERMINISTIC_CONNECTIONS

    from . import finance, freshness
    from .contracts import Operation

    if s.broker_client.remote or run.get("_finance"):
        return
    for raw in s.release(team, run["release_id"])["material"]["operations"].values():
        operation = Operation.model_validate(raw)
        if operation.connection not in DETERMINISTIC_CONNECTIONS:
            continue
        current = freshness.observe(s, team, operation)
        if current is None or s.source_provider is not None:
            continue
        if (_time(s.clock()) - _time(current["as_of"])).total_seconds() > maximum_age:
            finance.write(
                s,
                team,
                "fixture_source",
                operation.id,
                {"version": current["version"], "as_of": s.clock()},
            )


def reread_stale(s: "WorkflowRuntime", *, timing: Timing | None = None) -> bool:
    """Check one due review. A standalone maintenance call also warms the next fixture run."""
    from . import due_work

    if timing is None and not s.broker_client.remote:
        with s.lock:
            if s.closed or not s.store.lease.held:
                return False
            for key, team in schedule(s.store).ready(stamp(s.hold_clock())):
                run = s._verified_run(team, key)
                if run is not None:
                    prepare_fixtures(s, team, run, s.review_policy.evidence_max_age_seconds)
    return due_work.refresh(s, timing or Timing())


def _continue(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], sources: list[dict[str, str]]
) -> str:
    """Supersede a waiting review whose source changed, and run the same request again.

    The new run has the same version, inputs and submitter. It is not a new admission: it is
    the same request, continued on the new evidence, so every check the worker and the steps
    make applies to it again, and the submitter must still hold their rights.
    """
    from . import finance, reviews, scope_grants

    saved = reviews.record(s, team, run["_review_id"])
    require_runnable(s, team, run["release_id"])
    reviews.authorize_submitter(s, team, run.get("_submitter"))
    release = s.release(team, run["release_id"])
    scope_grants.require_record(s, team, run["_submitter"], release, run["inputs"])
    spec = Workflow.model_validate(release["material"]["spec"])
    s._type_authorize(team, run["_submitter"], spec, s.release_pack(release), "submit")
    root = next(n.id for n in spec.nodes if not any(e.target == n.id for e in spec.edges))
    new_id = "run_" + uuid4().hex[:24]
    fresh: dict[str, Any] = {
        "id": new_id,
        "team": team,
        "workflow_name": run["workflow_name"],
        "release_id": run["release_id"],
        "version": run["version"],
        "release_digest": run["release_digest"],
        "inputs": run["inputs"],
        "status": "queued",
        "next_node": root,
        "steps": [],
        "receipts": {},
        "result": None,
        "reason": None,
        "created_at": s.clock(),
        "finished_at": None,
        "_submitter": run["_submitter"],
        "_execution": {
            "version": 1,
            "epoch": 0,
            "attempt": 0,
            "phase": "ready",
            "node_attempts": {},
            "events": [],
            "max_attempts": run["_execution"].get("max_attempts", 6),
        },
        "_continues": {
            "run_id": run["id"],
            "review_id": saved["packet"]["id"],
            "sources": sources,
        },
    }
    run.update(
        status="blocked",
        reason={
            "code": "review_superseded",
            "message": "The source changed when it was read again. This request continues as "
            f"{new_id}, which ran every step again on the new evidence.",
        },
        finished_at=s.clock(),
        _superseded_by=new_id,
    )
    s._event(run, "blocked")
    s._event(fresh, "submitted")
    saved["status"] = "expired"
    s._insert("run", new_id, team, fresh)
    finance.write(s, team, "run", run["id"], run)
    finance.write(s, team, "review", saved["packet"]["id"], saved)
    return new_id


def evidence_changes(
    s: "WorkflowRuntime", team: str, actor: str, review_id: str
) -> dict[str, Any] | None:
    """What changed between a superseded packet and the one that replaced it, or None.

    Read by a reviewer before deciding. Each field whose value differs is listed with both
    values, and each source with the versions it moved between.
    """
    from . import reviews

    with s.lock:
        reviews.authorize(s, team, actor, "read")
        reviews.authorize(s, team, actor, "review")
        saved = reviews.record(s, team, review_id)
        s.type_read_check(
            team,
            actor,
            s.release(team, saved["packet"]["release_id"]),
            run_id=saved["packet"]["run_id"],
        )
        run = s.get("run", saved["packet"]["run_id"], team)
        link = run.get("_continues")
        if not link:
            return None
        before = reviews.record(s, team, link["review_id"])["packet"]
        after = saved["packet"]
        names = sorted(set(before["fields"]) | set(after["fields"]))
        fields = [
            {
                "field": name,
                "before": before["fields"].get(name),
                "after": after["fields"].get(name),
            }
            for name in names
            if before["fields"].get(name) != after["fields"].get(name)
        ]
        return {
            "review_id": review_id,
            "superseded_run_id": link["run_id"],
            "superseded_review_id": link["review_id"],
            "sources": link["sources"],
            "fields": fields,
        }


# ---------------------------------------------------------------- cases at activation (BU-09)


class ActivationCases(Wire):
    release_id: str
    release_digest: str
    total: int
    passed: int
    ran_by: str
    ran_at: str
    # Always true: a record is written only after the frozen cases ran and passed.
    rerun: bool = True


def check_activation(
    s: "WorkflowRuntime", team: str, actor: str, release: dict[str, Any], evidence: Any
) -> tuple[dict[str, Any], tuple["Change", ...]]:
    """BU-09: the cases pass against the frozen version, and the result is kept with it.

    Lane 7J's ``type_cases.check_activation`` runs the frozen cases against the frozen
    version and refuses on any failure, or when they cannot be run. Only after it succeeds is
    the result recorded.
    """
    from . import activation_replays, type_cases

    results = type_cases.check_activation(s, release, evidence, actor=actor)
    total = len(evidence.cases)
    record = ActivationCases(
        release_id=release["id"],
        release_digest=release["digest"],
        total=total,
        passed=total,
        ran_by=actor,
        ran_at=s.clock(),
        rerun=True,
    ).model_dump()
    changes = activation_replays.append(s, team, evidence, results, record)
    return record, changes or ()


def activation_cases(s: "WorkflowRuntime", team: str, release_id: str) -> dict[str, Any] | None:
    raw = s.get("activation_cases", release_id, team, required=False)
    if raw is None:
        return None
    try:
        record = ActivationCases.model_validate(raw).model_dump()
    except ValueError:
        raise Denied("integrity_failed", "The activation case record is malformed.", 409) from None
    if record["release_digest"] != s.release(team, release_id)["digest"]:
        raise Denied("integrity_failed", "The activation case record is for another version.", 409)
    return record


# ---------------------------------------------------------------- certification (PR-07)

Mode = Literal["off", "required", "provisional"]


def certification_mode(profile: str | None = None) -> Mode:
    """Whether activation needs a certification record, and whether a provisional one counts.

    The production profile always requires a full record. Outside it, ``STUDIO_CERTIFICATION``
    set to ``required`` or ``provisional`` turns the check on, as test does; unset, a local or
    development Studio activates without a record. An unknown value requires a full record.

    ``profile`` is the running Studio's own (``WorkflowRuntime.profile``, set from its hosted
    configuration). Production in either it or the process environment counts, so neither can
    weaken the other.
    """
    setting = os.environ.get("STUDIO_CERTIFICATION")
    if profile == "production" or os.environ.get("STUDIO_PROFILE") == "production":
        return "required"
    if setting is None:
        return "off"
    return "provisional" if setting == "provisional" else "required"


class CertificationEntry(Wire):
    type_id: str = Field(min_length=1, max_length=80)
    version: int = Field(ge=1)
    process_owner: str | None = Field(default=None, min_length=1, max_length=80)
    security_reviewer: str | None = Field(default=None, min_length=1, max_length=80)
    signed_on: str | None = Field(default=None, min_length=10, max_length=10)
    filed_at: str | None = Field(default=None, min_length=1, max_length=300)
    provisional_reason: str | None = Field(default=None, min_length=1, max_length=500)


def _key(type_id: str, version: int) -> str:
    return f"{type_id}@{version}"


def _type_digest(type_id: str, version: int) -> str:
    """The digest of exactly this type version, offered or registered beside the offered one.

    Lane 9B adds ``type_packs.type_version``, which also knows versions that are not offered
    packs (pricing review version 2). Until it is merged, only offered versions are known.
    """
    from . import type_packs

    lookup = getattr(type_packs, "type_version", None)
    try:
        if lookup is not None:
            return str(lookup(type_id, version).digest)
        kind = type_packs.get(type_id).descriptor
        if kind.version != version:
            raise KeyError(f"{type_id}@{version}")
        return digest(kind.document())
    except (KeyError, ValueError):
        raise Denied(
            "certification_type_unknown", "No known type has this ID and version.", 404
        ) from None


def certify(
    s: "WorkflowRuntime", team: str, actor: str, entry: CertificationEntry
) -> dict[str, Any]:
    """A release owner enters the record for one type version. It is an authority record."""
    from . import finance, recording, reviews

    with finance.transaction(s):
        reviews.authorize(s, team, actor, "manage_releases")
        if entry.provisional_reason is not None:
            if certification_mode(getattr(s, "profile", None)) != "provisional":
                raise Denied(
                    "certification_provisional_refused",
                    "A provisional record can be entered only where the setting allows it.",
                    409,
                )
            if any((entry.process_owner, entry.security_reviewer)):
                raise Denied("certification_invalid", "A provisional record names no signers.", 422)
        elif not all(
            (entry.process_owner, entry.security_reviewer, entry.signed_on, entry.filed_at)
        ):
            raise Denied(
                "certification_invalid",
                "A record names both signers, the date and where the signed review is filed.",
                422,
            )
        if entry.signed_on is not None:
            try:
                datetime.strptime(entry.signed_on, "%Y-%m-%d")
            except ValueError:
                raise Denied("certification_invalid", "Give the date as YYYY-MM-DD.", 422) from None
        record = {
            **entry.model_dump(),
            "digest": _type_digest(entry.type_id, entry.version),
            "entered_by": actor,
            "entered_at": s.clock(),
        }
        key = _key(entry.type_id, entry.version)
        # Older releases already have audited records under the numeric version.
        # Keep that key and proof intact if a correction introduced a different pin.
        previous = s.get("certification", key, team, required=False)
        if previous is not None and previous.get("digest") != record["digest"]:
            key = f"{key}@{record['digest']}"
        recording.change(
            s,
            team,
            actor,
            "certify",
            "certification",
            key,
            digest(record),
            recording.Change("certification", key, record),
        )
        return record


def certification(
    s: "WorkflowRuntime",
    team: str,
    type_id: str,
    version: int,
    *,
    expected_digest: str | None = None,
) -> dict[str, Any] | None:
    """Find the precise frozen pin or, by default, the currently offered one."""
    key = _key(type_id, version)
    raw = s.get("certification", key, team, required=False)
    if raw is None:
        return None
    expected = expected_digest or _type_digest(type_id, version)
    if raw.get("digest") != expected:
        raw = s.get("certification", f"{key}@{expected}", team, required=False)
    if raw is not None and (
        raw.get("type_id") != type_id
        or raw.get("version") != version
        or raw.get("digest") != expected
    ):
        raise Denied("integrity_failed", "The certification does not match this type.", 409)
    return raw


def certifications(s: "WorkflowRuntime", team: str) -> list[dict[str, Any]]:
    return sorted(s.items("certification", team, -1), key=lambda r: (r["type_id"], -r["version"]))


def _counts(raw: dict[str, Any] | None, mode: Mode, expected_digest: str) -> bool:
    if raw is None or raw.get("digest") != expected_digest:
        return False
    record = CertificationRecord(
        type_id=raw["type_id"],
        version=raw["version"],
        digest=raw["digest"],
        process_owner=raw.get("process_owner"),
        security_reviewer=raw.get("security_reviewer"),
        signed_on=raw.get("signed_on"),
        filed_at=raw.get("filed_at"),
        provisional_reason=raw.get("provisional_reason"),
    )
    return certification_counts(record, mode)


def require_certified(s: "WorkflowRuntime", team: str, release: dict[str, Any]) -> None:
    """Refuse activation of a typed version with no record that counts under the setting."""
    mode = certification_mode(getattr(s, "profile", None))
    if mode == "off":
        return
    kind = s.release_type(release)
    if kind is None:
        return
    expected = digest(kind.document())
    raw = certification(s, team, kind.id, kind.version, expected_digest=expected)
    if not _counts(raw, mode, expected):
        raise Denied(
            "certification_required",
            f"Version {kind.version} of the {kind.label} type has no certification record that "
            "counts here. A release owner enters it before activation.",
            409,
        )


def certification_label(s: "WorkflowRuntime", team: str, release: dict[str, Any]) -> str | None:
    """ "certified", "provisionally certified", or None, for every page of a typed version."""
    try:
        kind = s.release_type(release)
    except Denied:
        return None
    if kind is None:
        return None
    raw = certification(s, team, kind.id, kind.version, expected_digest=digest(kind.document()))
    if raw is None:
        return None
    return "provisionally certified" if raw.get("provisional_reason") else "certified"


# ---------------------------------------------------------------- where a part is used


def where_used(s: "WorkflowRuntime", team: str, kind: str, part_id: str) -> list[dict[str, Any]]:
    """The workflows and versions that pin an operation or a rule version, with their states."""
    from . import governance

    if kind not in ("operation", "rule"):
        raise Denied("invalid_part", "A part is an operation or a rule version.", 422)
    used = []
    for release in s.items("release", team, -1):
        material = release["material"]
        if kind == "operation":
            pinned = part_id in material.get("operations", {})
        else:
            # A rule version is named by its digest or as "<rule id>@<version>".
            pinned = any(
                part_id in (pin.get("digest"), f"{pin.get('id')}@{pin.get('version')}")
                for pin in (node.get("logic") or {} for node in material["spec"].get("nodes", []))
                if pin
            )
        if not pinned:
            continue
        try:
            status: str | None = governance.state(s, team, release["id"])["status"]
        except Denied:
            status = None
        used.append(
            {
                "workflow_id": release["workflow_id"],
                "release_id": release["id"],
                "version": release["version"],
                "status": status,
            }
        )
    return sorted(used, key=lambda item: (item["workflow_id"], -item["version"]))


def _parts(release: dict[str, Any]) -> dict[str, list[str]]:
    """The operations and rule versions a version pins, as ``where_used`` names them."""
    nodes = release["material"]["spec"].get("nodes", [])
    rules = {
        f"{pin['id']}@{pin['version']}"
        for pin in (node.get("logic") for node in nodes)
        if isinstance(pin, dict) and "id" in pin and "version" in pin
    }
    return {
        "operations": sorted(release["material"].get("operations", {})),
        "rules": sorted(rules),
    }


def may_activate(
    s: "WorkflowRuntime", team: str, actor: str, release_id: str, record: dict[str, Any] | None
) -> bool:
    """Whether this person would be let activate this submitted version (H8-02, PC-03).

    The same independence the activation itself checks: the right to activate, and not having
    edited, submitted or confirmed the cases and summary frozen with it. An unreadable record
    or evidence row counts as no, as activation itself refuses then. Only the answer leaves
    this function; who edited, submitted or confirmed is never returned.
    """
    from . import governance, reviews

    if record is None or record.get("status") != "published":
        return False
    try:
        reviews.authorize(s, team, actor, "activate")
        if actor in (*record["authors"], record["publisher"]):
            return False
        return actor != governance._frozen_confirmer(s, team, release_id, record)
    except (Denied, KeyError, TypeError):
        return False


def lifecycle(
    s: "WorkflowRuntime", team: str, workflow_id: str, actor: str | None = None
) -> dict[str, Any]:
    """Every version of a workflow, its state and what a release owner needs to act on it.

    With ``actor``, each version also says whether that person may activate it.
    """
    now = current(s, team, workflow_id)
    return {
        "workflow_id": workflow_id,
        "current": now["id"] if now else None,
        "versions": describe_versions(s, team, actor, releases_of(s, team, workflow_id)),
    }


def describe_versions(
    s: "WorkflowRuntime", team: str, actor: str | None, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    versions = []
    for item in rows:
        release, record = item["release"], item["governance"]
        try:
            cases = activation_cases(s, team, release["id"])
        except Denied:
            cases = None
        versions.append(
            {
                "release_id": release["id"],
                "version": release["version"],
                "digest": release["digest"],
                "created_at": release.get("created_at"),
                "status": record["status"] if record else None,
                "reason": record.get("reason") if record else None,
                "changed_by": record.get("changed_by") if record else None,
                "changed_at": record.get("changed_at") if record else None,
                "decidable_until": (
                    (_time(record["changed_at"]) + RETIRED_GRACE).isoformat()
                    if record and in_grace(s, record)
                    else None
                ),
                "activation_cases": cases,
                "certification": certification_label(s, team, release),
                "parts": _parts(release),
                "activatable": (
                    may_activate(s, team, actor, release["id"], record)
                    if actor is not None
                    else None
                ),
            }
        )
    return versions
