"""Guarded SDK 0.5 client tests. HTTP responses and observations stay in memory."""

import asyncio
import json
import socket
import time
from collections import deque
from dataclasses import dataclass
from threading import Event, Thread

import pytest
from workflow_studio_sdk.async_client import AsyncClient
from workflow_studio_sdk.client import Client, StudioRequestError, StudioWaitTimeout
from workflow_studio_sdk.contracts import digest
from workflow_studio_sdk.transports import LoopbackTransport, _LoopbackConnection

_RUN = "run_" + "a" * 24
_OTHER_RUN = "run_" + "b" * 24
_RELEASE = "rel_" + "c" * 24
_OTHER_RELEASE = "rel_" + "d" * 24
_ROOT = "rcp_" + "e" * 24
_PARENT = "rcp_" + "f" * 24
_DIGEST = "1" * 64
_KEY = "synthetic-request-001"
_NOW = "2026-01-01T00:00:00Z"


@dataclass
class Response:
    status_code: int
    body: object

    def json(self):
        return self.body


class Transport:
    def __init__(self, *replies):
        self.replies = deque(replies)
        self.calls = []
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        assert kwargs["follow_redirects"] is False
        if url == "/api/session":
            return Response(200, {"csrf": "local-test"})
        result = self.replies.popleft()
        if isinstance(result, Exception):
            raise result
        if callable(result):
            result = result()
        return result

    def close(self):
        self.closed = True


def run_response(status="queued", **changes):
    body = {
        "id": _RUN,
        "workflow_name": "Fixture",
        "release_id": _RELEASE,
        "release_digest": _DIGEST,
        "version": 1,
        "inputs": {"case_id": "CASE-1"},
        "status": status,
        "steps": [],
        "receipts": {},
        "result": None,
        "reason": None,
        "created_at": _NOW,
        "finished_at": None,
        "execution": {
            "mode": "durable",
            "attempt": int(status != "queued"),
            "max_attempts": 3,
            "next_node": None,
            "events": [],
            "step_attempts": {},
        },
    }
    if status == "blocked":
        body.update(reason={"code": "fixture_blocked", "message": "Fixture"}, finished_at=_NOW)
    body.update(changes)
    return Response(200, body)


def receipt(receipt_id, parent=None, **changes):
    payload = {"field": "synthetic"}
    lineage = (
        {}
        if parent is None
        else {
            "field": {
                "receipt_id": parent,
                "source": "fixture",
                "field": "field",
                "value_digest": digest(payload["field"]),
                "origin": "fixture",
            }
        }
    )
    body = {
        "id": receipt_id,
        "run_id": _RUN,
        "node_id": "fixture",
        "invocation_id": "invocation",
        "operation_id": "fixture.v1",
        "release_digest": _DIGEST,
        "request_digest": _DIGEST,
        "content_digest": digest(payload),
        "origin": "fixture",
        "payload": payload,
        "lineage": lineage,
        "captured_at": _NOW,
        "integrity": "verified",
    }
    body.update(changes)
    return Response(200, body)


@pytest.mark.parametrize(
    "reply,code,outcome",
    [
        (OSError("transport-secret"), "transport_error", "unknown"),
        (Response(302, {"code": "invalid_inputs"}), "request_failed", "unknown"),
        (Response(422, {"code": "credential-canary"}), "request_failed", "unknown"),
        (Response(422, {"code": "outcome_unknown"}), "outcome_unknown", "unknown"),
        (Response(409, {"code": "idempotency_conflict"}), "idempotency_conflict", "rejected"),
        (run_response(release_id=_OTHER_RELEASE), "invalid_response", "unknown"),
    ],
)
def test_submit_diagnostics_preserve_key_and_do_not_replay(reply, code, outcome):
    transport = Transport(reply)
    client = Client(transport)
    with pytest.raises(StudioRequestError) as raised:
        client.submit_run(_RELEASE, {"case_id": "CASE-1"}, _KEY)
    error = raised.value
    assert error.request_key == _KEY
    assert (error.code, error.outcome) == (code, outcome)
    assert error.message == str(error)
    assert error.node_id is None and error.field is None
    assert "secret" not in repr(error) and "canary" not in repr(error)
    assert error.__context__ is None
    assert [(method, path) for method, path, _ in transport.calls] == [
        ("GET", "/api/session"),
        ("POST", "/api/submissions"),
    ]


