"""Read-only checks for an explicitly selected synthetic Studio origin."""

import time
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .client import Client, _identifier, _read_model, _type_path
from .contracts import Operation, Wire
from .errors import StudioRequestError
from .logic_records import RuleApproval
from .transports import LoopbackTransport
from .validation import validate

VersionList = Annotated[list[Annotated[int, Field(ge=1, le=65535)]], Field(max_length=16)]


class _Capabilities(Wire):
    schema_version: Literal[1]
    runtime_version: Annotated[
        str, Field(pattern=r"^(0|[1-9][0-9]{0,9})(\.(0|[1-9][0-9]{0,9})){2}$")
    ]
    mode: Literal["offline"]
    workflow_schema_versions: VersionList
    release_contract_versions: VersionList
    event_envelope_versions: VersionList
    logic_languages: list[str] | None = None
    logic_evaluators: list[str] | None = None
    logic_profiles: list[str] | None = None
    logic_source_formats: list[str] | None = None

    @model_validator(mode="after")
    def unique_versions(self) -> "_Capabilities":
        for versions in (
            self.workflow_schema_versions,
            self.release_contract_versions,
            self.event_envelope_versions,
        ):
            if len(versions) != len(set(versions)):
                raise ValueError("Expected unique capability versions.")
        logic_ready = 4 in self.workflow_schema_versions
        for values in (self.logic_languages, self.logic_evaluators, self.logic_profiles):
            if logic_ready and (not values or len(values) > 16 or len(values) != len(set(values))):
                raise ValueError("Expected unique custom logic capability versions.")
        optional = self.logic_source_formats
        if optional is not None and (len(optional) > 16 or len(optional) != len(set(optional))):
            raise ValueError("Expected unique optional logic capabilities.")
        return self


class _Approval(RuleApproval):
    shared: bool
    is_author: bool


def _type_readiness(
    client: Client,
    type_id: str,
    version: int | None,
    workflow_id: str | None,
    *,
    compatible: bool,
    logic_ready: bool,
) -> dict[str, Any]:
    """Check prerequisites for creating a fresh draft, without importing or saving one."""
    blockers: list[dict[str, str]] = []
    state: dict[str, Any] = {
        "id": type_id,
        "version": version,
        "offered": None,
        "installed": False,
        "approved": False,
        "usable": False,
        "blockers": blockers,
    }

    def block(code: str, role: str, action: str) -> None:
        blockers.append({"code": code, "role": role, "action": action})

    if not compatible:
        block("incompatible_runtime", "developer", "Install matching SDK and Studio versions.")
        return state
    offered = client.types()
    entry = min(
        (t for t in offered if t.id == type_id and version in (None, t.version)),
        key=lambda item: item.version,
        default=None,
    )
    state["offered"] = entry is not None
    if entry is None:
        block("type_unavailable", "developer", "Choose a version listed by workflow-studio types.")
        return state
    state["version"] = entry.version
    session = client._object("GET", "/api/session", {"permissions": list})
    if not all(isinstance(right, str) for right in session["permissions"]):
        raise StudioRequestError("Invalid Studio permissions.")
    if not {"author", "publish"}.issubset(session["permissions"]):
        block(
            "author_required", "analyst", "Sign in as an analyst or developer to author this type."
        )
    try:
        kind = client.get_type(type_id, version=entry.version)
    except StudioRequestError as error:
        if error.status_code != 403:
            raise
        block("type_access_required", "release-owner", "Check the author's access to this type.")
        return state
    if kind.pin() != entry.pin or kind.workflow_id != entry.workflow_id:
        raise StudioRequestError("Studio changed the offered type. Check again.")
    candidate = workflow_id or kind.workflow_id
    reserved = {
        t.workflow_id for t in offered if t.workflow_id and t.workflow_id != kind.workflow_id
    }
    if (kind.workflow_id and candidate != kind.workflow_id) or candidate in reserved:
        block(
            "workflow_mismatch",
            "analyst",
            "Check the reserved workflow IDs in workflow-studio types.",
        )
    elif candidate:
        try:
            client._object("GET", f"/api/workflows/{candidate}", {"spec": dict, "revision": int})
        except StudioRequestError as error:
            if error.status_code != 404 or error.code != "unavailable":
                raise
        else:
            block(
                "workflow_exists", "analyst", "Open the existing draft or use a new, unreserved ID."
            )

    catalog: dict[str, Operation] = {}
    statuses: dict[str, str] = {}
    for row in client.catalog():
        operation = _read_model(Operation, row["operation"])
        if operation.id in catalog or row["status"] not in ("approved", "draft"):
            raise StudioRequestError("Invalid Studio operation catalog.")
        catalog[operation.id] = operation
        statuses[operation.id] = row["status"]
    install = "Start a new local Studio with workflow-studio dev --seeded --port PORT."
    for role in kind.roles:
        if not role.operation:
            continue
        if role.operation not in catalog:
            block("operation_missing", "developer", f"Install {role.operation}. {install}")
        elif statuses[role.operation] != "approved":
            block("operation_unapproved", "release-owner", f"Review and approve {role.operation}.")

    templates = kind.templates()
    required = {
        (pin.id, pin.version, pin.digest)
        for spec in templates
        for pin in spec.logic_definitions.values()
    }
    if required:
        if not logic_ready:
            block(
                "logic_unavailable",
                "developer",
                "Install the matching Studio runtime with rule support.",
            )
            return state
        records = client._call("GET", "/api/logic/approvals?include_context=true")
        if not isinstance(records, list):
            raise StudioRequestError("Invalid Studio rule approvals.")
        rules: dict[tuple[str, int], _Approval] = {}
        for record in records:
            approval = _read_model(_Approval, record)
            key = (approval.logic_id, approval.version)
            if key in rules:
                raise StudioRequestError("Duplicate Studio rule version.")
            rules[key] = approval
        for name, number, digest in sorted(required):
            rule = rules.get((name, number))
            if not rule or not rule.shared or rule.digest != digest:
                block(
                    "rule_missing",
                    "developer",
                    f"Install the shared rule {name} v{number}. {install}",
                )
            elif rule.status != "approved" or not rule.approved_by or not rule.approved_at:
                block("rule_unapproved", "release-owner", f"Review and approve {name} v{number}.")

    codes = {b["code"] for b in blockers}
    state["installed"] = not codes.intersection({"operation_missing", "rule_missing"})
    state["approved"] = state["installed"] and not codes.intersection(
        {"operation_unapproved", "rule_unapproved"}
    )
    if state["approved"] and any(
        validate(spec.model_copy(update={"certified_type": kind.pin()}), catalog, types=(kind,))
        for spec in templates
    ):
        block(
            "incompatible_parts",
            "developer",
            "Check the installed operations against the certified type.",
        )
    state["usable"] = not blockers
    return state


