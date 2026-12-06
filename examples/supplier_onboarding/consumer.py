"""Copy an approved supplier result once into a local application's SQLite inbox."""

from contextlib import closing
from pathlib import Path
from sqlite3 import connect

from eva_workflow_sdk import Client
from eva_workflow_sdk.contracts import encoded


def receive_approved(client: Client, inbox: Path, run_id: str) -> bool:
    """Return True only when this run's approved supplier result is first recorded."""
    run = client.get_run(run_id)
    result = run.result
    if run.status != "completed" or result is None or result.review != "approved":
        return False
    contract = client.get_release_contract(run.release_id)
    material = contract.release.material
    if (
        contract.release.digest != run.release_digest
        or material.certified_type is None
        or material.certified_type.id != "supplier-onboarding"
    ):
        raise ValueError("This run is not from the supplier onboarding release.")
    with closing(connect(inbox)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS approved_suppliers ("
            "run_id TEXT PRIMARY KEY, receipt_id TEXT NOT NULL, fields TEXT NOT NULL)"
        )
        inserted = db.execute(
            "INSERT INTO approved_suppliers VALUES (?, ?, ?) ON CONFLICT(run_id) DO NOTHING",
            (run.id, result.receipt_id, encoded(result.fields)),
        )
        return inserted.rowcount == 1
