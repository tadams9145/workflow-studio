"""Static types and path-sensitive missing/null checks for bounded logic."""

from dataclasses import dataclass, replace

from workflow_studio_sdk.contracts import FieldSpec, ValueSchema

from .logic_engine_json import WireObject
from .logic_engine_numeric import Failure

NUMERIC = {"integer", "decimal"}
ORDERED = NUMERIC | {"date", "string"}
COMPARABLE = ORDERED | {"boolean", "number"}
Fact = tuple[str, str]
Facts = frozenset[Fact]


@dataclass(frozen=True)
class Type:
    kind: str
    nullable: bool = False
    optional: bool = False
    item: "Type | None" = None
    fields: tuple[tuple[str, "Type"], ...] = ()

    def present(self) -> bool:
        return not (self.nullable or self.optional or self.kind == "null")


def schema_type(schema: ValueSchema) -> Type:
    return Type(
        schema.format or schema.type,
        schema.nullable,
        isinstance(schema, FieldSpec) and not schema.required,
        schema_type(schema.items) if schema.items else None,
        tuple(sorted((field.name, schema_type(field)) for field in schema.properties)),
    )


def assignable(source: Type, target: Type) -> bool:
    if source.kind == "null":
        return target.nullable
    if (
        source.kind != target.kind
        or (source.nullable and not target.nullable)
        or (source.optional and not target.optional)
    ):
        return False
    if source.kind == "array":
        assert source.item is not None and target.item is not None
        return assignable(source.item, target.item)
    if source.kind == "object":
        target_fields = dict(target.fields)
        source_fields = dict(source.fields)
        return all(
            name in target_fields and assignable(value, target_fields[name])
            for name, value in source.fields
        ) and all(value.optional or name in source_fields for name, value in target.fields)
    return True


def join(left: Type, right: Type, clause_id: str) -> Type:
    if left.kind == "null" or right.kind == "null":
        return replace(right if left.kind == "null" else left, nullable=True)
    result = replace(left, nullable=left.nullable or right.nullable)
    if assignable(right, result):
        return result
    result = replace(right, nullable=left.nullable or right.nullable)
    if assignable(left, result):
        return result
    raise Failure("type_mismatch", clause_id)


def guard(expr: WireObject, truth: bool) -> Facts:
    op = expr["op"]
    args = expr.get("args", [])
    if op == "not":
        return guard(args[0], not truth)
    if op in {"missing", "is_null"}:
        name = args[0]["name"]
        if op == "missing":
            return frozenset({(name, "missing")}) if not truth else frozenset()
        if truth:
            return frozenset({(name, "missing")})
        return frozenset({(name, "null")})
    if op in {"and", "or"}:
        paths = [guard(arg, truth) for arg in args]
        return (frozenset.union if (op == "and") == truth else frozenset.intersection)(*paths)
    return frozenset()


