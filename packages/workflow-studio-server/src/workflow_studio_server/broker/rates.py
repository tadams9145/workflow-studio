"""The broker's per-minute ceilings around the hosted attachment broker (06-SPECS.md 4.5).

Lane 9I's attachment broker reads lane 9A's source and asks the extraction model by itself.
Where the hosted start-up builds one, its reads and model calls count against the same
``BROKER_LIMIT_SOURCE_READS_PER_MINUTE`` and ``BROKER_LIMIT_MODEL_CALLS_PER_MINUTE`` as every
other broker call: past a ceiling a read answers ``limited`` and a model call ``unavailable``.
"""

from collections.abc import Mapping
from typing import Any

from ..model_adapter import ModelAdapter, Reply
from .core import RateWindow
from .pricing_source import SourceAnswer, SourceError


class RateLimitedSource:
    def __init__(self, source: Any, window: RateWindow, most: int) -> None:
        self._source, self._window, self._most = source, window, most

    def read(
        self, operation: str, *, time_limit: float | None = None, **params: str
    ) -> SourceAnswer:
        if not self._window.admit("source_reads_per_minute", self._most):
            raise SourceError("limited")
        answer: SourceAnswer = self._source.read(operation, time_limit=time_limit, **params)
        return answer


class RateLimitedModel:
    def __init__(self, model: ModelAdapter, window: RateWindow, most: int) -> None:
        self._model, self._window, self._most = model, window, most

    def invoke(self, operation_id: str, inputs: Mapping[str, object]) -> Reply:
        if not self._window.admit("model_calls_per_minute", self._most):
            return Reply("unavailable", None, "none", "none")
        return self._model.invoke(operation_id, inputs)
