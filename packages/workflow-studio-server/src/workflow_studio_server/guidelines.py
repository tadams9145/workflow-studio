"""Compile bounded pricing guideline CSV into the existing frozen rule format."""

import csv
import io
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError
from workflow_studio_sdk.contracts import ValueSchema, check_value
from workflow_studio_sdk.logic_contract import FrozenLogic, LogicPin

from . import logic_engine
from .contracts import Denied, Wire, digest

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

COLUMNS = ("rule_id", "left", "operator", "right", "route", "finding")
TABLE = "pricing_guidelines"
ROUTES = ("standard-review", "senior-review", "return-to-preparer")
MAX_BYTES = 16 * 1024
MAX_ROWS = 40
NAME = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
TEXT = {
    "currency": re.compile(r"[A-Z]{3}"),
    "change_type": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"),
    "price_status": re.compile(r"value|pending|non_numeric"),
}
MEMBERSHIP = {"in", "not_in"}
MAX_CHOICES = 8

# The CSV can select these facts, but cannot change their type or trusted origin.
FACTS = {
    "requested_price": ("decimal", "source"),
    "current_price": ("decimal", "source"),
    "floor_price": ("decimal", "source"),
    "machine_price": ("decimal", "source"),
    "machine_rate": ("decimal", "source"),
    "end_date_changed": ("boolean", "source"),
    "raiser_authorized": ("boolean", "source"),
    "required_document_present": ("boolean", "source"),
    "submitted_price": ("decimal", "request"),
    "document_price": ("decimal", "ai_proposed"),
    "requested_currency": ("currency", "source"),
    "document_currency": ("currency", "ai_proposed"),
    "change_type": ("change_type", "source"),
    "document_price_status": ("price_status", "ai_proposed"),
}


class Preview(Wire):
    label: Annotated[str, Field(min_length=1, max_length=60)]
    revision: Annotated[int, Field(ge=0)] = 0
    source: Annotated[str, Field(max_length=MAX_BYTES)] | None = None
    sample: Literal["baseline", "revised"] | None = None


class PreviewResult(Wire):
    definition: dict[str, Any]


def _invalid(message: str) -> Denied:
    return Denied("invalid_guideline_csv", message)


def _right_fact(row: Mapping[str, str]) -> str | None:
    right = row["right"]
    return right if row["operator"] not in MEMBERSHIP and right in FACTS else None


def rule_class(row: Mapping[str, str]) -> Literal["source", "ai-assisted"]:
    """Classify a validated row by the origins it can read."""
    right = _right_fact(row)
    inputs = (row["left"], right) if right else (row["left"],)
    return "ai-assisted" if any(FACTS[name][1] == "ai_proposed" for name in inputs) else "source"


def _valid_fact(kind: str, value: Any) -> bool:
    if kind in TEXT:
        return isinstance(value, str) and TEXT[kind].fullmatch(value) is not None
    try:
        schema = ValueSchema(type="boolean") if kind == "boolean" else ValueSchema(format="decimal")
        check_value(schema, value)
    except (TypeError, ValueError):
        return False
    return True


def _check_row(row: dict[str, str], number: int) -> None:
    rule_id, left, operator, right, route, finding = (row[column] for column in COLUMNS)
    if not NAME.fullmatch(rule_id) or rule_id == "otherwise":
        raise _invalid(f"Row {number} needs a valid rule ID.")
    if not finding or len(finding) > 200 or any(ord(character) < 32 for character in finding):
        raise _invalid(f"Row {number} needs a single-line finding of up to 200 characters.")
    if route not in ROUTES:
        raise _invalid(f"Row {number} needs a supported review route.")
    if left not in FACTS:
        raise _invalid(f"Row {number} names an unknown left input.")
    kind, _ = FACTS[left]
    if operator in MEMBERSHIP and kind in TEXT:
        choices = right.split("|")
        if (
            len(choices) > MAX_CHOICES
            or len(set(choices)) != len(choices)
            or not all(_valid_fact(kind, value) for value in choices)
        ):
            raise _invalid(
                f"Row {number} needs up to {MAX_CHOICES} distinct compatible values separated by |."
            )
        return
    if operator not in (
        ("eq", "ne", "lt", "le", "gt", "ge") if kind == "decimal" else ("eq", "ne")
    ):
        raise _invalid(f"Row {number} needs an operator compatible with its inputs.")
    if _right_fact(row):
        if FACTS[right][0] != kind:
            raise _invalid(f"Row {number} compares inputs of different types.")
        return
    literal = right == "TRUE" if kind == "boolean" and right in {"TRUE", "FALSE"} else right
    if _valid_fact(kind, literal):
        return
    raise _invalid(f"Row {number} needs a compatible right input or literal.")


