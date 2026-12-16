"""Consume the trusted business case, disposition and simulator APIs."""

import json
import sqlite3
from contextlib import suppress
from typing import Any, Literal, cast

from workflow_studio_sdk import Client, FinanceClient, StudioRequestError
from workflow_studio_sdk.contracts import digest
from workflow_studio_sdk.finance_models import Claim

from .service import Binder, Desk, _intent_state, require
from .session import Identity
from .storage import Store, encode, now
from .web import DeskError, integrity, studio_error, unavailable

type Operation = Literal["source_update", "consume", "assignment", "event"]

_PERMISSION: dict[Operation, str] = {
    "source_update": "submit",
    "consume": "submit",
    "assignment": "finance_assign",
    "event": "submit",
}


class BusinessStore(Store):
    """Keep replayable requests and cached handoffs in the Desk database."""

    def create_intents(self) -> None:
        with self.write() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS business_intents (
                    team TEXT NOT NULL, subject TEXT NOT NULL, request_key TEXT NOT NULL,
                    operation TEXT NOT NULL, target TEXT NOT NULL, payload TEXT NOT NULL,
                    created_at TEXT NOT NULL, state TEXT NOT NULL, error TEXT,
                    PRIMARY KEY (team, request_key)
                )
                """)

    def prepare_business(
        self,
        principal: Identity,
        key: str,
        operation: Operation,
        target: str,
        payload: dict[str, Any],
    ) -> sqlite3.Row:
        body = encode(payload)
        with self.write() as db:
            db.execute(
                """
                INSERT INTO business_intents VALUES (?,?,?,?,?,?,?,'prepared',NULL)
                ON CONFLICT(team,request_key) DO NOTHING
                """,
                (principal.team, principal.subject, key, operation, target, body, now()),
            )
            row = db.execute(
                "SELECT * FROM business_intents WHERE team=? AND request_key=?",
                (principal.team, key),
            ).fetchone()
            assert row is not None
            if (row["subject"], row["operation"], row["target"], row["payload"]) != (
                principal.subject,
                operation,
                target,
                body,
            ):
                raise DeskError(
                    409, "idempotency_conflict", "This key belongs to a different intent."
                )
            return cast(sqlite3.Row, row)

    def business_intent(self, principal: Identity, key: str) -> sqlite3.Row:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM business_intents WHERE team=? AND subject=? AND request_key=?",
                (principal.team, principal.subject, key),
            ).fetchone()
            if row is None:
                raise unavailable()
            return cast(sqlite3.Row, row)

    def business_intents(self, principal: Identity) -> list[dict[str, Any]]:
        with self.connection() as db:
            rows = db.execute(
                """
                SELECT operation,target,request_key,payload,state,error,created_at
                FROM business_intents WHERE team=? AND subject=?
                ORDER BY state NOT IN ('prepared','unknown'),created_at DESC,request_key
                LIMIT 100
                """,
                (principal.team, principal.subject),
            ).fetchall()
        return [
            {
                **dict(row),
                "payload": json.loads(row["payload"]),
                "error": json.loads(row["error"]) if row["error"] else None,
            }
            for row in rows
        ]

    def business_outcome(
        self,
        intent: sqlite3.Row,
        state: str,
        *,
        error: dict[str, str] | None = None,
        handoff: dict[str, Any] | None = None,
    ) -> None:
        with self.write() as db:
            if handoff is not None:
                row = db.execute(
                    "SELECT * FROM assessments WHERE team=? AND run_id=?",
                    (intent["team"], intent["target"]),
                ).fetchone()
                if row is not None:
                    inputs = json.loads(row["inputs"])
                    if (handoff["acr_id"], handoff["generation"], handoff["release_id"]) != (
                        inputs["dossier"]["acr_id"],
                        inputs["generation"],
                        row["release_id"],
                    ):
                        raise integrity()
                    self._save_handoff(db, row, handoff)
                    saved = db.execute(
                        "SELECT body FROM handoffs WHERE assessment_id=?", (row["id"],)
                    ).fetchone()
                    if saved is None or saved["body"] != encode(handoff):
                        raise integrity()
            db.execute(
                """
                UPDATE business_intents SET state=?,error=?
                WHERE team=? AND request_key=? AND state!='accepted'
                  AND (?='accepted' OR state!='unknown' OR ?='unknown')
                """,
                (
                    state,
                    encode(error) if error else None,
                    intent["team"],
                    intent["request_key"],
                    state,
                    state,
                ),
            )


class BusinessDesk(Desk):
    business_mode = True

    def __init__(self, store: BusinessStore, bind_workflow: Binder, workflow_id: str) -> None:
        super().__init__(store, bind_workflow, workflow_id)
        self.business_store = store
        store.create_intents()

    def summaries(self, client: Client, principal: Identity) -> list[dict[str, Any]]:
        rows = super().summaries(client, principal)
        for row in rows:
            row["handoff"] = None
        return rows

    def view(self, client: Client, principal: Identity, row: sqlite3.Row) -> dict[str, Any]:
        result = super().view(client, principal, row)
        result["current"] = False
        if row["run_id"] is not None:
            case = FinanceClient(client).case(result["inputs"]["dossier"]["acr_id"])
            run = case["current_run"]
            result["current"] = (
                case["generation"] == result["inputs"]["generation"]
                and case["source_fresh"] is True
                and run is not None
                and run["run_id"] == row["run_id"]
            )
            claim, disposition = result["handoff"], case["current_disposition"]
            if claim is not None:
                self._verify_cached_claim(claim, result)
                claim["current"] = (
                    disposition is not None
                    and disposition["current"] is True
                    and all(
                        claim[key] == disposition[key]
                        for key in (
                            "generation",
                            "run_id",
                            "review_id",
                            "decision_id",
                            "packet_digest",
                            "result_digest",
                        )
                    )
                )
        return result

    def mutate(
        self,
        client: Client,
        principal: Identity,
        key: str,
        operation: Operation,
        target: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        require(principal, _PERMISSION[operation])
        row = self.business_store.prepare_business(principal, key, operation, target, payload)
        return self._dispatch(client, row)

    def replay_business(self, client: Client, principal: Identity, key: str) -> dict[str, Any]:
        row = self.business_store.business_intent(principal, key)
        require(principal, _PERMISSION[row["operation"]])
        return self._dispatch(client, row)

    def _dispatch(self, client: Client, row: sqlite3.Row) -> dict[str, Any]:
        target, key, operation = row["target"], row["request_key"], row["operation"]
        payload = json.loads(row["payload"])
        finance = FinanceClient(client)
        handoff = None
        try:
            if operation == "source_update":
                result = finance.update_case(
                    target,
                    payload["dossier"],
                    expected_generation=payload["expected_generation"],
                    request_key=key,
                    reason=payload.get("reason"),
                )
            elif operation == "assignment":
                result = finance.assign(
                    target,
                    payload["assignee"],
                    expected_generation=payload["expected_generation"],
                    request_key=key,
                )
            elif operation == "event":
                result = finance.append_event(target, payload, request_key=key)
            else:
                assert operation == "consume"
                result = finance.consume(target, request_key=key)
                handoff = {name: value for name, value in result.items() if name != "current"}
            self.business_store.business_outcome(row, "accepted", handoff=handoff)
        except StudioRequestError as error:
            raise self._record_failure(row, error) from None
        except (sqlite3.Error, DeskError):
            invalid = StudioRequestError(
                "Desk could not record the business acknowledgement.",
                code="invalid_response",
                outcome="unknown",
            )
            raise self._record_failure(row, invalid) from None
        return result

    def _record_failure(self, row: sqlite3.Row, error: StudioRequestError) -> StudioRequestError:
        state = _intent_state(error, row["state"])
        if state == "unknown" and error.outcome != "unknown":
            error = StudioRequestError(
                "The original business write remains unresolved.",
                code=error.code,
                outcome="unknown",
                status_code=error.status_code,
            )
        with suppress(sqlite3.Error):
            self.business_store.business_outcome(row, state, error=studio_error(error).payload)
        return error

    @staticmethod
    def _verify_cached_claim(claim: Any, assessment: dict[str, Any]) -> None:
        run, review, inputs = assessment["run"], assessment["review"], assessment["inputs"]
        if (
            not isinstance(claim, dict)
            or run["status"] != "completed"
            or run["result"] is None
            or review is None
            or review["status"] != "approved"
            or review["decision"] is None
        ):
            raise integrity()
        try:
            verified = Claim.model_validate({**claim, "current": False})
        except (ValueError, TypeError, RecursionError):
            raise integrity() from None
        expected = {
            "acr_id": inputs["dossier"]["acr_id"],
            "generation": inputs["generation"],
            "run_id": run["id"],
            "release_id": run["release_id"],
            "review_id": review["packet"]["id"],
            "decision_id": review["decision"]["id"],
            "packet_digest": review["packet_digest"],
            "result_digest": digest(run["result"]["fields"]),
        }
        if any(getattr(verified, key) != value for key, value in expected.items()):
            raise integrity()
