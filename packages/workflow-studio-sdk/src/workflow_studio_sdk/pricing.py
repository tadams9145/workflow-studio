"""Pinned, source-ID admission and approved-result reads for pricing applications."""

from threading import Lock
from typing import Annotated, Any, Literal, NotRequired, cast

from pydantic import Field, TypeAdapter
from typing_extensions import TypedDict, TypeIs

from .capabilities import for_type, verify_operations
from .client import Client, _identifier
from .contracts import Name, ReleaseDigest, ReleaseId
from .errors import StudioRequestError
from .lifecycle import ReleaseEligibility, _check_pin, _check_release, _read_wire
from .pricing_result import SavedResult
from .release_contract import ReleaseContract
from .transports import _PRICING_KEY, _PRICING_REFERENCE, _PRICING_REQUESTS

_SOURCE_ID = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
_KEY_ALIASES = {".": "~1", "..": "~2"}
_TERMINAL = {"approved", "returned", "expired", "closed"}
_SourceId = Annotated[str, Field(pattern=rf"^{_SOURCE_ID}$")]
_Reference = Annotated[str, Field(pattern=rf"^{_PRICING_REFERENCE}$")]
_Resubmission = Annotated[int, Field(ge=0, le=2**53 - 1)]


class _Input(TypedDict):
    request_id: _SourceId


class _Acknowledgement(TypedDict):
    state: Literal["being_admitted"]
    reference: _Reference


class _Identity(_Input):
    reference: _Reference
    workflow_id: Name
    release_id: ReleaseId
    release_digest: ReleaseDigest


class _Pending(_Identity):
    state: Literal["being_admitted"]


class _Refused(_Identity):
    state: Literal["refused"]
    code: Literal["request_not_available", "source_wait_expired"]


class _Admitted(_Identity):
    state: Literal["admitted"]
    run_id: Annotated[str, Field(pattern=r"^pr2-[0-9a-f]{32}$")]
    run_status: Literal["queued", "held", "in_review", "approved", "returned", "expired", "closed"]
    existing: bool
    resubmission: _Resubmission
    packet_digest: NotRequired[ReleaseDigest]


class _Unused(TypedDict):
    state: Literal["unrecorded", "abandoned"]


PricingRequestStatus = _Pending | _Refused | _Admitted
PricingKeyStatus = PricingRequestStatus | _Unused
_INPUT = TypeAdapter(_Input)
_ACKNOWLEDGEMENT = TypeAdapter(_Acknowledgement)
_STATUS: TypeAdapter[PricingRequestStatus] = TypeAdapter(
    Annotated[PricingRequestStatus, Field(discriminator="state")]
)
_KEY_STATUS: TypeAdapter[PricingKeyStatus] = TypeAdapter(
    Annotated[PricingKeyStatus, Field(discriminator="state")]
)
_RESULT = TypeAdapter(SavedResult)


def _recorded(status: PricingKeyStatus) -> TypeIs[PricingRequestStatus]:
    return "reference" in status


