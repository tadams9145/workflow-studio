"""Explicit synthetic Finance case operations using an existing Studio session."""

from collections.abc import Callable
from copy import deepcopy
from typing import Any
from urllib.parse import urlencode

from .bound_workflow import BoundWorkflow
from .client import Client, _identifier, _read_model
from .contracts import Wire, digest
from .errors import StudioRequestError
from .event_models import EVENT_CURSOR_PATTERN
from .finance_models import (
    MAX_SEQUENCE,
    CaseList,
    CaseSnapshot,
    Claim,
    DownstreamPage,
    DownstreamSnapshot,
    PolicyView,
)

_WORKFLOW_IDS = frozenset({"finance-acr-business-v1", "finance-acr-demo-v1"})


def _invalid_response() -> StudioRequestError:
    return StudioRequestError("Invalid Finance response shape, identity or evidence.")


class FinanceClient:
    """Case coordination is separate from generated immutable workflow execution."""

    def __init__(self, client: Client):
        self.client = client

    def _request(
        self,
        method: str,
        path: str,
        model: type[Wire],
        body: dict[str, Any] | None = None,
        *,
        expected: dict[str, Any] | None = None,
        verify: Callable[[dict[str, Any]], None] | None = None,
        recovery: bool = False,
    ) -> dict[str, Any]:
        key = _identifier(body["request_key"], r"[A-Za-z0-9_-]{8,80}") if body else None
        try:
            raw = self.client._call(method, "/api/finance" + path, body)
        except StudioRequestError as error:
            if key is not None:
                error.request_key = key
                error._mark_recovery(recovery)
            raise

        try:
            result = _read_model(model, raw)
            value = result.model_dump()
            if expected is not None and any(value.get(k) != v for k, v in expected.items()):
                raise _invalid_response()
            if verify is not None:
                verify(value)
            return value
        except (StudioRequestError, ValueError, TypeError, RecursionError):
            invalid = _invalid_response()
            if key is not None:
                invalid.mark_dispatched()
                invalid.request_key = key
            raise invalid from None

    def policy(self) -> dict[str, Any]:
        return self._request("GET", "/policy", PolicyView)

    def cases(self) -> dict[str, Any]:
        return self._request("GET", "/cases", CaseList)

    def case(self, acr_id: str) -> dict[str, Any]:
        _identifier(acr_id, r"ACR-[0-9]{1,24}")
        return self._request("GET", f"/cases/{acr_id}", CaseSnapshot, expected={"acr_id": acr_id})

    def update_case(
        self,
        acr_id: str,
        dossier: dict[str, Any],
        *,
        expected_generation: int,
        request_key: str,
        reason: str | None = None,
        recovery: bool = False,
    ) -> dict[str, Any]:
        _identifier(acr_id, r"ACR-[0-9]{1,24}")
        if type(expected_generation) is not int or not 0 <= expected_generation <= MAX_SEQUENCE:
            raise ValueError("Use a nonnegative case generation.")
        snapshot = deepcopy(dossier)
        body: dict[str, Any] = {
            "dossier": deepcopy(snapshot),
            "expected_generation": expected_generation,
            "request_key": request_key,
        }
        if reason is not None:
            body["reason"] = reason

        def verify(value: dict[str, Any]) -> None:
            if value["generation"] not in (expected_generation, expected_generation + 1) or digest(
                value["dossier"]
            ) != digest(snapshot):
                raise _invalid_response()

        return self._request(
            "PUT",
            f"/cases/{acr_id}",
            CaseSnapshot,
            body,
            expected={"acr_id": acr_id},
            verify=verify,
            recovery=recovery,
        )

    def _verify_claim(self, claim: dict[str, Any]) -> None:
        contract = self.client.get_release_contract(claim["release_id"])
        if contract.release.workflow_id not in _WORKFLOW_IDS:
            raise _invalid_response()
        workflow = BoundWorkflow[dict[str, Any], dict[str, Any]](self.client, contract)
        run = workflow.reopen(claim["run_id"]).inspect()
        dossier = run.inputs.get("dossier")
        if (
            run.status != "completed"
            or run.result is None
            or run.result.review != "approved"
            or run.approval is None
            or run.approval.review_id != claim["review_id"]
            or run.approval.packet_digest != claim["packet_digest"]
            or run.inputs.get("generation") != claim["generation"]
            or not isinstance(dossier, dict)
            or dossier.get("acr_id") != claim["acr_id"]
            or digest(run.result.fields) != claim["result_digest"]
        ):
            raise _invalid_response()
        review = self.client.get_review(claim["review_id"])
        if (
            review.status != "approved"
            or review.decision is None
            or review.decision.id != claim["decision_id"]
            or review.packet_digest != claim["packet_digest"]
        ):
            raise _invalid_response()

    def consume(self, run_id: str, *, request_key: str, recovery: bool = False) -> dict[str, Any]:
        _identifier(run_id, r"run_[a-f0-9]{24}")
        return self._request(
            "POST",
            f"/runs/{run_id}/consume",
            Claim,
            {"request_key": request_key},
            expected={"run_id": run_id},
            verify=self._verify_claim,
            recovery=recovery,
        )

    def append_event(
        self, acr_id: str, event: dict[str, Any], *, request_key: str, recovery: bool = False
    ) -> dict[str, Any]:
        _identifier(acr_id, r"ACR-[0-9]{1,24}")
        return self._request(
            "POST",
            f"/cases/{acr_id}/events",
            DownstreamSnapshot,
            {**event, "request_key": request_key},
            expected={
                name: event.get(name) for name in ("revision", "sequence", "status", "source_time")
            },
            recovery=recovery,
        )

    def events(self, acr_id: str, *, cursor: str | None = None, limit: int = 40) -> dict[str, Any]:
        _identifier(acr_id, r"ACR-[0-9]{1,24}")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Use a page limit from 1 to 100.")
        query: dict[str, str | int] = {"limit": limit}
        if cursor is not None:
            _identifier(cursor, EVENT_CURSOR_PATTERN)
            query["cursor"] = cursor

        def verify(value: dict[str, Any]) -> None:
            if len(value["events"]) > limit:
                raise _invalid_response()

        return self._request(
            "GET", f"/cases/{acr_id}/events?{urlencode(query)}", DownstreamPage, verify=verify
        )

    def assign(
        self,
        acr_id: str,
        assignee: str,
        *,
        expected_generation: int,
        request_key: str,
        recovery: bool = False,
    ) -> dict[str, Any]:
        _identifier(acr_id, r"ACR-[0-9]{1,24}")

        def verify(value: dict[str, Any]) -> None:
            assignment = value["assignment"]
            if assignment is None or assignment["assignee"] != assignee:
                raise _invalid_response()

        return self._request(
            "POST",
            f"/cases/{acr_id}/assignment",
            CaseSnapshot,
            {
                "assignee": assignee,
                "expected_generation": expected_generation,
                "request_key": request_key,
            },
            expected={"acr_id": acr_id, "generation": expected_generation},
            verify=verify,
            recovery=recovery,
        )
