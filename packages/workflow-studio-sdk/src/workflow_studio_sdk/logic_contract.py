"""Runtime-independent wire validation for frozen custom logic definitions."""

import math
import re
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

if TYPE_CHECKING:
    from .contracts import FieldSpec

LOGIC_DEFINITION_MAX_BYTES = 256 * 1024
LOGIC_BATCH_MAX_BYTES = 1024 * 1024
LOGIC_ARTIFACT_MAX_BYTES = 8 * 1024 * 1024
LOGIC_MANIFEST_MAX_BYTES = 256 * 1024
LOGIC_PAYLOAD_MAX_BYTES = 16000

LogicDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
LogicName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
ReleaseNumber = Annotated[int, Field(ge=1, le=2**53 - 1)]
LanguageVersion = Annotated[str, Field(pattern=r"^workflow-studio\.logic/[1-9][0-9]{0,8}$")]
EvaluatorVersion = Annotated[str, Field(pattern=r"^workflow-studio\.eval/[1-9][0-9]{0,8}$")]
ProfileVersion = Annotated[str, Field(pattern=r"^bounded/[1-9][0-9]{0,8}$")]

_NAME = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_RESERVED = {"__proto__", "prototype", "constructor"}


class DuplicateReferenceKey(ValueError):
    def __init__(self, table: str) -> None:
        self.table = table
        super().__init__("Reference keys must be unique.")


def _name(value: Any) -> bool:
    return type(value) is str and _NAME.fullmatch(value) is not None


def _object(value: Any, required: set[str], optional: tuple[str, ...] = ()) -> dict[str, Any]:
    if type(value) is not dict or not required <= value.keys() <= required.union(optional):
        raise ValueError("Unexpected or missing logic fields.")
    return value


def _array(value: Any, maximum: int) -> list[Any]:
    if type(value) is not list or len(value) > maximum:
        raise ValueError("Invalid logic collection.")
    return value


def _identity(item: dict[str, Any], seen: set[str]) -> None:
    identity = item["id"]
    if not _name(identity) or identity in seen:
        raise ValueError("Logic IDs must be valid and unique within their namespace.")
    seen.add(identity)