class PricingWorkflow[Input, Output]:
    """A generated client for one immutable pricing release, before a run exists."""

    def __init__(self, client: Client, contract: ReleaseContract):
        self._client = client
        self._release = ReleaseContract.load(contract.dumps()).release
        material = self._release.material
        pin = material.spec.certified_type
        # Binding an existing contract does not distribute its example. Only the
        # generators need the additional example check in capabilities.for_release.
        protocol = for_type(material.certified_type)
        if (
            pin is None
            or pin.id != "pricing-review"
            or pin.version not in (2, 3)
            or protocol.admission_mode != "pricing"
        ):
            raise ValueError("This release does not pin a supported pricing request type.")
        protocol.require_target("python", application=client.uses_application_identity)
        verify_operations(protocol, material.operations)

    def check_release(self) -> ReleaseEligibility:
        """Report current eligibility. A replacement never changes this client's pin."""
        return _check_release(self._client, self._release)

    def validate_inputs(self, inputs: Input) -> Input:
        """Snapshot only the source request ID before the caller records its intent."""
        try:
            return cast(Input, _INPUT.validate_python(inputs, strict=True, extra="forbid"))
        except (ValueError, TypeError, RecursionError):
            pass
        raise StudioRequestError(
            "Supply only a valid pricing source request ID.",
            code="invalid_inputs",
            outcome="not_sent",
            field="request_id",
        )

    def submit(
        self, inputs: Input, *, request_key: str, recovery: bool = False
    ) -> "PricingRequestHandle[Output]":
        """Submit to the pinned release and retain the original key for recovery.

        The returned reference is an unverified acknowledgement until status() or
        result() confirms it by key. If the reply is lost, use recover() with the
        original key and source ID. Set recovery=True for an explicit replay.
        """
        key = _identifier(request_key, _PRICING_KEY)
        try:
            request_id = cast(_Input, self.validate_inputs(inputs))["request_id"]
            raw = self._client._call(
                "POST",
                _PRICING_REQUESTS,
                {
                    "workflow_id": self._release.workflow_id,
                    "release_id": self._release.id,
                    "request_id": request_id,
                    "key": key,
                },
            )
            answer = _read_wire(_ACKNOWLEDGEMENT, raw)
            return PricingRequestHandle(self, answer["reference"], request_id, request_key=key)
        except StudioRequestError as error:
            error._mark_intent(key, recovery=recovery)
            raise

    def reopen(self, reference: str, request_id: str) -> "PricingRequestHandle[Output]":
        """Reopen a previously verified reference. For a raw acknowledgement use recover()."""
        return PricingRequestHandle(self, reference, request_id)

    def get_request_status(self, request_key: str) -> PricingKeyStatus:
        return self._by_key(request_key, give_up=False)

    def give_up_request(self, request_key: str) -> PricingKeyStatus:
        """Ask Studio to abandon an unused key or return the existing admission."""
        return self._by_key(request_key, give_up=True)

    def _by_key(self, request_key: str, *, give_up: bool) -> PricingKeyStatus:
        key = _identifier(request_key, _PRICING_KEY)
        path = f"{_PRICING_REQUESTS}/by-key/{_KEY_ALIASES.get(key, key)}"
        try:
            raw = (
                self._client._call("POST", f"{path}/give-up")
                if give_up
                else self._client._call("GET", path)
            )
            status = _read_wire(_KEY_STATUS, raw)
            if give_up and status["state"] == "unrecorded":
                raise StudioRequestError("Invalid Studio give-up response.")
            if _recorded(status):
                self._verify(status)
            return status
        except StudioRequestError as error:
            error._mark_intent(key, recovery=True)
            raise

    def _lookup(self, request_key: str) -> PricingRequestStatus | None:
        status = self.get_request_status(request_key)
        if _recorded(status):
            return status
        if status["state"] == "abandoned":
            raise StudioRequestError(
                "This pricing request key was abandoned.",
                code="request_abandoned",
                request_key=request_key,
            )
        return None

    def recover(self, request_key: str, request_id: str) -> "PricingRequestHandle[Output] | None":
        """Look up the saved intent without sending it again.

        An unrecorded key returns None and may still be in flight. A closed key
        raises request_abandoned. A recorded key supplies the verified reference.
        """
        request_id = _identifier(request_id, _SOURCE_ID)
        status = self._lookup(request_key)
        if status is None:
            return None
        handle = self.reopen(status["reference"], request_id)
        try:
            handle._remember(status)
        except StudioRequestError as error:
            error._mark_intent(request_key, recovery=True)
            raise
        return handle

    def _verify(self, status: PricingRequestStatus) -> None:
        _check_pin(
            self._release,
            status["workflow_id"],
            status["release_id"],
            status["release_digest"],
            code="pricing_release_mismatch",
        )
        if status["state"] == "admitted" and (
            (status["run_status"] == "approved") != ("packet_digest" in status)
        ):
            raise StudioRequestError("Invalid pricing approval evidence.")


