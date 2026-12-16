"""Prove the broker client's answer reader over a real loopback connection (lane 7D; 06-SPECS 4.5).

The test suite opens no socket, so an in-memory transport there would bypass the one thing this
checks: that ``gateway.urllib_transport`` reads at most the bound it is given, and that
``RemoteBroker`` gives each call its own bound, so a 5 MiB attachment crosses and a larger
answer does not.

Four parts, on this machine's loopback interface only, with synthetic bytes, a synthetic token
and no source:

1. **The reader at its edge.** A plain HTTP server answers with exactly the bound, and with
   more. The reader returns the first whole and stops the second at the bound plus one byte.
2. **The whole round trip.** The real broker service app, served by uvicorn on an ephemeral
   loopback port, answers ``fetch-attachment`` (lane 9I's canonical reference) for a file of
   exactly 5 MiB, decoded with 9I's ``Download.from_wire``; a file one byte larger is refused
   by the broker as ``limited``; and the reader's old fixed 1 MiB cut would have refused the
   5 MiB answer. The download's bound is lane 9I's 7,056,044 bytes, counted once.
3. **The whole call's time.** A server that answers slowly (the body of a success, the body of
   an error, or the headers themselves, each byte inside a socket timeout) is cut off at the
   call's deadline, not after; a quick answer is unaffected; and no thread or descriptor is
   left behind.
4. **Before the socket is connected.** The same deadline holds from the first stage: the token
   (an injected slow provider, and the platform's identity request against a slow local
   endpoint), a connect that never completes (127.0.0.2, which macOS routes to its loopback
   interface and no one answers; elsewhere the check says it cannot run), several addresses in
   turn, a proxy that never answers CONNECT, a proxy whose slow tunnel leaves little time for a
   TLS handshake that then stalls, and a TLS handshake that never completes. Name
   resolution cannot be interrupted: a slow resolver is measured, and the overrun recorded.

    python scripts/broker_attachment_loopback_check.py

Prints one value-free line per check and exits 0 only if every check holds.
"""

import http.server
import json
import os
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "packages" / "workflow-studio-sdk" / "src")]

from workflow_studio_server.broker import service as broker_service  # noqa: E402
from workflow_studio_server.broker.attachment_operations import FETCH_REF  # noqa: E402
from workflow_studio_server.broker.attachment_wire import download_encoded_limit  # noqa: E402
from workflow_studio_server.broker.attachments import Download  # noqa: E402
from workflow_studio_server.broker.gateway import urllib_transport  # noqa: E402
from workflow_studio_server.broker.pricing_source import (  # noqa: E402
    FILE_LIMIT,
    Observation,
    SourceAnswer,
    SourceError,
)
from workflow_studio_server.broker.remote import BrokerUnreachable, RemoteBroker, answer_bound  # noqa: E402
from workflow_studio_server.interfaces.broker import (  # noqa: E402
    CallLimits,
    DownloadPin,
    SourceAnswered,
    download_binding,
)

TENANT = "00000000-0000-4000-8000-0000000000aa"
AUDIENCE = "00000000-0000-4000-8000-0000000000bb"
CALLER = "00000000-0000-4000-8000-0000000000cc"
TOKEN = "synthetic-loopback-token"
SETTINGS = {
    "BROKER_ENTRA_TENANT_ID": TENANT,
    "BROKER_AUDIENCE": AUDIENCE,
    "BROKER_ALLOWED_CALLER": CALLER,
    "BROKER_MODEL_ADAPTER": "none",
}
results: list[tuple[str, bool]] = []


def check(name: str, held: bool) -> None:
    results.append((name, held))
    print(f"{'ok  ' if held else 'FAIL'} {name}", flush=True)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


# --- 1. the reader at its edge ------------------------------------------------------------

BOUND = 64 * 1024


