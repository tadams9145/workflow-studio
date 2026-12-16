"""Configuration-owned model adapters, which only the broker calls (``06-SPECS.md`` 4.6).

The local implementation uses synthetic text. A model hosted in the subscription is not part
of Release 1 (AR-08): there is no adapter for one, and the setting value ``azure`` is refused.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class Reply:
    status: Literal["candidate", "refused", "unavailable"]
    output: Mapping[str, object] | None
    requested_model: str
    served_model: str
    input_tokens: int = 0
    output_tokens: int = 0


class ModelAdapter(Protocol):
    def invoke(self, operation_id: str, inputs: Mapping[str, object]) -> Reply: ...


@runtime_checkable
class BudgetedModelAdapter(Protocol):
    """An adapter that dispatches provider work under a per-attempt reservation."""

    def invoke_bounded(
        self, operation_id: str, inputs: Mapping[str, object], *, max_model_tokens: int
    ) -> Reply: ...


@runtime_checkable
class AnswersFromExamples(Protocol):
    """An adapter that answers from the example response of the pinned operation.

    The example travels with each call, so nothing is stored between calls and two calls,
    from two workspaces that approved different examples under one ID, cannot cross.
    """

    def answer(
        self, operation_id: str, inputs: Mapping[str, object], example: Mapping[str, object]
    ) -> Reply: ...


# The one model operation the scripted adapter has a script of its own for.
_SCRIPTED = "model.summary.v1"


def _estimated_tokens(text: str) -> int:
    """A stand-in count, so that the model limits can be exercised with the scripted model."""
    return max(1, len(text) // 4)


# A marked synthetic request the scripted model refuses to summarise, so a rehearsal can show
# a model refusal end to end through the real broker. It is a reserved synthetic ID that no
# generated request uses, and only the scripted model knows it; the broker never lets the
# scripted model answer a real run in the production profile (06-SPECS.md 4.2, rule 3).
SCRIPTED_REFUSAL_ACR_ID = "ACR-999999999999999999999999"


class ScriptedAdapter:
    """Answers the built-in summary from its script and any other operation with its example."""

    def invoke(self, operation_id: str, inputs: Mapping[str, object]) -> Reply:
        if operation_id != _SCRIPTED:
            raise ValueError("Unknown scripted model operation.")
        if inputs.get("description") == SCRIPTED_REFUSAL_ACR_ID:
            return Reply("refused", None, "scripted", "scripted")
        summary = (
            f"Draft for {inputs['customer_name']}: {inputs['description']} "
            "Confirm the service window with the account team. No external action has been taken."
        )
        return Reply(
            "candidate",
            {"summary": summary},
            "scripted",
            "scripted",
            _estimated_tokens(repr(dict(inputs))),
            _estimated_tokens(summary),
        )

    def answer(
        self, operation_id: str, inputs: Mapping[str, object], example: Mapping[str, object]
    ) -> Reply:
        """The Studio's path: an operation with no script returns the example it carries."""
        if operation_id == _SCRIPTED:
            return self.invoke(operation_id, inputs)
        return Reply(
            "candidate",
            dict(example),
            "scripted",
            "scripted",
            _estimated_tokens(repr(dict(inputs))),
            _estimated_tokens(repr(dict(example))),
        )


class NoModelAdapter:
    """The ``none`` adapter: every model operation is unavailable, so a run gets no draft."""

    def invoke(self, operation_id: str, inputs: Mapping[str, object]) -> Reply:
        return Reply("unavailable", None, "none", "none")


MODEL_CONNECTION = "scripted-model"


def is_model_call(operation_id: str | None, connection: str) -> bool:
    """Every operation on the model connection reaches the adapter, and no other does.

    Pass the connection the pinned release records for the step, never one read from an
    object that could have been changed after the release was frozen.
    """
    return operation_id is not None and connection == MODEL_CONNECTION


# Reserved for a model hosted in the subscription, which Release 1 does not have (AR-08).
RESERVED_ADAPTER = "azure"
ADAPTER_NAMES = ("none", "scripted", "gateway")


class AdapterSettingError(ValueError):
    """The model adapter setting cannot be used. The message names the setting, not a value."""


def from_setting(name: str | None, environ: Mapping[str, str] | None = None) -> ModelAdapter:
    """Choose the adapter from one deployment setting. A workflow never names a model."""
    chosen = name or "scripted"
    if chosen == RESERVED_ADAPTER:
        raise AdapterSettingError(
            "BROKER_MODEL_ADAPTER=azure is reserved: a model hosted in the subscription is not "
            "part of Release 1. Use none, scripted or gateway."
        )
    if chosen == "none":
        return NoModelAdapter()
    if chosen == "scripted":
        return ScriptedAdapter()
    if chosen == "gateway":
        from .broker.gateway import from_environment

        return from_environment(environ or {})
    raise AdapterSettingError("Set BROKER_MODEL_ADAPTER to none, scripted or gateway.")


def setting(environ: Mapping[str, str]) -> str:
    """Read the adapter's name. The setting's old name is refused rather than ignored."""
    if "STUDIO_MODEL_ADAPTER" in environ:
        raise AdapterSettingError(
            "STUDIO_MODEL_ADAPTER is now BROKER_MODEL_ADAPTER. Remove the old setting."
        )
    return environ.get("BROKER_MODEL_ADAPTER") or "scripted"
