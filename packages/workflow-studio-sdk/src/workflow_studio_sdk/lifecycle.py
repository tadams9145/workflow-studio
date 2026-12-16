"""Online eligibility for the exact release in a generated client."""

from typing import Literal

from pydantic import TypeAdapter
from typing_extensions import TypedDict

from .client import Client
from .contracts import Name, ReleaseDigest, ReleaseId, ReleaseRecord, ReleaseVersion
from .errors import StudioRequestError


class ReleaseEligibility(TypedDict):
    workflow_id: Name
    release_id: ReleaseId
    release_digest: ReleaseDigest
    eligible: bool
    reason: Literal[
        "active", "published", "suspended", "declined", "retired", "pricing_source_unavailable"
    ]
    replacement_id: ReleaseId | None
    replacement_version: ReleaseVersion | None


_ELIGIBILITY = TypeAdapter(ReleaseEligibility)


def _read_wire[T](adapter: TypeAdapter[T], raw: object) -> T:
    """Validate the entire reply without exposing a validation error's input to callers."""
    try:
        return adapter.validate_python(raw, strict=True, extra="forbid")
    except (TypeError, ValueError, RecursionError):
        pass
    raise StudioRequestError("Invalid Studio response shape or state.")


def _check_pin(
    release: ReleaseRecord,
    workflow_id: str,
    release_id: str,
    digest: str,
    *,
    code: str = "release_mismatch",
) -> None:
    if (workflow_id, release_id, digest) != (release.workflow_id, release.id, release.digest):
        raise StudioRequestError(
            "The response did not match the pinned workflow and release.",
            code=code,
        )


def _check_release(client: Client, release: ReleaseRecord) -> ReleaseEligibility:
    path = f"/api/releases/{release.id}/eligibility?workflow_id={release.workflow_id}"
    answer = _read_wire(_ELIGIBILITY, client._call("GET", path))
    _check_pin(release, answer["workflow_id"], answer["release_id"], answer["release_digest"])
    replacement, version = answer["replacement_id"], answer["replacement_version"]
    if (
        answer["eligible"] != (answer["reason"] == "active")
        or (replacement is None) != (version is None)
        or (version is not None and version > 2**53 - 1)
        or replacement == release.id
        or version == release.version
        or (
            answer["reason"] in ("active", "pricing_source_unavailable") and replacement is not None
        )
    ):
        raise StudioRequestError("Inconsistent Studio release eligibility.")
    return answer
