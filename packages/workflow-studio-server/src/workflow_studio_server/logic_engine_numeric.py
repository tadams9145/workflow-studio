"""Portable exact scalar arithmetic for workflow-studio.eval/1."""

import operator
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)

MAX_INTEGER = 2**53 - 1
EXACT_OPERATORS = {"add": operator.add, "sub": operator.sub, "mul": operator.mul}
EXACT_CONTEXT = Context(
    prec=64,
    rounding=ROUND_HALF_EVEN,
    Emax=100,
    Emin=-100,
    clamp=0,
    traps=[DivisionByZero, Inexact, InvalidOperation, Overflow],
)


class Failure(Exception):
    def __init__(self, code: str, clause_id: str | None = None, field: str | None = None) -> None:
        super().__init__(code)
        self.details = {"code": code}
        if clause_id is not None:
            self.details["clause_id"] = clause_id
        if field is not None:
            self.details["field"] = field


@dataclass(frozen=True)
class Exact:
    value: Decimal
    wire: str | None = None
    rounded: bool = False


def checked_integer(value: int) -> int:
    if abs(value) > MAX_INTEGER:
        raise Failure("numeric_overflow")
    return value


def checked_decimal(value: Decimal) -> Decimal:
    parts = value.as_tuple()
    if (
        not isinstance(parts.exponent, int)
        or len(parts.digits) > 64
        or parts.exponent < -24
        or (value and not -24 <= value.adjusted() <= 38)
    ):
        raise Failure("numeric_overflow")
    return value


def arithmetic(op: str, left: int | Exact, right: int | Exact) -> int | Exact:
    calculate = EXACT_OPERATORS[op]
    if isinstance(left, int) and isinstance(right, int):
        return checked_integer(calculate(left, right))
    if isinstance(left, Exact) and isinstance(right, Exact):
        try:
            with localcontext(EXACT_CONTEXT):
                return Exact(checked_decimal(calculate(left.value, right.value)))
        except DecimalException:
            raise Failure("numeric_overflow") from None
    raise Failure("type_mismatch")


def rounded(left: Exact, right: Exact | None, scale: int, mode: str) -> Exact:
    numerator, denominator = left.value.as_integer_ratio()
    if right is not None:
        if not right.value:
            raise Failure("divide_by_zero")
        right_numerator, right_denominator = right.value.as_integer_ratio()
        numerator *= right_denominator
        denominator *= right_numerator
    negative = (numerator < 0) != (denominator < 0)
    quotient, remainder = divmod(abs(numerator) * 10**scale, abs(denominator))
    doubled = 2 * remainder
    if doubled > abs(denominator) or (
        doubled == abs(denominator) and (mode == "half_up" or quotient % 2)
    ):
        quotient += 1
    digits = str(quotient).zfill(scale + 1)
    sign = "-" if negative and quotient else ""
    wire = f"{sign}{digits[:-scale]}.{digits[-scale:]}" if scale else f"{sign}{digits}.0"
    return Exact(checked_decimal(Decimal(wire)), wire, True)


def decimal_wire(number: Exact) -> str:
    value = number.value
    if value and value.adjusted() > 17:
        raise Failure("numeric_overflow")
    if number.wire is not None:
        return number.wire
    whole, _, fraction = format(value if value else Decimal(0), "f").partition(".")
    fraction = fraction.rstrip("0") or "0"
    if len(fraction) > 6:
        raise Failure("numeric_overflow")
    return f"{whole}.{fraction}"
