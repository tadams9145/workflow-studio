"""SQLite-backed authoring and qualification for frozen pure logic."""

import json
from time import monotonic
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field
from workflow_studio_sdk.logic_contract import FrozenLogic, validate_case_batch
from workflow_studio_sdk.logic_records import RuleApproval
from workflow_studio_sdk.release_contract import ReleaseContract

from . import finance, guidelines, logic_engine, recording, reviews
from .contracts import Denied, Name, Wire, Workflow, digest, encoded

if TYPE_CHECKING:
    from .authoring_surface import Surface
    from .runtime import WorkflowRuntime

HexDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class SaveLogic(Wire):
    revision: Annotated[int, Field(ge=0)]
    visibility: Literal["private", "shared"]
    workflow_id: Name | None
    definition: dict[str, Any]
    case_reasons: Annotated[dict[str, str], Field(max_length=100)]


class LogicRevision(Wire):
    revision: Annotated[int, Field(ge=1)]
    digest: HexDigest


class TestLogic(LogicRevision):
    cases: Annotated[list[dict[str, Any]], Field(max_length=100)] | None = None


class Acknowledgement(Wire):
    digest: HexDigest
    analyzer: Literal["unique/1"]


class PublishLogic(LogicRevision):
    acknowledgement: Acknowledgement | None = None


class LogicImport(Wire):
    document: dict[str, Any]


class QualifyImport(Wire):
    revision: Annotated[int, Field(ge=1)]
    acknowledgements: Annotated[dict[HexDigest, Acknowledgement], Field(max_length=20)] = Field(
        default_factory=dict
    )

    case_reasons: Annotated[
        dict[HexDigest, Annotated[dict[Name, str], Field(max_length=100)]], Field(max_length=20)
    ] = Field(default_factory=dict)


class ImportCaseChange(Wire):
    id: Name
    before: dict[str, Any]
    after: dict[str, Any] | None


class ImportComparison(Wire):
    id: Name
    version: int
    digest: HexDigest
    previous_version: int
    previous_digest: HexDigest
    cases: list[ImportCaseChange]


class ImportComparisons(Wire):
    revision: int
    comparisons: list[ImportComparison]


class ParseLogic(Wire):
    source: Annotated[str, Field(min_length=1, max_length=16384)]
    id_prefix: Name = "expr"


class LogicIndex(Wire):
    id: Name
    visibility: Literal["private", "shared"]
    workflow_id: Name | None
    digest: HexDigest
    revision: int | None = None
    definition: dict[str, Any] | None = None
    case_reasons: dict[str, str] | None = None
    version: int | None = None
    label: str | None = None


class LogicDraftRecord(SaveLogic):
    id: Name
    digest: HexDigest


class LogicTestReport(Wire):
    passed: bool
    cases: list[dict[str, Any]]
    coverage: dict[str, Any]
    analysis: dict[str, Any]


class LogicTestRecord(LogicRevision, LogicTestReport):
    evaluator: str


class ValidationDenied(Denied):
    def __init__(self, issue: dict[str, Any]):
        super().__init__(issue["code"], issue["message"])
        self.identifiers = {
            key: issue[key] for key in ("field", "clause_id") if isinstance(issue.get(key), str)
        }


class LogicUsage(Wire):
    workflow_id: Name
    node_id: Name
    version: int
    digest: HexDigest
    revision: int | None = None
    release_id: str | None = None


class ParsedExpression(Wire):
    expr: dict[str, Any]


def _bytes(value: Any) -> int:
    return len(encoded(value).encode("utf-8"))


def require_size(value: Any, limit: int) -> None:
    try:
        if _bytes(value) <= limit:
            return
    except (ValueError, TypeError, RecursionError):
        raise Denied("invalid_request", "Supply a bounded JSON document.") from None
    raise Denied("request_too_large", "The canonical JSON exceeds its size limit.", 413)


def integration_project(
    contract: ReleaseContract,
    language: Literal["python", "typescript"],
    *,
    application: bool = False,
) -> dict[str, Any]:
    from workflow_studio_sdk.integration import generate_integration_project

    files = generate_integration_project(contract, language, application=application)
    payload = {"files": files, "manifest": json.loads(files["consumer-lock.json"])}
    if contract.schema_version == 2:
        require_size(payload, 8 * 1024 * 1024)
    return payload


def _validate(definition: dict[str, Any]) -> None:
    require_size(definition, 256 * 1024)
    issues = logic_engine.validate_definition(definition)
    if issues:
        raise ValidationDenied(issues[0])
    if guidelines.TABLE in definition.get("references", {}):
        guidelines.rows(definition)