def test_error_locations_must_match_identifiers_in_the_request():
    transport = Transport(
        Response(
            422,
            {
                "code": "invalid_request",
                "message": "credential-canary",
                "field": "case_id",
                "node_id": "credential_canary",
            },
        )
    )
    client = Client(transport)
    with pytest.raises(StudioRequestError) as raised:
        client.save({"id": "fixture", "inputs": [{"name": "case_id"}]}, 1)
    assert raised.value.field == "case_id"
    assert raised.value.node_id is None
    assert "credential" not in str(raised.value)


def test_watch_yields_changed_snapshots_and_only_reads():
    transport = Transport(run_response(), run_response(), run_response("blocked"))
    client = Client(transport)
    watch = client.watch_run(_RUN, interval=0.01)
    first = next(watch)
    first.workflow_name = "caller mutation"
    assert [run.status for run in watch] == ["blocked"]
    assert len(transport.calls) == 4
    assert all(method == "GET" for method, _, _ in transport.calls)


def test_watch_limit_and_wrong_id():
    transport = Transport(run_response(), run_response(id=_OTHER_RUN))
    client = Client(transport)
    with pytest.raises(StudioWaitTimeout) as raised:
        list(client.watch_run(_RUN, max_polls=1))
    assert raised.value.run_id == _RUN
    with pytest.raises(StudioRequestError) as malformed:
        next(client.watch_run(_RUN))
    assert malformed.value.outcome == "read_only"
    assert len(transport.calls) == 3


def test_trace_checks_identities_and_stops_at_cycle_and_limits():
    transport = Transport(receipt(_ROOT, _PARENT), receipt(_PARENT, _ROOT))
    trace = Client(transport).trace_evidence(_RUN, _ROOT)
    assert [entry.id for entry in trace.receipts] == [_ROOT, _PARENT]
    assert trace.cycles == [_ROOT] and not trace.truncated
    assert len(transport.calls) == 3

    transport = Transport(receipt(_ROOT, _PARENT))
    trace = Client(transport).trace_evidence(_RUN, _ROOT, max_depth=0)
    assert trace.truncated and not trace.cycles and len(transport.calls) == 2

    transport = Transport(receipt(_ROOT, _PARENT), receipt(_PARENT, run_id=_OTHER_RUN))
    with pytest.raises(StudioRequestError):
        Client(transport).trace_evidence(_RUN, _ROOT)


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:8000",
        "http://127.0.0.1",
        "http://127.0.0.1:1023",
        "http://user:secret@127.0.0.1:8000",
        "http://127.0.0.1:8000/api",
        "http://127.0.0.1:8000?",
        "http://192.0.2.1:8000",
    ],
)
def test_transport_requires_explicit_loopback_origin(url):
    with pytest.raises(ValueError, match="loopback origin"):
        LoopbackTransport(url)


def test_loopback_transport_cookie_lifecycle_and_redirect_handling(monkeypatch):
    sent = []
    closed = []
    responses = deque(
        [
            (
                200,
                {"csrf": "fixture-csrf"},
                [("Set-Cookie", "studio_session=local-session; Path=/")],
            ),
            (302, {}, [("Location", "http://192.0.2.1:8000/private")]),
        ]
    )

    class HTTP:
        def __init__(self, host, port, *, deadline):
            assert (host, port) == ("127.0.0.1", 8765)
            assert 0 < deadline.remaining() <= 3

        def request(self, method, url, *, body, headers):
            sent.append((method, url, headers))

        def getresponse(self):
            status, body, headers = responses.popleft()

            class Result:
                def read(self, limit):
                    return json.dumps(body).encode()

                def getheaders(self):
                    return headers

                def close(self):
                    pass

            response = Result()
            response.status = status
            return response

        def close(self):
            closed.append(True)

    monkeypatch.setattr("workflow_studio_sdk.transports._LoopbackConnection", HTTP)
    monkeypatch.setenv("HTTP_PROXY", "http://192.0.2.1:8000")
    with Client.loopback("http://localhost:8765", timeout=3) as client:
        with pytest.raises(StudioRequestError) as raised:
            client.history()
        assert raised.value.status_code == 302
    assert len(sent) == len(closed) == 2
    assert "Cookie" not in sent[0][2]
    assert sent[1][2]["Cookie"] == "studio_session=local-session"
    with pytest.raises(StudioRequestError) as raised:
        client.history()
    assert raised.value.outcome == "not_sent"


