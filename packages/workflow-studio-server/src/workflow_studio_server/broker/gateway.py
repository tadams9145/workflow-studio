"""The ``gateway`` model adapter (``06-SPECS.md`` 4.6).

It calls the customer's model-serving gateway in the chat-completions format, naming the served
model in ``BROKER_MODEL_DEPLOYMENT``, asking for output in the operation's shape and for the
lowest randomness. Nothing is known of the gateway yet and nothing has called one: every test
gives it a stand-in transport. Building it calls nothing.
"""

import http.client
import inspect
import json
import socket
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import urlencode, urlsplit

from ..contracts import Operation, encoded
from ..interfaces.limits import LIMITS
from ..model_adapter import AdapterSettingError, Reply
from .adapters import PromptTooLarge, TimedOut, Unreachable, messages


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes


# A transport sends one POST. Only a proven pre-connection failure may signal
# Unreachable(False). A disconnect before the response headers can follow a complete POST.
Transport = Callable[[str, Mapping[str, str], bytes, float], Response]
TokenProvider = Callable[[str], str]

_MAX_BODY = 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A credentialed request goes to its configured address only. urllib would follow a
    redirect from a POST as a GET to any address the answer names, carrying the request's
    ``Authorization`` header with it; here a redirect is an answer like any other non-200."""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


def credentialed_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    """urllib's opener with redirects refused. Tests add an in-process network stand-in."""
    return urllib.request.build_opener(_NoRedirect(), *handlers)


class _Deadline:
    """One call's time, from before it resolves its address until its last byte is read.

    A socket timeout bounds each wait on its own, so an answer that trickles in could take far
    longer than the call allows. Here each address tried is given only the time left, and a
    timer shuts the call's socket down when the call's time is up, wherever the call is:
    connecting, a proxy's tunnel, a TLS handshake, sending, or reading the headers or the body
    of a success or an error. The timer is cancelled, and its thread finished, before the call
    returns, and the socket is closed.

    One stage is not interruptible: name resolution (``getaddrinfo``). It counts against the
    time, and nothing is connected once the time has passed, but a resolver slower than the
    whole call overruns it by its own delay (``_connect``)."""

    def __init__(self, seconds: float) -> None:
        self.at = monotonic() + max(0.0, seconds)
        self.expired = False
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()
        self._timer = threading.Timer(max(0.0, seconds), self._expire)
        self._timer.daemon = True

    def remaining(self) -> float:
        return max(0.0, self.at - monotonic())

    def attach(self, sock: socket.socket) -> None:
        with self._lock:
            self._socket = sock
            if self.expired:
                _shut(sock)

    def _expire(self) -> None:
        with self._lock:
            self.expired = True
            if self._socket is not None:
                _shut(self._socket)

    def __enter__(self) -> "_Deadline":
        self._timer.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._timer.cancel()
        self._timer.join()
        with self._lock:
            if self._socket is not None:
                try:
                    self._socket.close()
                except OSError:
                    pass


def _timed_out(error: BaseException) -> bool:
    reason = getattr(error, "reason", None)
    return isinstance(error, TimeoutError) or isinstance(reason, TimeoutError)


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # Already closed: the call is over either way.


def _connect(
    deadline: _Deadline, address: tuple[str, int], source_address: Any = None
) -> socket.socket:
    """``socket.create_connection`` within ``deadline``: each address tried gets only the time
    left, and its socket is handed to the deadline before it connects, so that what follows on
    it (a proxy's tunnel, a TLS handshake, the request) is cut off at the deadline too.

    Name resolution is the one stage nothing here can interrupt: the platform's resolver
    (``getaddrinfo``) cannot be cancelled. The deadline is checked before it and after it, and
    nothing is connected once it has passed; a resolver that is slow can still overrun the
    deadline by as long as its own timeout. An address that is already numeric resolves at
    once."""
    host, port = address
    if deadline.remaining() <= 0:
        raise TimeoutError()
    found = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    failure: OSError | None = None
    for family, kind, protocol, _, where in found:
        remaining = deadline.remaining()
        if remaining <= 0:
            raise TimeoutError()
        sock = socket.socket(family, kind, protocol)
        deadline.attach(sock)
        try:
            sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect(where)
            return sock
        except OSError as error:
            failure = error
            sock.close()
    if deadline.remaining() <= 0:
        raise TimeoutError()
    raise failure or OSError("no address to connect to")


