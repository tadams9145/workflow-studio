"""Fictional collection definitions and a shared reviewed procurement workflow."""


def _field(name, kind, **attributes):
    return {"name": name, "type": kind, **attributes}


def _array(name, item):
    return _field(name, "array", items=item)


def _ref(clause_id, name):
    return {"id": clause_id, "op": "ref", "name": name}


def _literal(clause_id, kind, value):
    return {"id": clause_id, "op": "literal", "type": kind, "value": value}


def _op(clause_id, op, *args, **attributes):
    return {"id": clause_id, "op": op, "args": list(args), **attributes}


def _definition(identifier, label, description, inputs, output_fields, outputs, cases, **extra):
    return {
        "id": identifier,
        "label": label,
        "description": description,
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": inputs,
        "output_fields": output_fields,
        "constraints": {},
        "derived": [],
        "table": None,
        "outputs": outputs,
        "cases": cases,
        **extra,
    }


def _example(identifier, inputs, **outputs):
    return {"id": identifier, "inputs": inputs, "expect": {"kind": "output", "outputs": outputs}}


def procurement_definition():
    """Round each source line and total those rounded amounts by currency."""
    line = {
        "type": "object",
        "properties": [
            _field("line_id", "string"),
            _field("currency", "string"),
            _field("amount", "string", format="decimal"),
        ],
    }
    total = {
        "type": "object",
        "properties": [
            _field("currency", "string"),
            _field("amount", "string", format="decimal"),
        ],
    }
    amount = _op("source-amount", "field", _ref("amount-line", "line"), field="amount")
    rounded = _op("round-line", "round", amount, scale=2, rounding="half_even")
    replace = _op(
        "write-line-amount", "set_field", _ref("copy-line", "line"), rounded, field="amount"
    )
    mapped = _op("round-lines", "map", _ref("source-lines", "lines"), replace, field="line")
    grouped = _op(
        "group-currencies",
        "group_sum",
        _ref("group-lines", "rounded_lines"),
        field="currency",
        value_field="amount",
    )
    sources = {
        "lines": [
            {"line_id": "p1", "currency": "GBP", "amount": "1.005"},
            {"line_id": "p2", "currency": "USD", "amount": "2.355"},
            {"line_id": "p3", "currency": "GBP", "amount": "1.005"},
        ]
    }
    return _definition(
        "procurement-line-totals",
        "Round procurement lines and total by currency",
        "Synthetic independent line rounding before currency totals.",
        [_array("lines", line)],
        [_array("rounded", line), _array("totals", total)],
        {"rounded": _ref("return-lines", "rounded_lines"), "totals": grouped},
        [
            _example(
                "mixed-currency",
                sources,
                rounded=[
                    {"line_id": "p1", "currency": "GBP", "amount": "1.00"},
                    {"line_id": "p2", "currency": "USD", "amount": "2.36"},
                    {"line_id": "p3", "currency": "GBP", "amount": "1.00"},
                ],
                totals=[
                    {"currency": "GBP", "amount": "2.0"},
                    {"currency": "USD", "amount": "2.36"},
                ],
            ),
            _example("empty-lines", {"lines": []}, rounded=[], totals=[]),
        ],
        derived=[{"id": "rounded-list", "name": "rounded_lines", "expr": mapped}],
    )


def completeness_definition():
    """Check structured metadata against a pinned list of required document IDs."""
    attachment = {
        "type": "object",
        "properties": [
            _field("document_id", "string"),
            _field("filename", "string"),
        ],
    }
    requirements = {
        "version": 1,
        "key": "packet_type",
        "fields": [_field("packet_type", "string"), _array("required_ids", {"type": "string"})],
        "rows": [
            {"packet_type": "inspection", "required_ids": ["site-map", "signoff", "photo"]},
            {"packet_type": "followup", "required_ids": ["signoff"]},
        ],
    }
    lookup = _op(
        "packet-requirements", "lookup", _ref("packet-input", "packet_type"), table="requirements"
    )
    required = _op("required-ids", "field", lookup, field="required_ids")
    missing = _op(
        "compare-attachments",
        "missing_ids",
        required,
        _ref("actual-attachments", "attachments"),
        field="document_id",
    )
    units = _op(
        "one-per-missing-id",
        "map",
        _ref("count-missing", "missing_ids"),
        _literal("one-id", "integer", 1),
        field="each_id",
    )
    count = _op("count-missing-ids", "sum", units)
    reason = _op(
        "legible-reason",
        "if",
        _op("any-missing", "gt", count, _literal("no-missing", "integer", 0)),
        _literal("incomplete", "string", "required_documents_missing"),
        _literal("complete", "string", "all_required_documents_present"),
    )
    return _definition(
        "inspection-document-completeness",
        "Check inspection document completeness",
        "Synthetic required-document checks based on attachment metadata.",
        [_field("packet_type", "string"), _array("attachments", attachment)],
        [_array("missing", {"type": "string"}), _field("reason", "string")],
        {"missing": _ref("return-missing", "missing_ids"), "reason": reason},
        [
            _example(
                "inspection-needs-two",
                {
                    "packet_type": "inspection",
                    "attachments": [
                        {"document_id": "signoff", "filename": "decision.pdf"},
                        {"document_id": "other", "filename": "cover.pdf"},
                    ],
                },
                missing=["site-map", "photo"],
                reason="required_documents_missing",
            ),
            _example(
                "followup-complete",
                {
                    "packet_type": "followup",
                    "attachments": [
                        {"document_id": "signoff", "filename": "signed.pdf"},
                    ],
                },
                missing=[],
                reason="all_required_documents_present",
            ),
            {
                "id": "unknown-packet",
                "inputs": {"packet_type": "unknown", "attachments": []},
                "expect": {
                    "kind": "evaluation_error",
                    "code": "missing_lookup",
                    "clause_id": "packet-requirements",
                },
            },
        ],
        derived=[{"id": "missing-list", "name": "missing_ids", "expr": missing}],
        references={"requirements": requirements},
    )


def _bindings(fields, source):
    return {field["name"]: {"source": source, "field": field["name"]} for field in fields}


def _workflow(identifier, step, rule, material, *, review=False):
    output = _bindings(rule["output_fields"], step["id"])
    nodes = [step]
    edges = [{"source": step["id"], "target": "publish"}]
    if review:
        nodes.append(
            {
                "id": "review",
                "kind": "review",
                "label": "Approve exact totals",
                "review": {},
                "bindings": output,
            }
        )
        edges = [
            {"source": step["id"], "target": "review"},
            {"source": "review", "target": "publish", "port": "approved"},
        ]
    nodes.append(
        {"id": "publish", "kind": "publish", "label": "Publish totals", "bindings": output}
    )
    return {
        "id": identifier,
        "name": identifier.replace("-", " ").capitalize(),
        "schema_version": 4,
        "logic_definitions": {},
        "inputs": rule["inputs"],
        "example_input": rule["cases"][0]["inputs"],
        "nodes": nodes,
        "edges": edges,
        **material,
    }


def procurement_workflow(frozen, identifier="review-procurement-totals"):
    rule = frozen["definition"]
    pin = {key: frozen[key] for key in ("id", "version", "digest")}
    step = {
        "id": "calculate",
        "kind": "logic",
        "label": "Calculate procurement totals",
        "logic": pin,
        "bindings": _bindings(rule["inputs"], "input"),
    }
    return _workflow(
        identifier, step, rule, {"logic_definitions": {pin["digest"]: frozen}}, review=True
    )