@pytest.mark.asyncio
async def test_async_watch_cancellation_leaves_inflight_read_and_never_writes():
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    release = Event()

    def slow_read():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
        return run_response()

    transport = Transport(slow_read)
    async with await AsyncClient.connect(transport) as client:
        watch = client.watch_run(_RUN, interval=0.01)
        reading = asyncio.create_task(anext(watch))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            reading.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reading
        finally:
            release.set()
        await watch.aclose()
    assert not transport.closed
    assert [(method, path) for method, path, _ in transport.calls] == [
        ("GET", "/api/session"),
        ("GET", f"/api/runs/{_RUN}"),
    ]


@pytest.mark.asyncio
async def test_async_write_cancellation_retains_explicit_key():
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    release = Event()

    def lost_ack():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
        raise OSError("transport-canary")

    transport = Transport(lost_ack)
    async with await AsyncClient.connect(transport) as client:
        submitting = asyncio.create_task(client.submit_run(_RELEASE, {"case_id": "CASE-1"}, _KEY))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            submitting.cancel()
            with pytest.raises(asyncio.CancelledError) as raised:
                await submitting
        finally:
            release.set()
        assert raised.value.request_key == _KEY
        assert "unknown" in " ".join(raised.value.__notes__)
    assert len(transport.calls) == 2


@pytest.mark.asyncio
async def test_async_wait_timeout_leaves_accepted_run_and_trace_remains_available():
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    release = Event()

    def slow_read():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
        return run_response()

    transport = Transport(slow_read, receipt(_ROOT, _PARENT), receipt(_PARENT))
    async with await AsyncClient.connect(transport) as client:
        observing = asyncio.create_task(client.wait_for_run(_RUN, timeout=0.2))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            with pytest.raises(StudioWaitTimeout) as raised:
                await observing
            assert raised.value.run_id == _RUN
        finally:
            release.set()
        trace = await client.trace_evidence(_RUN, _ROOT)
        assert [entry.id for entry in trace.receipts] == [_ROOT, _PARENT]
    assert len(transport.calls) == 4 and all(call[0] == "GET" for call in transport.calls)


@pytest.mark.parametrize(
    "update, elapsed, expected",
    [
        ("studio_session=new; Domain=127.0.0.1; Path=/", 0, "old"),
        ("studio_session=new; Secure; Path=/", 0, "old"),
        ("studio_session=new; Path=/api", 0, "old"),
        ("studio_session=new; Path=/; Max-Age=1", 0, "new"),
        ("studio_session=new; Path=/; Max-Age=1", 2, None),
        ("studio_session=; Path=/; Max-Age=0", 0, None),
        ("studio_session=new; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT", 0, None),
        (
            "studio_session=new; Max-Age=20; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
            1,
            "new",
        ),
    ],
)
def test_loopback_transport_uses_scoped_unexpired_cookies(monkeypatch, update, elapsed, expected):
    sent = []
    cookies = deque(
        ["studio_session=old; Path=/; Max-Age=3600", update, "studio_session=ignored; Path=/"]
    )
    clock = [2_000_000_000.0]

    class HTTP:
        status = 200

        def __init__(self, host, port, *, deadline):
            pass

        def request(self, method, url, *, body, headers):
            sent.append(headers.get("Cookie"))

        def getresponse(self):
            return self

        def read(self, limit):
            return b'{"csrf":"local-test"}'

        def getheaders(self):
            return [("Set-Cookie", cookies.popleft())]

        def close(self):
            pass

    monkeypatch.setattr("workflow_studio_sdk.transports._LoopbackConnection", HTTP)
    monkeypatch.setattr("workflow_studio_sdk.transports.time.time", lambda: clock[0])
    with LoopbackTransport("http://127.0.0.1:8765") as transport:
        transport.request("GET", "/api/session", json=None, headers={})
        transport.request("POST", "/api/session/identity", json={}, headers={})
        clock[0] += elapsed
        transport.request("GET", "/api/runs", json=None, headers={})
        transport.request("GET", "/api/runs", json=None, headers={})

    session = f"studio_session={expected}" if expected is not None else None
    assert sent == [None, "studio_session=old", session, session]


