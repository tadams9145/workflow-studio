"""Studio-side authorization and business access records for broker attachments."""

from collections.abc import Callable, Collection, Iterable
from typing import TYPE_CHECKING
from uuid import uuid4

from . import callers, content_access, finance, reviews
from .broker.attachments import AttachmentBroker, Download, FileFinding
from .broker.pricing_source import (
    AttachmentInfo,
    Fields,
    Identifier,
    SourceError,
    attachment_digest,
)
from .contracts import Denied

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

PIN = "run_attachment_source"
ACCESS = "request_content_access"


class AttachmentBinding(Fields):
    run_id: Identifier
    release_digest: str
    request_id: Identifier
    edition: Identifier
    division: Identifier
    files: list[AttachmentInfo]


def bind_manifest(
    service: "WorkflowRuntime",
    team: str,
    run_id: str,
    *,
    request_id: str,
    edition: str,
    division: str,
    files: Iterable[AttachmentInfo],
    parsed: Iterable[FileFinding] = (),
) -> None:
    """Pin the trusted admission's request edition and metadata to its run once.

    Called by the worker with the admitted source reference and broker manifest.
    An exact retry is safe. No public request data or file body is accepted here.
    """
    digests = {item.attachment_id: item.bytes_digest for item in parsed}
    pinned = [
        info.model_copy(
            update={
                "bytes_digest": attachment_digest(
                    info.bytes_digest, digests.get(info.attachment_id)
                )
            }
        )
        for info in files
    ]
    if len({item.attachment_id for item in pinned}) != len(pinned):
        raise ValueError("duplicate attachment id")
    with finance.transaction(service):
        run = service.get("run", run_id, team)
        if run.get("_finance") and division != finance.bound(run)["division"]:
            raise Denied(
                "attachment_binding_invalid", "The attachment scope failed verification.", 409
            )
        material = AttachmentBinding(
            run_id=run_id,
            release_digest=run["release_digest"],
            request_id=request_id,
            edition=edition,
            division=division,
            files=pinned,
        ).model_dump(mode="json")
        existing = service.get(PIN, run_id, team, required=False)
        if existing is not None and existing != material:
            raise Denied(
                "attachment_binding_invalid", "The attachment binding already exists.", 409
            )
        if existing is None:
            finance.write(service, team, PIN, run_id, material)


def entitled(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    review_id: str,
    *,
    current_rights: Collection[str] | None = None,
) -> AttachmentBinding:
    if callers.is_blocked(service, team, actor):
        raise callers.blocked()
    reviews.authorize(service, team, actor, "read")
    review = reviews.record(service, team, review_id)
    run_id = review["packet"]["run_id"]
    run = service.get("run", run_id, team)
    reviews.binding(service, team, run, review)
    pin = service.get(PIN, run_id, team, required=False)
    if pin is None:
        raise Denied("attachment_not_available", "The attachment is not available.", 404)
    try:
        binding = AttachmentBinding.model_validate(pin)
        if binding.run_id != run_id or binding.release_digest != run["release_digest"]:
            raise ValueError("binding does not match the run")
        if run.get("_finance") and binding.division != finance.bound(run)["division"]:
            raise ValueError("binding does not match the division")
    except (KeyError, ValueError):
        raise Denied(
            "attachment_binding_invalid", "The attachment scope failed verification.", 409
        ) from None

    principal = service.get("principal", actor, team)
    rights = set(principal["permissions"])
    if current_rights is not None:
        rights.intersection_update(current_rights)
    grant = service.get("finance_grant", actor, team, required=False)
    same_requester = actor == run.get("_submitter")
    reviewer = "review" in rights and (
        not run.get("_finance")
        or bool(grant and finance.APPROVAL_LEVEL in grant["approval_levels"])
    )
    auditor = "read_evidence" in rights
    if (
        "read" not in rights
        or not grant
        or binding.division not in grant["divisions"]
        or not (same_requester or reviewer or auditor)
    ):
        raise Denied("attachment_access_denied", "This identity cannot read this attachment.", 403)
    return binding


def fetch_pinned(
    broker: AttachmentBroker,
    request_id: str,
    edition: str | None,
    attachment: AttachmentInfo,
) -> Download:
    """One versioned source read, only for a file with proof recorded before access."""
    if not edition or attachment.is_restricted or attachment.bytes_digest is None:
        raise Denied("attachment_not_available", "The attachment is not available.", 404)
    try:
        return broker.fetch(request_id, attachment, edition=edition)
    except SourceError as error:
        status = {"refused": 404, "limited": 413, "timeout": 504, "malformed": 502}.get(
            error.status, 503
        )
        raise Denied(
            "attachment_not_available", "The attachment is not available.", status
        ) from None


def download(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    review_id: str,
    attachment_id: str,
    broker: AttachmentBroker,
    *,
    current_rights: Collection[str] | None = None,
    revalidate_caller: Callable[[], None] | None = None,
) -> Download:
    with service.lock:
        binding = entitled(service, team, actor, review_id, current_rights=current_rights)
        attachment = next(
            (item for item in binding.files if item.attachment_id == attachment_id), None
        )
        if attachment is None:
            raise Denied("attachment_not_available", "The attachment is not available.", 404)
    result = fetch_pinned(broker, binding.request_id, binding.edition, attachment)
    with finance.transaction(service):
        if revalidate_caller is not None:
            revalidate_caller()
        if entitled(service, team, actor, review_id, current_rights=current_rights) != binding:
            raise Denied("attachment_binding_invalid", "The attachment scope changed.", 409)
        # Only bytes that are the file pinned are handed over, and recorded once (lane 9H).
        handed = content_access.verified_digest(result.data, attachment.bytes_digest)
        finance.write(
            service,
            team,
            ACCESS,
            str(uuid4()),
            {
                "who": actor,
                "request_id": binding.request_id,
                "run_id": binding.run_id,
                "kind": "attachment",
                "at": service.clock(),
                "attachment_id": attachment.attachment_id,
                "bytes_digest": handed,
            },
        )
    return result
