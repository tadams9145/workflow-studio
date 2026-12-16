"""Independent wire fixtures and expected outcomes for the fictional support policy."""

OUTPUTS = (
    {"name": "remaining_minutes", "type": "integer"},
    {"name": "queue", "type": "string"},
    {"name": "reason", "type": "string"},
)

# Expected columns are manually specified and independent of the expression builder.
SUPPORT_CASES = (
    (
        "age-zero",
        0,
        "standard",
        "normal",
        "standard",
        "within_target",
        60,
        "standard",
        "within_target",
        45,
    ),
    (
        "age-fifty",
        50,
        "standard",
        "normal",
        "standard",
        "within_target",
        10,
        "urgent",
        "target_elapsed",
        -5,
    ),
    (
        "age-fifty-nine",
        59,
        "standard",
        "normal",
        "standard",
        "within_target",
        1,
        "urgent",
        "target_elapsed",
        -14,
    ),
    (
        "age-sixty",
        60,
        "standard",
        "normal",
        "urgent",
        "target_elapsed",
        0,
        "urgent",
        "target_elapsed",
        -15,
    ),
    (
        "age-sixty-one",
        61,
        "standard",
        "normal",
        "urgent",
        "target_elapsed",
        -1,
        "urgent",
        "target_elapsed",
        -16,
    ),
    (
        "premium-normal",
        5,
        "premium",
        "normal",
        "urgent",
        "premium_tier",
        55,
        "urgent",
        "premium_tier",
        40,
    ),
    (
        "standard-critical",
        5,
        "standard",
        "critical",
        "urgent",
        "critical_severity",
        55,
        "urgent",
        "critical_severity",
        40,
    ),
    (
        "unknown-tier",
        5,
        "partner",
        "normal",
        "manual_review",
        "unknown_contract_tier",
        55,
        "manual_review",
        "unknown_contract_tier",
        40,
    ),
    (
        "null-tier",
        5,
        None,
        "normal",
        "needs_information",
        "missing_contract_tier",
        55,
        "needs_information",
        "missing_contract_tier",
        40,
    ),
)


def support_input(age, tier="standard", severity="normal"):
    return {"age_minutes": age, "contract_tier": tier, "severity": severity}


def result(queue, reason, remaining):
    return {"queue": queue, "reason": reason, "remaining_minutes": remaining}


class Expressions:
    def __init__(self):
        self.counter = 0

    def expression(self, op, **fields):
        self.counter += 1
        return {"id": f"expr-{self.counter}", "op": op, **fields}

    def ref(self, name):
        return self.expression("ref", name=name)

    def literal(self, value):
        kind = "integer" if isinstance(value, int) else "string"
        return self.expression("literal", type=kind, value=value)

    def apply(self, op, *args, **fields):
        return self.expression(op, args=list(args), **fields)


def base(id_, label, inputs, output_fields):
    return {
        "id": id_,
        "label": label,
        "description": "Fictional offline consumer qualification.",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": inputs,
        "output_fields": output_fields,
        "constraints": {},
        "derived": [],
        "table": None,
        "outputs": {},
        "cases": [],
    }


def support(version):
    x = Expressions()
    rule = base(
        "choose-support-queue",
        "Choose support queue",
        [
            {"name": "age_minutes", "type": "integer"},
            {"name": "severity", "type": "string", "enum": ["normal", "critical"]},
            {"name": "contract_tier", "type": "string", "nullable": True},
        ],
        list(OUTPUTS),
    )
    target = {1: 60, 2: 45}[version]
    rule["constraints"] = {"age_minutes": {"minimum": 0}}
    rule["derived"] = [
        {
            "id": "remaining",
            "name": "remaining_minutes",
            "expr": x.apply("sub", x.literal(target), x.ref("age_minutes")),
        }
    ]

    def tier():
        return x.ref("contract_tier")

    def known_tier():
        return x.apply("not", x.apply("is_null", tier()))

    def eq(name, value):
        return x.apply("eq", x.ref(name), x.literal(value))

    def targets(queue, reason):
        return {"queue": x.literal(queue), "reason": x.literal(reason)}

    def when(id_, predicate, queue, reason):
        return {"id": id_, "when": predicate, "outputs": targets(queue, reason)}

    def ordinary(op):
        return x.apply(
            "and",
            known_tier(),
            eq("contract_tier", "standard"),
            eq("severity", "normal"),
            x.apply(op, x.ref("remaining_minutes"), x.literal(0)),
        )

    rule["table"] = {
        "rows": [
            when(
                "missing-tier",
                x.apply("is_null", tier()),
                "needs_information",
                "missing_contract_tier",
            ),
            when(
                "critical",
                x.apply(
                    "and",
                    known_tier(),
                    x.apply("in", tier(), x.literal("standard"), x.literal("premium")),
                    eq("severity", "critical"),
                ),
                "urgent",
                "critical_severity",
            ),
            when(
                "premium",
                x.apply(
                    "and", known_tier(), eq("contract_tier", "premium"), eq("severity", "normal")
                ),
                "urgent",
                "premium_tier",
            ),
            when("elapsed", ordinary("le"), "urgent", "target_elapsed"),
            when("within", ordinary("gt"), "standard", "within_target"),
        ],
        "otherwise": targets("manual_review", "unknown_contract_tier"),
    }
    rule["outputs"] = {"remaining_minutes": x.ref("remaining_minutes")}
    for case, age, tier_name, severity, *expected in SUPPORT_CASES:
        start = (version - 1) * 3
        rule["cases"].append(
            {
                "id": case,
                "inputs": support_input(age, tier_name, severity),
                "expect": {"kind": "output", "outputs": result(*expected[start : start + 3])},
            }
        )
    rule["cases"].extend(
        [
            {
                "id": "negative-age",
                "inputs": support_input(-1),
                "expect": {
                    "kind": "input_error",
                    "code": "invalid_input",
                    "field": "age_minutes",
                },
            },
            {
                "id": "absent-tier",
                "inputs": {"age_minutes": 5, "severity": "normal"},
                "expect": {
                    "kind": "input_error",
                    "code": "missing_required",
                    "field": "contract_tier",
                },
            },
        ]
    )
    return rule


