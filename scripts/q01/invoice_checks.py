"""Independent invoice expectations and the complete redacted receipt."""

import hashlib
import re
from itertools import product

from .checks import Cell, canonical

TYPE = "invoice-discrepancy"
OUTCOMES = ("approved", "returned")


def cells():
    for profile, language in product(("local", "application"), ("python", "typescript")):
        yield Cell(TYPE, 1, (), language, profile)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def expected(cell, outcome):
    # Both inclusive price boundaries, a missing receipt and an excessive quantity.
    suffix, price, units, received, finding = {
        ("python", "approved"): (1, 1005, 10, 10, "within_tolerance"),
        ("typescript", "approved"): (2, 995, 10, 10, "within_tolerance"),
        ("python", "returned"): (7, 1020, 10, 0, "missing_receipt"),
        ("typescript", "returned"): (5, 1000, 11, 11, "excess_quantity"),
    }[cell.language, outcome]
    return {
        "invoice_id": f"INV-10{suffix}",
        "po_id": f"PO-2{suffix}",
        "department": "OPS",
        "invoice_unit_cents": price,
        "invoice_units": units,
        "po_unit_cents": 1000,
        "ordered_units": 10,
        "receipt_id": f"RC-7{suffix}" if received else "MISSING",
        "receipt_present": bool(received),
        "received_units": received,
        "finding": finding,
        "route": "standard_review" if outcome == "approved" else "return_to_preparer",
    }


def complete(rows):
    """Require every observation in each fresh workspace. Reject extra receipt content."""
    matrix = {cell.label: cell for cell in cells()}
    if sorted(row["cell"] for row in rows) != sorted(matrix):
        return False
    hashes = ("release_digest", "equivalent_digest", "project_sha256", "lock_sha256", "type_digest")
    for row in rows:
        cell = matrix[row["cell"]]
        digests = {name: row.get(name) for name in hashes}
        if any(
            not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value)
            for value in digests.values()
        ):
            return False
        # Identical material in separate workspaces has the same digest. Inside one
        # workspace the independent analyst and developer workflows have distinct IDs.
        if digests["release_digest"] == digests["equivalent_digest"]:
            return False
        required = {
            "cell": cell.label,
            **digests,
            "passed": True,
            "cases": 10,
            "lock_verified": True,
            "certification_verified": True,
            "other_department_denied": True,
            "invalid_quantity_refused": True,
            "worker_submissions": 2,
            "results": {
                outcome: {
                    "recovered_by_key": True,
                    "reviewed_fields_sha256": fingerprint(expected(cell, outcome)),
                    "effects": int(outcome == "approved"),
                    "revoked_access_denied": True,
                    "duplicate_refused": True,
                }
                for outcome in OUTCOMES
            },
        }
        if canonical(row) != canonical(required):
            return False
    # Each exported project and its lock bind a fresh release ID in that cell.
    return len({row["type_digest"] for row in rows}) == 1 and all(
        len({row[key] for row in rows}) == len(matrix) for key in ("project_sha256", "lock_sha256")
    )
