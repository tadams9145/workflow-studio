"""Check the generated Python invoice types and worker lock inside the SDK-only install."""

import json
import sys
from pathlib import Path
from typing import Literal, get_type_hints

import workflow_studio_sdk


def main():
    assert __debug__ and Path(workflow_studio_sdk.__file__).is_relative_to(sys.prefix)
    sys.path.insert(0, str(Path.cwd()))
    from worker import main as command
    from workflow import WorkflowInput, WorkflowOutput

    assert WorkflowInput.__required_keys__ == {"invoice_id"}
    assert get_type_hints(WorkflowInput) == {"invoice_id": str}
    fields = {
        "invoice_id": str,
        "po_id": str,
        "department": Literal["OPS", "LAB"],
        "invoice_unit_cents": int,
        "invoice_units": int,
        "po_unit_cents": int,
        "ordered_units": int,
        "receipt_id": str,
        "receipt_present": bool,
        "received_units": int,
        "finding": Literal[
            "exact_match",
            "within_tolerance",
            "price_variance",
            "excess_quantity",
            "missing_receipt",
        ],
        "route": Literal["standard_review", "return_to_preparer"],
    }
    assert get_type_hints(WorkflowOutput) == fields and WorkflowOutput.__required_keys__ == set(
        fields
    )
    try:
        print(json.dumps(command(["check-lock"])))
    except ValueError as error:
        assert str(error) == "The consumer lock does not match the supplied release contract."
        print("lock_mismatch", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