class Types:
    def __init__(self, inputs: list[FieldSpec], references: dict[str, WireObject]) -> None:
        self.env = {field.name: schema_type(field) for field in inputs}
        self.types: dict[str, Type] = {}
        self.references = {
            name: (
                table["key"],
                Type(
                    "object",
                    fields=tuple(
                        sorted(
                            (field.name, schema_type(field))
                            for field in (
                                FieldSpec.model_validate(spec) for spec in table["fields"]
                            )
                        )
                    ),
                ),
            )
            for name, table in references.items()
        }

    def infer(self, expr: WireObject, facts: Facts = frozenset()) -> Type:
        inferred = self._infer(expr, facts)
        self.types[expr["id"]] = inferred
        return inferred

    def _infer(self, expr: WireObject, facts: Facts) -> Type:
        op, cid = expr["op"], expr["id"]
        args = expr.get("args", [])

        def require(test: bool) -> None:
            if not test:
                raise Failure("type_mismatch", cid)

        if op == "ref":
            name = expr["name"]
            if name not in self.env:
                raise Failure("invalid_definition", cid, name)
            source = self.env[name]
            return replace(
                source,
                nullable=source.nullable and (name, "null") not in facts,
                optional=source.optional and (name, "missing") not in facts,
            )
        if op == "literal":
            return Type(expr["type"])
        if op in {"missing", "is_null", "coalesce"}:
            require(args[0]["op"] == "ref")
            source = self.infer(args[0], facts)
            if op == "coalesce":
                fallback = self.infer(args[1], facts)
                require(not fallback.optional)
                if source.kind == "null":
                    return fallback
                return join(replace(source, optional=False, nullable=False), fallback, cid)
            return Type("boolean")
        if op in {"and", "or"}:
            for arg in args:
                require(self.infer(arg, facts) == Type("boolean"))
                facts |= guard(arg, op == "and")
            return Type("boolean")
        if op == "if":
            condition, yes, no = args
            require(self.infer(condition, facts) == Type("boolean"))
            left = self.infer(yes, facts | guard(condition, True))
            right = self.infer(no, facts | guard(condition, False))
            require(not left.optional and not right.optional)
            return join(left, right, cid)
        if op in {"map", "filter"}:
            source = self.infer(args[0], facts)
            name = expr["field"]
            require(source.present() and source.kind == "array")
            require(name not in self.env)
            assert source.item is not None
            self.env[name] = source.item
            try:
                body = self.infer(args[1], facts)
            finally:
                del self.env[name]
            require(not body.optional)
            if op == "filter":
                require(body == Type("boolean"))
                return source
            return Type("array", item=body)
        types = [self.infer(arg, facts) for arg in args]
        require(all(not item.optional for item in types))
        if op == "set_field":
            require(types[0].present())
        else:
            require(all(item.present() for item in types))
        first = types[0]
        if op in {"add", "sub", "mul"}:
            require(first.kind in NUMERIC and first == types[1])
            return first
        if op in {"div", "round"}:
            require(all(item == Type("decimal") for item in types))
            return Type("decimal")
        if op in {"eq", "ne", "lt", "le", "gt", "ge", "in"}:
            require(first.kind in (ORDERED if op in {"lt", "le", "gt", "ge"} else COMPARABLE))
            require(all(item == first for item in types))
            require(op != "in" or all(arg["op"] == "literal" for arg in args[1:]))
            return Type("boolean")
        if op == "not":
            require(first == Type("boolean"))
            return first
        if op in {"concat", "length"}:
            require(all(item == Type("string") for item in types))
            return Type("integer" if op == "length" else "string")
        if op in {"to_decimal", "to_integer"}:
            require(first.kind == ("integer" if op == "to_decimal" else "decimal"))
            return Type("decimal" if op == "to_decimal" else "integer")
        if op in {"field", "set_field"}:
            require(first.kind == "object")
            field = dict(first.fields).get(expr["field"])
            if field is None or field.optional:
                raise Failure("type_mismatch", cid)
            if op == "set_field":
                require(assignable(types[1], field))
                return first
            return field
        if op == "lookup":
            table = self.references.get(expr["table"])
            if table is None:
                raise Failure("type_mismatch", cid)
            key, row = table
            require(first == dict(row.fields)[key])
            return row
        require(first.kind == "array")
        item = first.item
        assert item is not None
        if op == "sum":
            require(item.present() and item.kind in NUMERIC)
            return item
        if op == "group_sum":
            require(item.kind == "object" and item.present())
            currency, amount = expr["field"], expr["value_field"]
            fields = dict(item.fields)
            require(fields.get(currency) == Type("string"))
            require(fields.get(amount) == Type("decimal"))
            return Type(
                "array",
                item=Type(
                    "object",
                    fields=tuple(sorted((name, fields[name]) for name in (currency, amount))),
                ),
            )
        if op == "missing_ids":
            attachments = types[1].item
            require(item == Type("string") and types[1].kind == "array")
            assert attachments is not None
            require(attachments.kind == "object" and attachments.present())
            require(dict(attachments.fields).get(expr["field"]) == Type("string"))
            return first
        raise Failure("invalid_definition", cid)