def parse(source: str) -> list[dict[str, str]]:
    """Read one CSV table. The accepted cells are data, never expressions."""
    try:
        length = len(source.encode("utf-8"))
    except UnicodeEncodeError:
        raise _invalid("Use UTF-8 text for a guideline CSV.") from None
    if not 0 < length <= MAX_BYTES or "\0" in source:
        raise _invalid("Use a nonempty UTF-8 CSV of at most 16 KiB.")
    reader = csv.reader(io.StringIO(source.removeprefix("\ufeff"), newline=""), strict=True)
    parsed: list[dict[str, str]] = []
    seen = set()
    try:
        if tuple(next(reader, [])) != COLUMNS:
            raise _invalid("Use the required guideline CSV header in the documented order.")
        for cells in reader:
            if not cells:
                continue
            number = reader.line_num
            if len(cells) != len(COLUMNS) or len(parsed) >= MAX_ROWS:
                raise _invalid(f"Use six cells per row and at most {MAX_ROWS} guideline rows.")
            row = dict(zip(COLUMNS, (cell.strip() for cell in cells), strict=True))
            _check_row(row, number)
            if row["rule_id"] in seen:
                raise _invalid(f"Row {number} repeats a rule ID.")
            seen.add(row["rule_id"])
            parsed.append(row)
    except csv.Error:
        raise _invalid("The guideline CSV has invalid quoting.") from None
    if not parsed:
        raise _invalid("Include at least one guideline row.")
    return sorted(parsed, key=lambda row: row["rule_id"])


def _literal(identity: str, kind: str, value: str | bool) -> dict[str, Any]:
    return {"id": identity, "op": "literal", "type": kind, "value": value}


def _ref(identity: str, name: str) -> dict[str, str]:
    return {"id": identity, "op": "ref", "name": name}


def _result(prefix: str, matched: dict[str, Any], route: str) -> dict[str, Any]:
    return {"matched": matched, "route": _literal(f"{prefix}-route", "string", route)}


def _text_comparison(prefix: str, row: dict[str, str]) -> dict[str, Any]:
    """Give optional inputs a presence guard so retained examples still work."""
    operator = row["operator"]
    fields = ["left_text"]
    args: list[dict[str, Any]] = [_ref(f"{prefix}-text-left", "left_text")]
    if _right_fact(row):
        fields.append("right_text")
        args.append(_ref(f"{prefix}-text-right", "right_text"))
    else:
        values = row["right"].split("|") if operator in MEMBERSHIP else [row["right"]]
        args.extend(
            _literal(f"{prefix}-value-{i}", "string", value) for i, value in enumerate(values)
        )
    comparison = {
        "id": f"{prefix}-compare-text",
        "op": "in" if operator in MEMBERSHIP else operator,
        "args": args,
    }
    if operator == "not_in":
        comparison = {"id": f"{prefix}-not-in", "op": "not", "args": [comparison]}
    guards = [
        {
            "id": f"{prefix}-present-{name}",
            "op": "not",
            "args": [
                {
                    "id": f"{prefix}-missing-{name}",
                    "op": "missing",
                    "args": [_ref(f"{prefix}-checked-{name}", name)],
                }
            ],
        }
        for name in fields
    ]
    return {"id": f"{prefix}-compare-present", "op": "and", "args": [*guards, comparison]}


