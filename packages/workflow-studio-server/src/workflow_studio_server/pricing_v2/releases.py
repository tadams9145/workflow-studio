"""Which released workflow a version 2 request runs on (owner's decision, 11 December 2026).

A new request names a workflow in the caller's workspace. It is admitted only against that
workflow's active release, and only when the release is pinned to the offered pricing review
version 2 type by its full pin. The run records the release, its digest, the type pin and the
guideline table the release pins. Anything else is refused before anything is written, and
this fails closed: while version 2 is not an offered type, no release can qualify.
"""

from typing import Any

from workflow_studio_sdk.contracts import TypePin

from .. import governance, type_packs, versions
from ..contracts import Denied
from . import pack


def offered_pins() -> dict[int, TypePin]:
    """The full pins of the offered type versions this admission serves (2 and 3), by version."""
    return {
        offered.descriptor.version: offered.descriptor.pin()
        for offered in type_packs.packs()
        if offered.descriptor.id == pack.TYPE_ID and offered.descriptor.version in pack.VERSIONS
    }


def v2_type_pin() -> TypePin | None:
    """The full pin of the offered version 2 type, or None while it is not offered."""
    return offered_pins().get(pack.VERSION)


def _unavailable() -> Denied:
    return Denied(
        "pricing_v2_unavailable",
        "Version 2 of the pricing review is not offered in this Studio yet.",
        409,
    )


def _inactive(workflow_id: str, state: str | None) -> Denied:
    named = f"is {state}" if state else "has no released version"
    return Denied(
        "release_inactive",
        f"The workflow {workflow_id} {named}; only an active version takes new requests.",
        409,
    )


def guideline_pin(spec: dict[str, Any]) -> dict[str, Any]:
    """The guideline table the release's check block pins: id, version and digest.

    The block is found by its per-line guideline marker and must match the offered version 2
    type's check role (lane 7J's ``case_runner.guideline_pin``); node IDs may be renamed."""
    from workflow_studio_sdk.contracts import Workflow

    from .case_runner import guideline_pin as find

    pinned = spec.get("certified_type")
    expected = TypePin.model_validate(pinned) if pinned is not None else None
    offered = (
        type_packs.pinned(expected)
        if expected is not None and expected in offered_pins().values()
        else None
    )
    try:
        if offered is None:
            raise Denied("pricing_v2_unavailable", "Version 2 is not offered.", 409)
        pin = find(Workflow.model_validate(spec), offered.descriptor)
    except (Denied, ValueError):
        raise Denied(
            "pricing_v2_release_invalid", "The release pins no guideline table to check with.", 409
        ) from None
    if pin.digest not in spec.get("logic_definitions", {}):
        raise Denied(
            "pricing_v2_release_invalid", "The release pins no guideline table to check with.", 409
        )
    return {"id": pin.id, "version": pin.version, "digest": pin.digest}


def _steps(spec: dict[str, Any]) -> list[str]:
    """The optional steps the release runs, by their operations, not by node IDs."""
    operations = {node.get("operation") for node in spec.get("nodes", [])}
    return sorted(
        step
        for step, operation in (("extract", pack.EXTRACT), ("summarise", pack.SUMMARY))
        if operation in operations
    )


def resolve(
    s: Any, team: str, workflow_id: str, *, release_id: str | None = None
) -> dict[str, Any]:
    """Use the requested active release, defaulting to the highest active version."""
    offered = offered_pins()
    if not offered:
        raise _unavailable()
    if release_id is None:
        release_id = versions.active_release(s, team, workflow_id)["id"]
    else:
        # Do not disclose another workflow's existence, state or successor.
        record = s.get("release", release_id, team, required=False)
        if record is None or record.get("workflow_id") != workflow_id:
            raise Denied("pricing_release_mismatch", "This request does not use that release.", 409)
        governance.require_active(s, team, release_id)
    release = s.release(team, release_id)
    spec = release["material"]["spec"]
    if release["workflow_id"] != workflow_id or spec["id"] != workflow_id:
        raise Denied("pricing_release_mismatch", "This request does not use that release.", 409)
    pinned = spec.get("certified_type")
    expected = TypePin.model_validate(pinned) if pinned is not None else None
    if expected is None or expected not in offered.values():
        raise Denied(
            "pricing_v2_release_invalid",
            f"The workflow {workflow_id} is not a version 2 pricing review.",
            409,
        )
    return {
        "release_id": release["id"],
        "release_digest": release["digest"],
        "workflow_id": workflow_id,
        "type_pin": expected.model_dump(mode="json"),
        # The model operations this type version approves (``pack.operation_digests``): what
        # ``attachment_operations.release_allows`` decides service extraction by.
        "operations": pack.operation_digests(expected.version),
        "guideline": guideline_pin(spec),
        "review_policy": next(node["review"] for node in spec["nodes"] if node["kind"] == "review"),
        # The optional steps present, by role: "extract" and "summarise".
        "nodes": _steps(spec),
    }


def _require_bound_pack(s: Any, team: str, binding: dict[str, Any]) -> None:
    """The frozen descriptor can use only its own hooks or its verified historical adapter."""
    release = s.release(team, binding["release_id"])
    offered = s.release_pack(release)
    if (
        offered is None
        or offered.descriptor.id != pack.TYPE_ID
        or offered.descriptor.version not in pack.VERSIONS
        or binding.get("workflow_id") != release["workflow_id"]
        or binding.get("workflow_id") != release["material"]["spec"]["id"]
        or binding.get("release_digest") != release["digest"]
        or binding.get("type_pin") != offered.descriptor.pin().model_dump(mode="json")
    ):
        raise Denied("pricing_release_mismatch", "This request does not use that release.", 409)


def still_active(s: Any, team: str, binding: dict[str, Any]) -> bool:
    try:
        governance.require_active(s, team, binding["release_id"])
        _require_bound_pack(s, team, binding)
    except Denied:
        return False
    return True


def require_runnable(s: Any, team: str, binding: dict[str, Any]) -> None:
    """An admitted review may also finish within an active release's retirement window."""
    if not still_active(s, team, binding):
        versions.require_runnable(s, team, binding["release_id"])
        _require_bound_pack(s, team, binding)


def runnable(s: Any, team: str, binding: dict[str, Any]) -> bool:
    try:
        require_runnable(s, team, binding)
    except Denied:
        return False
    return True


def active_workflows(s: Any, team: str) -> list[dict[str, Any]]:
    """The workspace's workflows that take version 2 requests now: an active release pinned to
    the offered version 2 type. Empty while version 2 is not offered."""
    if not offered_pins():
        return []
    found = []
    for workflow_id in sorted({r["workflow_id"] for r in s.items("release", team, -1)}):
        try:
            release = resolve(s, team, workflow_id)
        except Denied:
            continue
        name = s.get("release", release["release_id"], team)["material"]["spec"].get("name", "")
        found.append(
            {
                "workflow_id": workflow_id,
                "name": name,
                "release_id": release["release_id"],
                "guideline": release["guideline"],
            }
        )
    return found
