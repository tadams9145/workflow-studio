"""The broker call and answer as JSON, for the service form (``06-SPECS.md`` 4.1 and 4.3)."""

from dataclasses import asdict
from typing import Any

from ..interfaces.broker import (
    REASON_CODES,
    Binding,
    BrokerCall,
    CallLimits,
    ModelAnswered,
    Observation,
    OperationRef,
    SourceAnswered,
)
from .core import Answer

_STATUSES = frozenset({"ok", "refused", "unavailable", "malformed", "timeout", "limited"})
_EFFECTS = frozenset({"read", "generate", "write"})
_RUN_KINDS = frozenset({"real", "case"})


class WireError(ValueError):
    """A call or an answer that does not fit its shape."""


def _text(value: object, most: int = 200) -> str:
    if type(value) is not str or len(value) > most:
        raise WireError()
    return value


def _whole(value: object) -> int:
    if type(value) is not int or value < 0:
        raise WireError()
    return value


def call_to_json(call: BrokerCall) -> dict[str, Any]:
    """The call names its operation by ID, digest and effect; it never carries a definition."""
    return {
        "operation": asdict(call.operation),
        "inputs": dict(call.inputs),
        "binding": asdict(call.binding),
        "limits": asdict(call.limits),
    }


def call_from_json(body: object) -> BrokerCall:
    try:
        if not isinstance(body, dict) or set(body) != {"operation", "inputs", "binding", "limits"}:
            raise WireError()
        op, binding, limits, inputs = (
            body["operation"],
            body["binding"],
            body["limits"],
            body["inputs"],
        )
        if not all(isinstance(part, dict) for part in (op, binding, limits, inputs)):
            raise WireError()
        effect = op.get("effect")
        if set(op) != {"id", "digest", "effect"} or effect not in _EFFECTS:
            raise WireError()
        ref = OperationRef(_text(op["id"]), _text(op["digest"]), effect)
        if binding.get("run_kind") not in _RUN_KINDS or set(binding) != {
            "workspace",
            "run_id",
            "step_id",
            "call_id",
            "attempt",
            "inputs_digest",
            "run_kind",
        }:
            raise WireError()
        bound = Binding(
            _text(binding["workspace"]),
            _text(binding["run_id"]),
            _text(binding["step_id"]),
            _text(binding["call_id"]),
            _whole(binding["attempt"]),
            _text(binding["inputs_digest"]),
            binding["run_kind"],
        )
        if set(limits) != {"seconds", "max_output_bytes", "max_model_tokens"}:
            raise WireError()
        seconds = limits["seconds"]
        if type(seconds) not in (int, float) or not 0 < seconds <= 600:
            raise WireError()
        limit = CallLimits(
            float(seconds), _whole(limits["max_output_bytes"]), _whole(limits["max_model_tokens"])
        )
        return BrokerCall(ref, inputs, bound, limit)
    except WireError:
        raise
    except (KeyError, TypeError, ValueError):
        raise WireError() from None


def answer_to_json(answer: Answer) -> dict[str, Any]:
    observation = asdict(answer.observation)
    return {
        "status": answer.status,
        "output": dict(answer.output) if answer.output is not None else None,
        "observation": observation,
        "reason_code": answer.reason_code,
    }


def answer_from_json(body: object) -> Answer:
    try:
        if not isinstance(body, dict) or body.get("status") not in _STATUSES:
            raise WireError()
        seen = body["observation"]
        answered = seen["answered_by"]
        who: ModelAnswered | SourceAnswered | None = None
        if isinstance(answered, dict) and set(answered) == {"requested", "served", "prompt_digest"}:
            who = ModelAnswered(
                _text(answered["requested"]),
                _text(answered["served"]),
                _text(answered["prompt_digest"]),
            )
        elif isinstance(answered, dict) and set(answered) == {"name", "version", "data"}:
            if answered["data"] not in ("synthetic", "live"):
                raise WireError()
            who = SourceAnswered(
                _text(answered["name"]), _text(answered["version"]), answered["data"]
            )
        elif answered is not None:
            raise WireError()
        digest = seen["output_digest"]
        observation = Observation(
            _text(digest) if digest is not None else None,
            _text(seen["started_at"]),
            _text(seen["ended_at"]),
            who,
            _whole(seen["input_tokens"]),
            _whole(seen["output_tokens"]),
        )
        # Only a listed code crosses: no words, no values (REASON_CODES). The answer itself
        # refuses an unknown code or a code on an ``ok`` answer.
        code = body["reason_code"]
        if code is not None and (type(code) is not str or code not in REASON_CODES):
            raise WireError()
        if set(body) != {"status", "output", "observation", "reason_code"}:
            raise WireError()
        output = body["output"]
        if output is not None and not isinstance(output, dict):
            raise WireError()
        return Answer(body["status"], observation, output, reason_code=code)
    except WireError:
        raise
    except (KeyError, TypeError, ValueError):
        raise WireError() from None