def _decision(index: int, row: dict[str, str]) -> dict[str, Any]:
    prefix = f"guideline-{index}"
    kind, _ = FACTS[row["left"]]
    selector = {
        "id": f"{prefix}-select",
        "op": "eq",
        "args": [
            _ref(f"{prefix}-id", "rule_id"),
            _literal(f"{prefix}-key", "string", row["rule_id"]),
        ],
    }
    is_boolean = kind == "boolean"
    left = "left_flag" if is_boolean else "left_price"
    right = "right_flag" if is_boolean else "right_price"

    def compare(output: str) -> dict[str, Any]:
        if kind in TEXT:
            return _text_comparison(f"{prefix}-{output}", row)
        return {
            "id": f"{prefix}-compare-{output}",
            "op": row["operator"],
            "args": [
                _ref(f"{prefix}-left-{output}", left),
                _ref(f"{prefix}-right-{output}", right),
            ],
        }

    return {
        "id": row["rule_id"],
        "when": selector,
        "outputs": {
            "matched": compare("match"),
            "route": {
                "id": f"{prefix}-route",
                "op": "if",
                "args": [
                    compare("route"),
                    _literal(f"{prefix}-finding-route", "string", row["route"]),
                    _literal(f"{prefix}-clear-route", "string", ROUTES[0]),
                ],
            },
        },
    }


def _definition(
    logic_id: str, label: str, description: str, rules: list[dict[str, str]], cases: list[Any]
) -> dict[str, Any]:
    inputs: list[dict[str, Any]] = [
        {"name": "rule_id", "type": "string"},
        {"name": "left_price", "type": "string", "format": "decimal"},
        {"name": "right_price", "type": "string", "format": "decimal"},
        {"name": "left_flag", "type": "boolean"},
        {"name": "right_flag", "type": "boolean"},
    ]
    if any(FACTS[row["left"]][0] in TEXT for row in rules):
        inputs.extend(
            {"name": name, "type": "string", "required": False}
            for name in ("left_text", "right_text")
        )
    return {
        "id": logic_id,
        "label": label,
        "description": description,
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": inputs,
        "output_fields": [
            {"name": "matched", "type": "boolean"},
            {"name": "route", "type": "string"},
        ],
        "constraints": {},
        "derived": [],
        "outputs": {},
        "table": {
            "rows": [_decision(index, row) for index, row in enumerate(rules)],
            "otherwise": _result("other", _literal("other-match", "boolean", False), ROUTES[0]),
        },
        "references": {
            TABLE: {
                "version": 1,
                "key": "rule_id",
                "fields": [{"name": column, "type": "string"} for column in COLUMNS],
                "rows": rules,
            }
        },
        "cases": cases,
    }


def rows(definition: dict[str, Any]) -> list[dict[str, str]]:
    """Read only canonical tables so editing general logic cannot change a table's behavior."""
    try:
        rules: list[dict[str, str]] = definition["references"][TABLE]["rows"]
        if not 0 < len(rules) <= MAX_ROWS:
            raise ValueError
        for index, row in enumerate(rules, 2):
            _check_row(row, index)
        ids = [row["rule_id"] for row in rules]
        if sorted(set(ids)) != ids:
            raise ValueError
        expected = _definition(
            definition["id"],
            definition["label"],
            definition["description"],
            rules,
            definition["cases"],
        )
        if definition != expected:
            raise ValueError
    except (KeyError, TypeError, ValueError, Denied):
        raise Denied(
            "invalid_guideline_table", "Rebuild the guideline table from its CSV."
        ) from None
    return rules


def preview(
    service: "WorkflowRuntime", team: str, actor: str, logic_id: str, body: Preview
) -> PreviewResult:
    from . import custom_logic

    custom_logic.authorize_rule_author(service, team, actor)
    label = body.label.strip()
    if not label or (body.source is None) == (body.sample is None):
        raise _invalid("Provide a rule name and one CSV table.")
    previous = None
    if body.revision:
        previous = custom_logic.draft(service, team, actor, logic_id)
        if previous["revision"] != body.revision:
            raise Denied("draft_conflict", "This logic draft has a newer revision.", 409)
        rows(previous["definition"])
    source = body.source if body.source is not None else synthetic_csv(body.sample)
    cases = (
        previous["definition"]["cases"] if previous else _synthetic_cases() if body.sample else []
    )
    description = "Synthetic pricing guideline table" if body.sample else "Pricing guideline table"
    if previous:
        description = previous["definition"]["description"]
    definition = _definition(logic_id, label, description, parse(source), cases)
    if logic_engine.validate_definition(definition):
        raise _invalid("The guideline exceeds the bounded rule format. Reduce rows or list values.")
    return PreviewResult(definition=definition)