class Edge(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        size = BOUND if self.path == "/exact" else 3 * BOUND
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        try:
            self.wfile.write(b"x" * size)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The reader stopped early, as it should.

    def log_message(self, *_: object) -> None:
        pass


def reader_at_its_edge() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Edge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        exact = urllib_transport(base + "/exact", {}, b"{}", 10, max_body=BOUND)
        check("reader: an answer of exactly the bound is read whole", len(exact.body) == BOUND)
        over = urllib_transport(base + "/over", {}, b"{}", 10, max_body=BOUND)
        check(
            "reader: a larger answer is read only to the bound plus one byte",
            len(over.body) == BOUND + 1,
        )
    finally:
        server.shutdown()
        server.server_close()


# --- 2. the whole round trip --------------------------------------------------------------


class Caller:
    object_id, kind, roles = CALLER, "application", ("BrokerCaller",)


def verify(raw: str) -> Caller:
    if raw != TOKEN:
        raise ValueError("not the synthetic token")
    return Caller()


class FileSource:
    """One synthetic file per request, of the size the request ID names. Nothing is fetched."""

    def __init__(self) -> None:
        self.files = {
            "REQ-EXACT": b"a" * FILE_LIMIT,
            "REQ-OVER": b"b" * (FILE_LIMIT + 1),
        }

    def read(self, operation: str, *, time_limit: float | None = None, **params: str) -> object:
        seen = Observation("pricing", "loopback-1", True, datetime.now(UTC))
        data = self.files.get(params.get("request_id", ""))
        if data is None:
            raise SourceError("refused")
        if operation == "attachments":
            info = {
                "attachment_id": "doc-1",
                "name": "synthetic.txt",
                "media_type": "text/plain",
                "size": len(data),
                "bytes_digest": sha256(data).hexdigest(),
            }
            return SourceAnswer([info], seen, "application/json")
        if operation == "attachment":
            return SourceAnswer(data, seen, "text/plain")
        raise SourceError("refused")


def pin_for(request_id: str, data: bytes) -> DownloadPin:
    return DownloadPin(request_id, "e1", "doc-1", sha256(data).hexdigest(), len(data), "text/plain")


def round_trip() -> None:
    import uvicorn

    broker, app = broker_service.build(SETTINGS, verify)
    source = FileSource()
    broker.contract_source = source
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    try:
        remote = RemoteBroker(f"http://127.0.0.1:{port}", AUDIENCE, lambda audience: TOKEN)
        limits = CallLimits(20, download_encoded_limit(), 0)

        data = source.files["REQ-EXACT"]
        pin = pin_for("REQ-EXACT", data)
        call = _call(pin, limits)
        answer = remote.invoke(call)
        check(
            "round trip: the download's bound is 7,056,044 bytes, envelope counted once",
            answer_bound(call) == 7_056_044 == download_encoded_limit(),
        )
        check("round trip: a file of exactly 5 MiB is answered ok", answer.status == "ok")
        if answer.status == "ok":
            body = len(json.dumps(_wire(answer)).encode())
            check(
                "round trip: its answer is larger than the old 1 MiB cut and within the bound",
                1024 * 1024 + 1 < body <= answer_bound(call),
            )
            seen = answer.observation.answered_by
            assert isinstance(seen, SourceAnswered)
            file = Download.from_wire(
                answer.output,
                observation=Observation(seen.name, seen.version, True, datetime.now(UTC)),
                expected_digest=pin.bytes_digest,
                expected_size=pin.size,
                expected_media_type=pin.media_type,
            )
            check("round trip: 9I's decoder returns the same 5 MiB", file.data == data)

        over = source.files["REQ-OVER"]
        refused = remote.invoke(_call(pin_for("REQ-OVER", over), limits))
        check(
            "round trip: a file one byte over 5 MiB is refused as limited",
            refused.status == "limited" and refused.output is None,
        )

        def fixed_cut(
            url, headers, body, seconds
        ):  # the reader as it was: 1 MiB, whatever the call
            return urllib_transport(url, headers, body, seconds)

        old = RemoteBroker(
            f"http://127.0.0.1:{port}", AUDIENCE, lambda audience: TOKEN, transport=fixed_cut
        )
        try:
            cut = old.invoke(call).status
        except BrokerUnreachable:
            cut = "unreachable"  # the answer was cut mid-way and could not be read
        check(
            "round trip: the old fixed cut would not have let the 5 MiB answer through",
            cut != "ok",
        )
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# --- 3. the whole call's time ------------------------------------------------------------

TRICKLE = 0.2  # seconds between bytes: each wait well inside any socket timeout
DEADLINE = 1.0
STOP = threading.Event()  # tells the server's own handlers to finish once the checks are done


class JoinedServer(http.server.ThreadingHTTPServer):
    """A test server that waits for its own request threads when it closes, so that what is
    counted afterwards is the client's alone."""

    daemon_threads = False
    block_on_close = True


class Slow(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            if self.path == "/fast":
                self._head(200, 2)
                self.wfile.write(b"{}")
                return
            if self.path == "/slow-headers":
                for byte in b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}":
                    if STOP.is_set():
                        return
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                    time.sleep(TRICKLE)
                return
            self._head(500 if self.path == "/slow-error" else 200, 64)
            for _ in range(64):
                if STOP.is_set():
                    return
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(TRICKLE)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The client gave up at its deadline, as it should.

    do_GET = do_POST  # noqa: N815  (the platform's identity request is a GET)

    def _head(self, status: int, length: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(length))
        self.end_headers()
        self.wfile.flush()

    def log_message(self, *_: object) -> None:
        pass


def descriptors() -> int:
    return len(os.listdir("/dev/fd"))


def open_now() -> set[int]:
    """The descriptors open now. Listing /dev/fd opens one of its own for the listing, which
    is closed again by the time it is checked, so only those still open are kept."""
    listed = {int(fd) for fd in os.listdir("/dev/fd")}
    still = set()
    for fd in listed:
        try:
            os.fstat(fd)
        except OSError:
            continue
        still.add(fd)
    return still


def described(fd: int) -> str:
    """What a descriptor is: its kind, and for a socket its family and its two ends."""
    import stat

    try:
        mode = os.fstat(fd).st_mode
    except OSError:
        return f"{fd}: closed"
    if not stat.S_ISSOCK(mode):
        kinds = {stat.S_ISFIFO: "pipe", stat.S_ISREG: "file", stat.S_ISCHR: "device"}
        return f"{fd}: " + next((name for test, name in kinds.items() if test(mode)), oct(mode))
    probe = socket.socket(fileno=os.dup(fd))
    try:
        local = probe.getsockname()
        try:
            peer = probe.getpeername()
        except OSError:
            peer = None
        return f"{fd}: {probe.family.name} {local or '-'} -> {peer or '-'}"
    finally:
        probe.close()


def whole_call_time() -> None:
    from workflow_studio_server.broker.adapters import TimedOut

    threads, fds = threading.active_count(), descriptors()
    server = JoinedServer(("127.0.0.1", 0), Slow)
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        quick = urllib_transport(base + "/fast", {}, b"{}", DEADLINE)
        check("deadline: a quick answer is read whole", (quick.status, quick.body) == (200, b"{}"))
        for path, what in (
            ("/slow-body", "a success whose body trickles"),
            ("/slow-error", "an error whose body trickles"),
            ("/slow-headers", "an answer whose headers trickle"),
        ):
            began = time.monotonic()
            try:
                urllib_transport(base + path, {}, b"{}", DEADLINE)
                outcome = "answered"
            except TimedOut:
                outcome = "timed out"
            took = time.monotonic() - began
            check(
                f"deadline: {what} times out at the call's {DEADLINE:g} s ({took:.2f} s)",
                outcome == "timed out" and DEADLINE <= took < DEADLINE + 0.5,
            )
    finally:
        STOP.set()
        server.shutdown()
        server.server_close()  # waits for the server's own request threads
        serving.join(timeout=5)
    check(
        "deadline: no thread is left behind",
        threading.active_count() == threads,
    )
    check("deadline: no socket or descriptor is left open", descriptors() <= fds)


# --- 4. before the socket is connected --------------------------------------------------


class Stall:
    """A loopback listener that accepts, reads what it is sent, and never answers."""

    def __init__(self) -> None:
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.listener.settimeout(0.1)
        self.port = self.listener.getsockname()[1]
        self.held: list[socket.socket] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not STOP.is_set():
            try:
                conn, _ = self.listener.accept()
            except (TimeoutError, OSError):
                continue
            self.held.append(conn)

    def close(self) -> None:
        self.thread.join(timeout=5)
        for conn in self.held:
            conn.close()
        self.listener.close()


class SlowTunnel:
    """A loopback proxy that answers CONNECT only after ``delay`` and then says nothing more,
    so the TLS handshake through its tunnel never completes."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.listener.settimeout(0.1)
        self.port = self.listener.getsockname()[1]
        self.held: list[socket.socket] = []
        self.handlers: list[threading.Thread] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not STOP.is_set():
            try:
                conn, _ = self.listener.accept()
            except (TimeoutError, OSError):
                continue
            self.held.append(conn)
            handler = threading.Thread(target=self._tunnel, args=(conn,), daemon=True)
            self.handlers.append(handler)
            handler.start()

    def _tunnel(self, conn: socket.socket) -> None:
        conn.settimeout(0.1)
        request = b""
        while b"\r\n\r\n" not in request and not STOP.is_set():
            try:
                request += conn.recv(4096)
            except TimeoutError:
                continue
            except OSError:
                return
        if STOP.wait(self.delay):
            return
        try:
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        except OSError:
            return
        STOP.wait()  # the tunnel is open, and nothing ever answers the handshake

    def close(self) -> None:
        self.thread.join(timeout=5)
        for handler in self.handlers:
            handler.join(timeout=5)
        for conn in self.held:
            conn.close()
        self.listener.close()


def timed(run) -> tuple[str, float]:
    from workflow_studio_server.broker.adapters import TimedOut, Unreachable

    began = time.monotonic()
    try:
        run()
        outcome = "answered"
    except TimedOut:
        outcome = "timed out"
    except Unreachable:
        outcome = "unreachable"
    return outcome, time.monotonic() - began


def within(took: float) -> bool:
    return DEADLINE <= took < DEADLINE + 0.5


def before_the_socket() -> None:
    from workflow_studio_server.broker.gateway import ManagedIdentityToken

    STOP.clear()
    # The platform resolver keeps one connection of its own for the life of the process (on
    # macOS, to mDNSResponder), opened by the first name it resolves. Resolve one first, so the
    # count before and after is of what the calls leave, not of the resolver's own.
    socket.getaddrinfo("localhost", 80)
    threads, opened = threading.active_count(), open_now()
    slow = JoinedServer(("127.0.0.1", 0), Slow)
    serving = threading.Thread(target=slow.serve_forever, daemon=True)
    serving.start()
    stall = Stall()
    tunnels: list[SlowTunnel] = []
    slow_base = f"http://127.0.0.1:{slow.server_address[1]}"
    real_resolve = socket.getaddrinfo
    saved = {
        name: os.environ.get(name)
        for name in ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")
    }
    try:
        # The token, then the call, inside one budget.
        def slow_token(audience: str, *, seconds: float) -> str:
            time.sleep(0.6)
            return TOKEN

        remote = RemoteBroker(slow_base, AUDIENCE, slow_token)
        remote._url = slow_base + "/slow-body"  # a body that trickles past any budget
        limits = CallLimits(DEADLINE, 1024, 0)
        pin = pin_for("REQ-EXACT", b"a")
        outcome, took = timed(lambda: remote.invoke(_call(pin, limits)))
        check(
            f"before: a 0.6 s token and the call share the call's {DEADLINE:g} s ({took:.2f} s)",
            outcome == "timed out" and within(took),
        )

        identity = ManagedIdentityToken(
            {"IDENTITY_ENDPOINT": slow_base + "/slow-headers", "IDENTITY_HEADER": "synthetic"}
        )
        outcome, took = timed(lambda: identity("synthetic-audience", seconds=DEADLINE))
        check(
            f"before: the platform's identity request keeps the time it is given ({took:.2f} s)",
            outcome == "unreachable" and within(took),
        )
        outcome, took = timed(
            lambda: RemoteBroker(slow_base, AUDIENCE, identity).invoke(_call(pin, limits))
        )
        check(
            f"before: a slow token ends the call at the call's {DEADLINE:g} s ({took:.2f} s)",
            outcome == "unreachable" and within(took),
        )

        # A connect that never completes.
        probe = socket.socket()
        probe.settimeout(0.3)
        try:
            probe.connect(("127.0.0.2", stall.port))
            silent = False
        except TimeoutError:
            silent = True
        except OSError:
            silent = False
        finally:
            probe.close()
        if silent:
            outcome, took = timed(
                lambda: urllib_transport(f"http://127.0.0.2:{stall.port}/", {}, b"{}", DEADLINE)
            )
            check(
                f"before: a connect that never completes ends at the deadline ({took:.2f} s)",
                outcome == "timed out" and within(took),
            )

            def two_addresses(host, port, *args, **kwargs):
                if host == "two.invalid":
                    return [
                        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", stall.port)),
                        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", stall.port)),
                    ]
                return real_resolve(host, port, *args, **kwargs)

            socket.getaddrinfo = two_addresses
            outcome, took = timed(
                lambda: urllib_transport("http://two.invalid/", {}, b"{}", DEADLINE)
            )
            socket.getaddrinfo = real_resolve
            check(
                f"before: addresses tried in turn share one deadline ({took:.2f} s)",
                outcome == "timed out" and within(took),
            )
        else:
            check("before: no silent loopback address here; connect check not run", True)

        # A proxy that never answers CONNECT.
        os.environ.update(
            {"HTTPS_PROXY": f"http://127.0.0.1:{stall.port}", "NO_PROXY": "", "no_proxy": ""}
        )
        os.environ.pop("https_proxy", None)
        outcome, took = timed(
            lambda: urllib_transport("https://target.invalid/v1", {}, b"{}", DEADLINE)
        )
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        check(
            f"before: a proxy that never answers CONNECT ends at the deadline ({took:.2f} s)",
            outcome == "timed out" and within(took),
        )

        # A proxy that takes most of the time to open its tunnel, then a handshake that stalls:
        # the handshake must have only what the tunnel left, not a fresh socket timeout.
        tunnel = SlowTunnel(0.7)
        os.environ.update(
            {"HTTPS_PROXY": f"http://127.0.0.1:{tunnel.port}", "NO_PROXY": "", "no_proxy": ""}
        )
        os.environ.pop("https_proxy", None)
        try:
            outcome, took = timed(
                lambda: urllib_transport("https://target.invalid/v1", {}, b"{}", DEADLINE)
            )
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            tunnels.append(tunnel)
        check(
            "before: a 0.7 s tunnel then a stalled TLS handshake end at the call's "
            f"{DEADLINE:g} s ({took:.2f} s)",
            outcome == "timed out" and within(took),
        )

        # A TLS handshake that never completes.
        outcome, took = timed(
            lambda: urllib_transport(f"https://127.0.0.1:{stall.port}/", {}, b"{}", DEADLINE)
        )
        check(
            f"before: a TLS handshake that never completes ends at the deadline ({took:.2f} s)",
            outcome == "timed out" and within(took),
        )

        # Name resolution: counted against the budget, but not interruptible.
        def slow_resolver(delay: float):
            def resolve(host, port, *args, **kwargs):
                if host == "slow.invalid":
                    time.sleep(delay)
                    return real_resolve("127.0.0.1", port, *args, **kwargs)
                return real_resolve(host, port, *args, **kwargs)

            return resolve

        socket.getaddrinfo = slow_resolver(0.6)
        port = slow.server_address[1]
        outcome, took = timed(
            lambda: urllib_transport(f"http://slow.invalid:{port}/slow-body", {}, b"{}", DEADLINE)
        )
        check(
            f"before: a 0.6 s resolution counts against the {DEADLINE:g} s ({took:.2f} s)",
            outcome == "timed out" and within(took),
        )
        socket.getaddrinfo = slow_resolver(1.5)
        outcome, took = timed(
            lambda: urllib_transport(f"http://slow.invalid:{port}/fast", {}, b"{}", DEADLINE)
        )
        check(
            "before: LIMITATION, a resolver slower than the deadline is not interrupted; the "
            f"call times out when it returns, without connecting ({took:.2f} s)",
            outcome == "timed out" and 1.5 <= took < 2.0,
        )
    finally:
        socket.getaddrinfo = real_resolve
        STOP.set()
        slow.shutdown()
        slow.server_close()
        serving.join(timeout=5)
        stall.close()
        for tunnel in tunnels:
            tunnel.close()
    check("before: no thread is left behind", threading.active_count() == threads)
    left = sorted(open_now() - opened)
    check(
        "before: no socket or descriptor is left open"
        + (f" (left: {'; '.join(described(fd) for fd in left)})" if left else ""),
        not left,
    )


def _call(pin: DownloadPin, limits: CallLimits):
    from workflow_studio_server.interfaces.broker import BrokerCall

    binding = download_binding("lab", "loopback-run", "loopback-download", 1, pin, "real")
    return BrokerCall(FETCH_REF, pin.inputs(), binding, limits)


def _wire(answer) -> dict:
    from workflow_studio_server.broker.wire import answer_to_json

    return answer_to_json(answer)


if __name__ == "__main__":
    reader_at_its_edge()
    round_trip()
    whole_call_time()
    before_the_socket()
    failed = [name for name, held in results if not held]
    print(f"{len(results) - len(failed)} of {len(results)} checks held", flush=True)
    sys.exit(1 if failed else 0)
