"""Narrow, caller-owned pricing views. These routes use stored records only."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from pydantic import Field, RootModel
from workflow_studio_sdk.contracts import ReleaseDigest, ReleaseId

from .. import content_access
from ..application_releases import Access, unavailable
from ..contracts import Denied, Name, Wire, digest
from ..route_rights import declare
from ..runtime import WorkflowRuntime
from . import admission, models, pack, packet
from .api import PREFIX, SourceRequestId

REQUESTS = f"{PREFIX}/requests"
# Dot segments are normalized by URL parsers. Tilde is outside the submission alphabet.
KeySegment = Annotated[str, Field(pattern=r"^([A-Za-z0-9_.:-]{1,128}|~[12])$")]
_DOT_KEYS = {"~1": ".", "~2": ".."}


class _Reference(Wire):
    reference: Annotated[str, Field(pattern=r"^adm-[a-f0-9]{32}$")]
    workflow_id: Name
    release_id: ReleaseId
    release_digest: ReleaseDigest
    request_id: SourceRequestId


class PendingRequest(_Reference):
    state: Literal["being_admitted"]


class RefusedRequest(_Reference):
    state: Literal["refused"]
    code: models.RefusalCode


class AdmittedRequest(_Reference):
    state: Literal["admitted"]
    run_id: Annotated[str, Field(pattern=r"^pr2-[a-f0-9]{32}$")]
    run_status: Literal["queued", "held", "in_review", "approved", "returned", "expired", "closed"]
    existing: bool
    resubmission: Annotated[int, Field(ge=0, le=2**53 - 1)]
    packet_digest: ReleaseDigest | None = None


class UnusedKey(Wire):
    state: Literal["unrecorded", "abandoned"]


Status = PendingRequest | RefusedRequest | AdmittedRequest
Recovery = Status | UnusedKey


class PricingStatus(RootModel[Annotated[Status, Field(discriminator="state")]]):
    pass


class PricingRecovery(RootModel[Annotated[Recovery, Field(discriminator="state")]]):
    pass


def _key(access: Access, key: str) -> str:
    return digest({"submitter": access.caller.object_id, "key": key})


def _verify_release(access: Access, workflow: str, pin: dict[str, Any]) -> None:
    release, _ = access.release(workflow, pin["release_id"])
    kind = release["material"]["spec"].get("certified_type")
    if (
        not kind
        or kind["id"] != pack.TYPE_ID
        or kind["version"] not in pack.VERSIONS
        or pin.get("type_pin") != kind
        or pin.get("workflow_id") != workflow
        or pin.get("release_digest") != release["digest"]
    ):
        raise unavailable()


@dataclass(frozen=True)
class _Owned:
    request: dict[str, Any]
    run: dict[str, Any] | None

    @classmethod
    def read(cls, access: Access, reference: str, *, key: str | None = None) -> "_Owned":
        """Follow both directions of the caller/key binding and check the actual run owner."""
        s, team = access.service, access.team
        if not re.fullmatch(r"adm-[a-f0-9]{32}", reference):
            raise unavailable()
        request = s.get(admission.PENDING, reference, team, required=False)
        if (
            not request
            or request.get("reference") != reference
            or request.get("workspace") != team
            or request.get("submitter") != access.caller.object_id
            or (key is not None and request.get("request_key") != key)
        ):
            raise unavailable()
        sent = s.get(admission.SENT, _key(access, request["request_key"]), team, required=False)
        if not sent or sent.get("reference") != reference:
            raise unavailable()
        _verify_release(access, request["workflow_id"], request["release"])
        if request["state"] in ("being_admitted", "refused"):
            access.require_scope()
            return cls(request, None)
        if request["state"] != "admitted":
            raise unavailable()

        run = s.get(admission.RUNS, request["run_id"], team, required=False)
        if (
            not run
            or run.get("id") != request["run_id"]
            or run.get("submitter") != access.caller.object_id
            or run.get("request_id") != request["source_request_id"]
            or run.get("type_id") != pack.TYPE_ID
            or run.get("version") != run["release"]["type_pin"]["version"]
            or not run.get("division")
        ):
            raise unavailable()
        access.require_scope(run["division"])
        if run.get("packet") is not None:
            source = run["packet"]["request"]
            if any(
                source.get(field) != run[field]
                for field in ("request_id", "resubmission", "division")
            ):
                raise unavailable()
        # Deduplication spans releases and workflows. Check both registrations and pins.
        if run["release"] != request["release"]:
            if request.get("existing") is not True:
                raise unavailable()
            _verify_release(access, run["workflow_id"], run["release"])
        elif run.get("workflow_id") != request["workflow_id"]:
            raise unavailable()
        return cls(request, admission._expire(s, team, run))

    def status(self, access: Access) -> Status:
        request, run = self.request, self.run
        pin = (run or request)["release"]
        fields = {
            "reference": request["reference"],
            "state": request["state"],
            "request_id": request["source_request_id"],
            "workflow_id": pin["workflow_id"],
            "release_id": pin["release_id"],
            "release_digest": pin["release_digest"],
        }
        answer: Status
        if run is not None:
            answer = AdmittedRequest(
                **fields,
                existing=request["existing"],
                run_id=run["id"],
                run_status=run["status"],
                resubmission=run["resubmission"],
                packet_digest=run["decision"]["packet_digest"]
                if run["status"] == "approved"
                else None,
            )
        elif request["state"] == "refused":
            answer = RefusedRequest(**fields, code=admission.refusal_code(request))
        else:
            answer = PendingRequest(**fields)
        content_access.require_content(
            access.service,
            access.team,
            access.caller,
            run["id"] if run else request["reference"],
            request["submitter"],
            ["request"],
        )
        return answer

    def result(self, access: Access, release_id: str) -> models.SavedResult:
        run = self.run
        # Even supplying the other pin explicitly cannot consume a cross-release duplicate.
        admission._require_release(self.request["release"], release_id)
        if run is not None:
            admission._require_release(run["release"], release_id)
        if run is None or run["status"] != "approved":
            raise Denied("pricing_result_unavailable", "No approved result is available.", 409)
        saved = access.service.get(admission.RESULTS, run["id"], access.team, required=False)
        try:
            if not admission._verified_for_release(run):
                raise ValueError
            result = models.SavedResult.model_validate(
                packet.verified_result(run, saved), strict=True
            )
        except (KeyError, TypeError, ValueError):
            raise Denied(
                "pricing_result_unavailable", "No approved result is available.", 409
            ) from None
        content_access.require_content(
            access.service, access.team, access.caller, run["id"], run["submitter"], ["result"]
        )
        return result


def register(
    app: FastAPI,
    team_dependency: Any,
    service: WorkflowRuntime,
    authorized: Callable[[Request, str], Access],
) -> None:
    def recover(request: Request, team: str, key: str, *, give_up: bool) -> Recovery:
        # The same transaction and key as admission.submit. An accepted, refused or
        # pending request can never be overwritten by a delayed give-up.
        with service.lock, service.store.write():
            access = authorized(request, team)
            access.require_scope()
            key = _DOT_KEYS.get(key, key)
            index = _key(access, key)
            known = service.get(admission.SENT, index, team, required=False)
            if known is None:
                if not give_up:
                    return UnusedKey(state="unrecorded")
                service._insert(admission.SENT, index, team, {"state": "abandoned"})
                return UnusedKey(state="abandoned")
            if known.get("state") == "abandoned":
                return UnusedKey(state="abandoned")
            return _Owned.read(access, known["reference"], key=key).status(access)

    # Match these first: "status" and "result" are also valid request keys.
    @app.get(
        f"{REQUESTS}/by-key/{{key}}",
        response_model=PricingRecovery,
        response_model_exclude_none=True,
        openapi_extra=declare("read"),
    )
    def pricing_by_key(key: KeySegment, request: Request, team: team_dependency) -> Recovery:
        return recover(request, team, key, give_up=False)

    @app.post(
        f"{REQUESTS}/by-key/{{key}}/give-up",
        response_model=PricingRecovery,
        response_model_exclude_none=True,
        openapi_extra=declare("submit"),
    )
    def pricing_give_up(key: KeySegment, request: Request, team: team_dependency) -> Recovery:
        return recover(request, team, key, give_up=True)

    @app.get(
        f"{REQUESTS}/{{reference}}/status",
        response_model=PricingStatus,
        response_model_exclude_none=True,
        openapi_extra=declare("read"),
    )
    def pricing_own_status(reference: str, request: Request, team: team_dependency) -> Status:
        with service.lock:
            access = authorized(request, team)
            return _Owned.read(access, reference).status(access)

    @app.get(
        f"{REQUESTS}/{{reference}}/result",
        response_model=models.SavedResult,
        openapi_extra=declare("read"),
    )
    def pricing_own_result(
        reference: str, release_id: ReleaseId, request: Request, team: team_dependency
    ) -> models.SavedResult:
        with service.lock:
            access = authorized(request, team)
            return _Owned.read(access, reference).result(access, release_id)
