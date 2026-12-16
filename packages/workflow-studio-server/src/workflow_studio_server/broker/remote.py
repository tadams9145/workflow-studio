"""``studio``'s connection to the broker service (``06-SPECS.md`` 4.3; ``STUDIO_BROKER``).

With the broker as a separate process, ``studio`` holds no model adapter and no source
credential: it holds this client, which sends one call at a time with a token for
``STUDIO_BROKER_AUDIENCE``. A failed connection, a refusal of the token or a malformed answer
raises, and the broker client treats that as a lost connection and tries again (4.4).
"""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from time import monotonic
from typing import Any, cast
from urllib.parse import urlsplit

from ..contracts import Operation
from ..interfaces.broker import BrokerCall, Observation
from .attachment_operations import FETCH_REF
from .attachment_wire import download_encoded_limit
from .core import Answer, BrokerLog
from .gateway import Response, Transport, takes_keyword, token_within, urllib_transport
from .service import INVOKE_PATH
from .wire import answer_from_json, call_to_json

_MOST = 8 * 1024 * 1024
# Room in an answer for everything but its output: the observation and the JSON around it.
_ENVELOPE = 64 * 1024


def answer_bound(call: BrokerCall) -> int:
    """The most of an answer the client reads for this call, decided before reading.

    For ``fetch-attachment`` it is the call's own output limit, at most lane 9I's
    ``download_encoded_limit()`` (7,056,044 bytes for 5 MiB), which already counts the whole
    answer: the file's encoding, the observation and the envelope. Any other call may have its
    output limit and the envelope, never more than 8 MiB."""
    if call.operation == FETCH_REF:
        return max(0, min(call.limits.max_output_bytes, download_encoded_limit()))
    return min(_MOST, max(0, call.limits.max_output_bytes) + _ENVELOPE)


class BrokerUnreachable(Exception):
    """The broker service did not give a usable answer."""


class RemoteBroker:
    def __init__(
        self,
        address: str,
        audience: str,
        token: Callable[[str], str],
        *,
        transport: Transport = urllib_transport,
        profile: str = "development",
    ) -> None:
        parts = urlsplit(address)
        local = parts.scheme == "http" and parts.hostname == "127.0.0.1"
        if not (parts.scheme == "https" or local) or parts.path not in ("", "/"):
            raise ValueError("Set STUDIO_BROKER to the broker's https address, or inprocess.")
        self._url = address.rstrip("/") + INVOKE_PATH
        self._audience = audience
        self._token = token
        self._transport = transport
        self._bounded = takes_keyword(transport, "max_body")
        self.profile = profile
        self.log = BrokerLog()

    def invoke(self, call: BrokerCall) -> Answer:
        began = monotonic()
        body = json.dumps(call_to_json(call), separators=(",", ":")).encode()
        # The token is asked for within the call's own time, and the call has only what is left:
        # the client's limit (4.4) holds from before the token to the answer's last byte.
        token = token_within(self._token, self._audience, call.limits.seconds)
        remaining = call.limits.seconds - (monotonic() - began)
        if remaining <= 0:
            stamp = datetime.now(UTC).isoformat()
            return Answer(
                "timeout", Observation(None, stamp, stamp, None), reason_code="client_timeout"
            )
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
        bound = answer_bound(call)
        if self._bounded:
            bounded = cast(Callable[..., Response], self._transport)
            response: Response = bounded(self._url, headers, body, remaining, max_body=bound)
        else:
            response = self._transport(self._url, headers, body, remaining)
        if response.status != 200:
            raise BrokerUnreachable()
        if len(response.body) > bound:
            # Larger than this call allows: refused, never parsed, and not a lost connection.
            stamp = datetime.now(UTC).isoformat()
            return Answer(
                "limited", Observation(None, stamp, stamp, None), reason_code="output_too_large"
            )
        try:
            return answer_from_json(json.loads(response.body))
        except ValueError:
            raise BrokerUnreachable() from None

    def source_version(self, workspace: str, operation: Operation) -> Mapping[str, Any] | None:
        """Nothing local stands for the source's version: studio's client asks the broker by
        reading again through ``invoke`` (client.py, ``reread``), and refuses if it cannot."""
        return None


def from_environment(environ: Mapping[str, str]) -> RemoteBroker | None:
    """``None`` for the in-process broker; otherwise the service at ``STUDIO_BROKER``."""
    address = environ.get("STUDIO_BROKER") or "inprocess"
    if address == "inprocess":
        return None
    audience = environ.get("STUDIO_BROKER_AUDIENCE", "")
    if not audience or not audience.isascii() or not audience.isprintable():
        raise ValueError("Set STUDIO_BROKER_AUDIENCE when STUDIO_BROKER is an address.")
    from .gateway import ManagedIdentityToken

    return RemoteBroker(
        address,
        audience,
        ManagedIdentityToken(environ),
        profile=environ.get("STUDIO_PROFILE", "development"),
    )
