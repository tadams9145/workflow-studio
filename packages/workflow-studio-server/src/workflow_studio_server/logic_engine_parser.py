"""Bounded parser for readable expressions. The result is ordinary logic AST data."""

import json
import re

from workflow_studio_sdk.contracts import ValueSchema, check_value, safe_field

from .logic_engine_json import WireObject, WireScalar

MAX_SOURCE_BYTES = 8192
MAX_DEPTH = 16
MAX_NODES = 512
NAME = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
TOKENS = re.compile(
    r'\s*(?:(?P<text>"(?:[^"\\\x00-\x1f]|\\.)*")'
    r"|(?P<number>(?:0|[1-9][0-9]*)(?:\.[0-9]+)?)"
    r"|(?P<name>[a-z][a-z0-9_.]*)"
    r"|(?P<mark>==|!=|<=|>=|[<>,()+*\-]))"
)
INFIX = {
    "or": (10, "or"),
    "and": (20, "and"),
    "==": (30, "eq"),
    "!=": (30, "ne"),
    "<": (30, "lt"),
    "<=": (30, "le"),
    ">": (30, "gt"),
    ">=": (30, "ge"),
    "+": (40, "add"),
    "-": (40, "sub"),
    "*": (50, "mul"),
}
ARITIES = {
    "add": (2, 2),
    "sub": (2, 2),
    "mul": (2, 2),
    "div": (4, 4),
    "round": (3, 3),
    "eq": (2, 2),
    "ne": (2, 2),
    "lt": (2, 2),
    "le": (2, 2),
    "gt": (2, 2),
    "ge": (2, 2),
    "and": (2, 512),
    "or": (2, 512),
    "not": (1, 1),
    "if": (3, 3),
    "in": (2, 512),
    "missing": (1, 1),
    "is_null": (1, 1),
    "coalesce": (2, 2),
    "concat": (1, 512),
    "length": (1, 1),
    "to_decimal": (1, 1),
    "to_integer": (1, 1),
    "field": (2, 2),
    "set_field": (3, 3),
    "map": (3, 3),
    "filter": (3, 3),
    "sum": (1, 1),
    "group_sum": (3, 3),
    "lookup": (2, 2),
    "missing_ids": (3, 3),
    "date": (1, 1),
    "decimal": (1, 1),
    "ref": (1, 1),
}
LITERAL_SCHEMAS = {
    "date": ValueSchema(type="string", format="date"),
    "decimal": ValueSchema(type="string", format="decimal"),
    "integer": ValueSchema(type="integer"),
    "boolean": ValueSchema(type="boolean"),
    "string": ValueSchema(type="string"),
}


