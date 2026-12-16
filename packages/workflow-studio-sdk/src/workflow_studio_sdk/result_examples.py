"""Synthetic wire examples for generic releases. Never copy run, draft or case values."""

from typing import Any

from .contracts import FieldSpec, ValueSchema, check_payload, encoded


def _example(schema: ValueSchema, *, compact: bool) -> Any:
    if compact and schema.nullable:
        return None
    if schema.enum:
        # An enum must use a declared constant. Prefer a short portable literal.
        return min(schema.enum, key=lambda value: len(encoded(value).encode()))
    if schema.type == "object":
        return _fields(schema.properties, compact=compact)
    if schema.type == "array":
        assert schema.items is not None
        return [] if compact else [_example(schema.items, compact=False)]
    if schema.format == "date":
        return "2026-01-01"
    if schema.format == "decimal":
        return "0.0" if compact else "1.00"
    if schema.type == "string":
        return "" if compact else "synthetic"
    if schema.type == "boolean":
        return True
    return 1


def _fields(fields: list[FieldSpec], *, compact: bool) -> dict[str, Any]:
    return {
        field.name: _example(field, compact=compact)
        for field in fields
        if field.required or not compact
    }


def result_examples(published: dict[str, list[FieldSpec]]) -> dict[str, dict[str, Any]]:
    """Provide a checked example of result.fields per publish step, including aliases."""
    examples = {}
    for node, fields in published.items():
        values = _fields(fields, compact=False)
        try:
            check_payload(fields, values)
        except ValueError:
            # Nested optional fields or array items can exceed the wire byte limit.
            values = _fields(fields, compact=True)
            if not values:
                field = min(fields, key=lambda f: len(encoded(_example(f, compact=True))))
                values[field.name] = _example(field, compact=True)
            check_payload(fields, values)
        examples[node] = values
    return examples