def _deadline_handlers(deadline: _Deadline) -> tuple[urllib.request.BaseHandler, ...]:
    """urllib's two HTTP handlers, with connections whose every socket belongs to ``deadline``
    from before it connects."""

    def create(address: tuple[str, int], timeout: float, source_address: Any = None) -> Any:
        try:
            return _connect(deadline, address, source_address)
        except TimeoutError:
            raise
        except OSError:
            if deadline.expired or deadline.remaining() <= 0:
                raise TimedOut() from None
            # No socket connected. This is the only place the transport can prove
            # that resending under the same reservation won't repeat provider work.
            raise Unreachable(False) from None

    class Http(http.client.HTTPConnection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._create_connection = create

    class Https(http.client.HTTPSConnection):
        def __init__(self, *args: Any, context: ssl.SSLContext | None = None, **kwargs: Any):
            tls = context or ssl.create_default_context()
            super().__init__(*args, context=tls, **kwargs)
            self._create_connection = create
            self._tls = tls

        def connect(self) -> None:
            # http.client's own connect, with the handshake taken apart from the wrap. Wrapping
            # moves the raw socket's descriptor into the TLS socket, and the TLS socket keeps
            # the timeout the raw one connected with: so the deadline is handed the TLS socket
            # before the handshake, and the handshake has only the time the connect and any
            # proxy tunnel left.
            http.client.HTTPConnection.connect(self)
            server_hostname = vars(self).get("_tunnel_host") or self.host
            self.sock = self._tls.wrap_socket(
                self.sock, server_hostname=server_hostname, do_handshake_on_connect=False
            )
            deadline.attach(self.sock)
            remaining = deadline.remaining()
            if remaining <= 0:
                raise TimeoutError()
            self.sock.settimeout(remaining)
            self.sock.do_handshake()

    class HttpHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(Http, req)

    class HttpsHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(Https, req, context=ssl.create_default_context())

    return HttpHandler(), HttpsHandler()


def token_within(token: Callable[..., str], audience: str, seconds: float) -> str:
    """Ask ``token`` for a token, giving it ``seconds`` where it takes a time limit."""
    if takes_keyword(token, "seconds"):
        return token(audience, seconds=seconds)
    return token(audience)


def takes_keyword(function: Callable[..., Any], name: str) -> bool:
    """Whether ``function`` takes the keyword ``name``. One that does not is called as before."""
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


# Tests replace this with an opener over an in-process network stand-in. Left as ``None``,
# every call that carries a token or the platform's identity header gets its own opener, with
# redirects refused and its whole time bounded.
_opener: urllib.request.OpenerDirector | None = None


def _open(request: urllib.request.Request, deadline: _Deadline) -> Any:
    opener = _opener or credentialed_opener(*_deadline_handlers(deadline))
    return opener.open(request, timeout=max(deadline.remaining(), 0.001))


def urllib_transport(
    url: str,
    headers: Mapping[str, str],
    body: bytes,
    seconds: float,
    *,
    max_body: int = _MAX_BODY,
) -> Response:
    """One POST, within ``seconds`` in all. At most ``max_body + 1`` bytes of the answer are
    ever read, so a caller that finds ``max_body`` bytes exceeded knows the answer was too large
    without holding it. The model gateway keeps the default; the broker client passes each
    call's own bound. Past ``seconds`` it raises ``TimedOut``, from connecting to the last byte;
    name resolution alone can overrun, by as long as the platform's resolver takes
    (``_Deadline``)."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    with _Deadline(seconds) as deadline:
        try:
            try:
                with _open(request, deadline) as answer:
                    response = Response(answer.status, answer.read(max_body + 1))
            except urllib.error.HTTPError as error:
                with error:
                    response = Response(error.code, error.read(max_body + 1))
        except TimeoutError:
            raise TimedOut() from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
            # The socket's own timeout (the time left when it connected) can end a wait a moment
            # before the deadline's timer does; urllib reports that wrapped in a URLError.
            if deadline.expired or _timed_out(error):
                raise TimedOut() from None
            raise Unreachable(True) from None
        if deadline.expired:
            # The socket was shut at the deadline: what was read may be cut short.
            raise TimedOut()
        return response


class ManagedIdentityToken:
    """A token for an audience, issued to the broker's managed identity by the platform.

    The platform's identity endpoint and its header are read from the environment the
    container platform sets, at the moment of the call, and never logged.
    """

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = environ

    def __call__(self, audience: str, *, seconds: float = 5) -> str:
        endpoint = self._environ.get("IDENTITY_ENDPOINT")
        header = self._environ.get("IDENTITY_HEADER")
        if not endpoint or not header:
            raise Unreachable(False)
        params = {"resource": audience, "api-version": "2019-08-01"}
        if client_id := self._environ.get("AZURE_CLIENT_ID"):
            params["client_id"] = client_id
        request = urllib.request.Request(
            f"{endpoint}?{urlencode(params)}",
            headers={"X-IDENTITY-HEADER": header},
        )
        try:
            with _Deadline(min(5.0, seconds)) as deadline:
                try:
                    with _open(request, deadline) as answer:
                        token = json.loads(answer.read(64 * 1024))["access_token"]
                except urllib.error.HTTPError as error:
                    error.close()  # its answer holds the socket open until it is closed
                    raise
                if deadline.expired:
                    raise TimeoutError()
        except Exception:
            raise Unreachable(False) from None
        if not isinstance(token, str) or not token:
            raise Unreachable(True)
        return token


class GatewayAdapter:
    """Asks the gateway for one operation's output. It decides nothing about the answer."""

    def __init__(
        self,
        *,
        endpoint: str,
        deployment: str,
        audience: str,
        token: TokenProvider,
        operations: Callable[[str], Operation | None],
        transport: Transport = urllib_transport,
        seconds: float = 60,
    ) -> None:
        self._endpoint = endpoint
        self._deployment = deployment
        self._audience = audience
        self._token = token
        self._operations = operations
        self._transport = transport
        self._seconds = seconds

    def invoke(self, operation_id: str, inputs: Mapping[str, object]) -> Reply:
        return self.invoke_bounded(
            operation_id, inputs, max_model_tokens=LIMITS["model_tokens_per_run"].default
        )

    def invoke_bounded(
        self, operation_id: str, inputs: Mapping[str, object], *, max_model_tokens: int
    ) -> Reply:
        began = monotonic()
        operation = self._operations(operation_id)
        if operation is None:
            return Reply("refused", None, self._deployment, "none")
        prompt = messages(operation, dict(inputs))
        # Chat completions cap output only. Reserve one token per serialized
        # message byte, including framing. Exact tokenizer and gateway
        # overhead still require verification with the deployment's provider.
        completion_limit = max_model_tokens - len(encoded(prompt).encode())
        if completion_limit <= 0:
            raise PromptTooLarge()
        body = json.dumps(
            {
                "model": self._deployment,
                "messages": prompt,
                "max_tokens": completion_limit,
                "temperature": 0,
                "response_format": {"type": "json_object"},
            },
            separators=(",", ":"),
        ).encode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token_within(self._token, self._audience, self._seconds),
        }
        # The token was asked for within the adapter's time; the call has only what is left.
        remaining = self._seconds - (monotonic() - began)
        if remaining <= 0:
            raise TimedOut()
        response = self._transport(self._endpoint, headers, body, remaining)
        if len(response.body) > _MAX_BODY:
            return Reply("unavailable", None, self._deployment, "none")
        try:
            answer = json.loads(response.body)
            if not isinstance(answer, dict):
                raise ValueError()
        except ValueError:
            if response.status != 200:
                return Reply("unavailable", None, self._deployment, "none")
            return Reply("candidate", None, self._deployment, self._deployment)
        usage = _usage(answer.get("usage"), max_model_tokens)
        if response.status != 200:
            error = answer.get("error")
            if (
                response.status in (400, 403, 451)
                and isinstance(error, dict)
                and error.get("code") == "content_filter"
            ):
                return Reply("refused", None, self._deployment, self._deployment, *usage)
            return Reply("unavailable", None, self._deployment, "none", *usage)
        served = answer.get("model")
        try:
            content = answer["choices"][0]["message"]["content"]
            output = json.loads(content) if isinstance(content, str) else None
        except (ValueError, TypeError, KeyError, IndexError):
            output = None
        return Reply(
            "candidate",
            output if isinstance(output, dict) else None,
            self._deployment,
            served if isinstance(served, str) else "none",
            *usage,
        )


