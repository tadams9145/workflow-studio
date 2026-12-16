"""Copy an approved supplier result once into a local application's SQLite inbox."""

from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from typing import Literal

from workflow_studio_sdk import Client
from workflow_studio_sdk.contracts import encoded

ReceiveOutcome = Literal[
    "pending",
    "returned",
    "blocked",
    "not_approved",
    "missing_documents",
    "recorded",
    "already_recorded",
]


def receive_approved(client: Client, inbox: Path, run_id: str) -> ReceiveOutcome:
    """Record an eligible approved result once and explain other run states."""
    run = client.get_run(run_id)
    if run.status == "rejected":
        return "returned"
    if run.status == "blocked":
        return "blocked"
    result = run.result
    if result is None:
        return "pending"
    if result.review != "approved":
        return "not_approved"
    contract = client.get_release_contract(run.release_id)
    material = contract.release.material
    if (
        contract.release.digest != run.release_digest
        or material.certified_type is None
        or material.certified_type.id != "supplier-onboarding"
    ):
        raise ValueError("This run is not from the supplier onboarding release.")
    if (
        result.fields.get("route") == "return_missing_documents"
        or result.fields.get("documents_complete") is not True
    ):
        return "missing_documents"
    with closing(connect(inbox)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS approved_suppliers ("
            "run_id TEXT PRIMARY KEY, receipt_id TEXT NOT NULL, fields TEXT NOT NULL)"
        )
        inserted = db.execute(
            "INSERT INTO approved_suppliers VALUES (?, ?, ?) ON CONFLICT(run_id) DO NOTHING",
            (run.id, result.receipt_id, encoded(result.fields)),
        )
        return "recorded" if inserted.rowcount == 1 else "already_recorded"
