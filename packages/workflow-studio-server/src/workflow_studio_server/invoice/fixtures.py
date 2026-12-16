"""Fictional single-line USD documents. No connection to a purchasing or payment system."""

from typing import Any

from workflow_studio_sdk.contracts import FieldSpec, FixtureCase, Operation

DEPARTMENTS = ("OPS", "LAB")
# Invoice suffix, department, purchase order, billed units, unit price in US cents.
_INVOICES = (
    ("100", "OPS", "PO-20", 10, 1000),
    ("101", "OPS", "PO-21", 10, 1005),
    ("102", "OPS", "PO-22", 10, 995),
    ("103", "OPS", "PO-23", 10, 1006),
    ("104", "OPS", "PO-24", 10, 994),
    ("105", "OPS", "PO-25", 11, 1000),
    ("106", "OPS", "PO-26", 10, 1000),
    ("107", "OPS", "PO-27", 10, 1020),
    ("108", "LAB", "PO-28", 10, 1000),
    ("109", "OPS", "PO-29", 10, 1004),
)
# PO, units ordered, unit price in US cents, receipt, units received. Missing is
# a confirmed absence on the synthetic ledger. An unavailable read is still a failure.
_ORDERS = (
    ("PO-20", 10, 1000, "RC-70", 10),
    ("PO-21", 10, 1000, "RC-71", 10),
    ("PO-22", 10, 1000, "RC-72", 10),
    ("PO-23", 10, 1000, "RC-73", 10),
    ("PO-24", 10, 1000, "RC-74", 10),
    ("PO-25", 10, 1000, "RC-75", 11),
    ("PO-26", 10, 1000, "RC-76", 9),
    ("PO-27", 10, 1000, None, 0),
    ("PO-28", 10, 1000, "RC-78", 10),
    ("PO-29", 10, 1000, "RC-79", 10),
)


def _read(
    name: str, label: str, key: str, outputs: list[FieldSpec], rows: dict[str, dict[str, Any]]
) -> Operation:
    first = next(iter(rows))
    return Operation(
        schema_version=2,
        id=f"invoice-discrepancy.{name}.v1",
        label=label,
        description="Synthetic three-way match. Read one fictional document in USD cents.",
        connection="synthetic-fixture",
        inputs=[FieldSpec(name=key)],
        outputs=outputs,
        example_input={key: first},
        fixture_response=rows[first],
        fixture_cases=[
            FixtureCase(inputs={key: value}, response=row) for value, row in rows.items()
        ],
    )


INVOICE = _read(
    "invoice",
    "Read the synthetic invoice",
    "invoice_id",
    [
        FieldSpec(name="po_id"),
        FieldSpec(name="department", enum=list(DEPARTMENTS)),
        FieldSpec(name="invoice_units", type="integer"),
        FieldSpec(name="invoice_unit_cents", type="integer"),
    ],
    {
        f"INV-{number}": dict(
            po_id=po, department=dept, invoice_units=units, invoice_unit_cents=price
        )
        for number, dept, po, units, price in _INVOICES
    },
)
ORDER = _read(
    "order",
    "Read the synthetic purchase order",
    "po_id",
    [
        FieldSpec(name="ordered_units", type="integer"),
        FieldSpec(name="po_unit_cents", type="integer"),
    ],
    {po: dict(ordered_units=units, po_unit_cents=price) for po, units, price, _, _ in _ORDERS},
)
RECEIPT = _read(
    "receipt",
    "Check the synthetic goods receipt",
    "po_id",
    [
        FieldSpec(name="receipt_present", type="boolean"),
        FieldSpec(name="receipt_id"),
        FieldSpec(name="received_units", type="integer"),
    ],
    {
        po: dict(
            receipt_present=receipt is not None,
            receipt_id=receipt or "MISSING",
            received_units=units,
        )
        for po, _, _, receipt, units in _ORDERS
    },
)
