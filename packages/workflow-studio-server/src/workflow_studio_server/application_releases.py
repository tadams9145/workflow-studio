"""Caller-bound release checks shared by online eligibility and pricing recovery."""

from dataclasses import dataclass
from typing import Any, Literal

from workflow_studio_sdk.contracts import ReleaseDigest, ReleaseId, ReleaseVersion

from . import callers, governance, reviews, scope_grants, versions
from .contracts import Denied, Name, Wire
from .interfaces.access import Caller
from .pricing_v2 import admission, pack, releases
from .runtime import WorkflowRuntime


def unavailable() -> Denied:
    return Denied("unavailable", "This item is not available in your workspace.", 404)


class Eligibility(Wire):
    workflow_id: Name
    release_id: ReleaseId
    release_digest: ReleaseDigest
    eligible: bool
    reason: Literal[
        "active", "published", "suspended", "declined", "retired", "pricing_source_unavailable"
    ]
    replacement_id: ReleaseId | None
    replacement_version: ReleaseVersion | None


@dataclass(frozen=True)
class Access:
    """Valid only inside the service lock for this request."""

    service: WorkflowRuntime
    team: str
    caller: Caller
    workflows: frozenset[str] | None
    local: bool

    @classmethod
    def check(cls, service: WorkflowRuntime, team: str, caller: Caller, *, local: bool) -> "Access":
        # The request's rights and the stored principal must both still allow submission.
        if not {"read", "submit"} <= caller.rights:
            raise unavailable()
        try:
            reviews.authorize_submitter(service, team, caller.object_id)
        except Denied as error:
            if error.code == "access_revoked":
                raise unavailable() from None
            raise
        workflows = None
        if caller.kind == "application":
            registration = callers.registration(service, team, caller.object_id)
            if not registration or registration.get("object_id") != caller.object_id:
                raise unavailable()
            workflows = frozenset(registration["workflow_ids"])
        return cls(service, team, caller, workflows, local)

    def require_scope(self, division: str | None = None) -> None:
        # Before admission there is no trusted division. Only the caller's own input
        # can be returned then. Once admitted, the saved record's division is required.
        subject = self.caller.object_id
        if (
            self.local
            and subject in admission.LOCAL_SCOPES
            and scope_grants.values_for(self.service, self.team, subject, pack.TYPE_ID) is None
        ):
            # A key lookup or eligibility check can be the first local pricing action.
            admission.seed_local_scopes(self.service, self.team)
        if division is None:
            allowed = bool(admission.grants(self.service, self.team, subject))
        else:
            allowed = admission.in_scope(self.service, self.team, subject, division)
        if not allowed:
            raise unavailable()

    def release(self, workflow_id: str, release_id: str) -> tuple[dict[str, Any], str]:
        if self.workflows is not None and workflow_id not in self.workflows:
            raise unavailable()
        row = self.service.get("release", release_id, self.team, required=False)
        if row is None or row.get("workflow_id") != workflow_id:
            raise unavailable()
        # state() verifies the frozen release, its workspace and governance digest.
        state = governance.state(self.service, self.team, release_id)
        if row["material"]["spec"]["id"] != workflow_id:
            raise unavailable()
        try:
            self.service.type_read_check(self.team, self.caller.object_id, row)
        except Denied as error:
            if error.status in (403, 404):
                raise unavailable() from None
            raise
        return row, state["status"]

    def eligibility(
        self, workflow_id: str, release_id: str, *, pricing_source: bool
    ) -> dict[str, Any]:
        row, status = self.release(workflow_id, release_id)
        offered = self.service.release_pack(row)
        pricing = False
        if offered is not None:
            try:
                offered.authorize(self.service, self.team, self.caller.object_id, "submit")
            except Denied as error:
                if error.status in (403, 404):
                    raise unavailable() from None
                raise
            kind = offered.descriptor
            if kind.id == pack.TYPE_ID and kind.version in pack.VERSIONS:
                pricing = True
                self.require_scope()
                if status == "active":
                    releases.resolve(self.service, self.team, workflow_id, release_id=release_id)

        reason = "suspended" if status == "quarantined" else status
        replacement = None
        if status != "active":
            current = versions.current(self.service, self.team, workflow_id)
            if current is not None:
                replacement, _ = self.release(workflow_id, current["id"])
        elif pricing and not pricing_source:
            reason = "pricing_source_unavailable"
        return {
            "workflow_id": workflow_id,
            "release_id": release_id,
            "release_digest": row["digest"],
            "eligible": reason == "active",
            "reason": reason,
            "replacement_id": replacement["id"] if replacement else None,
            "replacement_version": replacement["version"] if replacement else None,
        }
