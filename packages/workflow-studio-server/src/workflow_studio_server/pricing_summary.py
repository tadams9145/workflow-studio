"""Compatibility surface for the original pricing summary."""

from collections.abc import Mapping

from . import type_summary
from .contracts import Operation, Workflow
from .type_summary import Hex as Hex
from .type_summary import SummaryBlock as SummaryBlock
from .type_summary import TypeSummary


class PricingSummary(TypeSummary):
    pass


def summarize(spec: Workflow, operations: Mapping[str, Operation]) -> PricingSummary:
    return PricingSummary.model_validate(type_summary.summarize(spec, operations).model_dump())
