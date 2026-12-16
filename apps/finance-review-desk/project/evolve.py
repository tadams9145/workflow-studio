"""Publish a checked synthetic Finance candidate on the existing Studio workflow."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from workflow_studio_sdk import (
    Client,
    Operation,
    ReleaseContract,
    StudioRequestError,
    Workflow,
    WorkflowBundle,
)


def _load_bundle(root: Path, name: str) -> WorkflowBundle:
    return WorkflowBundle.load((root / name).read_bytes())


def _register_operations(
    client: Client, operations: Sequence[Operation], *, approver: Client | None = None
) -> None:
    registered = {item["operation"]["id"]: item for item in client.catalog()}
    for operation in operations:
        existing = registered.get(operation.id)
        if existing is not None and Operation.model_validate(existing["operation"]) != operation:
            raise ValueError(f"Conflicting operation content for {operation.id}.")
    for operation in operations:
        existing = registered.get(operation.id)
        if existing is None:
            client.register(operation)
        if existing is None or existing["status"] != "approved":
            if approver is None:
                raise ValueError("Have an independent approver qualify staged operations first.")
            approver.approve(operation.id)


def _verify_versioned_operations(baseline: WorkflowBundle, candidate: WorkflowBundle) -> None:
    if baseline.content.workflow.id != candidate.content.workflow.id:
        raise ValueError("The candidate must target the original Finance workflow.")
    original_ids = {operation.id for operation in baseline.content.operations}
    expected_ids = {operation_id.removesuffix(".v1") + ".v2" for operation_id in original_ids}
    if {operation.id for operation in candidate.content.operations} != expected_ids:
        raise ValueError("The candidate must use the versioned Finance v2 operations.")


def stage_operations(
    client: Client,
    project_root: Path,
    *,
    approver: Client | None = None,
    activator: Client | None = None,
) -> None:
    """Register and approve the versioned operations for manual visual authoring."""
    baseline = _load_bundle(project_root, "workflow.bundle.json")
    v2 = _load_bundle(project_root, "workflow.v2.bundle.json")
    _verify_versioned_operations(baseline, v2)
    _register_operations(client, v2.content.operations, approver=approver)


def publish_candidate(
    client: Client,
    project_root: Path,
    *,
    breaking: bool = False,
    approver: Client | None = None,
    activator: Client | None = None,
) -> ReleaseContract:
    """Publish the checked candidate using the authenticated SDK client and current draft."""
    baseline = _load_bundle(project_root, "workflow.bundle.json")
    v2 = _load_bundle(project_root, "workflow.v2.bundle.json")
    candidate = _load_bundle(project_root, "workflow.breaking.bundle.json") if breaking else v2
    _verify_versioned_operations(baseline, candidate)
    content = candidate.content
    expected = v2.content.workflow if breaking else baseline.content.workflow
    draft = next(
        (item for item in client.workflows() if item["spec"]["id"] == content.workflow.id), None
    )
    if draft is None:
        raise ValueError("Install the original Finance workflow before publishing a candidate.")
    current = Workflow.model_validate(draft["spec"])
    if current not in (expected, content.workflow):
        raise ValueError("The Finance draft has other edits. Use a disposable Finance seed.")

    _register_operations(client, content.operations, approver=approver)
    if not client.validate(content.workflow)["valid"]:
        raise ValueError("The Finance candidate failed Studio validation.")
    if current != content.workflow:
        draft = client.save(content.workflow, draft["revision"])
    release = client.publish(content.workflow.id, draft["revision"])
    if activator is not None:
        activator.activate(release["id"])
    contract = client.get_release_contract(release["id"])
    if contract.release.digest != release["digest"]:
        raise ValueError("The published release contract does not match Studio's release response.")
    return contract


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--breaking", action="store_true", help="Publish the incompatible candidate.")
    mode.add_argument(
        "--register-only", action="store_true", help="Stage v2 operations for visual authoring."
    )
    args = parser.parse_args()
    code = sys.stdin.readline(513).strip()
    if not code or len(code) > 512:
        parser.error("Supply one current Studio fixture access code on standard input.")
    root = Path(__file__).resolve().parent
    try:
        with Client.loopback(args.origin) as client:
            client.sign_in_fixture(code)
            if args.register_only:
                stage_operations(client, root)
                print("Finance v2 operations are approved in Studio.")
                return
            contract = publish_candidate(client, root, breaking=args.breaking)
    except (OSError, ValueError, StudioRequestError) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            {
                "release_id": contract.release.id,
                "release_digest": contract.release.digest,
                "version": contract.release.version,
            }
        )
    )


if __name__ == "__main__":
    main()
