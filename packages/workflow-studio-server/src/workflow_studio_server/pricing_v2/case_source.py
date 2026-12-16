"""The in-memory source a pricing review version 2 case run reads (lane 9B; 06-SPECS 16).

Section 16, item 3: a case run's sources are answered from the type's recorded examples and the
case's own inputs, and no live adapter is ever called. This source answers each read a case
makes from ``case_examples``, the pack's recorded examples, selected by the case's own request
ID and edition and the parameters of that read. It holds nothing else, opens nothing, and
calls nothing: a read it has no recorded answer for is refused, as the source would refuse a
request it does not know.

Every answer is marked synthetic. The checks, extraction, route and outcome are worked out
from these answers by the same pipeline a real run uses; nothing here knows what a case
expects.
"""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ..broker.attachment_wire import decode_attachment_bytes
from ..broker.pricing_source import FILE_LIMIT
from .source import Observation, SourceAnswer, SourceError

UNRECORDED = "pricing_case_unrecorded"


def key(operation: str, params: Mapping[str, str]) -> str:
    """The one key of a read: its operation and its parameters, in a fixed order."""
    return f"{operation}?{json.dumps(dict(sorted(params.items())), separators=(',', ':'))}"


def _answers() -> Mapping[str, Mapping[str, Any]]:
    from .case_examples import ANSWERS

    return ANSWERS


def recorded_requests() -> dict[str, str | None]:
    """Each recorded request ID and the edition its recorded request names."""
    found: dict[str, str | None] = {}
    for name, answer in _answers().items():
        operation, _, params = name.partition("?")
        if operation == "request":
            request_id = json.loads(params)["request_id"]
            found[request_id] = answer["data"]["json"].get("edition")
    return found


def supports(request_id: str, edition: str | None) -> bool:
    """Whether a case's own inputs name a recorded example: its request, and, if the case
    names an edition, the edition recorded for it."""
    recorded = recorded_requests()
    return request_id in recorded and edition in (None, recorded[request_id])


class RecordedPricingSource:
    """A ``PricingSource`` over the type's recorded examples, for one case run."""

    def __init__(
        self,
        answers: Mapping[str, Mapping[str, Any]] | None = None,
        *,
        max_attachment_bytes: int = FILE_LIMIT,
    ) -> None:
        self._answers = answers if answers is not None else _answers()
        self.max_attachment_bytes = max_attachment_bytes

    def read(
        self, operation: str, *, time_limit: float | None = None, **params: str
    ) -> SourceAnswer:
        recorded = self._answers.get(key(operation, params))
        if recorded is None:
            raise SourceError("refused")
        body = recorded["data"]
        data: Any = (
            decode_attachment_bytes(body["base64"], max_bytes=self.max_attachment_bytes)
            if "base64" in body
            else body["json"]
        )
        return SourceAnswer(
            data,
            Observation("pricing", str(recorded["version"]), True, datetime.now(UTC)),
            str(recorded["media_type"]),
        )