def _key(logic_id: str, version: int) -> str:
    return f"{logic_id}:{version}"


def authorize_rule_author(service: "WorkflowRuntime", team: str, actor: str) -> None:
    reviews.authorize(service, team, actor, "read")
    reviews.authorize(service, team, actor, "author_rule")


def _is_author(service: "WorkflowRuntime", team: str, actor: str) -> bool:
    record = service.get("principal", actor, team, required=False)
    return bool(
        record
        and record.get("enabled")
        and {"read", "author_rule"} <= set(record.get("permissions", []))
    )


def _can_read(service: "WorkflowRuntime", team: str, actor: str, acl: dict[str, Any]) -> bool:
    return acl["visibility"] == "shared" or (
        acl["owner"] == actor and _is_author(service, team, actor)
    )


def _is_shared(service: "WorkflowRuntime", team: str, entry: dict[str, Any]) -> bool:
    frozen = entry["frozen"]
    grant = service.get("logic_sharing", _key(frozen["id"], frozen["version"]), team, False)
    if grant is not None and grant != {"digest": frozen["digest"], "owner": entry["acl"]["owner"]}:
        raise Denied("logic_integrity", "The sharing grant failed verification.", 409)
    return entry["acl"]["visibility"] == "shared" or grant is not None


def _public(record: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if key != "owner"}


def _unavailable() -> Denied:
    return Denied("unavailable", "This logic record is not available in your workspace.", 404)


def drafts(service: "WorkflowRuntime", team: str, actor: str) -> list[dict[str, Any]]:
    with service.lock:
        reviews.authorize(service, team, actor, "read")
        result = []
        seen = set()
        for record in service.items("logic_draft", team, -1):
            if record["owner"] == actor and _is_author(service, team, actor):
                result.append(_public(record))
                seen.add(record["id"])
        for entry in service.items("logic_version", team, -1):
            frozen = entry["frozen"]
            if frozen["id"] not in seen and _is_shared(service, team, entry):
                result.append(
                    {
                        "id": frozen["id"],
                        "visibility": "shared",
                        "workflow_id": None,
                        "digest": frozen["digest"],
                        "version": frozen["version"],
                        "label": frozen["definition"]["label"],
                    }
                )
                seen.add(frozen["id"])
        require_size(result, 8 * 1024 * 1024)
        return result


def _draft(service: "WorkflowRuntime", team: str, actor: str, logic_id: str) -> dict[str, Any]:
    authorize_rule_author(service, team, actor)
    draft = service.get("logic_draft", logic_id, team, required=False)
    if draft is None or draft["owner"] != actor:
        raise _unavailable()
    return draft


def draft(service: "WorkflowRuntime", team: str, actor: str, logic_id: str) -> dict[str, Any]:
    with service.lock:
        return _public(_draft(service, team, actor, logic_id))