@pytest.mark.parametrize("body", [{}, {"csrf": 123}, {"csrf": "private token"}])
def test_malformed_successful_fixture_sign_in_has_unknown_outcome(body):
    transport = Transport(Response(200, body))
    client = Client(transport)
    with pytest.raises(StudioRequestError) as raised:
        client.sign_in_fixture("private-code")
    error = raised.value
    assert (error.code, error.outcome) == ("invalid_response", "unknown")
    assert "private" not in str(error)
    assert client.csrf == "local-test"
    assert len(transport.calls) == 2


def test_closed_injected_loopback_transport_fails_before_dispatch(monkeypatch):
    calls = []

    class HTTP:
        status = 200

        def __init__(self, host, port, *, deadline):
            pass

        def request(self, method, url, *, body, headers):
            calls.append((method, url))

        def getresponse(self):
            return self

        def read(self, limit):
            return b'{"csrf":"local-test"}'

        def getheaders(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr("workflow_studio_sdk.transports._LoopbackConnection", HTTP)
    transport = LoopbackTransport("http://127.0.0.1:8765")
    client = Client(transport)
    transport.close()
    with pytest.raises(StudioRequestError) as raised:
        client.submit_run(_RELEASE, {"case_id": "CASE-1"}, _KEY)
    assert (raised.value.code, raised.value.outcome) == ("client_closed", "not_sent")
    assert raised.value.request_key == _KEY
    assert calls == [("GET", "/api/session")]


def test_closed_transport_diagnostic_does_not_echo_transport_text():
    transport = Transport(
        StudioRequestError("private-canary", code="client_closed", outcome="not_sent")
    )
    with pytest.raises(StudioRequestError) as raised:
        Client(transport).submit_run(_RELEASE, {"case_id": "CASE-1"}, _KEY)
    error = raised.value
    assert (error.code, error.outcome) == ("client_closed", "not_sent")
    assert "private" not in str(error)
    assert error.__context__ is None


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_loopback_total_deadline_interrupts_trickled_http(monkeypatch, phase):
    # A connected local socket pair exercises http.client parsing without any IP socket.
    reader, writer = socket.socketpair()
    body = b'{"csrf":"synthetic-fixture-token"}'
    headers = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body)
    interrupted = Event()

    def synthetic_connect(connection):
        connection.sock = connection.deadline.socket = reader
        reader.settimeout(connection.deadline.remaining())

    def serve_trickle():
        with writer:
            try:
                if phase == "body":
                    writer.sendall(headers)
                for byte in headers + body if phase == "headers" else body:
                    writer.sendall(bytes([byte]))
                    time.sleep(0.015)
            except OSError:
                interrupted.set()

    monkeypatch.setattr(_LoopbackConnection, "connect", synthetic_connect)
    worker = Thread(target=serve_trickle)
    worker.start()
    try:
        with LoopbackTransport("http://127.0.0.1:8765", timeout=0.1) as transport:
            with pytest.raises(TimeoutError, match="timed out"):
                transport.request("GET", "/api/session", json=None, headers={})
    finally:
        reader.close()
        worker.join(timeout=2)
    assert interrupted.is_set() and not worker.is_alive()


@pytest.mark.parametrize(
    "path",
    [
        "/api/workflow-types/pricing-review?version=2",
        "/api/workflow-types/supplier-onboarding?version=2147483647",
        "/api/logic/approvals?include_context=true",
    ],
)
def test_loopback_allows_only_the_exact_type_discovery_reads(path, monkeypatch):
    seen = []

    def connection(*_args, **_kwargs):
        seen.append(True)
        raise OSError("Synthetic connection stopped before opening a socket.")

    monkeypatch.setattr("workflow_studio_sdk.transports._LoopbackConnection", connection)
    with LoopbackTransport("http://127.0.0.1:8788") as transport:
        with pytest.raises(OSError):
            transport.request("GET", path, json=None, headers={})
        for method, invalid in (
            ("POST", path),
            ("GET", path + "&extra=true"),
            ("GET", "/api/logic/approvals?include_context=1"),
            ("GET", "/api/workflow-types/pricing-review?version=0"),
            ("GET", "/api/workflow-types/pricing-review?version=2147483648"),
        ):
            with pytest.raises(ValueError):
                transport.request(method, invalid, json=None, headers={})
    assert seen == [True]