def _facts(
    row: Mapping[str, str], channels: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    left, right = row["left"], row["right"]
    kind, origin = FACTS[left]
    actual = channels[origin].get(left)
    if not _valid_fact(kind, actual):
        return None
    right_fact = _right_fact(row)
    inputs = _inputs(row["rule_id"])
    if kind in TEXT:
        inputs["left_text"] = actual
        if right_fact:
            expected = channels[FACTS[right_fact][1]].get(right_fact)
            if not _valid_fact(kind, expected):
                return None
            inputs["right_text"] = expected
        return inputs
    expected = (
        channels[FACTS[right_fact][1]].get(right_fact)
        if right_fact
        else (right == "TRUE" if kind == "boolean" else right)
    )
    if not _valid_fact(kind, expected):
        return None
    suffix = "flag" if kind == "boolean" else "price"
    inputs[f"left_{suffix}"] = actual
    inputs[f"right_{suffix}"] = expected
    return inputs


def _load_table(
    service: "WorkflowRuntime", team: str, actor: str, pin: LogicPin, workflow_id: str | None
) -> "_ApprovedTable":
    from . import custom_logic

    with service.lock:
        frozen = custom_logic.version(
            service, team, actor, pin.id, pin.version, workflow_id=workflow_id
        )
        approval = custom_logic.approval_status(service, team, actor, pin.id, pin.version)
        if approval.status != "approved" or approval.digest != pin.digest:
            raise Denied("rule_unapproved", "The guideline version is not approved.", 409)
    try:
        exact = FrozenLogic.model_validate(frozen)
    except ValidationError:
        raise Denied("logic_integrity", "The guideline version failed verification.", 409) from None
    if (exact.id, exact.version, exact.digest) != (pin.id, pin.version, pin.digest):
        raise Denied("logic_integrity", "The guideline version failed verification.", 409)
    return _ApprovedTable(exact)


class _ApprovedTable:
    """A runtime snapshot for one run, obtained through the approved table loader."""

    def __init__(self, frozen: FrozenLogic) -> None:
        self._logic_id = frozen.id
        self._version = frozen.version
        self._rows: tuple[Mapping[str, str], ...] = tuple(
            MappingProxyType(row) for row in rows(frozen.definition)
        )
        self._program = logic_engine.Program(frozen.definition)

    @property
    def rows(self) -> tuple[Mapping[str, str], ...]:
        return self._rows

    def evaluate(
        self,
        *,
        source: Mapping[str, Any],
        request: Mapping[str, Any] | None = None,
        ai_proposed: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        findings: list[dict[str, Any]] = []
        unverified: list[str] = []
        channels = {"source": source, "request": request or {}, "ai_proposed": ai_proposed or {}}
        for row in self.rows:
            inputs = _facts(row, channels)
            classification = rule_class(row)
            if inputs is None:
                unverified.append(row["rule_id"])
                continue
            evaluated = logic_engine.Evaluation(self._program).evaluate(inputs)
            if evaluated["kind"] != "output":
                raise Denied("logic_integrity", "The guideline check could not be evaluated.", 409)
            result = evaluated["outputs"]
            if result["matched"]:
                findings.append(
                    {
                        "rule_id": row["rule_id"],
                        "logic_id": self._logic_id,
                        "version": self._version,
                        "route": result["route"],
                        "finding": row["finding"],
                        "classification": classification,
                    }
                )
            elif classification == "ai-assisted":
                unverified.append(row["rule_id"])
        return {
            "findings": findings,
            "unverified": unverified,
            "route": max((f["route"] for f in findings), key=ROUTES.index, default=ROUTES[0]),
        }


def load_approved_table(
    service: "WorkflowRuntime", team: str, actor: str, pin: LogicPin, *, workflow_id: str
) -> _ApprovedTable:
    """Load the exact approved rule pinned by the caller's verified workflow or release."""
    if not isinstance(workflow_id, str) or not NAME.fullmatch(workflow_id):
        raise Denied(
            "logic_scope", "An exact workflow is required to load its guideline table.", 403
        )
    return _load_table(service, team, actor, pin, workflow_id)


def evaluate(
    service: "WorkflowRuntime",
    team: str,
    actor: str,
    pin: LogicPin,
    *,
    source: Mapping[str, Any],
    request: Mapping[str, Any] | None = None,
    ai_proposed: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one line of an approved rule in the actor's workspace."""
    table = _load_table(service, team, actor, pin, None)
    return table.evaluate(source=source, request=request, ai_proposed=ai_proposed)


_SYNTHETIC_BASELINE = """rule_id,left,operator,right,route,finding
price.below-floor,requested_price,lt,floor_price,senior-review,Requested price is below the floor.
price.decrease,requested_price,lt,current_price,senior-review,Requested price is below the current price.
machine.below-rate,machine_price,lt,machine_rate,senior-review,Machine price is below its rate.
price.zero,requested_price,eq,0.00,senior-review,Requested price is zero.
line.end-date,end_date_changed,eq,TRUE,senior-review,The request changes the end date.
raiser.not-authorised,raiser_authorized,eq,FALSE,return-to-preparer,The person who raised this request is not authorized.
document.missing,required_document_present,eq,FALSE,return-to-preparer,A required attachment is missing.
document.price-differs,document_price,ne,requested_price,return-to-preparer,AI-proposed document price differs from the source request.
"""


def synthetic_csv(sample: Literal["baseline", "revised"] | None = "baseline") -> str:
    if sample == "revised":
        return _SYNTHETIC_BASELINE.replace(
            "The request changes the end date.", "The requested end date needs senior review."
        )
    return _SYNTHETIC_BASELINE


def _inputs(rule_id: str) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "left_price": "0.00",
        "right_price": "0.00",
        "left_flag": False,
        "right_flag": False,
    }


def _synthetic_cases() -> list[dict[str, Any]]:
    # Expected routes and matches are written independently of the imported program.
    return [
        {
            "id": f"example-{rule_id}{'' if matched else '-clear'}",
            "inputs": {**_inputs(rule_id), **values},
            "expect": {"kind": "output", "outputs": {"matched": matched, "route": route}},
        }
        for rule_id, values, matched, route in (
            (
                "price.below-floor",
                {"left_price": "4.00", "right_price": "5.00"},
                True,
                "senior-review",
            ),
            (
                "price.decrease",
                {"left_price": "4.00", "right_price": "5.00"},
                True,
                "senior-review",
            ),
            (
                "machine.below-rate",
                {"left_price": "3.00", "right_price": "4.00"},
                True,
                "senior-review",
            ),
            ("price.zero", {}, True, "senior-review"),
            ("line.end-date", {"left_flag": True, "right_flag": True}, True, "senior-review"),
            ("raiser.not-authorised", {}, True, "return-to-preparer"),
            ("document.missing", {}, True, "return-to-preparer"),
            (
                "document.price-differs",
                {"left_price": "4.00", "right_price": "5.00"},
                True,
                "return-to-preparer",
            ),
            ("line.end-date", {"right_flag": True}, False, "standard-review"),
            ("no-matching-rule", {}, False, "standard-review"),
        )
    ]


def synthetic_version() -> FrozenLogic:
    """A synthetic initial pin for the pricing v2 type pack to register and approve."""
    definition = _definition(
        "synthetic-pricing-guidelines",
        "Synthetic pricing guidelines",
        "Synthetic pricing guideline table",
        parse(synthetic_csv()),
        _synthetic_cases(),
    )
    return FrozenLogic(
        id=definition["id"], version=1, digest=digest(definition), definition=definition
    )