def _comparison(
    prior: list[dict[str, Any]],
    definition: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    current = {case["id"]: case for case in definition["cases"]}
    return {
        case["id"]: {"before": case, "after": current.get(case["id"])}
        for case in prior
        if digest(case) != digest(current.get(case["id"]))
    }


def _case_changes(
    prior: list[dict[str, Any]], definition: dict[str, Any], reasons: dict[str, str]
) -> dict[str, Any]:
    changes = _comparison(prior, definition)
    for case_id, change in changes.items():
        reason = reasons.get(case_id, "").strip()
        if not reason or len(reason) > 1000:
            raise Denied("case_reason_required", "Explain each changed or removed test case.")
        change["reason"] = reason
    if set(reasons) - set(changes):
        raise Denied("invalid_case_reason", "Reasons attach to changed or removed test cases.")
    return changes


def save(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, body: SaveLogic
) -> dict[str, Any]:
    with service.lock:
        authorize_rule_author(service, team, actor)
        old = service.get("logic_draft", logic_id, team, required=False)
        if old and old["owner"] != actor:
            raise _unavailable()
        if body.revision != (old["revision"] if old else 0):
            raise Denied("draft_conflict", "This logic draft has a newer revision.", 409)
        if body.definition.get("id") != logic_id:
            raise Denied("logic_mismatch", "The logic ID must match the request path.")
        if (body.visibility == "private") != (body.workflow_id is not None):
            raise Denied("logic_scope", "Private logic must name its owning workflow.")
        if old and old["visibility"] == "private" and body.visibility == "private":
            if old["workflow_id"] != body.workflow_id:
                raise Denied("logic_scope", "A private draft keeps its original workflow scope.")
        _validate(body.definition)
        imported = (
            []
            if old
            else [
                entry["frozen"]["definition"]
                for entry in service.items("logic_version", team, -1)
                if entry["frozen"]["id"] == logic_id and entry["acl"]["owner"] == actor
            ]
        )
        if not old:
            foreign = any(
                entry["frozen"]["id"] == logic_id and entry["acl"]["owner"] != actor
                for entry in service.items("logic_version", team, -1)
            )
            if foreign:
                raise _unavailable()
        baseline = old["definition"] if old else imported[0] if imported else {"cases": []}
        active = {case["id"]: case for case in baseline["cases"]}
        if old and old["revision"] == 1:
            staged = next(
                (
                    entry["frozen"]
                    for entry in _pending_for_id(service, team, logic_id)
                    if entry["frozen"]["digest"] == old["digest"]
                ),
                None,
            )
            if staged and not _entry_for_pin(service, team, staged):
                _, prior = _import_baseline(service, team, actor, staged)
                for case_id, change in _comparison(prior, old["definition"]).items():
                    active[case_id] = change["before"]
        restored = {case["id"] for case in body.definition["cases"]} - active.keys()
        if restored and old:
            for revision in range(old["revision"] - 1, 0, -1):
                historical = service.get("logic_revision", _key(logic_id, revision), team)
                for case in historical["definition"]["cases"]:
                    if case["id"] in restored:
                        active[case["id"]] = case
                        restored.remove(case["id"])
                if not restored:
                    break
        changes = _case_changes(list(active.values()), body.definition, body.case_reasons)
        record = {
            **body.model_dump(),
            "id": logic_id,
            "revision": body.revision + 1,
            "digest": digest(body.definition),
            "owner": actor,
        }
        with service.store.write():
            if changes:
                service._insert(
                    "logic_case_audit",
                    _key(logic_id, record["revision"]),
                    team,
                    {"id": logic_id, "revision": record["revision"], "changes": changes},
                )
            service._insert("logic_revision", _key(logic_id, record["revision"]), team, record)
            from .finance import write

            write(service, team, "logic_draft", logic_id, record)
        return _public(record)


def _revision(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, body: LogicRevision
) -> dict[str, Any]:
    record = _draft(service, team, actor, logic_id)
    if record["revision"] != body.revision or record["digest"] != body.digest:
        raise Denied(
            "draft_conflict", "The submitted revision and digest must match the draft.", 409
        )
    return record


def _batch(
    definition: dict[str, Any],
    cases: list[dict[str, Any]] | None,
    *,
    compare_existing: bool = False,
) -> dict[str, Any]:
    if cases is not None:
        require_size(cases, 1024 * 1024)
    deadline = monotonic() + 15
    try:
        if cases is not None:
            validate_case_batch(cases, None if compare_existing else definition)
        batch = logic_engine.test_definition(definition, cases, compare_existing=compare_existing)
    except (ValueError, TypeError, KeyError, RecursionError):
        raise Denied("invalid_cases", "Check the case IDs, inputs and expectations.") from None
    if monotonic() > deadline:
        raise Denied(
            "evaluation_deadline", "The evaluation exceeded its operational deadline.", 503
        )
    return batch


def test(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, body: TestLogic
) -> dict[str, Any]:
    with service.lock:
        record = _revision(service, team, actor, logic_id, body)
    batch = _batch(record["definition"], body.cases)
    response = {
        **batch,
        "revision": record["revision"],
        "digest": record["digest"],
        "evaluator": record["definition"]["evaluator"],
    }
    return bound_test_response(response)


def bound_test_response(
    response: dict[str, Any], *, maximum: int = 2 * 1024 * 1024
) -> dict[str, Any]:
    if _bytes(response) > maximum:
        for case in response["cases"]:
            explanation = case.get("actual", {}).get("explanation")
            if explanation:
                explanation.update(entries=[], truncated=True)
    require_size(response, maximum)
    return response


def _qualify(definition: dict[str, Any], acknowledgement: dict[str, Any] | None) -> dict[str, Any]:
    _validate(definition)
    result = _batch(definition, None)
    analysis = result["analysis"]
    if analysis["status"] == "defect":
        raise Denied("decision_defect", "Resolve the decision table defects before publication.")
    expected_ack = {"digest": digest(definition), "analyzer": analysis["analyzer"]}
    if analysis["status"] == "inconclusive" and acknowledgement != expected_ack:
        raise Denied("analysis_acknowledgement", "Acknowledge this exact inconclusive analysis.")
    if acknowledgement is not None and acknowledgement != expected_ack:
        raise Denied("analysis_acknowledgement", "The analysis acknowledgement does not match.")
    if not definition["cases"] or not result["passed"]:
        raise Denied("case_failure", "Add passing independent cases for this definition.")
    table = definition["table"]
    if table:
        coverage = result["coverage"]
        if {row["id"] for row in table["rows"]} - set(coverage["rows"]) or (
            analysis["otherwise_reachable"] is not False and not coverage["otherwise"]
        ):
            raise Denied(
                "case_coverage", "Cover every reachable row and Otherwise before publishing."
            )
    return {
        "digest": expected_ack["digest"],
        "cases_digest": digest(definition["cases"]),
        "language": definition["language"],
        "evaluator": definition["evaluator"],
        "profile": definition["profile"],
        "analyzer": analysis["analyzer"],
        "acknowledgement": acknowledgement,
    }


def _versions(service: "WorkflowRuntime", team: str, logic_id: str) -> list[dict[str, Any]]:
    return sorted(
        (
            entry
            for entry in service.items("logic_version", team, -1)
            if entry["frozen"]["id"] == logic_id
        ),
        key=lambda entry: entry["frozen"]["version"],
    )


def _record_version(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    key: str,
    entry: dict[str, Any],
    *,
    actor_kind: recording.ActorKind = "person",
) -> None:
    recording.change(
        service,
        team,
        actor,
        "register_rule",
        "logic_version",
        key,
        entry["frozen"]["digest"],
        recording.Change("logic_version", key, entry, insert=True),
        actor_kind=actor_kind,
    )


def _record_sharing(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    key: str,
    content: str,
) -> None:
    recording.change(
        service,
        team,
        actor,
        "share_rule",
        "logic_sharing",
        key,
        content,
        recording.Change("logic_sharing", key, {"digest": content, "owner": actor}, insert=True),
    )


def publish(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, body: PublishLogic
) -> dict[str, Any]:
    with service.lock:
        record = _revision(service, team, actor, logic_id, body)
        attestation = _qualify(
            record["definition"],
            body.acknowledgement.model_dump() if body.acknowledgement else None,
        )
        acl = {key: record[key] for key in ("owner", "visibility", "workflow_id")}
        prior = _versions(service, team, logic_id)
        pending = _pending_for_id(service, team, logic_id)
        for entry in prior:
            frozen = entry["frozen"]
            if frozen["digest"] != record["digest"]:
                continue
            if entry["acl"] == acl:
                return dict(frozen)
            if record["visibility"] == "shared" and entry["acl"]["owner"] == actor:
                if not _is_shared(service, team, entry):
                    _record_sharing(
                        service, team, actor, _key(logic_id, frozen["version"]), frozen["digest"]
                    )
                return dict(frozen)
        exact = next(
            (entry for entry in pending if entry["frozen"]["digest"] == record["digest"]), None
        )
        if exact is not None:
            if exact["acl"]["owner"] != actor:
                raise _unavailable()
            frozen = exact["frozen"]
            _, baseline = _import_baseline(service, team, actor, frozen)
            if _comparison(baseline, frozen["definition"]):
                raise Denied(
                    "case_reason_required",
                    "Qualify this imported transition with its case reasons.",
                )
            version = frozen["version"]
            with service.joined():
                key = _key(logic_id, version)
                _record_version(service, team, actor, key, {**exact, "attestation": attestation})
                if record["visibility"] == "shared":
                    _record_sharing(service, team, actor, key, frozen["digest"])
            return dict(frozen)
        version = max((entry["frozen"]["version"] for entry in prior + pending), default=0) + 1
        frozen = {
            "id": logic_id,
            "version": version,
            "digest": record["digest"],
            "definition": record["definition"],
        }
        _record_version(
            service,
            team,
            actor,
            _key(logic_id, version),
            {"frozen": frozen, "acl": acl, "attestation": attestation},
        )
        return frozen


def versions(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str
) -> list[dict[str, Any]]:
    with service.lock:
        reviews.authorize(service, team, actor, "read")
        result = [
            entry["frozen"]
            for entry in _versions(service, team, logic_id)
            if _can_read(service, team, actor, entry["acl"]) or _is_shared(service, team, entry)
        ]
        require_size(result, 8 * 1024 * 1024)
        return result


def _read_version(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, number: int
) -> dict[str, Any]:
    reviews.authorize(service, team, actor, "read")
    entry = service.get("logic_version", _key(logic_id, number), team, required=False)
    if not entry or not (
        _can_read(service, team, actor, entry["acl"]) or _is_shared(service, team, entry)
    ):
        raise _unavailable()
    return entry


def version(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    logic_id: str,
    number: int,
    *,
    workflow_id: str | None = None,
) -> dict[str, Any]:
    with service.lock:
        entry = _read_version(service, team, actor, logic_id, number)
        if workflow_id is not None:
            _check_scope(service, team, actor, workflow_id, entry)
        return dict(entry["frozen"])


def _valid_approval(entry: dict[str, Any], approval: dict[str, Any] | None) -> bool:
    return bool(
        approval
        and approval.get("digest") == entry["frozen"]["digest"]
        and isinstance(approval.get("approved_by"), str)
        and approval["approved_by"]
        and approval["approved_by"] != entry["acl"]["owner"]
        and isinstance(approval.get("approved_at"), str)
    )


def _stored_approval(service: "WorkflowRuntime", team: str, key: str) -> dict[str, Any] | None:
    """The approval record as stored, or None when there is none or it cannot be verified."""
    try:
        return service.get("logic_approval", key, team, False)
    except Denied as error:
        if error.code == "integrity_failed":
            return None
        raise


def _status(service: "WorkflowRuntime", team: str, entry: dict[str, Any]) -> RuleApproval:
    frozen = entry["frozen"]
    approval = _stored_approval(service, team, _key(frozen["id"], frozen["version"]))
    valid = approval if _valid_approval(entry, approval) else None
    return RuleApproval(
        logic_id=frozen["id"],
        version=frozen["version"],
        digest=frozen["digest"],
        status="approved" if valid else "unapproved",
        approved_by=valid["approved_by"] if valid else None,
        approved_at=valid["approved_at"] if valid else None,
    )


def approval_status(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, number: int
) -> RuleApproval:
    with service.lock:
        return _status(service, team, _read_version(service, team, actor, logic_id, number))


class RuleApprovalContext(RuleApproval):
    is_author: bool | None = None
    shared: bool | None = None


def approvals(
    service: "WorkflowRuntime", team: str, actor: str, *, include_context: bool = False
) -> list[RuleApproval]:
    with service.lock:
        reviews.authorize(service, team, actor, "read")
        result = []
        for entry in service.items("logic_version", team, -1):
            shared = _is_shared(service, team, entry)
            if shared or _can_read(service, team, actor, entry["acl"]):
                status = _status(service, team, entry)
                if include_context:
                    status = RuleApprovalContext(
                        **status.model_dump(),
                        is_author=entry["acl"]["owner"] == actor,
                        shared=shared,
                    )
                result.append(status)
        return result


def _independent(author: str, approver: str) -> None:
    if author == approver:
        raise Denied(
            "independent_approver_required", "A different person must approve this version.", 403
        )


def _record_approval(
    service: "WorkflowRuntime", team: str, frozen: dict[str, Any], approver: str
) -> None:
    key = _key(frozen["id"], frozen["version"])
    recording.change(
        service,
        team,
        approver,
        "approve_rule",
        "logic_approval",
        key,
        frozen["digest"],
        recording.Change(
            "logic_approval",
            key,
            {
                "digest": frozen["digest"],
                "approved_by": approver,
                "approved_at": service.clock(),
            },
            insert=True,
        ),
    )


def approve(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, number: int, read_digest: str
) -> RuleApproval:
    with finance.transaction(service):
        reviews.authorize(service, team, actor, "approve_tool")
        entry = _read_version(service, team, actor, logic_id, number)
        _independent(entry["acl"]["owner"], actor)
        if entry["frozen"]["digest"] != read_digest:
            raise Denied("rule_approval_mismatch", "Reload and read this rule version again.", 409)
        held = service.get("logic_approval", _key(logic_id, number), team, False)
        if held is None:
            _record_approval(service, team, entry["frozen"], actor)
        elif not _valid_approval(entry, held):
            # The first approval stands, so a record that approves nothing cannot be replaced.
            raise Denied("logic_integrity", "The approval record failed verification.", 409)
        return _status(service, team, entry)


def _entry_for_pin(
    service: "WorkflowRuntime", team: str, frozen: dict[str, Any]
) -> dict[str, Any] | None:
    entry = service.get(
        "logic_version",
        _key(frozen["id"], frozen["version"]),
        team,
        required=False,
    )
    if entry and digest(entry["frozen"]) != digest(frozen):
        raise Denied("logic_conflict", "This logic identity already has different content.", 409)
    return entry


def check_guideline_approval(service: "WorkflowRuntime", team: str, pin: FrozenLogic) -> None:
    if guidelines.TABLE in pin.definition.get("references", {}):
        entry = _entry_for_pin(service, team, pin.model_dump())
        approval = _stored_approval(service, team, _key(pin.id, pin.version))
        if not entry or not _valid_approval(entry, approval):
            raise Denied("rule_unapproved", "The guideline version is not approved.", 409)


def _check_scope(
    service: "WorkflowRuntime", team: str, actor: str, workflow_id: str, entry: dict[str, Any]
) -> None:
    acl = entry["acl"]
    if acl["visibility"] == "shared":
        return
    if acl["workflow_id"] == workflow_id:
        if _can_read(service, team, actor, acl):
            return
    elif _is_shared(service, team, entry):
        return
    raise Denied("logic_scope", "This definition is outside the authorized workflow scope.", 403)


def workflow_access(
    service: "WorkflowRuntime", team: str, actor: str, spec: Workflow, *, qualify: bool = False
) -> None:
    if spec.schema_version != 4:
        return
    reviews.authorize(service, team, actor, "read")
    for pin in spec.logic_definitions.values():
        frozen = pin.model_dump()
        entry = _entry_for_pin(service, team, frozen)
        if not entry:
            if not qualify:
                entry = _staged(service, team, spec.id, frozen)
            if not entry:
                raise Denied(
                    "logic_unpublished", "Use an explicitly qualified, published logic version."
                )
        _check_scope(service, team, actor, spec.id, entry)
        if qualify:
            check_guideline_approval(service, team, pin)
            attestation = entry["attestation"]
            definition = frozen["definition"]
            expected = {
                "digest": frozen["digest"],
                "cases_digest": digest(definition["cases"]),
                "language": definition["language"],
                "evaluator": definition["evaluator"],
                "profile": definition["profile"],
                "analyzer": "unique/1",
                "acknowledgement": attestation.get("acknowledgement"),
            }
            valid_acknowledgement = {"digest": frozen["digest"], "analyzer": "unique/1"}
            if attestation != expected or expected["acknowledgement"] not in (
                None,
                valid_acknowledgement,
            ):
                raise Denied(
                    "logic_integrity", "This qualification failed integrity verification.", 409
                )


def _pending_for_id(service: "WorkflowRuntime", team: str, logic_id: str) -> list[dict[str, Any]]:
    return [
        entry
        for entry in service.items("logic_import_pin", team, -1)
        if entry["frozen"]["id"] == logic_id
    ]


def _staged(
    service: "WorkflowRuntime", team: str, workflow_id: str, frozen: dict[str, Any]
) -> dict[str, Any] | None:
    key = f"{workflow_id}/{_key(frozen['id'], frozen['version'])}"
    entry = service.get("logic_import_pin", key, team, required=False)
    return entry if entry and entry["frozen"] == frozen else None


def prepare_import(
    service: "WorkflowRuntime", team: str, actor: str, spec: Workflow
) -> list[tuple[str, str, dict[str, Any]]]:
    writes = []
    current: dict[str, dict[str, Any]] = {}
    for pin in spec.logic_definitions.values():
        frozen = pin.model_dump()
        existing = _entry_for_pin(service, team, frozen)
        if existing:
            _check_scope(service, team, actor, spec.id, existing)
            continue
        authorize_rule_author(service, team, actor)
        draft_record = service.get("logic_draft", pin.id, team, required=False)
        local = _versions(service, team, pin.id)
        prior_stages = _pending_for_id(service, team, pin.id)
        if (
            (draft_record and (draft_record["owner"] != actor or not local))
            or any(
                entry["acl"]["owner"] != actor or entry["frozen"]["version"] >= pin.version
                for entry in local
            )
            or any(
                entry["frozen"]["version"] >= pin.version
                or not _entry_for_pin(service, team, entry["frozen"])
                for entry in prior_stages
            )
        ):
            raise Denied(
                "logic_conflict",
                "Import as a new logic identity or use an exact local version.",
                409,
            )
        _validate(pin.definition)
        acl = {"owner": actor, "visibility": "private", "workflow_id": spec.id}
        writes.append(
            (
                "logic_import_pin",
                f"{spec.id}/{_key(pin.id, pin.version)}",
                {"frozen": frozen, "acl": acl},
            )
        )
        if not draft_record and (pin.id not in current or pin.version > current[pin.id]["version"]):
            current[pin.id] = frozen
    for logic_id, frozen in current.items():
        record = {
            "id": logic_id,
            "revision": 1,
            "visibility": "private",
            "workflow_id": spec.id,
            "definition": frozen["definition"],
            "digest": frozen["digest"],
            "case_reasons": {},
            "owner": actor,
        }
        writes.append(("logic_draft", logic_id, record))
        writes.append(("logic_revision", _key(logic_id, 1), record))
    return writes


def _import_baseline(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    frozen: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    entries = _versions(service, team, frozen["id"]) + _pending_for_id(service, team, frozen["id"])
    history = {
        entry["frozen"]["version"]: entry["frozen"]
        for entry in entries
        if entry["acl"]["owner"] == actor and entry["frozen"]["version"] < frozen["version"]
    }
    if not history:
        return None, []
    versions = sorted(history, reverse=True)
    previous = history[versions[0]]
    baseline = {case["id"]: case for case in previous["definition"]["cases"]}
    restored = {case["id"] for case in frozen["definition"]["cases"]} - baseline.keys()
    for version in versions[1:]:
        if not restored:
            break
        for case in history[version]["definition"]["cases"]:
            if case["id"] in restored:
                baseline[case["id"]] = case
                restored.remove(case["id"])
    return previous, list(baseline.values())


def _import_context(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
) -> tuple[dict[str, Any], Workflow]:
    authorize_rule_author(service, team, actor)
    draft_record = service.get("draft", workflow_id, team)
    spec = Workflow.model_validate(draft_record["spec"])
    if spec.schema_version != 4:
        raise Denied("logic_route_required", "Supply a schema 4 workflow.")
    workflow_access(service, team, actor, spec)
    return draft_record, spec


def import_comparisons(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
) -> dict[str, Any]:
    with service.lock:
        draft_record, spec = _import_context(service, team, actor, workflow_id)
        comparisons = []
        for pin in sorted(spec.logic_definitions.values(), key=lambda pin: (pin.id, pin.version)):
            frozen = pin.model_dump()
            if _entry_for_pin(service, team, frozen):
                continue
            previous, baseline = _import_baseline(service, team, actor, frozen)
            changes = _comparison(baseline, pin.definition)
            if previous and changes:
                comparisons.append(
                    {
                        "id": pin.id,
                        "version": pin.version,
                        "digest": pin.digest,
                        "previous_version": previous["version"],
                        "previous_digest": previous["digest"],
                        "cases": [{"id": case_id, **change} for case_id, change in changes.items()],
                    }
                )
        result = {"revision": draft_record["revision"], "comparisons": comparisons}
        require_size(result, 8 * 1024 * 1024)
        return result


def qualify_import(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    workflow_id: str,
    body: QualifyImport,
    *,
    surface: "Surface" = "python",
) -> list[dict[str, Any]]:
    from . import authoring_surface

    with service.lock:
        draft_record, spec = _import_context(service, team, actor, workflow_id)
        if draft_record["revision"] != body.revision:
            raise Denied("draft_conflict", "The imported workflow draft has changed.", 409)
        authoring_surface.require(draft_record, surface)
        if set(body.acknowledgements) - set(spec.logic_definitions) or any(
            hash_value != acknowledgement.digest
            for hash_value, acknowledgement in body.acknowledgements.items()
        ):
            raise Denied("analysis_acknowledgement", "Acknowledge only exact imported definitions.")
        require_size(body.case_reasons, 256 * 1024)
        if set(body.case_reasons) - set(spec.logic_definitions):
            raise Denied("invalid_case_reason", "Supply reasons for exact imported candidates.")
        pending = []
        result = []
        for pin in sorted(spec.logic_definitions.values(), key=lambda pin: (pin.id, pin.version)):
            frozen = pin.model_dump()
            result.append(frozen)
            if (existing := _entry_for_pin(service, team, frozen)) is not None:
                if pin.digest in body.case_reasons:
                    audit = service.get(
                        "logic_import_case_audit", _key(pin.id, pin.version), team, False
                    )
                    recorded = (
                        {name: change["reason"] for name, change in audit["changes"].items()}
                        if audit
                        else {}
                    )
                    submitted = {
                        name: reason.strip()
                        for name, reason in body.case_reasons[pin.digest].items()
                    }
                    if submitted != recorded or existing["acl"]["owner"] != actor:
                        raise Denied("invalid_case_reason", "Published case reasons are immutable.")
                continue
            entry = _staged(service, team, workflow_id, frozen)
            if not entry:
                raise Denied(
                    "logic_unpublished", "This definition is unavailable for qualification."
                )
            previous, baseline = _import_baseline(service, team, actor, frozen)
            changes = _case_changes(baseline, pin.definition, body.case_reasons.get(pin.digest, {}))
            key = _key(pin.id, pin.version)
            if previous and changes:
                pending.append(
                    (
                        "logic_import_case_audit",
                        key,
                        {
                            "workflow_id": workflow_id,
                            "id": pin.id,
                            "version": pin.version,
                            "digest": pin.digest,
                            "previous_version": previous["version"],
                            "previous_digest": previous["digest"],
                            "changes": changes,
                        },
                    )
                )
            ack = body.acknowledgements.get(pin.digest)
            pending.append(
                (
                    "logic_version",
                    key,
                    {
                        **entry,
                        "attestation": _qualify(pin.definition, ack.model_dump() if ack else None),
                    },
                )
            )
        with service.joined():
            if service.get("draft", workflow_id, team) != draft_record:
                raise Denied("draft_conflict", "The imported workflow draft has changed.", 409)
            for kind, key, entry in pending:
                if kind == "logic_version":
                    _record_version(service, team, actor, key, entry)
                else:
                    service._insert(kind, key, team, entry)
        return result


def usage(service: "WorkflowRuntime", team: str, actor: str, logic_id: str) -> list[dict[str, Any]]:
    with service.lock:
        if not versions(service, team, actor, logic_id):
            return []
        result = []
        for kind in ("draft", "release"):
            for record in service.items(kind, team, -1):
                spec = Workflow.model_validate(
                    record["spec"] if kind == "draft" else record["material"]["spec"]
                )
                if spec.schema_version != 4:
                    continue
                try:
                    workflow_access(service, team, actor, spec)
                except Denied as error:
                    if error.status != 403:
                        raise
                    continue
                for node in spec.nodes:
                    if node.logic and node.logic.id == logic_id:
                        pointer = {
                            "workflow_id": spec.id,
                            "node_id": node.id,
                            "version": node.logic.version,
                            "digest": node.logic.digest,
                        }
                        if kind == "draft":
                            pointer["revision"] = record["revision"]
                        else:
                            pointer["release_id"] = record["id"]
                        result.append(pointer)
        require_size(result, 8 * 1024 * 1024)
        return result


def approved_rules(service: "WorkflowRuntime", team: str) -> dict[tuple[str, int], str]:
    """Every approved rule version in the workspace: (rule ID, version) -> digest."""
    with service.lock:
        result = {}
        for key in service.keys("logic_approval", team, -1):
            try:
                approval = service.get("logic_approval", key, team)
                entry = service.get("logic_version", key, team, False)
            except Denied as error:
                if error.code == "integrity_failed":
                    continue
                raise
            try:
                if entry and _valid_approval(entry, approval):
                    frozen = entry["frozen"]
                    if key == _key(frozen["id"], frozen["version"]):
                        result[(frozen["id"], frozen["version"])] = frozen["digest"]
            except (KeyError, TypeError):
                # A record of the wrong shape approves nothing.
                continue
        return result


def install_version(
    service: "WorkflowRuntime",
    team: str,
    rule: FrozenLogic,
    *,
    author: str,
    approver: str | None,
    actor_kind: recording.ActorKind = "person",
) -> None:
    """Store a shipped rule version as shared, with author and approver kept independent.

    With no approver the version is stored and waits for a second person's approval.
    """
    with service.joined():
        authorize_rule_author(service, team, author)
        if approver is not None:
            reviews.authorize(service, team, approver, "approve_tool")
            _independent(author, approver)
        frozen = rule.model_dump()
        existing = _entry_for_pin(service, team, frozen)
        key = _key(rule.id, rule.version)
        approval = service.get("logic_approval", key, team, False)
        if existing and existing["acl"]["owner"] != author:
            raise Denied("logic_conflict", "This version has different ownership or approval.", 409)
        if existing and _is_shared(service, team, existing) and _valid_approval(existing, approval):
            return
        if approval:
            raise Denied("logic_conflict", "This version has different ownership or approval.", 409)
        if approver is None and existing and _is_shared(service, team, existing):
            return
        if rule.id != rule.definition.get("id") or rule.digest != digest(rule.definition):
            raise Denied(
                "logic_integrity", "The supplied rule identity or digest does not match.", 409
            )
        attestation = _qualify(rule.definition, None)
        if existing:
            if not _is_shared(service, team, existing):
                _record_sharing(service, team, author, key, rule.digest)
        else:
            draft_record = service.get("logic_draft", rule.id, team, False)
            if (draft_record and draft_record["owner"] != author) or any(
                entry["acl"]["owner"] != author
                or (entry["frozen"]["version"] == rule.version and entry["frozen"] != frozen)
                for entry in _versions(service, team, rule.id)
                + _pending_for_id(service, team, rule.id)
            ):
                raise Denied(
                    "logic_conflict", "This rule identity has different content or ownership.", 409
                )
            _record_version(
                service,
                team,
                author,
                key,
                {
                    "frozen": frozen,
                    "acl": {"owner": author, "visibility": "shared", "workflow_id": None},
                    "attestation": attestation,
                },
                actor_kind=actor_kind,
            )
        if approver is not None:
            _record_approval(service, team, frozen, approver)
