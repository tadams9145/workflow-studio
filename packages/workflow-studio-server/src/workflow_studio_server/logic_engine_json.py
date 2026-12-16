"""Shared wire annotations for the versioned logic engine."""

from typing import Any, Literal, TypedDict

# Dynamic keys and nested shapes depend on the SDK-validated definition.
type WireObject = dict[str, Any]
type WireScalar = str | int | float | bool | None


class TableAnalysis(TypedDict):
    status: Literal["proven", "defect", "inconclusive"]
    analyzer: str
    issues: list[dict[str, str]]
    otherwise_reachable: bool | None
