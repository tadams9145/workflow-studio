"""HTTP transport for the pricing source's fixed, bounded collection of GETs."""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from time import monotonic
from typing import Any

import httpx
from pydantic import AwareDatetime, TypeAdapter

from ..strict_json import _invalid_constant, _unique_object, check_depth
from .pricing_source import (
    AS_OF_HEADER,
    DATA_HEADER,
    FILE_LIMIT,
    JSON_LIMIT,
    READS,
    VERSION_HEADER,
    Identifier,
    Observation,
    Read,
    SourceAnswer,
    SourceError,
)

_version = TypeAdapter(Identifier)
_timestamp = TypeAdapter(AwareDatetime)


class HttpContractSource:
    def __init__(
        self,
        endpoint: str,
        expected_data: str,
        *,
        source: str = "pricing",
        transport: httpx.BaseTransport | None = None,
        auth: httpx.Auth | None = None,
        timeout: float = 10,
        max_attachment_bytes: int = FILE_LIMIT,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        url = httpx.URL(endpoint)
        if (
            url.scheme not in {"http", "https"}
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
        ):
            raise ValueError("invalid_source_endpoint")
        if auth is not None and url.scheme != "https" and url.host != "127.0.0.1":
            # A source credential travels only over https, or to this machine. The request
            # never follows a redirect (``follow_redirects=False``), so it reaches no other host.
            raise ValueError("invalid_source_endpoint")
        if expected_data not in {"synthetic", "live"}:
            raise ValueError("invalid_source_data_expectation")
        if timeout <= 0:
            raise ValueError("invalid_source_timeout")
        if type(max_attachment_bytes) is not int or not 0 < max_attachment_bytes <= FILE_LIMIT:
            raise ValueError("invalid_source_attachment_limit")
        self.endpoint = str(url).rstrip("/")
        self.synthetic = expected_data == "synthetic"
        self.name = source
        self.timeout = timeout
        self.clock = clock
        self.transport = transport
        self.auth = auth
        self.max_attachment_bytes = max_attachment_bytes

    @classmethod
    def from_settings(
        cls, endpoint: str, name: str, settings: Mapping[str, str]
    ) -> "HttpContractSource":
        return cls(endpoint, settings.get(f"BROKER_SOURCE_{name.upper()}_DATA", ""), source=name)

    def read(
        self, operation: str, *, time_limit: float | None = None, **params: str
    ) -> SourceAnswer:
        contract = READS.get(operation)
        if contract is None:
            raise SourceError("unknown_read")
        try:
            query = contract.parameters(**params)
        except (TypeError, ValueError):
            raise SourceError("malformed") from None
        timeout = self.timeout if time_limit is None else min(self.timeout, time_limit)
        deadline = monotonic() + timeout
        with httpx.Client(
            follow_redirects=False, trust_env=False, transport=self.transport, auth=self.auth
        ) as client:
            for attempt in range(2):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise SourceError("timeout")
                started = False
                try:
                    with client.stream(
                        "GET",
                        f"{self.endpoint}/v1/{operation}",
                        params=query,
                        timeout=remaining,
                        headers={"Accept-Encoding": "identity"},
                    ) as response:
                        started = True
                        return self._read_answer(response, contract, deadline)
                except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                    if started or attempt == 1:
                        status = (
                            "timeout"
                            if isinstance(error, httpx.TimeoutException)
                            else "unavailable"
                        )
                        raise SourceError(status) from None
                except httpx.TimeoutException:
                    raise SourceError("timeout") from None
                except httpx.HTTPError:
                    raise SourceError("unavailable") from None
        raise AssertionError("source attempt exited without an answer")

    def _read_answer(
        self, response: httpx.Response, contract: Read, deadline: float
    ) -> SourceAnswer:
        marker = response.headers.get(DATA_HEADER)
        if marker != ("synthetic" if self.synthetic else None):
            raise SourceError("refused")
        if response.status_code == 429:
            raise SourceError("limited")
        if response.status_code >= 500:
            raise SourceError("unavailable")
        if response.status_code != 200:
            raise SourceError("refused")

        max_size = self.max_attachment_bytes if contract.output is None else JSON_LIMIT
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        body = bytearray()
        try:
            version = _version.validate_python(response.headers.get(VERSION_HEADER))
            raw_time = response.headers.get(AS_OF_HEADER)
            as_of = _timestamp.validate_python(raw_time if raw_time is not None else self.clock())
            declared = response.headers.get("Content-Length")
            if declared is not None and int(declared) > max_size:
                raise SourceError("limited")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise SourceError("malformed")
            chunks = (response.content,) if response.is_stream_consumed else response.iter_raw()
            for chunk in chunks:
                if monotonic() >= deadline:
                    raise SourceError("timeout")
                if len(chunk) > max_size - len(body):
                    raise SourceError("limited")
                body.extend(chunk)
            if declared is not None and int(declared) != len(body):
                raise SourceError("malformed")
            data: Any = bytes(body)
            if contract.output is not None:
                if content_type != "application/json":
                    raise SourceError("malformed")
                raw = body.decode("utf-8")
                check_depth(raw)
                json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
                value = contract.output.validate_json(raw, strict=True)
                data = contract.output.dump_python(value, mode="json")
            elif not content_type:
                raise SourceError("malformed")
        except (ValueError, RecursionError):
            raise SourceError("malformed") from None
        return SourceAnswer(
            data, Observation(self.name, version, self.synthetic, as_of), content_type
        )