def division():
    x = Expressions()
    rule = base(
        "division-probe",
        "Division probe",
        [
            {"name": name, "type": "string", "format": "decimal"}
            for name in ("numerator", "denominator")
        ],
        [{"name": "quotient", "type": "string", "format": "decimal"}],
    )
    rule["outputs"] = {
        "quotient": {
            **x.apply(
                "div", x.ref("numerator"), x.ref("denominator"), scale=2, rounding="half_even"
            ),
            "id": "quotient",
        }
    }
    rule["cases"] = [
        {
            "id": "half",
            "inputs": {"numerator": "1.00", "denominator": "2.00"},
            "expect": {"kind": "output", "outputs": {"quotient": "0.50"}},
        },
        {
            "id": "zero",
            "inputs": {"numerator": "1.00", "denominator": "0.00"},
            "expect": {
                "kind": "evaluation_error",
                "code": "divide_by_zero",
                "clause_id": "quotient",
            },
        },
    ]
    return rule


def guarded_division():
    x = Expressions()
    rule = division()
    rule["id"] = "guarded-division"
    rule["label"] = "Guarded division"
    rule["output_fields"] = [
        {"name": "quotient", "type": "string", "format": "decimal", "nullable": True},
        {"name": "status", "type": "string"},
    ]

    def zero():
        return x.apply(
            "eq",
            x.ref("denominator"),
            x.expression(
                "literal",
                type="decimal",
                value="0.00",
            ),
        )

    calc = x.apply("div", x.ref("numerator"), x.ref("denominator"), scale=2, rounding="half_even")
    rule["outputs"] = {
        "quotient": x.apply("if", zero(), x.expression("literal", type="null", value=None), calc),
        "status": x.apply("if", zero(), x.literal("needs_information"), x.literal("calculated")),
    }
    rule["cases"][0]["expect"]["outputs"]["status"] = "calculated"
    rule["cases"][1]["expect"] = {
        "kind": "output",
        "outputs": {"quotient": None, "status": "needs_information"},
    }
    return rule


def workflow(name, frozen, *, review=False):
    rule = frozen["definition"]
    pin = {key: frozen[key] for key in ("id", "version", "digest")}
    bindings = {
        field["name"]: {"source": "calculate", "field": field["name"]}
        for field in rule["output_fields"]
    }
    nodes = [
        {
            "id": "calculate",
            "kind": "logic",
            "label": rule["label"],
            "logic": pin,
            "bindings": {
                field["name"]: {"source": "input", "field": field["name"]}
                for field in rule["inputs"]
            },
        }
    ]
    edges = [{"source": "calculate", "target": "publish"}]
    if review:
        nodes.append(
            {
                "id": "review",
                "kind": "review",
                "label": "Review proposal",
                "review": {},
                "bindings": bindings,
            }
        )
        edges = [
            {"source": "calculate", "target": "review"},
            {"source": "review", "target": "publish", "port": "approved"},
        ]
    nodes.append(
        {"id": "publish", "kind": "publish", "label": "Publish result", "bindings": bindings}
    )
    return {
        "id": name,
        "name": name.replace("-", " ").capitalize(),
        "schema_version": 4,
        "inputs": rule["inputs"],
        "example_input": rule["cases"][0]["inputs"],
        "nodes": nodes,
        "edges": edges,
        "logic_definitions": {pin["digest"]: frozen},
    }