def _usage(raw: object, reserved: int) -> tuple[int, int]:
    """Incomplete counts cannot refund a reservation or hide a known overrun."""
    if not isinstance(raw, dict):
        return 0, 0

    def count(value: object) -> int:
        return value if type(value) is int and 0 <= value < 10**9 else 0

    prompt = count(raw.get("prompt_tokens"))
    completion = count(raw.get("completion_tokens"))
    total = count(raw.get("total_tokens", prompt + completion))
    if prompt and completion and total == prompt + completion:
        return prompt, completion
    if total > max(reserved, prompt + completion):
        return total, 0
    if prompt + completion > reserved:
        return prompt, completion
    return 0, 0


def from_environment(environ: Mapping[str, str]) -> GatewayAdapter:
    """Build the adapter from its three settings. A setting is named; its value never is."""
    values = {}
    for name in ("BROKER_MODEL_ENDPOINT", "BROKER_MODEL_DEPLOYMENT", "BROKER_MODEL_AUDIENCE"):
        value = environ.get(name, "")
        if not value or not value.isascii() or not value.isprintable():
            raise AdapterSettingError(f"Set {name} for the gateway model adapter.")
        values[name] = value
    if urlsplit(values["BROKER_MODEL_ENDPOINT"]).scheme != "https":
        raise AdapterSettingError("BROKER_MODEL_ENDPOINT must be an https address.")
    from .table import shipped_operations

    shipped = {operation.id: operation for operation in shipped_operations()}
    return GatewayAdapter(
        endpoint=values["BROKER_MODEL_ENDPOINT"],
        deployment=values["BROKER_MODEL_DEPLOYMENT"],
        audience=values["BROKER_MODEL_AUDIENCE"],
        token=ManagedIdentityToken(environ),
        operations=shipped.get,
    )
