"""An application integration using only the packaged SDK and an injected transport."""

from typing import Any

from workflow_studio_sdk import Client
from workflow_studio_sdk.client import Transport


def create_review_packet(
    transport: Transport, release_id: str, supplier_id: str, request_key: str
) -> dict[str, Any]:
    client = Client(transport)
    run = client.start_run(
        release_id,
        {
            "supplier_id": supplier_id,
            "request": {"needed_by": "2027-02-01", "budget": "250.00"},
        },
        key=request_key,
    )
    if run.result is None:
        return {
            "run_id": run.id,
            "status": run.status,
            "reason": run.reason.code if run.reason else None,
        }
    receipt = client.get_evidence(run.id, run.result.receipt_id)
    return {
        "run_id": run.id,
        "status": run.status,
        "review": run.result.review,
        "packet": run.result.fields,
        "receipt_id": receipt.id,
        "digest": receipt.content_digest,
    }