def live_readiness(
    origin: str,
    *,
    sdk_version: str,
    timeout: float,
    release_id: str | None,
    release_digest: str | None,
    access_code: str | None,
    type_id: str | None = None,
    type_version: int | None = None,
    workflow_id: str | None = None,
) -> dict[str, Any]:
    """Check authenticated read capabilities and an optional exact release pin."""
    if type(timeout) not in (float, int) or not 0.01 <= timeout <= 30:
        raise ValueError("Use a doctor timeout between 0.01 and 30 seconds.")
    if type_id is not None:
        _type_path(type_id, type_version)
    elif type_version is not None or workflow_id is not None:
        raise ValueError("Specify a type to check a version or workflow ID.")
    if workflow_id is not None:
        _identifier(workflow_id)
    if release_id is not None:
        _identifier(release_id, r"rel_[a-f0-9]{24}")
    if release_digest is not None:
        _identifier(release_digest, r"[a-f0-9]{64}")
    report: dict[str, Any] = {
        "ready": False,
        "session": "unverified",
        "capabilities": "unverified",
        "release": "not_requested" if release_id is None else "unverified",
    }
    deadline = time.monotonic() + timeout
    try:
        with (
            LoopbackTransport(origin, timeout=timeout, _budget_end=deadline) as transport,
            Client(transport) as client,
        ):
            report["session"] = "opened"
            if access_code is not None:
                client.sign_in_fixture(access_code)
            capabilities = _read_model(_Capabilities, client._call("GET", "/api/capabilities"))
            report["session"] = "read_authorized"
            report["runtime_version"] = capabilities.runtime_version
            report["release_contract_versions"] = capabilities.release_contract_versions
            report["event_envelope_versions"] = capabilities.event_envelope_versions
            compatible = (
                capabilities.runtime_version == sdk_version
                and {1, 2, 3}.issubset(capabilities.workflow_schema_versions)
                and 1 in capabilities.release_contract_versions
                and 1 in capabilities.event_envelope_versions
            )
            logic_ready = (
                4 in capabilities.workflow_schema_versions
                and 2 in capabilities.release_contract_versions
                and "workflow-studio.logic/1" in (capabilities.logic_languages or ())
                and "workflow-studio.eval/1" in (capabilities.logic_evaluators or ())
                and "bounded/1" in (capabilities.logic_profiles or ())
            )
            report["custom_logic"] = {
                "ready": logic_ready,
                "languages": capabilities.logic_languages or [],
                "evaluators": capabilities.logic_evaluators or [],
                "profiles": capabilities.logic_profiles or [],
                "source_formats": capabilities.logic_source_formats or [],
            }
            report["capabilities"] = "compatible" if compatible else "incompatible"
            if release_id is not None and 1 in capabilities.release_contract_versions:
                contract = client.get_release_contract(release_id)
                report["release_id"] = contract.release.id
                report["release_digest"] = contract.release.digest
                unavailable = sorted(
                    {
                        frozen.definition["evaluator"]
                        for spec in contract.release.material.spec.transitive_workflows()
                        for frozen in spec.logic_definitions.values()
                        if frozen.definition["evaluator"]
                        not in (capabilities.logic_evaluators or ())
                    }
                )
                if unavailable:
                    report["unavailable_release_evaluators"] = unavailable
                report["release"] = (
                    "verified"
                    if release_digest in (None, contract.release.digest)
                    else "digest_mismatch"
                )
            if type_id is not None:
                report["type"] = _type_readiness(
                    client,
                    type_id,
                    type_version,
                    workflow_id,
                    compatible=compatible,
                    logic_ready=logic_ready,
                )
            if time.monotonic() >= deadline:
                report["code"] = "deadline_exceeded"
            elif not compatible:
                report["code"] = "incompatible_runtime"
            elif report["release"] == "digest_mismatch":
                report["code"] = "release_digest_mismatch"
            elif report.get("unavailable_release_evaluators"):
                report["code"] = "unsupported_evaluator"
            elif type_id is not None and not report["type"]["usable"]:
                report["code"] = "type_not_ready"
            else:
                report["ready"] = True
    except StudioRequestError as error:
        report["code"] = "deadline_exceeded" if time.monotonic() >= deadline else error.code
        if type_id is not None:
            identity = error.status_code in {401, 403}
            report["blockers"] = [
                {
                    "code": report["code"],
                    "role": "analyst" if identity else "developer",
                    "action": (
                        "Supply a current analyst code with --access-code-stdin."
                        if identity
                        else "Check the loopback origin and matching Studio runtime, then retry doctor."
                    ),
                }
            ]
    return report
