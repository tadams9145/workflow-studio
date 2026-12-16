"""Limits, their defaults, settings and refusal codes (``06-SPECS.md`` 10 and 4.5; lanes 7G, 7D).

A missing setting takes the default. A malformed one stops the start with a message that
names the setting and never its value (section 1).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Keeper = Literal["api", "broker_client", "broker"]

KIB = 1024
MIB = 1024 * KIB


@dataclass(frozen=True)
class Limit:
    setting: str
    default: int
    code: str
    keeper: Keeper


LIMITS: Mapping[str, Limit] = {
    "request_body_bytes": Limit(
        "STUDIO_LIMIT_REQUEST_BODY_BYTES", 256 * KIB, "request_too_large", "api"
    ),
    "person_requests_per_hour": Limit(
        "STUDIO_LIMIT_PERSON_REQUESTS_PER_HOUR", 60, "request_rate_limited", "api"
    ),
    "application_requests_per_hour": Limit(
        "STUDIO_LIMIT_APPLICATION_REQUESTS_PER_HOUR", 600, "request_rate_limited", "api"
    ),
    "case_runs_per_hour": Limit("STUDIO_LIMIT_CASE_RUNS_PER_HOUR", 120, "case_run_limited", "api"),
    "queued_runs": Limit("STUDIO_LIMIT_QUEUED_RUNS", 100, "queue_full", "api"),
    "api_calls_per_minute": Limit(
        "STUDIO_LIMIT_API_CALLS_PER_MINUTE", 600, "api_rate_limited", "api"
    ),
    "model_calls_per_run": Limit(
        "STUDIO_LIMIT_MODEL_CALLS_PER_RUN", 4, "model_calls_limited", "broker_client"
    ),
    "model_tokens_per_run": Limit(
        "STUDIO_LIMIT_MODEL_TOKENS_PER_RUN", 60_000, "model_tokens_limited", "broker_client"
    ),
    "model_tokens_per_day": Limit(
        "STUDIO_LIMIT_MODEL_TOKENS_PER_DAY", 5_000_000, "model_budget_spent", "broker_client"
    ),
    "attachments_per_request": Limit(
        "BROKER_LIMIT_ATTACHMENTS_PER_REQUEST", 10, "limited", "broker"
    ),
    "attachment_bytes": Limit("BROKER_LIMIT_ATTACHMENT_BYTES", 5 * MIB, "limited", "broker"),
    "source_reads_per_minute": Limit(
        "BROKER_LIMIT_SOURCE_READS_PER_MINUTE", 120, "limited", "broker"
    ),
    "model_calls_per_minute": Limit("BROKER_LIMIT_MODEL_CALLS_PER_MINUTE", 30, "limited", "broker"),
    "input_bytes": Limit("BROKER_LIMIT_INPUT_BYTES", 256 * KIB, "limited", "broker"),
    "output_bytes": Limit("BROKER_LIMIT_OUTPUT_BYTES", 1 * MIB, "limited", "broker"),
    "attachment_output_bytes": Limit(
        "BROKER_LIMIT_ATTACHMENT_OUTPUT_BYTES", 5 * MIB, "limited", "broker"
    ),
}


class LimitSettingError(ValueError):
    """Names the malformed setting, never its value."""


def read_limits(environ: Mapping[str, str], keeper: Keeper) -> dict[str, int]:
    """The limits one keeper enforces, from the environment, with defaults."""
    values: dict[str, int] = {}
    for name, limit in LIMITS.items():
        if limit.keeper != keeper:
            continue
        raw = environ.get(limit.setting)
        if raw is None:
            values[name] = limit.default
            continue
        if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
            raise LimitSettingError(f"{limit.setting} must be a positive whole number.")
        values[name] = int(raw)
    return values