def _mismatch() -> StudioRequestError:
    return StudioRequestError(
        "Pricing status did not match the original request.", code="pricing_request_mismatch"
    )


def _changed_digest() -> StudioRequestError:
    return StudioRequestError(
        "The pricing packet did not match the approval.", code="packet_digest_mismatch"
    )


def _continuation(
    previous: PricingRequestStatus | None, current: PricingRequestStatus, *, overlapping: bool
) -> PricingRequestStatus:
    """Ignore delayed pre-decision reads only if they overlap the newer observation."""
    if previous is None or previous["state"] == "being_admitted":
        return current
    if overlapping and current["state"] == "being_admitted":
        return previous
    if previous["state"] == "refused":
        if current != previous:
            raise _mismatch()
        return current
    if (
        current["state"] != "admitted"
        or previous["run_id"] != current["run_id"]
        or previous["resubmission"] != current["resubmission"]
        or previous["existing"] != current["existing"]
    ):
        raise _mismatch()
    if previous["run_status"] in _TERMINAL:
        if overlapping and current["run_status"] not in _TERMINAL:
            return previous
        if previous["run_status"] != current["run_status"]:
            raise _mismatch()
        if previous.get("packet_digest") != current.get("packet_digest"):
            raise _changed_digest()
    return current


class PricingRequestHandle[Output]:
    """Observe one caller-owned reference. Only a fresh approval permits a result read."""

    def __init__(
        self,
        workflow: PricingWorkflow[Any, Output],
        reference: str,
        request_id: str,
        *,
        request_key: str | None = None,
    ):
        self._workflow = workflow
        self._request_key = request_key
        self._reference = _identifier(reference, _PRICING_REFERENCE)
        self._request_id = _identifier(request_id, _SOURCE_ID)
        # Replace this private snapshot atomically. Never hold the lock across a request.
        self._lock = Lock()
        self._latest: PricingRequestStatus | None = None

    @property
    def reference(self) -> str:
        """A submit acknowledgement is provisional until the first verified status read."""
        return self._reference

    def _remember(
        self, status: PricingRequestStatus, start: PricingRequestStatus | None = None
    ) -> PricingRequestStatus:
        if status["reference"] != self.reference or status["request_id"] != self._request_id:
            raise _mismatch()
        _continuation(start, status, overlapping=False)
        with self._lock:
            if self._latest is not start:
                status = _continuation(self._latest, status, overlapping=True)
            self._latest = status
            return status.copy()

    def status(self) -> PricingRequestStatus:
        """Verify a new submission by key before relying on its reference."""
        with self._lock:
            start = self._latest
        if start is None and self._request_key is not None:
            # The key lookup returns the same full status. A lost or contradictory
            # reply leaves the acknowledgement unverified for the next read.
            key = self._request_key
            try:
                recorded = self._workflow._lookup(key)
                if recorded is None:
                    raise _mismatch()
                return self._remember(recorded)
            except StudioRequestError as error:
                error._mark_intent(key, recovery=True)
                raise
        path = f"{_PRICING_REQUESTS}/{self.reference}/status"
        status = _read_wire(_STATUS, self._workflow._client._call("GET", path))
        self._workflow._verify(status)
        return self._remember(status, start)

    def result(self) -> Output:
        status = self.status()
        if status["state"] != "admitted" or status["run_status"] != "approved":
            raise StudioRequestError(
                "No approved pricing result is available.", code="pricing_result_unavailable"
            )
        path = (
            f"{_PRICING_REQUESTS}/{self.reference}/result?release_id={self._workflow._release.id}"
        )
        result = _read_wire(_RESULT, self._workflow._client._call("GET", path))
        if result.request_id != self._request_id or result.resubmission != status["resubmission"]:
            raise _mismatch()
        if result.packet_digest != status["packet_digest"]:
            raise _changed_digest()
        return cast(Output, result.model_dump(mode="json"))