def _json(value: Any, depth: int = 0) -> None:
    if depth > 64:
        raise ValueError("Logic JSON is nested too deeply.")
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str or key in _RESERVED:
                raise ValueError("Invalid logic JSON key.")
            key.encode("utf-8")
            _json(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _json(child, depth + 1)
    elif type(value) is str:
        value.encode("utf-8")
    elif value is None or type(value) is bool:
        pass
    elif type(value) is int:
        if abs(value) > 2**53 - 1:
            raise ValueError("Number is outside the portable JSON range.")
    elif type(value) is not float or not math.isfinite(value) or abs(value) > 2**53 - 1:
        raise ValueError("Expected plain finite logic JSON.")


def _limit(value: Any, maximum: int) -> None:
    from .contracts import encoded

    if len(encoded(value).encode()) > maximum:
        raise ValueError("Logic JSON exceeds its canonical size limit.")


def logic_fields(
    definition: dict[str, Any], direction: Literal["inputs", "outputs"]
) -> list["FieldSpec"]:
    """Read executable input or output schemas without transforming the definition."""
    from .contracts import FieldSpec, check_schema_bounds, fields_map, safe_field

    key = "inputs" if direction == "inputs" else "output_fields"
    fields = [FieldSpec.model_validate(field) for field in _array(definition[key], 12)]
    if any(not safe_field(field) for field in fields_map(fields)):
        raise ValueError("Use safe logic field names.")
    if sum(check_schema_bounds(field) for field in fields) > 64:
        raise ValueError("Logic fields exceed the schema bounds.")
    return fields


# Each entry gives minimum arity, maximum arity and the exact auxiliary keys.
_OPERATORS: dict[str, tuple[int, int, tuple[str, ...]]] = {
    **{
        op: (2, 2, ())
        for op in ("add", "sub", "mul", "eq", "ne", "lt", "le", "gt", "ge", "coalesce")
    },
    **{
        op: (1, 1, ()) for op in ("missing", "is_null", "length", "to_integer", "to_decimal", "not")
    },
    "if": (3, 3, ()),
    "div": (2, 2, ("scale", "rounding")),
    "round": (1, 1, ("scale", "rounding")),
    "and": (2, 512, ()),
    "or": (2, 512, ()),
    "in": (2, 512, ()),
    "concat": (1, 512, ()),
    "field": (1, 1, ("field",)),
    "set_field": (2, 2, ("field",)),
    "map": (2, 2, ("field",)),
    "filter": (2, 2, ("field",)),
    "sum": (1, 1, ()),
    "group_sum": (1, 1, ("field", "value_field")),
    "lookup": (1, 1, ("table",)),
    "missing_ids": (2, 2, ("field",)),
}


def _literal(expr: dict[str, Any]) -> None:
    from .contracts import ValueSchema, check_value

    kinds: dict[str, ValueSchema] = {
        "integer": ValueSchema(type="integer"),
        "decimal": ValueSchema(format="decimal"),
        "date": ValueSchema(format="date"),
        "string": ValueSchema(),
        "boolean": ValueSchema(type="boolean"),
        "null": ValueSchema(nullable=True),
    }
    _object(expr, {"id", "op", "type", "value"})
    kind = expr["type"]
    if type(kind) is not str or kind not in kinds or kind == "null" and expr["value"] is not None:
        raise ValueError("Invalid literal type.")
    check_value(kinds[kind], expr["value"])


class _Expressions:
    def __init__(self, tables: set[str]) -> None:
        self.ids: set[str] = set()
        self.tables = tables

    def validate(self, expr: Any, names: set[str], depth: int = 1) -> None:
        from .contracts import safe_field

        if depth > 16 or len(self.ids) >= 512:
            raise ValueError("Logic expressions exceed their size or depth limit.")
        expr = _object(
            expr,
            {"id", "op"},
            ("name", "type", "value", "args", "scale", "rounding", "field", "value_field", "table"),
        )
        _identity(expr, self.ids)
        op = expr["op"]
        if op == "ref":
            _object(expr, {"id", "op", "name"})
            if type(expr["name"]) is not str or expr["name"] not in names:
                raise ValueError("Logic reference is unknown or points forward.")
            return
        if op == "literal":
            _literal(expr)
            return
        if type(op) is not str or op not in _OPERATORS:
            raise ValueError("Unknown logic operator.")
        minimum, maximum, attributes = _OPERATORS[op]
        _object(expr, {"id", "op", "args", *attributes})
        args = _array(expr["args"], maximum)
        if len(args) < minimum:
            raise ValueError("Invalid operator arity.")
        if "scale" in attributes and (
            type(expr["scale"]) is not int
            or not 0 <= expr["scale"] <= 6
            or expr["rounding"] not in ("half_even", "half_up")
        ):
            raise ValueError("Invalid decimal rounding.")
        for key in ("field", "value_field"):
            if key in attributes and (type(expr[key]) is not str or not safe_field(expr[key])):
                raise ValueError("Use a safe expression field name.")
        if op == "group_sum" and expr["field"] == expr["value_field"]:
            raise ValueError("Currency and amount fields must differ.")
        if op == "lookup" and (type(expr["table"]) is not str or expr["table"] not in self.tables):
            raise ValueError("Lookup must name a pinned reference table.")
        for index, arg in enumerate(args):
            scope = names
            if index == 1 and op in ("map", "filter"):
                if expr["field"] in names:
                    raise ValueError("Collection variable shadows a declared name.")
                scope = names | {expr["field"]}
            self.validate(arg, scope, depth + 1)
        if op in ("missing", "is_null", "coalesce") and args[0]["op"] != "ref":
            raise ValueError("This operator requires a field reference.")
        if op == "in" and any(arg["op"] != "literal" for arg in args[1:]):
            raise ValueError("Membership candidates must be literal values.")

    def outputs(self, mapping: Any, outputs: set[str], names: set[str]) -> None:
        if type(mapping) is not dict or not mapping.keys() <= outputs:
            raise ValueError("Logic outputs must use declared fields.")
        for expr in mapping.values():
            self.validate(expr, names)


def validate_case_batch(cases: Any, definition: dict[str, Any] | None) -> None:
    """Validate case shape, checking output schemas when a definition is supplied."""
    from .contracts import check_payload, safe_field

    _array(cases, 100)
    _json(cases)
    _limit(cases, LOGIC_BATCH_MAX_BYTES)
    outputs = logic_fields(definition, "outputs") if definition is not None else None
    ids: set[str] = set()
    for item in cases:
        case = _object(item, {"id", "inputs", "expect"})
        _identity(case, ids)
        if type(case["inputs"]) is not dict:
            raise ValueError("Logic case inputs must be an object.")
        _limit(case["inputs"], LOGIC_PAYLOAD_MAX_BYTES)
        expected = _object(case["expect"], {"kind"}, ("outputs", "code", "field", "clause_id"))
        if expected["kind"] == "output":
            _object(expected, {"kind", "outputs"})
            values = expected["outputs"]
            if outputs is not None:
                check_payload(outputs, values)
            else:
                if (
                    type(values) is not dict
                    or len(values) > 12
                    or any(not safe_field(field) for field in values)
                ):
                    raise ValueError("Comparison expectations require safe output field names.")
                _limit(values, LOGIC_PAYLOAD_MAX_BYTES)
        elif expected["kind"] in ("input_error", "evaluation_error"):
            _object(expected, {"kind", "code"}, ("field", "clause_id"))
            if (
                not _name(expected["code"])
                or "field" in expected
                and (type(expected["field"]) is not str or not safe_field(expected["field"]))
                or "clause_id" in expected
                and not _name(expected["clause_id"])
            ):
                raise ValueError("Invalid expected error identifiers.")
        else:
            raise ValueError("Unknown logic case outcome.")


def validate_definition_shape(definition: dict[str, Any]) -> None:
    """Validate exact versioned wire shape, references and limits, without evaluation."""
    from .contracts import check_payload, comparison_key, safe_field

    _json(definition)
    _limit(definition, LOGIC_DEFINITION_MAX_BYTES)
    definition = _object(
        definition,
        {
            "id",
            "label",
            "description",
            "language",
            "evaluator",
            "profile",
            "inputs",
            "output_fields",
            "constraints",
            "derived",
            "table",
            "outputs",
            "cases",
        },
        ("references", "provenance"),
    )
    if (
        not _name(definition["id"])
        or type(definition["label"]) is not str
        or not 1 <= len(definition["label"]) <= 60
        or type(definition["description"]) is not str
        or len(definition["description"]) > 300
        or definition["language"] != "workflow-studio.logic/1"
        or definition["profile"] != "bounded/1"
        or type(definition["evaluator"]) is not str
        or not re.fullmatch(r"workflow-studio\.eval/[1-9][0-9]{0,8}", definition["evaluator"])
    ):
        raise ValueError("Invalid logic identity, metadata or version.")
    inputs = {field.name: field for field in logic_fields(definition, "inputs")}
    outputs = {field.name for field in logic_fields(definition, "outputs")}
    if not outputs:
        raise ValueError("Declare at least one logic output.")
    constraints = definition["constraints"]
    if type(constraints) is not dict or not constraints.keys() <= inputs.keys():
        raise ValueError("Logic constraints must name declared inputs.")
    for name, constraint in constraints.items():
        minimum = _object(constraint, {"minimum"})["minimum"]
        if inputs[name].type != "integer" or type(minimum) is not int or abs(minimum) > 2**53 - 1:
            raise ValueError("Minimum constraints require safe integers.")
    if "provenance" in definition:
        entry = _object(definition["provenance"], {"source", "source_digest"})
        if (
            type(entry["source"]) is not str
            or type(entry["source_digest"]) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", entry["source_digest"])
        ):
            raise ValueError("Invalid logic source provenance.")
    references = definition.get("references", {})
    if type(references) is not dict:
        raise ValueError("Invalid logic reference tables.")
    for name, value in references.items():
        table = _object(value, {"version", "rows", "key", "fields"})
        if (
            not _name(name)
            or type(table["version"]) is not int
            or not 1 <= table["version"] <= 2**53 - 1
        ):
            raise ValueError("Invalid logic reference table.")
        key = table["key"]
        if type(key) is not str or not safe_field(key):
            raise ValueError("Invalid logic reference key.")
        fields = logic_fields({"inputs": table["fields"]}, "inputs")
        schema = next((field for field in fields if field.name == key), None)
        if (
            schema is None
            or not schema.required
            or schema.nullable
            or schema.type in ("array", "object")
        ):
            raise ValueError("Reference keys must be required scalars.")
        used: set[str | Decimal] = set()
        for row in _array(table["rows"], 50):
            check_payload(fields, row)
            value = row[key]
            identity = Decimal(value) if schema.format == "decimal" else comparison_key(value)
            if identity in used:
                raise DuplicateReferenceKey(name)
            used.add(identity)
    names = set(inputs)
    expressions = _Expressions(set(references))
    derived_ids: set[str] = set()
    for item in _array(definition["derived"], 12):
        derived = _object(item, {"id", "name", "expr"})
        _identity(derived, derived_ids)
        name = derived["name"]
        if type(name) is not str or not safe_field(name) or name in names:
            raise ValueError("Derived logic names must be safe and unique.")
        expressions.validate(derived["expr"], names)
        names.add(name)
    final = definition["outputs"]
    expressions.outputs(final, outputs, names)
    remaining = outputs - final.keys()
    if definition["table"] is None:
        if remaining:
            raise ValueError("Logic output mapping is incomplete.")
    else:
        table = _object(definition["table"], {"rows", "otherwise"})
        row_ids: set[str] = set()
        maps = [table["otherwise"]]
        for item in _array(table["rows"], 50):
            row = _object(item, {"id", "when", "outputs"})
            _identity(row, row_ids)
            if row["id"] == "otherwise":
                raise ValueError("The Otherwise row ID is reserved.")
            expressions.validate(row["when"], names)
            maps.append(row["outputs"])
        for mapping in maps:
            expressions.outputs(mapping, remaining, names)
            if mapping.keys() != remaining:
                raise ValueError("Every decision result must complete the declared outputs.")
    validate_case_batch(definition["cases"], definition)


def definition_digest(definition: dict[str, Any]) -> str:
    """Hash exact definition JSON, including explicit defaults."""
    from .contracts import digest

    return digest(definition)


class LogicDefinition(RootModel[dict[str, Any]]):
    @model_validator(mode="after")
    def valid_definition(self) -> "LogicDefinition":
        validate_definition_shape(self.root)
        return self


class LogicPin(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, revalidate_instances="always")

    id: LogicName
    version: ReleaseNumber
    digest: LogicDigest


class FrozenLogic(LogicPin):
    definition: dict[str, Any]

    @model_validator(mode="after")
    def verified(self) -> "FrozenLogic":
        validate_definition_shape(self.definition)
        if self.id != self.definition["id"] or self.digest != definition_digest(self.definition):
            raise ValueError("The frozen logic identity or digest does not match.")
        return self