def _literal(kind: str, value: WireScalar) -> WireObject:
    if kind != "null":
        try:
            check_value(LITERAL_SCHEMAS[kind], value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Expression literal is outside its declared type.") from None
    return {"op": "literal", "type": kind, "value": value}


def _field(name: str) -> str:
    if not safe_field(name):
        raise ValueError("Expression field name is invalid.")
    return name


def _quoted_arg(arg: WireObject) -> str:
    if arg["op"] != "literal" or arg.get("type") != "string":
        raise ValueError("Expression option requires a quoted string.")
    value = arg["value"]
    assert isinstance(value, str)
    return value


def _call(name: str, args: list[WireObject]) -> WireObject:
    arity = ARITIES.get(name)
    if arity is None or not arity[0] <= len(args) <= arity[1]:
        raise ValueError("Expression operator or operand count is invalid.")
    if name in {"date", "decimal", "ref"}:
        value = _quoted_arg(args[0])
        if name == "ref":
            return {"op": "ref", "name": _field(value)}
        return _literal(name, value)

    attrs: WireObject = {}
    if name in {"round", "div"}:
        scale = args[-2]
        if (
            scale["op"] != "literal"
            or scale.get("type") != "integer"
            or not 0 <= scale["value"] <= 6
        ):
            raise ValueError("Expression rounding requires an integer scale from zero to six.")
        mode = _quoted_arg(args[-1])
        if mode not in {"half_even", "half_up"}:
            raise ValueError("Expression rounding mode is invalid.")
        attrs.update(scale=scale["value"], rounding=mode)
        args = args[:-2]
    if name == "lookup":
        table = _quoted_arg(args[-1])
        if not NAME.fullmatch(table):
            raise ValueError("Expression table name is invalid.")
        attrs["table"] = table
        args = args[:-1]
    if name == "group_sum":
        attrs["value_field"] = _field(_quoted_arg(args[-1]))
        args = args[:-1]
    if name in {"field", "set_field", "map", "filter", "group_sum", "missing_ids"}:
        attrs["field"] = _field(_quoted_arg(args[-1]))
        args = args[:-1]
    if name in {"missing", "is_null", "coalesce"} and args[0]["op"] != "ref":
        raise ValueError("Expression operator requires a field reference.")
    if name == "in" and any(arg["op"] != "literal" for arg in args[1:]):
        raise ValueError("Expression membership requires literal choices.")
    return {"op": name, "args": args, **attrs}


class Parser:
    def __init__(self, source: str) -> None:
        self.tokens: list[tuple[str, str]] = []
        position = 0
        while position < len(source):
            match = TOKENS.match(source, position)
            if match is None:
                raise ValueError("Expression contains an invalid token.")
            group = match.lastgroup
            assert group is not None
            self.tokens.append((group, match.group(group)))
            position = match.end()
        self.tokens.append(("end", ""))
        self.position = 0

    def take(self) -> tuple[str, str]:
        token = self.tokens[self.position]
        if token[0] != "end":
            self.position += 1
        return token

    def peek(self) -> str:
        return self.tokens[self.position][1]

    def accept(self, text: str) -> bool:
        if self.peek() == text:
            self.take()
            return True
        return False

    def need(self, text: str) -> None:
        if not self.accept(text):
            raise ValueError("Expression operands or delimiters are invalid.")

    def expression(self, depth: int, minimum: int = 0) -> WireObject:
        if depth > MAX_DEPTH:
            raise ValueError("Expression nesting exceeds the bounded contract.")
        node = self.primary(depth)
        while self.peek() in INFIX:
            precedence, name = INFIX[self.peek()]
            if precedence < minimum:
                break
            self.take()
            right = self.expression(depth + 1, precedence + 1)
            node = {"op": name, "args": [node, right]}
        return node

    def primary(self, depth: int) -> WireObject:
        kind, token = self.take()
        if token == "(":
            node = self.expression(depth + 1)
            self.need(")")
            return node
        if token == "not" and self.peek() != "(":
            return {"op": "not", "args": [self.expression(depth + 1, 30)]}
        if token == "-":
            kind, token = self.take()
            if kind != "number":
                raise ValueError("A negative literal requires a number.")
            token = "-" + token
        if kind == "number":
            if "." in token:
                return _literal("decimal", token)
            if len(token) > 17:
                raise ValueError("Expression integer is outside the portable range.")
            return _literal("integer", int(token))
        if kind == "text":
            try:
                value = json.loads(token)
            except ValueError:
                raise ValueError("Expression string has an invalid escape.") from None
            return _literal("string", value)
        if kind != "name":
            raise ValueError("Expression requires a value or operator.")
        if self.accept("("):
            args = []
            if not self.accept(")"):
                while True:
                    args.append(self.expression(depth + 1))
                    if not self.accept(","):
                        self.need(")")
                        break
            return _call(token, args)
        if token in {"true", "false", "null"}:
            value = {"true": True, "false": False, "null": None}[token]
            return _literal("null" if value is None else "boolean", value)
        return {"op": "ref", "name": _field(token)}


def parse_expression(source: str, *, id_prefix: str = "expr") -> WireObject:
    """Parse a readable formula into the bounded, typed-literal wire AST."""
    if type(source) is not str or type(id_prefix) is not str:
        raise ValueError("Expression source and identifier prefix must be strings.")
    try:
        if len(source) > MAX_SOURCE_BYTES or len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise ValueError("Expression source exceeds the bounded contract.")
    except UnicodeError:
        raise ValueError("Expression contains invalid Unicode.") from None
    if len(id_prefix) > 60 or not NAME.fullmatch(id_prefix):
        raise ValueError("Expression identifier prefix is invalid.")
    parser = Parser(source.strip())
    result = parser.expression(0)
    if parser.peek():
        raise ValueError("Expression contains an unexpected operand.")

    count = 0
    stack = [(result, 1)]
    while stack:
        node, depth = stack.pop()
        count += 1
        if depth > MAX_DEPTH or count > MAX_NODES:
            raise ValueError("Expression exceeds the bounded AST contract.")
        node["id"] = f"{id_prefix}.{count}"
        stack.extend((child, depth + 1) for child in reversed(node.get("args", [])))
    return result
